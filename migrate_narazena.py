"""
migrate_narazena.py — Миграция колонки narazena_hladina_m: REAL → TEXT

SQLite не поддерживает ALTER COLUMN, поэтому:
1. Переименовываем Boreholes → Boreholes_old
2. Создаём новую Boreholes с narazena_hladina_m TEXT
3. Копируем данные (CAST числа в строку)
4. Удаляем Boreholes_old
5. Пересоздаём индекс

Запуск: python migrate_narazena.py
"""

import sqlite3
import sys
from pathlib import Path

DB_PATH = Path(__file__).parent / "db" / "hydro.db"


def migrate(db_path: Path) -> None:
    print(f"[INFO] Миграция: {db_path}")

    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = OFF")  # отключаем FK на время миграции
    conn.execute("PRAGMA journal_mode = WAL")

    try:
        with conn:
            cur = conn.cursor()

            # 1. Проверим текущий тип колонки
            cols = cur.execute("PRAGMA table_info(Boreholes)").fetchall()
            col_types = {c[1]: c[2] for c in cols}
            current_type = col_types.get("narazena_hladina_m", "NOT FOUND")
            print(f"[INFO] Текущий тип narazena_hladina_m: {current_type}")

            if current_type == "TEXT":
                print("[OK] Колонка уже TEXT — миграция не нужна.")
                return

            # 2. Сохраним текущие данные для проверки
            count_before = cur.execute("SELECT COUNT(*) FROM Boreholes").fetchone()[0]
            print(f"[INFO] Записей в Boreholes до миграции: {count_before}")

            # 3. Переименовываем старую таблицу
            cur.execute("ALTER TABLE Boreholes RENAME TO Boreholes_old")
            print("[INFO] Boreholes → Boreholes_old")

            # 4. Создаём новую таблицу с TEXT
            cur.execute("""
                CREATE TABLE Boreholes (
                    well_id              TEXT PRIMARY KEY,
                    doc_id               TEXT REFERENCES Documents(doc_id),
                    typ_studny           TEXT CHECK(typ_studny IN ('vrtaná', 'kopaná', NULL)),
                    lokalita             TEXT,
                    hloubka_vrtu_m       REAL CHECK(hloubka_vrtu_m > 0 AND hloubka_vrtu_m < 1000),
                    vystroj_material     TEXT,
                    vystroj_dimenze_mm             TEXT,
                    perforace_vypaznice            TEXT,
                    zhlavi_typ                     TEXT CHECK(zhlavi_typ IN ('zapuštěná', 'polozapuštěná', NULL)),
                    zhlavi_material                TEXT,
                    doporucena_hloubka_cerpadla_m  REAL CHECK(doporucena_hloubka_cerpadla_m IS NULL OR doporucena_hloubka_cerpadla_m > 0),
                    narazena_hladina_m             TEXT,
                    ustaljena_hladina_m            REAL CHECK(ustaljena_hladina_m IS NULL OR ustaljena_hladina_m >= 0)
                )
            """)
            print("[INFO] Новая таблица Boreholes создана (narazena_hladina_m TEXT)")

            # 5. Копируем данные — CAST числа в строку с чешской запятой
            cur.execute("""
                INSERT INTO Boreholes
                SELECT
                    well_id, doc_id, typ_studny, lokalita, hloubka_vrtu_m,
                    vystroj_material, vystroj_dimenze_mm, perforace_vypaznice,
                    zhlavi_typ, zhlavi_material, doporucena_hloubka_cerpadla_m,
                    CASE
                        WHEN narazena_hladina_m IS NULL THEN NULL
                        ELSE REPLACE(CAST(narazena_hladina_m AS TEXT), '.', ',')
                    END,
                    ustaljena_hladina_m
                FROM Boreholes_old
            """)
            print("[INFO] Данные скопированы")

            # 6. Удаляем старую таблицу
            cur.execute("DROP TABLE Boreholes_old")
            print("[INFO] Boreholes_old удалена")

            # 7. Пересоздаём индексы
            cur.execute("CREATE INDEX IF NOT EXISTS idx_boreholes_doc ON Boreholes(doc_id)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_boreholes_typ ON Boreholes(typ_studny)")
            print("[INFO] Индексы пересозданы")

            # 8. Проверка
            count_after = cur.execute("SELECT COUNT(*) FROM Boreholes").fetchone()[0]
            print(f"[INFO] Записей после миграции: {count_after}")
            assert count_after == count_before, f"Потеря данных! {count_before} → {count_after}"

            # 9. Покажем результат
            rows = cur.execute(
                "SELECT well_id, narazena_hladina_m FROM Boreholes"
            ).fetchall()
            print("\n[INFO] Текущие значения narazena_hladina_m:")
            for well_id, val in rows:
                print(f"  {well_id}: {val!r}")

        print("\n[OK] Миграция завершена успешно.")

    except Exception as e:
        print(f"\n[ERROR] Ошибка — транзакция откатана: {e}", file=sys.stderr)
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.close()


if __name__ == "__main__":
    migrate(DB_PATH)
