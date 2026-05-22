"""
reimport_water_from_raw.py — Перезапись water-данных в БД из raw JSON без вызова API.

Зачем: после добавления записи цитат в ExtractionQuotes нужно обновить БД
для уже обработанных документов — без повторного парсинга через Gemini/Claude.

Поток:
    *.water.raw.json (уже есть на диске)
     → _validate_water_json()     # Pydantic + compute_derived()
     → _save_full_json()          # перезаписывает *.water.full.json с цитатами
     → write_water_analysis()     # перезаписывает БД + пишет цитаты в ExtractionQuotes

Использование:
    python reimport_water_from_raw.py                  # все raw JSON в processed/raw/
    python reimport_water_from_raw.py w_doc3           # только w_doc3
    python reimport_water_from_raw.py w_doc3 w_doc1    # несколько документов
    python reimport_water_from_raw.py --db db/test.db  # кастомная БД
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

_ROOT = Path(__file__).parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.db_schema import DEFAULT_DB, create_schema
from src.db_write import WriteStats, write_water_analysis
from src.validate import ExtractionMeta, _load_pipeline_version
from src.w_ingest import (
    _ensure_document,
    _save_full_json,
    _validate_water_json,
)

_RAW_DIR    = _ROOT / "data" / "processed" / "raw"
_PDF_DIR    = _ROOT / "Docs" / "water_analysis"


def _find_raw_jsons(stems: list[str]) -> list[Path]:
    """Возвращает список raw JSON файлов по именам стемов или все если stems пуст."""
    if stems:
        paths = []
        for stem in stems:
            p = _RAW_DIR / f"{stem}.water.raw.json"
            if not p.exists():
                print(f"[WARN] Не найден: {p}", file=sys.stderr)
            else:
                paths.append(p)
        return paths
    return sorted(_RAW_DIR.glob("*.water.raw.json"))


def _doc_id_from_pdf(stem: str) -> tuple[str, str]:
    """
    Вычисляет doc_id и file_hash из оригинального PDF.
    Если PDF не найден — использует имя файла как seed (fallback).
    """
    pdf = _PDF_DIR / f"{stem}.pdf"
    if not pdf.exists():
        # Ищем с любым регистром расширения
        candidates = list(_PDF_DIR.glob(f"{stem}.*"))
        pdf_candidates = [c for c in candidates if c.suffix.lower() == ".pdf"]
        pdf = pdf_candidates[0] if pdf_candidates else None

    if pdf and pdf.exists():
        data = pdf.read_bytes()
        full_hash = hashlib.sha256(data).hexdigest()
    else:
        print(f"[WARN] PDF не найден для {stem!r} — doc_id вычислен из имени файла", file=sys.stderr)
        full_hash = hashlib.sha256(stem.encode()).hexdigest()

    return full_hash[:12], full_hash


def _migrate_extraction_quotes(conn) -> None:
    """
    Приводит ExtractionQuotes к актуальной схеме без потери данных.

    Проблема: SQLite не поддерживает ALTER TABLE ... MODIFY CHECK.
    Решение: проверяем нужно ли мигрировать (смотрим на присутствие WaterAnalysisSamples в CHECK
    и поля sample_idx), если нужно — пересоздаём по классической схеме SQLite:
    rename → create new → copy data → drop old.
    """
    cur = conn.cursor()

    # Проверяем текущую схему таблицы
    row = cur.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='ExtractionQuotes'"
    ).fetchone()
    if not row:
        return  # Таблицы нет — create_schema создаст её с правильным CHECK

    ddl = row[0]
    needs_check  = "WaterAnalysisSamples" not in ddl
    needs_column = "sample_idx" not in ddl

    if not needs_check and not needs_column:
        return  # Уже актуальна

    print("[reimport] Миграция ExtractionQuotes: пересоздание таблицы...")
    with conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("ALTER TABLE ExtractionQuotes RENAME TO _ExtractionQuotes_old")
        conn.execute("""
            CREATE TABLE ExtractionQuotes (
                quote_id      INTEGER PRIMARY KEY AUTOINCREMENT,
                well_id       TEXT NOT NULL,
                doc_id        TEXT,
                source_table  TEXT NOT NULL CHECK(source_table IN
                    ('Boreholes', 'Yields', 'PumpTests', 'WaterAnalysisSamples')),
                field_name    TEXT NOT NULL,
                quote_text    TEXT NOT NULL,
                pump_test_idx INTEGER,
                sample_idx    INTEGER,
                model_version TEXT,
                ingestion_ts  DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # Копируем старые данные (без sample_idx — NULL будет по умолчанию)
        conn.execute("""
            INSERT INTO ExtractionQuotes
                (quote_id, well_id, doc_id, source_table, field_name,
                 quote_text, pump_test_idx, model_version, ingestion_ts)
            SELECT
                quote_id, well_id, doc_id, source_table, field_name,
                quote_text, pump_test_idx, model_version, ingestion_ts
            FROM _ExtractionQuotes_old
        """)
        conn.execute("DROP TABLE _ExtractionQuotes_old")
        conn.execute("PRAGMA foreign_keys = ON")
    print("[reimport] Миграция ExtractionQuotes: готово")


def reimport_one(
    raw_path: Path,
    *,
    db_path: str | Path,
    meta: ExtractionMeta,
) -> WriteStats:
    stem = raw_path.name.replace(".water.raw.json", "")
    print(f"\n{'='*60}")
    print(f"[reimport] {stem}")
    print(f"{'='*60}")

    # 1. Читаем raw JSON
    raw_data = json.loads(raw_path.read_text(encoding="utf-8"))
    print(f"[reimport] Raw JSON прочитан: {raw_path.name}")

    # 2. Pydantic-валидация + compute_derived()
    doc_id, file_hash = _doc_id_from_pdf(stem)
    result = _validate_water_json(raw_data, doc_id=doc_id)

    if not result.has_data:
        print(f"[reimport] Нет данных — пропускаем {stem}", file=sys.stderr)
        return WriteStats()

    if result.errors:
        print(f"[reimport] Ошибки валидации:", file=sys.stderr)
        for e in result.errors:
            print(f"  [ERROR] {e}", file=sys.stderr)

    # 3. Перезаписываем full JSON с цитатами
    _save_full_json(stem, result, raw_data)

    # 4. Запись в БД
    stats = WriteStats()
    conn  = create_schema(str(db_path))

    # Миграция: приводим ExtractionQuotes к актуальной схеме
    # (ALTER TABLE не умеет менять CHECK — пересоздаём таблицу если нужно)
    _migrate_extraction_quotes(conn)

    try:
        with conn:
            # Документ — INSERT OR IGNORE (не перезаписываем метаданные)
            _ensure_document(
                conn,
                doc_id=doc_id,
                file_hash=file_hash,
                source_filename=f"{stem}.pdf",
                meta=meta,
            )

            # Протокол + образцы + цитаты — DELETE + re-INSERT (идемпотентно)
            write_water_analysis(
                conn,
                result.protocol,
                result.samples,
                doc_id=doc_id,
                meta=meta,
                stats=stats,
                raw_samples=raw_data.get("samples"),
            )

    except Exception as e:
        import traceback
        stats.errors.append(str(e))
        print(f"[reimport] ОШИБКА: {e}", file=sys.stderr)
        traceback.print_exc()
    finally:
        conn.close()

    print(f"[reimport] Готово: {stats}")
    if result.warnings:
        for w in result.warnings:
            print(f"  [WARN] {w}")
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Перезапись water-данных в БД из raw JSON (без API).",
        epilog="""
Примеры:
  python reimport_water_from_raw.py
  python reimport_water_from_raw.py w_doc3
  python reimport_water_from_raw.py w_doc3 w_doc1 w_doc4
  python reimport_water_from_raw.py --db db/test.db w_doc3
        """,
    )
    parser.add_argument(
        "stems", nargs="*",
        help="Стемы документов (w_doc3, w_doc1, ...). Без аргументов — все raw JSON.",
    )
    parser.add_argument("--db", default=DEFAULT_DB, help="Путь к SQLite БД")
    args = parser.parse_args()

    raw_paths = _find_raw_jsons(args.stems)
    if not raw_paths:
        print("[reimport] Нет файлов для обработки.", file=sys.stderr)
        sys.exit(1)

    print(f"[reimport] Файлов для обработки: {len(raw_paths)}")
    print(f"[reimport] БД: {args.db}")

    meta = ExtractionMeta(
        model_version="reimport_from_raw",
        pipeline_version=_load_pipeline_version(),
        parser_used="none",
        processed_by_fallback=False,
    )

    total = WriteStats()
    results: dict[str, str] = {}

    for raw_path in raw_paths:
        stats = reimport_one(raw_path, db_path=args.db, meta=meta)
        stem = raw_path.name.replace(".water.raw.json", "")
        if stats.errors:
            results[stem] = "error"
        elif stats.water_samples == 0:
            results[stem] = "no_data"
        else:
            results[stem] = "ok"
        total.water_protocols += stats.water_protocols
        total.water_samples   += stats.water_samples
        total.errors.extend(stats.errors)

    print(f"\n{'='*60}")
    print("[reimport] ИТОГ:")
    for stem, status in results.items():
        icon = "v" if status == "ok" else "x"
        print(f"  {icon} {stem}: {status}")
    print(f"\n  Протоколов: {total.water_protocols} | Образцов: {total.water_samples} | Ошибок: {len(total.errors)}")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    main()
