"""
migrate_quotes.py — Однократная миграция: перенос _quote полей из JSON в ExtractionQuotes.

Безопасность:
  - ТОЛЬКО INSERT в таблицу ExtractionQuotes
  - Основные таблицы (Boreholes, Yields, PumpTests и др.) НЕ ТРОГАЮТСЯ
  - Идемпотентность: перед вставкой очищает ExtractionQuotes для well_id из файла
    (можно запускать повторно без дублирования)
  - Пропускает null-цитаты (quote_text IS NULL → не вставляем)

Использование:
    python migrate_quotes.py --dry-run   # только показать что будет вставлено
    python migrate_quotes.py             # реальная запись
"""

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).parent
DEFAULT_DB = BASE_DIR / "db" / "hydro.db"
DEFAULT_JSON_DIR = BASE_DIR / "data" / "processed"

# Поля с _quote в корне well (таблица Boreholes)
BOREHOLE_QUOTE_FIELDS = [
    "hloubka_vrtu_m",
    "narazena_hladina_m",
    "ustaljena_hladina_m",
    "doporucena_hloubka_cerpadla_m",
    "vystroj_material",
    "vystroj_dimenze_mm",
    "perforace_vypaznice",
    "zhlavi_typ",
    "zhlavi_material",
]

# Поля с _quote в yields
YIELD_QUOTE_FIELDS = [
    "vydatnost_prumerna_ls",
    "vydatnost_prumerna_m3_den",
    "vydatnost_max_ls",
    "vydatnost_max_m3_mes",
    "vydatnost_max_m3_rok",
]

