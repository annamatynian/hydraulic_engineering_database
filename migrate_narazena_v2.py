"""
migrate_narazena_v2.py — Миграция БД: добавить BoreholeWaterLevels и
новые поля narazena_min_m / narazena_max_m в Boreholes.

Что делает:
  1. Добавляет столбцы narazena_min_m REAL и narazena_max_m REAL в Boreholes
  2. Создаёт таблицу BoreholeWaterLevels (если не существует)
  3. Заполняет BoreholeWaterLevels и новые поля из существующих значений
     narazena_hladina_m TEXT ("2,9" → 2.9, "5,0; 18,0; 88,0" → три строки)
  4. Пересоздаёт индексы

Запуск: python migrate_narazena_v2.py [--db path/to/hydro.db]
"""

import argparse
import sqlite3
import sys
from pathlib import Path

BASE_DIR = Path(__file__).parent
DEFAULT_DB = BASE_DIR / "db" / "hydro.db"


def parse_narazena(value: str | None) -> list[float]:
    """Разбирает "2,9" → [2.9], "5,0; 18,0; 88,0" → [5.0, 18.0, 88.0]."""
    if not value:
        return []
    result = []
    for part in value.split(";"):
        part = part.strip().replace(",", ".")
        try:
            result.append(float(part))
        except ValueError:
            pass
    return result


def migrate(db_path: Path) -> None:
    print(f"[INFO] Миграция v2: {db_path}")

    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("PRAGMA journal_mode = WAL")

    try:
        with conn:
            cur = conn.cursor()

            # 1. Проверяем существующие столбцы в Boreholes
            cols = {c[1] for c in cur.execute("PRAGMA table_info(Boreholes)").fetchall()}
            print(f"[INFO] Существующие столбцы Boreholes: {sorted(cols)}")

            # 2. Добавляем narazena_min_m и narazena_max_m если их нет
            for col, typedef in [("narazena_min_m", "REAL"), ("narazena_max_m", "REAL")]:
                if col not in cols:
                    cur.execute(f"ALTER TABLE Boreholes ADD COLUMN {col} {typedef}")
                    print(f"[INFO] Добавлен столбец Boreholes.{col}")
                else:
                    print(f"[OK]   Столбец {col} уже существует")

            # 3. Создаём BoreholeWaterLevels если не существует
            cur.execute("""
                CREATE TABLE IF NOT EXISTS BoreholeWaterLevels (
                    level_id   INTEGER PRIMARY KEY AUTOINCREMENT,
                    well_id    TEXT NOT NULL REFERENCES Boreholes(well_id),
                    hladina_m  REAL NOT NULL CHECK(hladina_m >= 0),
                    poradi     INTEGER NOT NULL CHECK(poradi >= 1)
                )
            """)
            print("[INFO] Таблица BoreholeWaterLevels создана (или уже существовала)")

            # 4. Заполняем из существующих данных
            rows = cur.execute(
                "SELECT well_id, narazena_hladina_m, hloubka_vrtu_m FROM Boreholes"
            ).fetchall()

            total_levels = 0
            for well_id, narazena_text, hloubka in rows:
                values = parse_narazena(narazena_text)
                if not values:
                    continue

                # Физическая фильтрация: горизонт не глубже скважины
                if hloubka is not None:
                    filtered = [v for v in values if v <= hloubka]
                    skipped = len(values) - len(filtered)
                    if skipped:
                        print(f"  [WARN] {well_id}: пропущено {skipped} горизонт(ов) "
                              f"глубже hloubka_vrtu_m={hloubka}")
                    values = filtered

                if not values:
                    continue

                # Удаляем старые горизонты и вставляем новые
                cur.execute("DELETE FROM BoreholeWaterLevels WHERE well_id = ?", (well_id,))
                for i, val in enumerate(values, start=1):
                    cur.execute(
                        "INSERT INTO BoreholeWaterLevels (well_id, hladina_m, poradi) VALUES (?, ?, ?)",
                        (well_id, val, i),
                    )
                    total_levels += 1

                # Обновляем min/max в Boreholes
                cur.execute(
                    "UPDATE Boreholes SET narazena_min_m = ?, narazena_max_m = ? WHERE well_id = ?",
                    (min(values), max(values), well_id),
                )
                print(f"  [{well_id}] горизонты: {values}  min={min(values)} max={max(values)}")

            print(f"[INFO] Записано горизонтов в BoreholeWaterLevels: {total_levels}")

            # 5. Создаём индексы
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_waterlevels_well ON BoreholeWaterLevels(well_id)"
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_waterlevels_hladina ON BoreholeWaterLevels(hladina_m)"
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_boreholes_narazena_min ON Boreholes(narazena_min_m)"
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_boreholes_narazena_max ON Boreholes(narazena_max_m)"
            )
            print("[INFO] Индексы созданы")

        # 6. Проверка результата
        print("\n[INFO] Результат миграции:")
        conn2 = sqlite3.connect(db_path)
        rows_check = conn2.execute(
            "SELECT well_id, narazena_hladina_m, narazena_min_m, narazena_max_m FROM Boreholes"
        ).fetchall()
        print(f"  {'well_id':<20} {'narazena_text':<30} {'min_m':<10} {'max_m'}")
        print("  " + "-" * 75)
        for r in rows_check:
            print(f"  {str(r[0]):<20} {str(r[1]):<30} {str(r[2]):<10} {str(r[3])}")

        levels_check = conn2.execute(
            "SELECT well_id, poradi, hladina_m FROM BoreholeWaterLevels ORDER BY well_id, poradi"
        ).fetchall()
        print(f"\n  BoreholeWaterLevels ({len(levels_check)} строк):")
        for r in levels_check:
            print(f"  well_id={r[0]:<15} порядок={r[1]}  hladina_m={r[2]} (REAL)")
        conn2.close()

        print("\n[OK] Миграция v2 завершена успешно.")

    except Exception as e:
        print(f"\n[ERROR] Ошибка — транзакция откатана: {e}", file=sys.stderr)
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Миграция БД v2: BoreholeWaterLevels")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="Путь к .db файлу")
    args = parser.parse_args()
    migrate(Path(args.db))
