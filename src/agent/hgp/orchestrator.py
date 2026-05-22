"""
orchestrator.py — HGP-оркестратор верификации скважин.

Паттерн: копия run_water_agent() из core/orchestrator.py,
адаптированная для HGP-документов со скважинами.

Ключевые отличия от water-оркестратора:
  - Цикл по wells[] (не по samples[])
  - PDF ищется в Docs/ (не в Docs/water_analysis/)
  - Порядок верификации: physical_checks → verify_well() → geo_verifier
  - Нет протокола (protokol блок отсутствует в HGP-документах)
  - Нет write_well_data() (запись в БД — следующая ветка)

Порядок вызовов верификации (per well):
  1. check_physical_invariants()  — без OCR/LLM, чистая арифметика
  2. verify_well()                — числовые поля через ocr_resolver + LLM
  3. verify_geo_profile()         — геологический профиль (числа + popis)

WHY physical_checks первые: физические нарушения не требуют OCR.
Если hloubka=5 и cerpadlo=80 — это уже data_error без всякого OCR.
Запускать LLM-верификатор на явно неверных данных бессмысленно.
В будущем: физические нарушения могут блокировать верификацию (dry_run
для конкретной скважины) — сейчас просто добавляются в отчёт.

Использование:
    from src.agent.hgp.orchestrator import run_hgp_agent

    result = run_hgp_agent(
        processed_json_path=Path("data/processed/doc_14.json"),
        db_path=Path("db/hydro.db"),
        dry_run=True,
    )
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from src.agent.core.agent_log import AgentLogEntry, AgentLogWriter
from src.agent.core.classifier import ClassifiedError, FieldMismatch, classify
from src.agent.core.reporter import generate_tomas_report, generate_prompt_report
from src.agent.hgp.verifier import verify_well, WellVerifyResult
from src.agent.hgp.physical_checks import check_physical_invariants
from src.agent.hgp.geo_verifier import verify_geo_profile


# ── Константы путей ───────────────────────────────────────────────────────────

_ROOT        = Path(__file__).parent.parent.parent.parent
_OCR_CACHE   = _ROOT / "data" / "ocr_cache"
_REPORTS_DIR = _ROOT / "data" / "reports" / "agent"
_LOG_DIR     = _ROOT / "data" / "agent_logs"
_HGP_DOCS    = _ROOT / "Docs"  # WHY: HGP-документы в Docs/, не в Docs/water_analysis/

AGENT_VERSION = "0.1.0"


# ── Выходная структура ────────────────────────────────────────────────────────

@dataclass
class HGPAgentRunResult:
    """Результат одного запуска HGP-агента."""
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


# ── OCR-кэш + PDF fallback ────────────────────────────────────────────────────

def _find_ocr_cache(stem: str) -> tuple[str, dict[int, bytes]]:
    """
    Ищет OCR-кэш для HGP-документа.

    1:1 логика из core/orchestrator._find_ocr_cache().
    Отличие: PDF ищется в _HGP_DOCS (Docs/), не в Docs/water_analysis/.
    WHY: HGP-отчёты хранятся в корневом Docs/ — разные документы, разная папка.
    """
    from src.agent.core.ocr_resolver import _is_ocr_empty

    ocr_text: Optional[str] = None
    if _OCR_CACHE.exists():
        for path in _OCR_CACHE.glob(f"{stem}_*.txt"):
            ocr_text = path.read_text(encoding="utf-8", errors="replace")
            break

    if ocr_text and not _is_ocr_empty(ocr_text):
        return ocr_text, {}

    reason = "не найден" if ocr_text is None else "пустой/сломан"
    print(f"[hgp-agent] OCR-кэш {reason} для '{stem}' — пробую PDF...", flush=True)

    pdf_path = _find_pdf(stem)
    if pdf_path is None:
        print(f"[hgp-agent] WARN: PDF для '{stem}' не найден в {_HGP_DOCS}", flush=True)
        return ocr_text or "", {}

    try:
        from src.parse_docling import parse_pdf
        from src.sanitize import sanitize_for_prompt
        print(f"[hgp-agent] Парсинг PDF: {pdf_path.name}", flush=True)
        markdown_text, parser_used, page_images = parse_pdf(pdf_path)
        clean_text = sanitize_for_prompt(markdown_text, source=pdf_path.name)
        print(f"[hgp-agent] PDF распарсен ({parser_used}): {len(clean_text)} символов",
              flush=True)
        if page_images:
            print(f"[hgp-agent] Vision-fallback: {len(page_images)} PNG стр.", flush=True)
        return clean_text, page_images
    except Exception as e:
        print(f"[hgp-agent] WARN: ошибка PDF '{pdf_path.name}': {e}", flush=True)
        return ocr_text or "", {}


def _find_pdf(stem: str) -> Optional[Path]:
    """Ищет PDF в Docs/ (не в Docs/water_analysis/)."""
    if not _HGP_DOCS.exists():
        return None
    for path in _HGP_DOCS.iterdir():
        if path.stem.lower() == stem.lower() and path.suffix.lower() == ".pdf":
            return path
    return None


# ── Вспомогательные функции ────────────────────────────────────────────────────

def _save_report(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


# ── Главная функция ───────────────────────────────────────────────────────────

def run_hgp_agent(
    processed_json_path: Path,
    *,
    db_path:  Path = Path("db/hydro.db"),
    dry_run:  bool = False,
) -> HGPAgentRunResult:
    """
    Запускает HGP-агент верификации для одного processed.json.

    Параметры:
      processed_json_path — путь к doc_*.json (не .water.processed.json)
      db_path             — путь к SQLite БД (сейчас не используется — следующая ветка)
      dry_run             — True: не писать в БД, только отчёты

    Возвращает HGPAgentRunResult.
    """
    stem = processed_json_path.stem  # "doc_14" из "doc_14.json"
    result = HGPAgentRunResult(stem=stem)
    writer = AgentLogWriter(log_dir=_LOG_DIR)

    print(f"\n[hgp-agent] Верификация: {processed_json_path.name}", flush=True)

    # ── 1. Загрузка processed.json ────────────────────────────────────────────
    if not processed_json_path.exists():
        result.errors.append(f"Файл не найден: {processed_json_path}")
        return result

    try:
        processed = json.loads(processed_json_path.read_text(encoding="utf-8"))
    except Exception as e:
        result.errors.append(f"Ошибка чтения JSON: {e}")
        return result

    wells = processed.get("wells", [])
    print(f"[hgp-agent] Скважин: {len(wells)}", flush=True)

    # ── 2. OCR-кэш ────────────────────────────────────────────────────────────
    ocr_text, page_images = _find_ocr_cache(stem)
    if not ocr_text and not page_images:
        # Нет ни OCR-кэша, ни PDF для Vision-fallback — верификация невозможна.
        # WHY ранний выход: запускать верификаторы без источника бессмысленно —
        # все поля получат ocr_empty/not_found, что создаёт шум в отчёте Томаша
        # без какой-либо диагностической ценности.
        # Правило: нет OCR + есть PDF → Vision fallback (обрабатывается в _find_ocr_cache).
        #          нет OCR + нет PDF → ранний выход с одним сообщением.
        print(f"[hgp-agent] SKIP: нет источника (OCR и PDF отсутствуют) — "
              f"верификация невозможна для '{stem}'", flush=True)
        result.errors_by_type = {"skip": []}
        return result

    all_classified: list[ClassifiedError] = []

    # ── 3. Цикл по скважинам ──────────────────────────────────────────────────
    for well_idx, well in enumerate(wells):
        well_id = well.get("well_id", f"well_{well_idx}")
        print(f"\n[hgp-agent] Скважина {well_idx + 1}/{len(wells)}: {well_id}",
              flush=True)

        well_mismatches: list[FieldMismatch] = []

        # ── 3.1 Физические инварианты (без OCR) ──────────────────────────────
        physical_violations = check_physical_invariants(well)
        well_mismatches.extend(physical_violations)

        # ── 3.2 Верификация числовых полей ────────────────────────────────────
        verify_result: WellVerifyResult = verify_well(
            well, ocr_text, page_images=page_images
        )
        if verify_result.has_errors:
            for e in verify_result.errors:
                result.errors.append(f"[{well_id}] {e}")
            print(f"[hgp-agent] WARN: ошибки верификатора для {well_id}: "
                  f"{verify_result.errors}", flush=True)
        well_mismatches.extend(verify_result.mismatches)

        # ── 3.3 Геологический профиль ─────────────────────────────────────────
        geo_profile = well.get("geological_profile", []) or []
        if geo_profile:
            geo_mismatches = verify_geo_profile(geo_profile, ocr_text,
                                                page_images=page_images)
            well_mismatches.extend(geo_mismatches)

        # ── 3.4 Классификация и логирование ──────────────────────────────────
        for mismatch in well_mismatches:
            classified = classify(mismatch)
            all_classified.append(classified)

            entry = AgentLogEntry(
                doc_id=stem,
                source_file=processed_json_path.name,
                agent_version=AGENT_VERSION,
                field_name=f"{well_id}.{classified.field_name}",
                verdict=classified.verdict,
                old_value=str(mismatch.json_value) if mismatch.json_value is not None else None,
                new_value=None,
                note=classified.note,
            )
            writer.write(stem, entry)
            result.log_entries += 1

    # ── 4. Группировка результатов ────────────────────────────────────────────
    by_type: dict[str, list[ClassifiedError]] = {
        "ok": [], "skip": [], "hallucination": [],
        "data_error": [], "prompt_error": [], "engineer_question": [],
    }
    for c in all_classified:
        by_type.setdefault(c.verdict, []).append(c)
    result.errors_by_type = by_type

    counts = {k: len(v) for k, v in by_type.items() if v}
    print(f"\n[hgp-agent] Результаты: {counts}", flush=True)

    # ── 5. Запись в БД (пока пропускаем — следующая ветка) ────────────────────
    # WHY пропускаем: HGP-модели БД (HGPBorehole, HGPYield, ...) ещё не созданы.
    # Следующая ветка: Направление B — структурированный OCR + БД.
    if not dry_run:
        print("[hgp-agent] Запись в БД: пропускаю (не реализовано в этой ветке)",
              flush=True)

    # ── 6. Отчёты ─────────────────────────────────────────────────────────────
    _REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    doc_name = processed.get("document", {}).get("nazev_akce", stem)

    if result.has_data_errors:
        tomas_md   = generate_tomas_report(all_classified, doc_name,
                                           processed_json_path.name)
        tomas_path = _REPORTS_DIR / f"{stem}.hgp.report.md"
        _save_report(tomas_path, tomas_md)
        result.tomas_report = tomas_path
        print(f"[hgp-agent] Отчёт для Томаша: {tomas_path}", flush=True)

    if result.has_prompt_errors:
        prompt_md   = generate_prompt_report(all_classified, processed_json_path.name)
        prompt_path = _REPORTS_DIR / f"{stem}.hgp.prompt_changes.md"
        _save_report(prompt_path, prompt_md)
        result.prompt_report = prompt_path
        print(f"[hgp-agent] Отчёт о промпте: {prompt_path}", flush=True)

    print(
        f"\n[hgp-agent] Завершено: {stem} | "
        f"wells={len(wells)} | "
        f"DB={'записано' if result.db_written else 'пропущено'} | "
        f"log={result.log_entries}",
        flush=True,
    )

    return result
