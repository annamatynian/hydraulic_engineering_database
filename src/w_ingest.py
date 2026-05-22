"""
w_ingest.py — Оркестратор пайплайна «PDF (лабораторный анализ воды) → SQLite».

Поток:
    PDF
     → parse_docling.parse_pdf()          # Docling → Markdown (fallback: PyMuPDF, pdfminer)
     → sanitize.sanitize_for_prompt()     # OCR-очистка + injection-фильтр
     → Gemini/Claude (v2_water_analysis)  # Raw JSON {protokol, samples}
     → _save_validation_json()            # *.water.json — сырой ответ модели (для валидации)
     → _convert_konduktivita()            # µS/cm → mS/m (в коде, до Pydantic)
     → _validate_water_json()             # Pydantic → WaterValidationResult
     →   model_validator.compute_derived()# tvrdost_dH + все klasifikace (в коде)
     → _save_processed_json()             # *.water.processed.json — финал после pipeline
     → db_write.write_water_analysis()    # → SQLite

Архитектура (v2 — «код считает, модель только извлекает»):
  - Одноагентный: один промпт v2_water_analysis.txt
  - Модель возвращает ТОЛЬКО сырые числа + цитаты + konduktivita_jednotka.
    Никаких классификаций, никаких конвертаций со стороны модели.
  - _convert_konduktivita(): конвертация µS/cm → mS/m выполняется в коде.
  - model_validator.compute_derived(): tvrdost_dH = mmol × 5.6, все klasifikace —
    вычисляются принудительно, значения из JSON модели игнорируются.
  - JSON-схема: {protokol: {...}, samples: [...]} — не {document: ..., wells: [...]}
  - Запись через write_water_analysis() — не write_to_db()
  - Documents: INSERT OR IGNORE через _ensure_document()

Использование:
    python src/w_ingest.py "Docs/protokol_ALS_PR2512139.pdf"
    python src/w_ingest.py Docs/water/
    python src/w_ingest.py Docs/water/ --db db/test.db
    python src/w_ingest.py "Docs/protokol.pdf" --quiet
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

# WHY: Windows defaults to cp1252 для stdout/pipes и для HTTP-транспорта
# в google-genai. Должно быть до любых других импортов.
if sys.platform == "win32":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")

import yaml

_ROOT = Path(__file__).parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.db_schema import DEFAULT_DB, create_schema
from src.db_write import WriteStats, write_water_analysis
from src.extract import _call_api, _provider, parse_json
from src.models import WaterAnalysisProtocolModel, WaterAnalysisSampleModel
from src.parse_docling import parse_pdf
from src.sanitize import sanitize_for_prompt
from src.validate import ExtractionMeta, _load_pipeline_version

_CONFIG_PATH   = _ROOT / "config" / "thresholds.yaml"
_WATER_PROMPT  = _ROOT / "prompts" / "v2_water_analysis.txt"
_ROUTER_PROMPT = _ROOT / "prompts" / "v2_water_router.txt"
_OUTPUT_DIR    = _ROOT / "data" / "processed"

# Роутер запускается только если страниц > порога. Маленькие документы идут в экстрактор как есть.
_ROUTER_PAGE_THRESHOLD = 6


# ── Конфигурация ──────────────────────────────────────────────────────────────

def _load_config() -> dict:
    if _CONFIG_PATH.exists():
        with open(_CONFIG_PATH, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    return {}


def _preferred_parser(cfg: dict, cli_parser: str | None) -> str:
    if cli_parser:
        return cli_parser
    return cfg.get("parser", {}).get("preferred", "docling")


def _active_model(cfg: dict) -> str:
    provider = cfg.get("provider", "gemini").lower()
    if provider == "claude":
        return cfg.get("claude", {}).get("model", "claude-sonnet-4-6")
    return cfg.get("gemini", {}).get("model", "gemini-2.5-flash")


# ── Промпт ───────────────────────────────────────────────────────────────────

def _load_water_prompt(markdown_text: str) -> str:
    """Загружает промпт анализа воды и вставляет текст документа."""
    if not _WATER_PROMPT.exists():
        raise FileNotFoundError(f"Промпт не найден: {_WATER_PROMPT}")
    template = _WATER_PROMPT.read_text(encoding="utf-8")
    if "{DOCUMENT_TEXT}" not in template:
        raise ValueError(
            f"Промпт {_WATER_PROMPT} не содержит плейсхолдер {{DOCUMENT_TEXT}}"
        )
    return template.replace("{DOCUMENT_TEXT}", markdown_text)


def _is_ocr_empty_text(text: str) -> bool:
    """
    True если OCR-текст пустой или состоит только из HTML-комментариев (OCR FAILED).
    Используется в _call_api_water() чтобы решить: один вызов с всеми PNG или
    постраничные вызовы.
    """
    import re as _re
    non_comment = _re.sub(r"<!--.*?-->", "", text, flags=_re.DOTALL).strip()
    return len(non_comment) < 30


def _route_water_pages(
    pdf_path: "Path",
    page_images: "dict[int, bytes]",
    provider: str,
) -> tuple[str, list[int]]:
    """
    Роутер документа: определяет тип документа и находит страницы с анализом воды.

    Алгоритм:
    - Рендерим все страницы в 75 DPI (в 4 раза меньше токенов чем 200 DPI)
    - Один вызов модели со всеми страницами + короткий промпт
    - Возвращает (doc_type, water_pages):
        doc_type = "water_only" → экстрактор получает все страницы
        doc_type = "mixed"      → экстрактор получает только water_pages (0-based)
        doc_type = "unknown"    → fallback, экстрактор получает все страницы

    WHY 75 DPI: достаточно читать заголовки и структуру таблиц — не нужно читать числа.
    WHY один вызов: классификация и навигация в одном запросе — дешевле.
    """
    from src.parse_docling import render_page_as_png_lowres

    if not _ROUTER_PROMPT.exists():
        print("[w_ingest] [Router] Промпт v2_water_router.txt не найден — fallback: все страницы", flush=True)
        return "unknown", []

    router_prompt = _ROUTER_PROMPT.read_text(encoding="utf-8")
    total_pages = max(page_images.keys()) + 1 if page_images else 0
    print(f"[w_ingest] [Router] Рендеринг {total_pages} стр. @ 75 DPI для классификации...", flush=True)

    # Рендерим все страницы в 75 DPI
    lowres_images: dict[int, bytes] = {}
    for idx in sorted(page_images.keys()):
        try:
            lowres_images[idx] = render_page_as_png_lowres(pdf_path, idx, dpi=75)
        except Exception as e:
            print(f"[w_ingest] [Router] Стр. {idx+1}: ошибка рендеринга: {e}", flush=True)

    # Если page_images пуст (OCR-текстовый документ) — рендерим все страницы
    if not lowres_images:
        print("[w_ingest] [Router] Нет PNG для роутера — пропускаю fallback", flush=True)
        return "unknown", []

    # Один вызов модели со всеми страницами
    try:
        raw_response = _call_api(
            router_prompt, provider,
            page_images=lowres_images,
            label="[Router]",
        )
        result = parse_json(raw_response)
    except Exception as e:
        print(f"[w_ingest] [Router] Ошибка вызова API: {e} — fallback: все страницы", flush=True)
        return "unknown", []

    doc_type = result.get("doc_type", "unknown")
    # Роутер возвращает 1-based номера — переводим в 0-based для совместимости с page_images
    water_pages_1based = result.get("water_pages") or []
    water_pages_0based = [p - 1 for p in water_pages_1based if isinstance(p, int) and p >= 1]

    print(
        f"[w_ingest] [Router] doc_type={doc_type!r} | "
        f"water_pages={water_pages_1based}",
        flush=True,
    )
    return doc_type, water_pages_0based


def _merge_page_jsons(responses: list[dict]) -> dict:
    """
    Объединяет JSON-ответы постраничных вызовов в единый dict.

    WHY: при постраничном парсинге стр. 1 даёт {protokol, samples[]} с хим. параметрами,
    стр. 2 даёт {protokol, samples[]} с микробиологией + подписью.
    Мерж стратегия:
      - protokol: берём из первого ответа где поле не null, заполняю оставшиеся null из других
      - samples: объединяем samples[] из всех ответов — sample_id используется как ключ,
        если один sample_id встречается в нескольких ответах — поля null заполняются из других.
    """
    if not responses:
        return {}
    if len(responses) == 1:
        return responses[0]

    # Объединяем protokol: берём первое не-null значение для каждого поля
    merged_proto: dict = {}
    proto_keys = ["cislo_protokolu", "datum_vystaveni", "datum_odberu",
                  "laborator", "zakaznik", "misto_odberu"]
    for key in proto_keys:
        for resp in responses:
            val = (resp.get("protokol") or {}).get(key)
            if val is not None:
                merged_proto[key] = val
                break
        else:
            merged_proto[key] = None

    # Объединяем samples: используем sample_id как ключ, заполняем null-поля из других ответов
    samples_by_id: dict[str, dict] = {}
    all_samples_ordered: list[str] = []  # сохраняем порядок
    for resp in responses:
        for s in (resp.get("samples") or []):
            sid = str(s.get("sample_id") or "")
            if sid not in samples_by_id:
                samples_by_id[sid] = dict(s)
                all_samples_ordered.append(sid)
            else:
                # Дополняем null-поля из этого ответа
                existing = samples_by_id[sid]
                for k, v in s.items():
                    if existing.get(k) is None and v is not None:
                        existing[k] = v

    merged_samples = [samples_by_id[sid] for sid in all_samples_ordered]

    return {"protokol": merged_proto, "samples": merged_samples}


def _call_api_water(
    prompt: str,
    provider: str,
    page_images: "dict[int, bytes] | None",
    ocr_text: str,
) -> str:
    """
    Умный вызов API для water-парсинга.

    Два режима:
      A) OCR-текст есть → один вызов со 0 или более PNG (Legacy режим, без изменений).
      B) OCR-текст пустой/сломан → постраничные вызовы: каждый PNG отдельным вызовом →
         результаты merge.

    WHY постраничные вызовы: Gemini при 2+ PNG в одном запросе путает строки
    между страницами в плотных таблицах. Для doc20-N (ЗУ Ostrava): стр. 1 = химия,
    стр. 2 = микробиология. Отдельные вызовы устраняют пересечение.
    """
    if not page_images or not _is_ocr_empty_text(ocr_text):
        # Режим A: OCR-текст есть — один вызов (легаси)
        return _call_api(prompt, provider, page_images=page_images, label="[Water]")

    if len(page_images) == 1:
        # Режим B с одной страницей — один вызов, оптимизация не нужна
        print("[w_ingest] Vision-only: 1 PNG — один вызов", flush=True)
        return _call_api(prompt, provider, page_images=page_images, label="[Water-p1]")

    # Режим B с несколькими страницами — постраничные вызовы
    page_indices = sorted(page_images.keys())
    print(
        f"[w_ingest] Vision-only: {len(page_indices)} PNG — постраничные вызовы "
        f"(стр. {[i+1 for i in page_indices]})",
        flush=True,
    )
    page_responses: list[dict] = []
    for page_idx in page_indices:
        single_page = {page_idx: page_images[page_idx]}
        label = f"[Water-p{page_idx+1}]"
        raw_resp = _call_api(prompt, provider, page_images=single_page, label=label)
        try:
            page_responses.append(parse_json(raw_resp))
        except json.JSONDecodeError as e:
            print(f"[w_ingest] [WARN] Стр. {page_idx+1}: невалидный JSON: {e}", file=sys.stderr)

    if not page_responses:
        raise RuntimeError("[w_ingest] Все постраничные вызовы вернули невалидный JSON")

    merged = _merge_page_jsons(page_responses)
    # Возвращаем JSON-строку чтобы остальной пайплайн не менялся
    return json.dumps(merged, ensure_ascii=False)


# ── Конвертация единиц (в коде, до Pydantic) ─────────────────────────────────

def _convert_konduktivita(
    raw_value: float | None,
    unit: str | None,
) -> tuple[float | None, list[str]]:
    """
    Конвертирует конduктивность в mS/m.

    Архитектура (v2): модель возвращает konduktivita_raw в оригинальных единицах
    и konduktivita_jednotka. Конвертацию выполняет КОД — не модель.

    Правила (Excel: mS/m — эталонная единица):
      mS/m               → значение без изменения
      µS/cm (варианты)   → значение ÷ 10
      None / неизвестная → предупреждение, значение без изменения

    Возвращает: (konduktivita_ms_m, [список предупреждений])
    """
    warns: list[str] = []
    if raw_value is None:
        return None, warns

    # Нормализация единицы: µ и μ — разные Unicode-символы
    unit_norm = (unit or "").strip().lower().replace("\u00b5", "u").replace("\u03bc", "u")

    if unit_norm == "ms/m":
        return round(raw_value, 4), warns
    elif unit_norm == "":
        warns.append(
            f"[KONDUKTIVITA] konduktivita_jednotka отсутствует, "
            f"значение {raw_value} принято как mS/m — проверьте документ"
        )
        return round(raw_value, 4), warns
    elif "us/cm" in unit_norm or "s/cm" in unit_norm:
        converted = round(raw_value / 10.0, 4)
        warns.append(
            f"[KONDUKTIVITA] Конвертация: {raw_value} {unit} ÷ 10 = {converted} mS/m"
        )
        return converted, warns
    else:
        warns.append(
            f"[KONDUKTIVITA] Неизвестная единица {unit!r}, "
            f"значение {raw_value} принято без конвертации — проверьте документ"
        )
        return round(raw_value, 4), warns


# ── Валидация JSON воды ───────────────────────────────────────────────────────

@dataclass
class WaterValidationResult:
    protocol: Optional[WaterAnalysisProtocolModel]
    samples:  list[WaterAnalysisSampleModel]
    warnings: list[str]
    errors:   list[str]

    @property
    def ok(self) -> bool:
        return self.protocol is not None and len(self.errors) == 0

    @property
    def has_data(self) -> bool:
        return self.protocol is not None and len(self.samples) > 0


def _validate_water_json(
    raw: dict,
    *,
    doc_id: str,
) -> WaterValidationResult:
    """
    Валидирует JSON {protokol: {...}, samples: [...]} через Pydantic-модели.

    Архитектура (v2 — «код считает, модель только извлекает»):
      - _convert_konduktivita(): конвертация единиц выполняется ЗДЕСЬ, до Pydantic.
      - Классификации из JSON модели игнорируются полностью — None передаётся
        в Pydantic, model_validator.compute_derived() вычисляет всё сам.
      - Мягкая валидация: невалидный образец пропускается с ошибкой, не стопит всё.
      - Если protokol невалиден — result.protocol = None, записи не будет.
    """
    from pydantic import ValidationError

    warns:  list[str] = []
    errors: list[str] = []

    # ── Протокол ──────────────────────────────────────────────────────────────
    raw_proto = raw.get("protokol") or {}
    if not isinstance(raw_proto, dict):
        errors.append(
            f"'protokol' ожидался dict, получен {type(raw_proto).__name__}"
        )
        return WaterValidationResult(None, [], warns, errors)

    protocol_model: Optional[WaterAnalysisProtocolModel] = None
    try:
        protocol_model = WaterAnalysisProtocolModel(
            doc_id=doc_id,
            cislo_protokolu=raw_proto.get("cislo_protokolu"),
            datum_vystaveni=raw_proto.get("datum_vystaveni"),
            datum_odberu=raw_proto.get("datum_odberu"),
            laborator=raw_proto.get("laborator"),
            zakaznik=raw_proto.get("zakaznik"),
            misto_odberu=raw_proto.get("misto_odberu"),
        )
    except (ValidationError, TypeError) as e:
        errors.append(f"WaterAnalysisProtocol: {e}")
        return WaterValidationResult(None, [], warns, errors)

    if not protocol_model.cislo_protokolu:
        warns.append(
            "cislo_protokolu отсутствует — протокол будет записан без номера"
        )

    # ── Образцы ───────────────────────────────────────────────────────────────
    raw_samples = raw.get("samples") or []
    if not isinstance(raw_samples, list):
        errors.append(
            f"'samples' ожидался list, получен {type(raw_samples).__name__}"
        )
        return WaterValidationResult(protocol_model, [], warns, errors)

    if not raw_samples:
        warns.append("Модель вернула пустой список samples[] — данных для записи нет")

    sample_models: list[WaterAnalysisSampleModel] = []

    for i, rs in enumerate(raw_samples):
        if not isinstance(rs, dict):
            errors.append(
                f"samples[{i}]: ожидался dict, получен {type(rs).__name__} — пропущен"
            )
            continue

        sample_id_str = rs.get("sample_id", "?")

        # ── Конвертация konduktivita в коде, до Pydantic ───────────────────
        # WHY: модель (v2) возвращает raw-значение + единицу без конвертации.
        # Конвертацию выполняем здесь чтобы гарантировать правильность
        # независимо от того что сделала или не сделала модель.
        konduktivita_ms_m, k_warns = _convert_konduktivita(
            rs.get("konduktivita_raw"),
            rs.get("konduktivita_jednotka"),
        )
        for w in k_warns:
            warns.append(f"samples[{i}] ({sample_id_str}): {w}")

        # protocol_id = 0 — placeholder; реальный id подставляет write_water_analysis()
        # после INSERT в WaterAnalysisProtocols.
        #
        # Классификации передаём как None — model_validator.compute_derived()
        # вычислит их принудительно из числовых значений.
        # tvrdost_dH = None — compute_derived() пересчитает из tvrdost_mmol_l × 5.6.
        try:
            sample = WaterAnalysisSampleModel(
                protocol_id=0,
                well_id=None,
                nazev_vzorku=rs.get("nazev_vzorku"),
                sample_ref=rs.get("sample_id"),     # JSON sample_id → sample_ref в БД
                datum_odberu=rs.get("datum_odberu"),
                Ca_mg_l=rs.get("Ca_mg_l"),
                Ca_klasifikace_rizika=None,          # compute_derived() заполнит
                Fe_mg_l=rs.get("Fe_mg_l"),
                Fe_klasifikace_rizika=None,
                Mn_mg_l=rs.get("Mn_mg_l"),
                Mn_klasifikace_rizika=None,
                konduktivita_ms_m=konduktivita_ms_m, # уже сконвертировано выше
                konduktivita_klasifikace=None,
                koliformni_ktj_100ml=rs.get("koliformni_ktj_100ml"),
                koliformni_klasifikace=None,
                ecoli_ktj_100ml=rs.get("ecoli_ktj_100ml"),
                ecoli_klasifikace=None,
                tvrdost_mmol_l=rs.get("tvrdost_mmol_l"),
                tvrdost_dH=None,                    # compute_derived() вычислит
                klasifikace_tvrdosti=None,           # compute_derived() вычислит
            )
            sample_models.append(sample)
        except (ValidationError, TypeError) as e:
            errors.append(f"samples[{i}] ({sample_id_str}): {e}")
            warns.append(f"Образец samples[{i}] пропущен из-за ошибки валидации")

    return WaterValidationResult(protocol_model, sample_models, warns, errors)


# ── Отчёт валидации ───────────────────────────────────────────────────────────

def _print_water_report(
    result: WaterValidationResult,
    *,
    source_filename: str,
    doc_id: str,
) -> None:
    """Аналог print_validation_report() из validate.py для water-данных."""
    print("\n-- WATER VALIDATION REPORT -------------------------------------------")
    print(f"  Файл       : {source_filename}")
    print(f"  doc_id     : {doc_id}")

    if result.protocol:
        p = result.protocol
        print(f"  Протокол   : {p.cislo_protokolu or '(без номера)'}")
        print(f"  Лаборатория: {p.laborator or '(не указана)'}")
        print(f"  Заказчик   : {p.zakaznik or '(не указан)'}")
        print(f"  Дата выдачи: {p.datum_vystaveni or '(не указана)'}")
        print(f"  Дата отбора: {p.datum_odberu or '(не указана)'}")
        print(f"  Место отбора: {p.misto_odberu or '(не указано)'}")
    else:
        print("  Протокол   : [НЕ ВАЛИДИРОВАН]")

    print(f"  Образцов   : {len(result.samples)}")
    for i, s in enumerate(result.samples):
        print(f"\n  [Образец {i + 1}]  {s.sample_ref or s.nazev_vzorku or '(без ID)'}")
        print(f"    Ca          = {s.Ca_mg_l} mg/l  [{s.Ca_klasifikace_rizika}]")
        print(f"    Fe          = {s.Fe_mg_l} mg/l  [{s.Fe_klasifikace_rizika}]")
        print(f"    Mn          = {s.Mn_mg_l} mg/l  [{s.Mn_klasifikace_rizika}]")
        print(f"    Kondukt.    = {s.konduktivita_ms_m} mS/m  [{s.konduktivita_klasifikace}]")
        print(f"    Koliformní  = {s.koliformni_ktj_100ml} KTJ/100ml  [{s.koliformni_klasifikace}]")
        print(f"    E. coli     = {s.ecoli_ktj_100ml} KTJ/100ml  [{s.ecoli_klasifikace}]")
        print(f"    Tvrdost     = {s.tvrdost_mmol_l} mmol/l -> {s.tvrdost_dH} dH  [{s.klasifikace_tvrdosti}]")

    print()
    if result.warnings:
        print(f"  Предупреждения ({len(result.warnings)}):")
        for w in result.warnings:
            print(f"    [WARN]  {w}")
    if result.errors:
        print(f"\n  Ошибки ({len(result.errors)}):")
        for e in result.errors:
            print(f"    [ERROR] {e}")
    else:
        print("  [OK] Ошибок валидации нет.")
    print("----------------------------------------------------------------------\n")


# ── Запись документа (Documents) ─────────────────────────────────────────────

def _ensure_document(
    conn,
    *,
    doc_id: str,
    file_hash: str,
    source_filename: str,
    meta: ExtractionMeta,
) -> bool:
    """
    INSERT OR IGNORE документа в таблицу Documents.

    WHY отдельная функция: write_water_analysis() не трогает Documents.
    Возвращает True если документ был вставлен (новый), False — уже существовал.

    WHY UPDATE source_filename: один PDF может обрабатываться двумя пайплайнами
    (скважинным и водным) под разными именами файла. При повторном запуске
    водного пайплайна source_filename обновляется до актуального имени (w_doc*.pdf),
    чтобы в БД было видно что документ обработан и водным пайплайном тоже.
    """
    cur = conn.cursor()
    cur.execute(
        """
        INSERT OR IGNORE INTO Documents
            (doc_id, file_hash, nazev_akce, typ_zpravy,
             source_filename, ingestion_ts, pipeline_version)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            doc_id,
            file_hash,
            None,
            "laboratorni protokol",
            source_filename,
            datetime.now(timezone.utc).isoformat(),
            meta.pipeline_version,
        ),
    )
    if cur.rowcount == 1:
        return True
    # Документ уже существует — обновляем source_filename если изменилось
    cur.execute(
        """
        UPDATE Documents
        SET source_filename = ?
        WHERE doc_id = ? AND source_filename != ?
        """,
        (source_filename, doc_id, source_filename),
    )
    if cur.rowcount == 1:
        print(f"[w_ingest] source_filename обновлён: doc_id={doc_id} → {source_filename}")
    return False


