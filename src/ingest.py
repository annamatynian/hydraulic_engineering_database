"""
ingest.py — Оркестратор пайплайна «PDF → SQLite».

Полный поток (PIPELINE_PLAN.md):
    PDF
     → parse_docling.parse_pdf()          # Docling → Markdown (fallback: PyMuPDF, pdfminer)
     → sanitize.sanitize_for_prompt()     # OCR-очистка + injection-фильтр
     → extract.extract_from_markdown()    # Gemini → Raw JSON
     → validate.validate_extracted()      # Pydantic → ValidatedDoc
     → db_write.write_to_db()             # ValidatedDoc → SQLite

Каждый модуль — одна ответственность, тестируется независимо.
Оркестратор только связывает их и логирует прогресс.

Использование:
    # Один файл:
    python src/ingest.py "Docs/závěrečná zpráva včetně rozboru a vydatnosti.pdf"

    # Вся папка Docs/ (только PDF):
    python src/ingest.py Docs/

    # Кастомная БД:
    python src/ingest.py Docs/ --db db/test.db

    # Конкретный парсер:
    python src/ingest.py Docs/ --parser pymupdf
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

# WHY: Windows defaults to cp1252 for stdout/pipes and for HTTP transport
# in google-genai. Setting UTF-8 here fixes 'ascii' codec errors on Czech text.
# Must be done before any other imports that might trigger encoding.
if sys.platform == "win32":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")

import yaml

# Добавляем корень проекта в sys.path чтобы работал import src.*
_ROOT = Path(__file__).parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.db_schema import DEFAULT_DB
from src.db_write import WriteStats, write_to_db
from src.extract import extract_from_markdown
from src.parse_docling import parse_pdf
from src.sanitize import sanitize_for_prompt
from src.validate import ValidatedDoc, print_validation_report, validate_extracted

_CONFIG_PATH = _ROOT / "config" / "thresholds.yaml"


def _load_config() -> dict:
    if _CONFIG_PATH.exists():
        with open(_CONFIG_PATH, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    return {}


def _gemini_model(cfg: dict) -> str:
    return cfg.get("gemini", {}).get("model", "gemini-2.5-flash")


def _preferred_parser(cfg: dict, cli_parser: str | None) -> str:
    if cli_parser:
        return cli_parser
    return cfg.get("parser", {}).get("preferred", "docling")


# ── Обработка одного файла ────────────────────────────────────────────────────

def process_file(
    pdf_path: Path,
    *,
    db_path: str | Path = DEFAULT_DB,
    preferred_parser: str = "docling",
    model_version: str = "gemini-2.5-flash",
    verbose: bool = True,
    force: bool = False,
) -> tuple[ValidatedDoc | None, WriteStats | None]:
    """
    Полный пайплайн для одного PDF.

    Возвращает (ValidatedDoc, WriteStats) или (None, None) при критической ошибке.
    """
    t_start = time.time()
    print(f"\n{'='*60}")
    print(f"[ingest] Файл: {pdf_path.name}")
    print(f"{'='*60}", flush=True)

    # ── Шаг 1: PDF → Markdown ─────────────────────────────────────────────────
    try:
        markdown_text, parser_used, page_images = parse_pdf(pdf_path, preferred=preferred_parser)
        print(f"[ingest] Текст: {len(markdown_text)} символов | парсер: {parser_used}")
        if page_images:
            print(f"[ingest] Vision-fallback: {len(page_images)} стр. будут переданы Gemini как PNG")
    except Exception as e:
        print(f"[ingest] КРИТИЧЕСКАЯ ОШИБКА при парсинге PDF: {e}", file=sys.stderr)
        return None, None

    # ── Шаг 2: sanitize (OCR + injection-фильтр) ──────────────────────────────
    clean_text = sanitize_for_prompt(markdown_text, source=pdf_path.name)
    print(f"[ingest] После санации: {len(clean_text)} символов")

    # ── Шаг 3: Gemini → Raw JSON ──────────────────────────────────────────────
    try:
        raw_json = extract_from_markdown(
            clean_text,
            source_filename=pdf_path.name,
            save_output=True,
            page_images=page_images,
        )
    except Exception as e:
        print(f"[ingest] КРИТИЧЕСКАЯ ОШИБКА при вызове Gemini: {e}", file=sys.stderr)
        return None, None

    # ── Шаг 4: Pydantic-валидация ─────────────────────────────────────────────
    pdf_bytes: bytes | None = None
    try:
        pdf_bytes = pdf_path.read_bytes()
    except OSError:
        pass  # SHA-256 будет из имени файла — некритично

    validated = validate_extracted(
        raw_json,
        source_filename=pdf_path.name,
        file_bytes=pdf_bytes,
        parser_used=parser_used,
        model_version=model_version,
    )

    if verbose:
        print_validation_report(validated)

    if not validated.has_data:
        print(
            f"[ingest] Нет данных для записи в БД — пропускаем {pdf_path.name}",
            file=sys.stderr,
        )
        return validated, None

    # ── Шаг 5: Запись в SQLite ────────────────────────────────────────────────
    # WHY: OCR кеш именуется по шаблону {stem}_{hash16}.txt — тот же hash что в Documents.file_hash
    _ocr_dir = _ROOT / "data" / "ocr_cache"
    _file_hash = validated.document.file_hash or ""
    _ocr_candidate = _ocr_dir / f"{pdf_path.stem}_{_file_hash[:16]}.txt"
    ocr_cache_path_str: str | None = str(_ocr_candidate) if _ocr_candidate.exists() else None

    stats = write_to_db(validated, db_path=db_path, ocr_cache_path=ocr_cache_path_str, force=force)

    elapsed = time.time() - t_start
    print(f"[ingest] Готово за {elapsed:.1f} с | {stats}")

    if stats.errors:
        print("[ingest] ОШИБКИ при записи:", file=sys.stderr)
        for e in stats.errors:
            print(f"  {e}", file=sys.stderr)

    return validated, stats


# ── Batch: обработка папки ────────────────────────────────────────────────────

def process_folder(
    folder: Path,
    *,
    db_path: str | Path = DEFAULT_DB,
    preferred_parser: str = "docling",
    model_version: str = "gemini-2.5-flash",
    force: bool = False,
) -> dict[str, str]:
    """
    Обрабатывает все PDF в папке.
    Возвращает dict {filename: "ok" | "no_data" | "error"}.
    """
    pdfs = sorted(folder.glob("*.pdf"))
    if not pdfs:
        print(f"[ingest] PDF-файлы не найдены в: {folder}")
        return {}

    print(f"[ingest] Найдено PDF: {len(pdfs)}")
    results: dict[str, str] = {}

    for pdf_path in pdfs:
        validated, stats = process_file(
            pdf_path,
            db_path=db_path,
            preferred_parser=preferred_parser,
            model_version=model_version,
            force=force,
        )
        if validated is None:
            results[pdf_path.name] = "error"
        elif stats is None:
            results[pdf_path.name] = "no_data"
        elif stats.errors:
            results[pdf_path.name] = "db_error"
        else:
            results[pdf_path.name] = "ok"

    # Итоговый отчёт
    print(f"\n{'='*60}")
    print("[ingest] ИТОГ:")
    for fname, status in results.items():
        icon = "✓" if status == "ok" else "✗"
        print(f"  {icon} {fname}: {status}")
    ok_count = sum(1 for s in results.values() if s == "ok")
    print(f"\n  Успешно: {ok_count}/{len(pdfs)}")
    print(f"{'='*60}\n")

    return results


# ── CLI ───────────────────────────────────────────────────────────────────────

def main() -> None:
    cfg = _load_config()

    parser = argparse.ArgumentParser(
        description="Пайплайн: PDF → Docling → Gemini → Pydantic → SQLite",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Примеры:
  python src/ingest.py "Docs/závěrečná zpráva.pdf"
  python src/ingest.py Docs/
  python src/ingest.py Docs/ --db db/test.db --parser pymupdf
        """,
    )
    parser.add_argument(
        "path",
        help="Путь к PDF-файлу или папке с PDF",
    )
    parser.add_argument(
        "--db",
        default=DEFAULT_DB,
        help=f"Путь к SQLite БД (по умолчанию: {DEFAULT_DB})",
    )
    parser.add_argument(
        "--parser",
        choices=["docling", "pymupdf", "pdfminer"],
        default=None,
        help="Принудительный выбор парсера (по умолчанию: из config/thresholds.yaml)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Перезаписать документ в БД даже если он уже существует (удаляет старые данные)",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Не печатать полный validation report",
    )

    args = parser.parse_args()

    # Проверка API ключа до начала работы (зависит от провайдера в config)
    cfg_check = _load_config()
    _active_provider = cfg_check.get("provider", "gemini").lower()
    if _active_provider == "gemini" and not os.environ.get("GEMINI_API_KEY"):
        print(
            "[ingest] ОШИБКА: переменная GEMINI_API_KEY не установлена.\n"
            "  Windows: set GEMINI_API_KEY=your_key_here\n"
            "  Linux:   export GEMINI_API_KEY=your_key_here",
            file=sys.stderr,
        )
        sys.exit(1)
    elif _active_provider == "claude" and not os.environ.get("ANTHROPIC_API_KEY"):
        print(
            "[ingest] ОШИБКА: переменная ANTHROPIC_API_KEY не установлена.\n"
            "  Windows: set ANTHROPIC_API_KEY=your_key_here\n"
            "  Linux:   export ANTHROPIC_API_KEY=your_key_here",
            file=sys.stderr,
        )
        sys.exit(1)

    preferred = _preferred_parser(cfg, args.parser)
    model     = _gemini_model(cfg)
    target    = Path(args.path)

    print(f"[ingest] Парсер: {preferred} | Модель: {model} | БД: {args.db}")

    if target.is_dir():
        process_folder(
            target,
            db_path=args.db,
            preferred_parser=preferred,
            model_version=model,
            force=args.force,
        )
    elif target.is_file() and target.suffix.lower() == ".pdf":
        process_file(
            target,
            db_path=args.db,
            preferred_parser=preferred,
            model_version=model,
            verbose=not args.quiet,
            force=args.force,
        )
    else:
        print(f"[ingest] ОШИБКА: {target} — не PDF и не папка", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
