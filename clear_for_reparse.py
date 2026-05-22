"""
clear_for_reparse.py — Удаляет все записи из БД для повторного парсинга.

Удаляет ВСЕ данные из всех таблиц (кроме структуры схемы),
чтобы повторный парсинг всех документов прошёл как первичный.

Запуск: python clear_for_reparse.py
"""

import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).parent / "db" / "hydro.db"

TABLES_IN_ORDER = [
    # Сначала зависимые таблицы (FK — строгий порядок)
    "ExtractionHistory",
    "TestTimeSeries",
    "PumpTests",
    "GeologicalProfile",
    "Yields",
    "BoreholeWaterLevels",
    "Boreholes",
    "Documents",
]


def clear_all(db_path: Path) -> None:
    print(f"[INFO] Очистка БД: {db_path}")
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = OFF")

    try:
        with conn:
            cur = conn.cursor()
            for table in TABLES_IN_ORDER:
                try:
                    count = cur.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    cur.execute(f"DELETE FROM {table}")
                    print(f"[INFO] {table}: удалено {count} записей")
                except sqlite3.OperationalError:
                    print(f"[SKIP] {table}: таблица не существует, пропущена")

        print("\n[OK] БД очищена. Готово к повторному парсингу всех документов.")

    finally:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.close()


if __name__ == "__main__":
    answer = input("Удалить ВСЕ данные из БД? (yes/no): ").strip().lower()
    if answer == "yes":
        clear_all(DB_PATH)
    else:
        print("[ОТМЕНА] Ничего не удалено.")
