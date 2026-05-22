"""
migrate_add_quotes.py — Миграция БД для RAG-готовности.

Что делает:
  1. Добавляет колонку ocr_cache_path в Documents (если отсутствует)
  2. Создаёт таблицу ExtractionQuotes (если отсутствует)
  3. Создаёт индексы на ExtractionQuotes

Безопасно запускать повторно (идемпотентно).

Использование:
    python src/migrate_add_quotes.py
    python src/migrate_add_quotes.py --db path/to/custom.db
"""

import argparse
import sqlite3
import sys
import os

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB = os.path.join(BASE_DIR, "db", "hydro.db")


def migrate(db_path: str) -> None:
    if not os.path.exists(db_path):
        print(f"[ERROR] БД не найдена: {db_path}", file=sys.stderr)
        sys.exit(1)

    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    cur = conn.cursor()

    # 1. ocr_cache_path в Documents
    cols = {row[1] for row in cur.execute("PRAGMA table_info(Documents)").fetchall()}
    if "ocr_cache_path" not in cols:
        cur.execute("ALTER TABLE Documents ADD COLUMN ocr_cache_path TEXT")
        print("[OK] Documents.ocr_cache_path — добавлено")
    else:
        print("[SKIP] Documents.ocr_cache_path — уже существует")

    # 2. ExtractionQuotes
    tables = {row[0] for row in cur.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()}

    if "ExtractionQuotes" not in tables:
        cur.execute("""CREATE TABLE ExtractionQuotes (
            quote_id      INTEGER PRIMARY KEY AUTOINCREMENT,
            well_id       TEXT NOT NULL,
            doc_id        TEXT,
            source_table  TEXT NOT NULL CHECK(source_table IN ('Boreholes', 'Yields', 'PumpTests')),
            field_name    TEXT NOT NULL,
            quote_text    TEXT NOT NULL,
            pump_test_idx INTEGER,
            model_version TEXT,
            ingestion_ts  DATETIME DEFAULT CURRENT_TIMESTAMP
        )""")
        print("[OK] ExtractionQuotes — создана")
    else:
        print("[SKIP] ExtractionQuotes — уже существует")

    # 3. Индексы
    cur.execute("CREATE INDEX IF NOT EXISTS idx_quotes_well  ON ExtractionQuotes(well_id)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_quotes_field ON ExtractionQuotes(field_name)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_quotes_doc   ON ExtractionQuotes(doc_id)")
    print("[OK] Индексы ExtractionQuotes — созданы/проверены")

    conn.commit()
    conn.close()
    print(f"\n[DONE] Миграция завершена: {db_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Миграция БД: добавить ExtractionQuotes и ocr_cache_path")
    parser.add_argument("--db", default=DEFAULT_DB, help="Путь к .db файлу")
    args = parser.parse_args()
    migrate(args.db)