# Поля с _quote в pump_tests
PUMP_TEST_QUOTE_FIELDS = [
    "staticka_hladina_m",
    "snizeni_max_m",
    "hladina_po_zk_m",
    "doba_zkousky_min",
    "cerpadlo_hloubka_m",
    "cerpadlo_prutok_m3_h",
    "cerpadlo_prutok_ls",
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def collect_quotes(json_path: Path) -> list[dict]:
    """
    Извлекает все _quote поля из одного JSON-файла.
    Возвращает список записей для вставки в ExtractionQuotes.
    Пропускает записи где quote_text is None или пустая строка.
    """
    with open(json_path, encoding="utf-8") as f:
        data = json.load(f)

    records = []

    for well in data.get("wells", []):
        well_id = well.get("well_id")
        if not well_id:
            continue

        # ── Boreholes ────────────────────────────────────────────────────────
        for field in BOREHOLE_QUOTE_FIELDS:
            quote = well.get(f"{field}_quote")
            if quote and str(quote).strip():
                records.append({
                    "well_id": well_id,
                    "source_table": "Boreholes",
                    "field_name": field,
                    "quote_text": str(quote).strip(),
                    "pump_test_idx": None,
                })

        # ── Yields ───────────────────────────────────────────────────────────
        yields = well.get("yields") or {}
        for field in YIELD_QUOTE_FIELDS:
            quote = yields.get(f"{field}_quote")
            if quote and str(quote).strip():
                records.append({
                    "well_id": well_id,
                    "source_table": "Yields",
                    "field_name": field,
                    "quote_text": str(quote).strip(),
                    "pump_test_idx": None,
                })

        # ── PumpTests ─────────────────────────────────────────────────────────
        for idx, pt in enumerate(well.get("pump_tests") or []):
            for field in PUMP_TEST_QUOTE_FIELDS:
                quote = pt.get(f"{field}_quote")
                if quote and str(quote).strip():
                    records.append({
                        "well_id": well_id,
                        "source_table": "PumpTests",
                        "field_name": field,
                        "quote_text": str(quote).strip(),
                        "pump_test_idx": idx,
                    })

    return records


def resolve_doc_id(conn: sqlite3.Connection, doc_id_hint: str) -> str | None:
    """
    Ищет doc_id в таблице Documents по source_filename (stem JSON = stem PDF).
    """
    rows = conn.execute(
        "SELECT doc_id, source_filename FROM Documents"
    ).fetchall()
    for doc_id, src in rows:
        if src and (doc_id_hint in src or src.replace(".pdf", "") == doc_id_hint):
            return doc_id
    return None


def migrate(db_path: Path, json_dir: Path, dry_run: bool = False):
    json_files = sorted(json_dir.glob("*.json"))
    if not json_files:
        print(f"[ERROR] Нет JSON файлов в {json_dir}", file=sys.stderr)
        sys.exit(1)

    print(f"\n{'='*60}")
    print(f"  migrate_quotes.py")
    print(f"  БД:       {db_path}")
    print(f"  JSON dir: {json_dir}")
    print(f"  Файлов:   {len(json_files)}")
    print(f"  Режим:    {'DRY RUN (без записи)' if dry_run else 'ЗАПИСЬ'}")
    print(f"{'='*60}\n")

    if not db_path.exists():
        print(f"[ERROR] БД не найдена: {db_path}", file=sys.stderr)
        sys.exit(1)

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys = OFF")

    # Создаём таблицу если ещё не существует
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ExtractionQuotes (
            quote_id      INTEGER PRIMARY KEY AUTOINCREMENT,
            well_id       TEXT NOT NULL,
            doc_id        TEXT,
            source_table  TEXT NOT NULL CHECK(source_table IN ('Boreholes', 'Yields', 'PumpTests')),
            field_name    TEXT NOT NULL,
            quote_text    TEXT NOT NULL,
            pump_test_idx INTEGER,
            model_version TEXT,
            ingestion_ts  DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_quotes_well ON ExtractionQuotes(well_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_quotes_field ON ExtractionQuotes(field_name)")
    conn.commit()

    total_inserted = 0

    for json_path in json_files:
        try:
            records = collect_quotes(json_path)
        except Exception as e:
            print(f"  [WARN] {json_path.name}: ошибка чтения — {e}")
            continue

        if not records:
            print(f"  {json_path.name}: 0 цитат (пропущен)")
            continue

        doc_id_hint = json_path.stem
        resolved_doc_id = resolve_doc_id(conn, doc_id_hint)

        if not dry_run:
            # Идемпотентность: удаляем старые цитаты для well_id из этого файла
            well_ids = list({r["well_id"] for r in records})
            placeholders = ",".join("?" * len(well_ids))
            deleted = conn.execute(
                f"DELETE FROM ExtractionQuotes WHERE well_id IN ({placeholders})",
                well_ids
            ).rowcount
            if deleted:
                print(f"  {json_path.name}: удалено {deleted} старых записей (idempotency)")

            ts = _now()
            conn.executemany(
                """
                INSERT INTO ExtractionQuotes
                    (well_id, doc_id, source_table, field_name, quote_text, pump_test_idx, ingestion_ts)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        r["well_id"],
                        resolved_doc_id,
                        r["source_table"],
                        r["field_name"],
                        r["quote_text"],
                        r["pump_test_idx"],
                        ts,
                    )
                    for r in records
                ],
            )
            conn.commit()
            doc_label = resolved_doc_id or "?"
            print(f"  ✅ {json_path.name}: вставлено {len(records)} цитат (doc_id={doc_label})")
        else:
            print(f"  [DRY RUN] {json_path.name}: {len(records)} цитат")
            for r in records[:3]:
                print(f"    {r['well_id']} | {r['source_table']}.{r['field_name']}: "
                      f"{r['quote_text'][:80]!r}")
            if len(records) > 3:
                print(f"    ... и ещё {len(records) - 3}")

        total_inserted += len(records)

    conn.close()

    print(f"\n{'='*60}")
    if dry_run:
        print(f"  DRY RUN завершён. Итого цитат: {total_inserted}")
        print(f"  Запусти без --dry-run для реальной записи.")
    else:
        print(f"  ✅ Миграция завершена. Вставлено: {total_inserted} цитат.")
    print(f"{'='*60}\n")


def main():
    parser = argparse.ArgumentParser(description="Миграция _quote полей → ExtractionQuotes")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="Путь к hydro.db")
    parser.add_argument("--json-dir", default=str(DEFAULT_JSON_DIR), help="Папка с JSON")
    parser.add_argument("--dry-run", action="store_true", help="Показать без записи")
    args = parser.parse_args()

    migrate(
        db_path=Path(args.db),
        json_dir=Path(args.json_dir),
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    main()