# ── Сохранение JSON-файлов ─────────────────────────────────────────────────────
#
# Архитектура (аналогична extract.py для скважин):
#
#   *.water.json           ← сырой ответ модели, ДО Pydantic  [для валидации инженером]
#                            sample_id, konduktivita_raw, konduktivita_jednotka,
#                            _quote-цитаты, tvrdost_dH=null, klasifikace=null.
#                            Аналог {stem}.json в ingest.py/extract.py (скважины).
#
#   *.water.processed.json ← финал после pipeline, ПОСЛЕ Pydantic  [для сверки с БД]
#                            sample_ref, konduktivita_ms_m, _quote-цитаты,
#                            вычисленные tvrdost_dH, все klasifikace_rizika.
#
#   data/raw/water/*.water.raw.json ← необработанный ответ модели (аудит)

_WATER_RAW_DIR = _OUTPUT_DIR / "raw" / "water"


def _save_validation_json(stem: str, raw_data: dict) -> None:
    """Сохраняет *.water.json — сырой ответ модели ДО Pydantic.

    Основной файл для валидации инженером. Точно соответствует схеме
    промпта v2_water_analysis.txt. Аналог {stem}.json в extract.py (скважины).
    """
    try:
        _OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        out = _OUTPUT_DIR / f"{stem}.water.json"
        out.write_text(json.dumps(raw_data, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[w_ingest] JSON для валидации (сырой ответ модели): {out}")
    except OSError as e:
        print(f"[w_ingest] [WARN] Не удалось сохранить validation JSON: {e}", file=sys.stderr)


def _save_raw_json(stem: str, data: dict) -> None:
    """Сохраняет *.water.raw.json в raw/water/ — необработанный ответ модели (аудит)."""
    try:
        _WATER_RAW_DIR.mkdir(parents=True, exist_ok=True)
        out = _WATER_RAW_DIR / f"{stem}.water.raw.json"
        out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[w_ingest] Raw JSON (аудит, raw/water/): {out}")
    except OSError as e:
        print(f"[w_ingest] [WARN] Не удалось сохранить raw JSON: {e}", file=sys.stderr)


def _save_raw_error(stem: str, raw_text: str) -> None:
    """Сохраняет сырой ответ модели при ошибке парсинга JSON."""
    try:
        _WATER_RAW_DIR.mkdir(parents=True, exist_ok=True)
        out = _WATER_RAW_DIR / f"{stem}.water.error.txt"
        out.write_text(raw_text, encoding="utf-8", errors="replace")
        print(f"[w_ingest] Ошибочный ответ сохранён: {out}", file=sys.stderr)
    except OSError:
        pass


def _save_processed_json(stem: str, result: "WaterValidationResult", raw_data: dict | None = None) -> Path:
    """Сохраняет *.water.processed.json — финал ПОСЛЕ pipeline.

    Содержит данные из Pydantic-объектов (уже после compute_derived()):
    sample_ref, konduktivita_ms_m, вычисленные tvrdost_dH, все klasifikace_rizika.
    _quote-цитаты пробрасываются из raw_data.
    Используется для сверки что реально пошло в БД, не для валидации парсера.
    """
    try:
        _OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        out = _OUTPUT_DIR / f"{stem}.water.processed.json"

        # Индексируем цитаты из raw_data по порядку образцов
        raw_samples: list[dict] = []
        if raw_data and isinstance(raw_data.get("samples"), list):
            raw_samples = raw_data["samples"]

        proto = result.protocol
        full: dict = {
            "protokol": {
                "cislo_protokolu": proto.cislo_protokolu if proto else None,
                "datum_vystaveni": proto.datum_vystaveni if proto else None,
                "datum_odberu":    proto.datum_odberu    if proto else None,
                "laborator":       proto.laborator       if proto else None,
                "zakaznik":        proto.zakaznik        if proto else None,
                "misto_odberu":    proto.misto_odberu    if proto else None,
            },
            "samples": [
                {
                    "sample_ref":               s.sample_ref,
                    "nazev_vzorku":             s.nazev_vzorku,
                    "datum_odberu":             s.datum_odberu,
                    "Ca_mg_l":                  s.Ca_mg_l,
                    "Ca_mg_l_quote":            raw_samples[i].get("Ca_mg_l_quote")            if i < len(raw_samples) else None,
                    "Ca_klasifikace_rizika":    s.Ca_klasifikace_rizika,
                    "Fe_mg_l":                  s.Fe_mg_l,
                    "Fe_mg_l_quote":            raw_samples[i].get("Fe_mg_l_quote")            if i < len(raw_samples) else None,
                    "Fe_klasifikace_rizika":    s.Fe_klasifikace_rizika,
                    "Mn_mg_l":                  s.Mn_mg_l,
                    "Mn_mg_l_quote":            raw_samples[i].get("Mn_mg_l_quote")            if i < len(raw_samples) else None,
                    "Mn_klasifikace_rizika":    s.Mn_klasifikace_rizika,
                    "konduktivita_ms_m":        s.konduktivita_ms_m,
                    "konduktivita_quote":       raw_samples[i].get("konduktivita_quote")       if i < len(raw_samples) else None,
                    "konduktivita_klasifikace": s.konduktivita_klasifikace,
                    "koliformni_ktj_100ml":     s.koliformni_ktj_100ml,
                    "koliformni_quote":         raw_samples[i].get("koliformni_quote")         if i < len(raw_samples) else None,
                    "koliformni_klasifikace":   s.koliformni_klasifikace,
                    "ecoli_ktj_100ml":          s.ecoli_ktj_100ml,
                    "ecoli_quote":              raw_samples[i].get("ecoli_quote")              if i < len(raw_samples) else None,
                    "ecoli_klasifikace":        s.ecoli_klasifikace,
                    "tvrdost_mmol_l":           s.tvrdost_mmol_l,
                    "tvrdost_mmol_l_quote":     raw_samples[i].get("tvrdost_mmol_l_quote")     if i < len(raw_samples) else None,
                    "tvrdost_dH":               s.tvrdost_dH,
                    "klasifikace_tvrdosti":     s.klasifikace_tvrdosti,
                }
                for i, s in enumerate(result.samples)
            ],
        }
        out.write_text(json.dumps(full, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[w_ingest] Processed JSON (финал после pipeline): {out}")
        return out
    except OSError as e:
        print(f"[w_ingest] [WARN] Не удалось сохранить processed JSON: {e}", file=sys.stderr)
    return _OUTPUT_DIR / f"{stem}.water.processed.json"  # путь даже при ошибке записи


# ── Обработка одного файла ────────────────────────────────────────────────────

def process_water_file(
    pdf_path: Path,
    *,
    db_path: str | Path = DEFAULT_DB,
    preferred_parser: str = "docling",
    model_version: str = "gemini-2.5-flash",
    skip_agent: bool = False,
    dry_run: bool = True,
    verbose: bool = True,
) -> tuple[WaterValidationResult | None, WriteStats | None]:
    """
    Полный пайплайн для одного PDF с лабораторным анализом воды.
    Возвращает (WaterValidationResult, WriteStats) или (None, None) при критической ошибке.
    """
    import hashlib
    t_start = time.time()
    print(f"\n{'='*60}")
    print(f"[w_ingest] Файл: {pdf_path.name}")
    print(f"{'='*60}", flush=True)

    # Шаг 1: PDF -> Markdown
    try:
        markdown_text, parser_used, page_images = parse_pdf(
            pdf_path, preferred=preferred_parser
        )
        print(f"[w_ingest] Текст: {len(markdown_text)} символов | парсер: {parser_used}")
        if page_images:
            print(f"[w_ingest] Vision-fallback: {len(page_images)} стр. переданы как PNG")
    except Exception as e:
        print(f"[w_ingest] КРИТИЧЕСКАЯ ОШИБКА при парсинге PDF: {e}", file=sys.stderr)
        return None, None

    # Шаг 2: Санация
    clean_text = sanitize_for_prompt(markdown_text, source=pdf_path.name)
    print(f"[w_ingest] После санации: {len(clean_text)} символов")

    # Шаг 2а: Page Router — только для больших документов (vision-режим)
    # WHY: для чисто водных протоколов роутер не нужен и добавляет лишний вызов.
    # Запускаем только если: страниц > порога И документ в vision-режиме (есть page_images).
    # Текстовые документы (page_images пуст) идут напрямую — OCR уже дал текст.
    provider = _provider()
    if page_images and len(page_images) > _ROUTER_PAGE_THRESHOLD:
        print(
            f"[w_ingest] Документ {len(page_images)} стр. > порога {_ROUTER_PAGE_THRESHOLD} "
            f"— запускаем роутер",
            flush=True,
        )
        doc_type, water_pages_0based = _route_water_pages(pdf_path, page_images, provider)

        if doc_type == "mixed" and water_pages_0based:
            # Фильтруем page_images — оставляем только страницы с протоколом воды
            original_count = len(page_images)
            page_images = {i: page_images[i] for i in water_pages_0based if i in page_images}
            print(
                f"[w_ingest] [Router] Смешанный документ: {original_count} стр. → "
                f"{len(page_images)} стр. (стр. {[p+1 for p in sorted(page_images)]})",
                flush=True,
            )
        elif doc_type == "mixed" and not water_pages_0based:
            print(
                "[w_ingest] [Router] Смешанный документ, но протокол воды не найден "
                "— пропускаем файл",
                file=sys.stderr,
            )
            return None, None
        else:
            # water_only или unknown — страницы без изменений
            print(
                f"[w_ingest] [Router] doc_type={doc_type!r} — все страницы передаём экстрактору",
                flush=True,
            )
    else:
        reason = "нет PNG (текстовый PDF)" if not page_images else f"≤ {_ROUTER_PAGE_THRESHOLD} стр."
        print(f"[w_ingest] Роутер пропущен ({reason}) — экстрактор получает весь документ", flush=True)

    # Шаг 3: Gemini/Claude -> Raw JSON
    try:
        prompt   = _load_water_prompt(clean_text)
        print(f"\n[w_ingest] === Запрос к {provider.upper()} (water analysis) ===", flush=True)
        raw_response = _call_api_water(
            prompt, provider,
            page_images=page_images,
            ocr_text=clean_text,
        )
    except Exception as e:
        print(f"[w_ingest] КРИТИЧЕСКАЯ ОШИБКА при вызове API: {e}", file=sys.stderr)
        return None, None

    print("\n-- WATER RAW (первые 800 символов) -----------------------------------")
    print(raw_response[:800])
    print("----------------------------------------------------------------------\n")

    try:
        raw_data = parse_json(raw_response)
    except json.JSONDecodeError as e:
        print(f"[w_ingest] ОШИБКА: невалидный JSON от модели: {e}", file=sys.stderr)
        _save_raw_error(pdf_path.stem, raw_response)
        return None, None

    # Шаг 4: Сохранение JSON для валидации инженером (сырой ответ модели, ДО Pydantic)
    _save_validation_json(pdf_path.stem, raw_data)

    # Шаг 4б: Сохранение необработанного ответа модели в raw/ (аудит)
    _save_raw_json(pdf_path.stem, raw_data)

    # Шаг 5: Хэши + метаданные
    try:
        file_bytes = pdf_path.read_bytes()
        full_hash  = hashlib.sha256(file_bytes).hexdigest()
    except OSError:
        seed      = pdf_path.name.encode()
        full_hash = hashlib.sha256(seed).hexdigest()

    doc_id = full_hash[:12]

    meta = ExtractionMeta(
        model_version=model_version,
        pipeline_version=_load_pipeline_version(),
        parser_used=parser_used,
        processed_by_fallback=(parser_used != "docling"),
    )

    # Шаг 6: Pydantic-валидация + конвертация + классификация (всё в коде)
    result = _validate_water_json(raw_data, doc_id=doc_id)

    # Шаг 6б: Сохранение processed JSON (финал после pipeline, для сверки с БД)
    processed_json_path = _save_processed_json(pdf_path.stem, result, raw_data)

    if verbose:
        _print_water_report(result, source_filename=pdf_path.name, doc_id=doc_id)

    if not result.has_data:
        print(f"[w_ingest] Нет данных для записи — пропускаем {pdf_path.name}", file=sys.stderr)
        return result, None

    # Шаг 7: Запись в SQLite
    stats = WriteStats()
    conn  = create_schema(str(db_path))

    try:
        with conn:
            is_new_doc = _ensure_document(
                conn,
                doc_id=doc_id,
                file_hash=full_hash,
                source_filename=pdf_path.name,
                meta=meta,
            )
            if is_new_doc:
                stats.documents += 1
                print(f"[w_ingest] Новый документ записан: doc_id={doc_id}")
            else:
                # Документ уже в БД — write_water_analysis сделает upsert протокола
                print(f"[w_ingest] Документ уже в БД, обновляем протокол: doc_id={doc_id}")

            write_water_analysis(
                conn,
                result.protocol,
                result.samples,
                doc_id=doc_id,
                meta=meta,
                stats=stats,
                raw_samples=(raw_data.get("samples") if isinstance(raw_data, dict) else None),
            )

    except Exception as e:
        import traceback
        stats.errors.append(f"DB error: {e}")
        print(f"[w_ingest] ОШИБКА — транзакция откатана: {e}", file=sys.stderr)
        traceback.print_exc()
    finally:
        conn.close()

    elapsed = time.time() - t_start
    print(f"[w_ingest] Готово за {elapsed:.1f} с | {stats}")

    if stats.errors:
        print("[w_ingest] ОШИБКИ при записи:", file=sys.stderr)
        for err in stats.errors:
            print(f"  {err}", file=sys.stderr)

    # Шаг 8: Агент-верификатор ———————————————————————————————————————————————
    # WHY после записи в БД: агент верифицирует уже записанные данные,
    # поэтому не запускаем если: была ошибка парсинга, запись не удалась, или skip_agent.
    if not skip_agent and not stats.errors and processed_json_path.exists():
        from src.agent.core.orchestrator import run_water_agent
        try:
            run_water_agent(
                processed_json_path=processed_json_path,
                db_path=Path(db_path),
                dry_run=dry_run,
            )
        except Exception as _agent_exc:
            import traceback as _tb
            _crash_tb = _tb.format_exc()
            print(f"[w_ingest] ОШИБКА агента: {_agent_exc}", file=sys.stderr)
            try:
                from src.notify import send_tomas_crash
                send_tomas_crash(
                    traceback_str=_crash_tb,
                    pdf_name=pdf_path.name,
                    stage="agent",
                    pipeline_type="water",
                )
            except Exception:
                pass  # notify не должен маскировать ошибку агента

    # Шаг 9: Уведомления ————————————————————————————————————————————————————
    # Отправляем после агента: отчёты записаны агентом в data/reports/agent/
    # WHY не внутри try/except агента: уведомления нужны и при skip_agent
    _stem = pdf_path.stem
    _reports_dir = _ROOT / "data" / "reports" / "agent"
    _report_path         = _reports_dir / f"{_stem}.report.md"
    _prompt_changes_path = _reports_dir / f"{_stem}.prompt_changes.md"

    try:
        from src.notify import send_engineer_report, send_tomas_alert

        if _report_path.exists():
            _report_md = _report_path.read_text(encoding="utf-8")
            _cislo = (
                result.protocol.cislo_protokolu
                if result and result.protocol and result.protocol.cislo_protokolu
                else pdf_path.stem
            )
            send_engineer_report(
                report_md=_report_md,
                xlsx_s3_key=None,  # TODO Шаг 4: подставить реальный S3-ключ
                cislo_doc=_cislo,
                pipeline_type="water",
            )
        else:
            print(f"[w_ingest] report.md не найден — уведомление инженеру пропущено: {_report_path}")

        if _prompt_changes_path.exists():
            _prompt_md = _prompt_changes_path.read_text(encoding="utf-8")
            send_tomas_alert(
                prompt_changes_md=_prompt_md,
                source_pdf=pdf_path.name,
                pipeline_type="water",
            )
    except Exception as _notify_exc:
        print(f"[w_ingest] [WARN] Ошибка в notify: {_notify_exc}", file=sys.stderr)

    return result, stats


# ── Batch: обработка папки ────────────────────────────────────────────────────

def process_water_folder(
    folder: Path,
    *,
    db_path: str | Path = DEFAULT_DB,
    preferred_parser: str = "docling",
    model_version: str = "gemini-2.5-flash",
    skip_agent: bool = False,
    dry_run: bool = True,
) -> dict[str, str]:
    """
    Обрабатывает все PDF в папке.
    Возвращает dict {filename: "ok" | "no_data" | "error" | "db_error"}.
    """
    pdfs = sorted(folder.glob("*.pdf"))
    if not pdfs:
        print(f"[w_ingest] PDF-файлы не найдены в: {folder}")
        return {}

    print(f"[w_ingest] Найдено PDF: {len(pdfs)}")
    results: dict[str, str] = {}

    for pdf_path in pdfs:
        result, stats = process_water_file(
            pdf_path,
            db_path=db_path,
            preferred_parser=preferred_parser,
            model_version=model_version,
            skip_agent=skip_agent,
            dry_run=dry_run,
        )
        if result is None:
            results[pdf_path.name] = "error"
        elif stats is None:
            results[pdf_path.name] = "no_data"
        elif stats.errors:
            results[pdf_path.name] = "db_error"
        else:
            results[pdf_path.name] = "ok"

    print(f"\n{'='*60}")
    print("[w_ingest] ИТОГ:")
    for fname, status in results.items():
        icon = "v" if status == "ok" else "x"
        print(f"  {icon} {fname}: {status}")
    ok_count = sum(1 for s in results.values() if s == "ok")
    print(f"\n  Успешно: {ok_count}/{len(pdfs)}")
    print(f"{'='*60}\n")

    return results


# ── CLI ───────────────────────────────────────────────────────────────────────

def main() -> None:
    cfg = _load_config()

    parser = argparse.ArgumentParser(
        description="Пайплайн: PDF (лабораторный анализ воды) -> Gemini/Claude -> SQLite",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Примеры:
  python src/w_ingest.py "Docs/protokol_ALS_PR2512139.pdf"
  python src/w_ingest.py Docs/water/
  python src/w_ingest.py Docs/water/ --db db/test.db --parser pymupdf
        """,
    )
    parser.add_argument(
        "path", nargs="?", default=None,
        help="Путь к PDF-файлу или папке с PDF (не нужен при --s3-key)",
    )
    parser.add_argument(
        "--s3-key",
        default=None,
        metavar="S3_KEY",
        help=(
            "S3-ключ PDF для облачного режима (напр. 'input/w_doc21.pdf'). "
            "Скачивает из S3, обрабатывает, загружает результаты обратно. "
            "Взаимоисключает с positional path."
        ),
    )
    parser.add_argument(
        "--db", default=DEFAULT_DB,
        help=f"Путь к SQLite БД (по умолчанию: {DEFAULT_DB})",
    )
    parser.add_argument(
        "--parser", choices=["docling", "pymupdf", "pdfminer"], default=None,
        help="Принудительный выбор парсера (по умолчанию: из config/thresholds.yaml)",
    )
    parser.add_argument("--quiet", action="store_true", help="Не печатать validation report")
    parser.add_argument(
        "--skip-agent", action="store_true",
        help="Не запускать агент-верификатор после извлечения (только для отладки экстрактора)",
    )
    parser.add_argument(
        "--agent-write", action="store_true",
        help="Разрешить агенту применять правки в БД (dry_run=False). По умолчанию агент работает в режиме dry_run.",
    )
    args = parser.parse_args()

    _active_provider = cfg.get("provider", "gemini").lower()
    if _active_provider == "gemini" and not os.environ.get("GEMINI_API_KEY"):
        print(
            "[w_ingest] ОШИБКА: GEMINI_API_KEY не установлена.\n"
            "  Windows: set GEMINI_API_KEY=your_key_here\n"
            "  Linux:   export GEMINI_API_KEY=your_key_here",
            file=sys.stderr,
        )
        sys.exit(1)
    elif _active_provider == "claude" and not os.environ.get("ANTHROPIC_API_KEY"):
        print(
            "[w_ingest] ОШИБКА: ANTHROPIC_API_KEY не установлена.\n"
            "  Windows: set ANTHROPIC_API_KEY=your_key_here\n"
            "  Linux:   export ANTHROPIC_API_KEY=your_key_here",
            file=sys.stderr,
        )
        sys.exit(1)

    preferred = _preferred_parser(cfg, args.parser)
    model     = _active_model(cfg)
    agent_dry_run = not args.agent_write

    # ── Облачный режим (--s3-key) ───────────────────────────────────────────────
    if args.s3_key:
        from src.s3_storage import download_pdf, upload_results, mark_processed
        import traceback as _tb

        print(f"[w_ingest] Облачный режим: s3://{os.environ.get('S3_BUCKET', 'hydrodb-bucket')}/{args.s3_key}")
        print(f"[w_ingest] Парсер: {preferred} | Модель: {model} | БД: {args.db}")

        # 1. Скачиваем PDF из S3
        try:
            local_pdf = download_pdf(args.s3_key)
        except Exception as e:
            crash_tb = _tb.format_exc()
            print(f"[w_ingest] ОШИБКА скачивания PDF: {e}", file=sys.stderr)
            try:
                from src.notify import send_tomas_crash
                send_tomas_crash(crash_tb, Path(args.s3_key).name, "s3_download", "water")
            except Exception:
                pass
            sys.exit(1)

        # 2. Запускаем пайплайн
        try:
            result, stats = process_water_file(
                local_pdf,
                db_path=args.db,
                preferred_parser=preferred,
                model_version=model,
                skip_agent=args.skip_agent,
                dry_run=agent_dry_run,
                verbose=not args.quiet,
            )
        except Exception as e:
            crash_tb = _tb.format_exc()
            print(f"[w_ingest] ОШИБКА пайплайна: {e}", file=sys.stderr)
            try:
                from src.notify import send_tomas_crash
                send_tomas_crash(crash_tb, local_pdf.name, "pipeline", "water")
            except Exception:
                pass
            sys.exit(1)

        # 3. Загружаем результаты в S3
        stem = local_pdf.stem
        uploaded = upload_results(
            stem=stem,
            processed_dir=_OUTPUT_DIR,
            reports_dir=_ROOT / "data" / "reports" / "agent",
        )

        # 4. Подставляем xlsx_s3_key в уведомление инженеру (если ещё не отправлено)
        # WHY здесь а не в process_water_file: xlsx_s3_key известен только после upload_results
        xlsx_s3_key = uploaded.get("xlsx")
        if xlsx_s3_key:
            report_path = _ROOT / "data" / "reports" / "agent" / f"{stem}.report.md"
            if report_path.exists():
                try:
                    from src.notify import send_engineer_report
                    _cislo = (
                        result.protocol.cislo_protokolu
                        if result and result.protocol and result.protocol.cislo_protokolu
                        else stem
                    )
                    send_engineer_report(
                        report_md=report_path.read_text(encoding="utf-8"),
                        xlsx_s3_key=xlsx_s3_key,
                        cislo_doc=_cislo,
                        pipeline_type="water",
                    )
                except Exception as _ne:
                    print(f"[w_ingest] [WARN] Ошибка повторной отправки: {_ne}", file=sys.stderr)

        # 5. Перемещаем PDF в input/done/
        mark_processed(args.s3_key)
        return

    # ── Локальный режим (positional path) ───────────────────────────────────────────
    if not args.path:
        print("[w_ingest] ОШИБКА: укажите path или --s3-key", file=sys.stderr)
        sys.exit(1)

    target = Path(args.path)
    print(f"[w_ingest] Парсер: {preferred} | Модель: {model} | БД: {args.db}")

    if target.is_dir():
        process_water_folder(
            target,
            db_path=args.db,
            preferred_parser=preferred,
            model_version=model,
            skip_agent=args.skip_agent,
            dry_run=agent_dry_run,
        )
    elif target.is_file() and target.suffix.lower() == ".pdf":
        process_water_file(
            target,
            db_path=args.db,
            preferred_parser=preferred,
            model_version=model,
            skip_agent=args.skip_agent,
            dry_run=agent_dry_run,
            verbose=not args.quiet,
        )
    else:
        print(f"[w_ingest] ОШИБКА: {target} — не PDF и не папка", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
