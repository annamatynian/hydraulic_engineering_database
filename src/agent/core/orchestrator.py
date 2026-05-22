"""
orchestrator.py — универсальный оркестратор агента верификации.

Связывает все модули pipeline в единый поток:
  1. Загрузить processed.json
  2. Найти OCR-кэш
  3. Для каждого образца → verify_sample() → список FieldMismatch
  4. Для каждого FieldMismatch → classify() → ClassifiedError
  5. Разбить ошибки по типам: hallucination / data_error / prompt_error
  6. Применить точечные правки в processed.json (hallucination)
  7. Если нет data_error → write_water_analysis() → БД
  8. Сгенерировать отчёты (Томаш / промпт)
  9. Записать всё в AgentLog

Универсальность:
  Оркестратор не знает про конкретные поля (water vs HGP).
  Верификатор передаётся как параметр (verifier_fn).
  WHY: HGP-агент переиспользует этот же оркестратор, передав hgp/verifier.

Политика записи в БД:
  - Все поля ok/skip → пишем в БД автоматически
  - Есть hallucination → правим JSON, пишем в БД
  - Есть data_error → НЕ пишем, только отчёт Томашу
  - Есть prompt_error → правим что можно, отчёт для нас, пишем в БД если нет data_error

Использование:
    from src.agent.core.orchestrator import run_water_agent

    result = run_water_agent(
        processed_json_path=Path("data/processed/w_doc1.water.processed.json"),
        db_path=Path("db/hydro.db"),
        dry_run=False,
    )
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from src.agent.core.agent_log import AgentLogEntry, AgentLogWriter
from src.agent.core.classifier import ClassifiedError, FieldMismatch, classify
from src.agent.core.ocr_resolver import resolve
from src.agent.core.reporter import append_engineer_questions_log, generate_prompt_report, generate_tomas_report
from src.agent.water.field_rules import WATER_FIELD_RULES
from src.agent.water.verifier import VerifyResult, verify_sample, verify_protocol
from src.agent.water.protocol_rules import WATER_PROTOCOL_RULES
from src.db_schema import DEFAULT_DB
from src.db_write import WriteStats, write_water_analysis

# ── Константы путей ───────────────────────────────────────────────────────────

_ROOT         = Path(__file__).parent.parent.parent.parent
_OCR_CACHE    = _ROOT / "data" / "ocr_cache"
_REPORTS_DIR  = _ROOT / "data" / "reports" / "agent"
_LOG_DIR      = _ROOT / "data" / "agent_logs"

AGENT_VERSION = "0.1.0"


# ── Выходная структура ────────────────────────────────────────────────────────

@dataclass
class AgentRunResult:
    """
    Результат одного запуска агента.

    stem            — имя файла без расширений (w_doc1)
    errors_by_type  — группировка ClassifiedError по verdict
    db_written      — True если данные записаны в БД
    tomas_report    — путь к отчёту для Томаша (если создан)
    prompt_report   — путь к отчёту о промпте (если создан)
    log_entries     — количество записей в AgentLog
    errors          — технические ошибки pipeline
    """
    stem:           str
    errors_by_type: dict[str, list[ClassifiedError]] = field(default_factory=dict)
    db_written:     bool                             = False
    tomas_report:   Optional[Path]                   = None
    prompt_report:  Optional[Path]                   = None
    log_entries:    int                              = 0
    errors:         list[str]                        = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return len(self.errors) == 0

    @property
    def has_data_errors(self) -> bool:
        return len(self.errors_by_type.get("data_error", [])) > 0

    @property
    def has_prompt_errors(self) -> bool:
        return len(self.errors_by_type.get("prompt_error", [])) > 0

    @property
    def has_hallucinations(self) -> bool:
        return len(self.errors_by_type.get("hallucination", [])) > 0

    @property
    def has_engineer_questions(self) -> bool:
        return len(self.errors_by_type.get("engineer_question", [])) > 0


# ── Поиск OCR-кэша + fallback на PDF ────────────────────────────────────────

_WATER_DOCS_DIR = _ROOT / "Docs" / "water_analysis"


def _is_vision_only_ocr(ocr_text: str) -> bool:
    """
    Определяет является ли OCR «числовым Vision-документом» — то есть
    семантически непустой (прошёл _is_ocr_empty), но не содержит
    ни одного синонима параметра из WATER_FIELD_RULES.

    WHY (баг P1-B): doc19-N OCR = "Strana 1/1\nAkce:\n7,7\n86,0\n..."
    Слова "strana" и "akce" проходят _is_ocr_empty(), но это не слова
    химических параметров: верификатор не сможет найти в нём
    цитаты вида "vápník mg/l 88", "koliformní bakterie" или "Fe".
    Такой OCR бесполезен для верификации — нужно добавить PNG.

    True → Vision-документ (PNG нужен).
    False → обычный OCR (есть синонимы параметров).
    """
    ocr_lower = ocr_text.lower()
    for rule in WATER_FIELD_RULES.values():
        for syn in rule.synonyms:
            if syn.lower() in ocr_lower:
                return False
    return True


def _find_ocr_cache(stem: str) -> tuple[str, dict[int, bytes]]:
    """
    Ищет OCR-кэш для документа по stem (w_doc1, w_doc7, ...).

    Паттерн файла: data/ocr_cache/{stem}_{hash}.txt
    Берём первый подходящий файл.

    Если кэш не найден ИЛИ пустой/сломан (OCR FAILED) →
    fallback: читаем оригинальный PDF через parse_pdf().
    WHY: w_doc3/7/14 имеют кэш-файл 129 байт с сообщением об ошибке OCR —
    нужно пробовать PDF напрямую.

    Возвращает (ocr_text, page_images) где:
      ocr_text    — текст OCR/markdown или пустая строка если всё упало
      page_images — dict {page_index: png_bytes} для скан-страниц с пустым OCR
                    WHY: при нечитаемом OCR Gemini-fallback в verifier получает
                    PNG напрямую — единственный способ верифицировать цитаты
                    когда текстовый OCR физически недоступен (нет моделей RapidOCR).
    """
    from src.agent.core.ocr_resolver import _is_ocr_empty

    # ── Шаг 1: ищем кэш ──────────────────────────────────────────────────────
    ocr_text: Optional[str] = None
    if _OCR_CACHE.exists():
        for path in _OCR_CACHE.glob(f"{stem}_*.txt"):
            ocr_text = path.read_text(encoding="utf-8", errors="replace")
            break

    # ── Шаг 2: если кэш есть и не пустой — возвращаем его ────────────────────
    if ocr_text and not _is_ocr_empty(ocr_text):
        # ── Шаг 2Б: Vision-документ — OCR есть, но не содержит синонимов параметров
        # WHY (баг P1-B, часть 2): doc19-N OCR содержит "Strana 1/1\nAkce:\n7,7\n86,0\n..."
        # Это проходит _is_ocr_empty() (есть буквенные токены "strana", "akce"),
        # но цитаты вида "vápník mg/l 88" не совпадут с этим текстом → not_found →
        # Gemini text-fallback тоже не находит → data_error → запись в БД заблокирована.
        # Решение: если OCR не содержит ни одного синонима параметра из WATER_FIELD_RULES
        # — это числовой Vision-документ. Возвращаем OCR + PNG чтобы верификатор
        # получил оба источника и мог выбрать Vision-путь для not_found полей.
        if _is_vision_only_ocr(ocr_text):
            pdf_path = _find_pdf(stem)
            if pdf_path is not None:
                try:
                    from src.parse_docling import parse_pdf
                    from src.sanitize import sanitize_for_prompt
                    print(f"[agent] Vision-документ (числовой OCR) — добавляю PNG из PDF: {pdf_path.name}",
                          flush=True)
                    _, _, page_images = parse_pdf(pdf_path)
                    if page_images:
                        print(f"[agent] Vision-fallback доступен: {len(page_images)} PNG стр.",
                              flush=True)
                        return ocr_text, page_images
                except Exception as e:
                    print(f"[agent] WARN: не удалось получить PNG для Vision-документа: {e}",
                          flush=True)
        return ocr_text, {}

    # ── Шаг 3: fallback на оригинальный PDF ──────────────────────────────────
    reason = "не найден" if ocr_text is None else "пустой/сломан"
    print(f"[agent] OCR-кэш {reason} для '{stem}' — пробую оригинальный PDF...",
          flush=True)

    pdf_path = _find_pdf(stem)
    if pdf_path is None:
        print(f"[agent] WARN: PDF для '{stem}' не найден в {_WATER_DOCS_DIR}",
              flush=True)
        return ocr_text or "", {}

    try:
        from src.parse_docling import parse_pdf
        from src.sanitize import sanitize_for_prompt
        print(f"[agent] Парсинг PDF: {pdf_path.name}", flush=True)
        markdown_text, parser_used, page_images = parse_pdf(pdf_path)
        clean_text = sanitize_for_prompt(markdown_text, source=pdf_path.name)
        print(f"[agent] PDF распарсен ({parser_used}): {len(clean_text)} символов",
              flush=True)
        if page_images:
            print(f"[agent] Vision-fallback доступен: {len(page_images)} PNG стр.",
                  flush=True)
        return clean_text, page_images
    except Exception as e:
        print(f"[agent] WARN: ошибка парсинга PDF '{pdf_path.name}': {e}",
              flush=True)
        return ocr_text or "", {}


def _find_pdf(stem: str) -> Optional[Path]:
    """
    Ищет PDF-файл для документа по stem.
    Проверяет расширения .pdf и .PDF (Windows case-insensitive, но glob — нет).
    """
    if not _WATER_DOCS_DIR.exists():
        return None
    for ext in ("*.pdf", "*.PDF"):
        for path in _WATER_DOCS_DIR.glob(f"{stem}{ext[1:]}"):
            return path
        # glob без учёта регистра: пробуем напрямую
    for path in _WATER_DOCS_DIR.iterdir():
        if path.stem.lower() == stem.lower() and path.suffix.lower() == ".pdf":
            return path
    return None


# ── Применение правок в processed.json ──────────────────────────────────────

def _apply_hallucination_fixes(
    processed_json: dict,
    hallucinations: list[ClassifiedError],
) -> dict:
    """
    Применяет точечные правки для hallucination-ошибок.

    WHY только hallucination: это единственный случай где агент ЗНАЕТ
    правильное значение (из OCR/цитаты) и может исправить JSON.
    data_error → Томаш решает. prompt_error → нет цитаты → нечего брать.

    Сейчас: помечает поля как null + добавляет note в _quote.
    В будущей версии: восстанавливать значение из found_text.
    """
    fixed = json.loads(json.dumps(processed_json))  # deep copy через JSON

    for sample in fixed.get("samples", []):
        for err in hallucinations:
            field_name = err.field_name
            if field_name in sample:
                # Обнуляем поле — лучше null чем неверное значение
                sample[field_name] = None
                # Помечаем цитату
                rule = WATER_FIELD_RULES.get(field_name)
                if rule:
                    quote_field = rule.quote_field
                    original_quote = sample.get(quote_field, "")
                    sample[quote_field] = f"[AGENT_FIX] {original_quote}"

    return fixed


# ── Запись отчётов ────────────────────────────────────────────────────────────

def _save_report(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


# ── Основная функция ──────────────────────────────────────────────────────────

def run_water_agent(
    processed_json_path: Path,
    *,
    db_path:    Path = Path(DEFAULT_DB),
    dry_run:    bool = False,
    verifier_fn: Callable = verify_sample,
) -> AgentRunResult:
    """
    Запускает water-агент верификации для одного processed.json.

    Параметры:
      processed_json_path — путь к *.water.processed.json
      db_path             — путь к SQLite БД
      dry_run             — True: не писать в БД, только отчёты
      verifier_fn         — функция верификации (по умолчанию verify_sample)
                            WHY параметр: позволяет подменить для HGP-агента

    Возвращает AgentRunResult.
    """
    # WHY re.split: тестовые файлы могут иметь имя w_doc6.water.processed.error.json
    # replace(".water.processed.json") не сработает — берём часть до первого ".water."
    import re as _re
    _m = _re.match(r"^([^.]+(?:\.[^.]+)*?)\.water\.", processed_json_path.name)
    stem = _m.group(1) if _m else processed_json_path.name.replace(".water.processed.json", "")
    result = AgentRunResult(stem=stem)
    writer = AgentLogWriter(log_dir=_LOG_DIR)

    print(f"\n[agent] Верификация: {processed_json_path.name}", flush=True)

    # ── 1. Загрузка processed.json ────────────────────────────────────────────
    if not processed_json_path.exists():
        result.errors.append(f"Файл не найден: {processed_json_path}")
        return result

    try:
        processed = json.loads(processed_json_path.read_text(encoding="utf-8"))
    except Exception as e:
        result.errors.append(f"Ошибка чтения JSON: {e}")
        return result

    protokol       = processed.get("protokol", {})
    cislo          = protokol.get("cislo_protokolu", stem)
    samples        = processed.get("samples", [])

    # ── 2. OCR-кэш ────────────────────────────────────────────────────────────
    ocr_text, page_images = _find_ocr_cache(stem)
    if not ocr_text and not page_images:
        print(f"[agent] WARN: OCR-кэш для '{stem}' не найден и PNG недоступны — верификация невозможна",
              flush=True)

    # ── 3. Верификация блока protokol ──────────────────────────────────────────
    all_classified: list[ClassifiedError] = []

    # Верификация метаданных протокола (нечисловые поля)
    protocol_mismatches = verify_protocol(protokol, ocr_text, page_images=page_images)
    for mismatch in protocol_mismatches:
        classified = classify(mismatch)
        all_classified.append(classified)
        entry = AgentLogEntry(
            doc_id=stem,
            source_file=processed_json_path.name,
            agent_version=AGENT_VERSION,
            field_name=classified.field_name,
            verdict=classified.verdict,
            old_value=str(mismatch.json_value) if mismatch.json_value is not None else None,
            new_value=None,
            note=classified.note,
        )
        writer.write(stem, entry)
        result.log_entries += 1

    # Политика блокировки БД для cislo_protokolu
    # WHY: prompt_error для cislo_protokolu блокирует запись аналогично data_error.
    # Без номера протокола запись в БД создаст дубликаты при повторном запуске.
    _protocol_blocking_fields = {
        fname for fname, rule in WATER_PROTOCOL_RULES.items() if rule.block_db_on_error
    }
    _protocol_db_blocked = any(
        c.verdict == "prompt_error" and c.field_name.replace("protokol.", "") in _protocol_blocking_fields
        for c in all_classified
    )
    if _protocol_db_blocked:
        print(
            "[agent] WARN: prompt_error для cislo_protokolu — запись в БД заблокирована",
            flush=True,
        )

    # ── 4. Верификация каждого образца ──────────────────────────────────────────

    # WHY _is_multi_sample: при >1 образца в документе Vision-верификатор без
    # контекста читает первый столбец таблицы для всех образцов → ложные data_error.
    # sample_context передаётся в verify_sample → _gemini_fallback → _build_vision_prompt
    # и указывает Gemini в каком именно столбце искать значения.
    # Для однообразцовых документов sample_context=None — поведение без изменений.
    _is_multi_sample = len(samples) > 1

    for sample_idx, sample in enumerate(samples):
        sample_ref = sample.get("sample_ref", f"sample_{sample_idx}")
        print(f"[agent]   Образец {sample_idx + 1}/{len(samples)}: {sample_ref}", flush=True)

        sample_context: Optional[dict] = None
        if _is_multi_sample:
            sample_context = {k: v for k, v in {
                "sample_id":    str(sample.get("sample_id") or "") or None,
                "nazev_vzorku": sample.get("nazev_vzorku"),
                "datum_odberu": sample.get("datum_odberu"),
            }.items() if v}

        verify_result: VerifyResult = verifier_fn(
            sample, ocr_text, page_images=page_images, sample_context=sample_context
        )

        if verify_result.has_errors:
            for e in verify_result.errors:
                result.errors.append(f"[{sample_ref}] {e}")
            print(f"[agent]   WARN: ошибки верификатора для {sample_ref}: "
                  f"{verify_result.errors}", flush=True)
            continue

        # ── 4. Классификация каждого поля ─────────────────────────────────
        for mismatch in verify_result.mismatches:
            classified = classify(mismatch)
            all_classified.append(classified)

            # Логируем каждое решение
            entry = AgentLogEntry(
                doc_id=stem,
                source_file=processed_json_path.name,
                agent_version=AGENT_VERSION,
                field_name=classified.field_name,
                verdict=classified.verdict,
                old_value=str(mismatch.json_value) if mismatch.json_value is not None else None,
                new_value=None,
                note=classified.note,
            )
            writer.write(stem, entry)
            result.log_entries += 1

    # ── 5. Группировка по типам ───────────────────────────────────────────────
    by_type: dict[str, list[ClassifiedError]] = {
        "ok": [], "skip": [], "hallucination": [],
        "data_error": [], "prompt_error": [], "engineer_question": [],
    }
    for c in all_classified:
        by_type.setdefault(c.verdict, []).append(c)
    result.errors_by_type = by_type

    counts = {k: len(v) for k, v in by_type.items()}
    print(f"[agent] Результаты: {counts}", flush=True)

    # ── 6. Применение правок для hallucination ────────────────────────────────
    if result.has_hallucinations:
        print(f"[agent] Применяю {len(by_type['hallucination'])} правок (hallucination)",
              flush=True)
        processed = _apply_hallucination_fixes(processed, by_type["hallucination"])
        # Логируем правки
        for err in by_type["hallucination"]:
            fix_entry = AgentLogEntry(
                doc_id=stem,
                source_file=processed_json_path.name,
                agent_version=AGENT_VERSION,
                field_name=err.field_name,
                verdict="hallucination",
                old_value=err.note,
                new_value="null (поле обнулено агентом)",
                note="Автоматическая правка: значение не совпадало с цитатой",
            )
            writer.write(stem, fix_entry)
            result.log_entries += 1

    # ── 7. Запись в БД ─────────────────────────────────────────────────────────
    if result.has_data_errors or _protocol_db_blocked:
        print(f"[agent] НЕ пишу в БД: есть {len(by_type['data_error'])} data_error — "
              f"ожидаю подтверждения Томаша", flush=True)
    elif dry_run:
        print(f"[agent] dry_run=True — пропускаю запись в БД", flush=True)
    else:
        try:
            from src.db_schema import create_schema
            from src.validate import ExtractionMeta, _load_pipeline_version
            _conn = create_schema(str(db_path))
            _meta = ExtractionMeta(
                model_version="agent",
                pipeline_version=_load_pipeline_version(),
                parser_used="agent",
                processed_by_fallback=False,
            )
            _stats = WriteStats()
            # Убедиться что документ есть в Documents
            from src.w_ingest import _ensure_document
            import hashlib
            _hash = hashlib.md5(processed_json_path.read_bytes()).hexdigest()
            with _conn:
                _ensure_document(
                    _conn,
                    doc_id=stem,
                    file_hash=_hash,
                    source_filename=processed_json_path.name,
                    meta=_meta,
                )
                write_water_analysis(
                    _conn,
                    _build_protocol_model(processed),
                    _build_sample_models(processed),
                    doc_id=stem,
                    meta=_meta,
                    stats=_stats,
                    raw_samples=samples,
                )
            _conn.close()
            write_stats = _stats
            result.db_written = write_stats.ok
            if write_stats.ok:
                print(f"[agent] Записано в БД: protocols={write_stats.water_protocols}, "
                      f"samples={write_stats.water_samples}", flush=True)
            else:
                result.errors.extend(write_stats.errors)
        except Exception as e:
            import traceback
            result.errors.append(f"Ошибка записи в БД: {e}")
            print(f"[agent] ERROR: {e}", flush=True)
            traceback.print_exc()

    # ── 8. Генерация отчётов ──────────────────────────────────────────────────
    _REPORTS_DIR.mkdir(parents=True, exist_ok=True)

    if result.has_data_errors or result.has_engineer_questions:
        tomas_md   = generate_tomas_report(all_classified, cislo, processed_json_path.name)
        tomas_path = _REPORTS_DIR / f"{stem}.report.md"
        _save_report(tomas_path, tomas_md)
        result.tomas_report = tomas_path
        print(f"[agent] Отчёт для Томаша: {tomas_path}", flush=True)

    if result.has_engineer_questions:
        eq_log_path = _REPORTS_DIR / "engineer_questions.md"
        written = append_engineer_questions_log(all_classified, cislo, processed_json_path.name, eq_log_path)
        if written:
            print(f"[agent] Engineer questions дописаны в: {eq_log_path}", flush=True)

    if result.has_prompt_errors:
        prompt_md   = generate_prompt_report(all_classified, processed_json_path.name)
        prompt_path = _REPORTS_DIR / f"{stem}.prompt_changes.md"
        _save_report(prompt_path, prompt_md)
        result.prompt_report = prompt_path
        print(f"[agent] Отчёт о промпте: {prompt_path}", flush=True)

    print(f"[agent] Завершено: {stem} | "
          f"DB={'записано' if result.db_written else 'пропущено'} | "
          f"log_entries={result.log_entries}", flush=True)

    return result


# ── Вспомогательные конвертеры ────────────────────────────────────────────────
# WHY: write_water_analysis() принимает Pydantic-модели, а у нас dict.
# Повторяем логику _validate_water_json() из w_ingest.py без вызова модели.

def _build_protocol_model(processed: dict):
    """Строит WaterAnalysisProtocolModel из processed.json."""
    from src.models import WaterAnalysisProtocolModel
    p = processed.get("protokol", {})
    return WaterAnalysisProtocolModel(
        cislo_protokolu=p.get("cislo_protokolu"),
        datum_vystaveni=p.get("datum_vystaveni"),
        datum_odberu=p.get("datum_odberu"),
        laborator=p.get("laborator"),
        zakaznik=p.get("zakaznik"),
        misto_odberu=p.get("misto_odberu"),
    )


def _build_sample_models(processed: dict) -> list:
    """Строит список WaterAnalysisSampleModel из processed.json."""
    from src.models import WaterAnalysisSampleModel
    models = []
    for s in processed.get("samples", []):
        try:
            models.append(WaterAnalysisSampleModel(
                protocol_id=0,
                well_id=None,
                nazev_vzorku=s.get("nazev_vzorku"),
                sample_ref=s.get("sample_ref"),
                datum_odberu=s.get("datum_odberu"),
                Ca_mg_l=s.get("Ca_mg_l"),
                Fe_mg_l=s.get("Fe_mg_l"),
                Mn_mg_l=s.get("Mn_mg_l"),
                konduktivita_ms_m=s.get("konduktivita_ms_m"),
                koliformni_ktj_100ml=s.get("koliformni_ktj_100ml"),
                ecoli_ktj_100ml=s.get("ecoli_ktj_100ml"),
                tvrdost_mmol_l=s.get("tvrdost_mmol_l"),
            ))
        except Exception:
            pass
    return models
