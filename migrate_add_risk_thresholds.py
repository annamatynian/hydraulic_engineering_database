"""
migrate_add_risk_thresholds.py — Добавляет таблицу WaterRiskThresholds в существующую БД.

Запуск: python migrate_add_risk_thresholds.py
"""
import sqlite3
import sys
import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from src.models import WATER_RISK_THRESHOLDS

DB = Path(__file__).parent / "db" / "hydro.db"

PARAM_UNITS = {
    "Ca":           "mg/l",
    "Fe":           "mg/l",
    "Mn":           "mg/l",
    "konduktivita": "mS/m",
    "koliformni":   "KTJ/100ml",
    "ecoli":        "KTJ/100ml",
}

conn = sqlite3.connect(DB)
cur = conn.cursor()

# 1. Создаём таблицу если не существует
cur.execute("""
    CREATE TABLE IF NOT EXISTS WaterRiskThresholds (
        threshold_id  INTEGER PRIMARY KEY AUTOINCREMENT,
        param         TEXT NOT NULL,
        unit          TEXT NOT NULL,
        low           REAL NOT NULL,
        high          REAL NOT NULL,
        valid_from    TEXT NOT NULL DEFAULT (date('now')),
        UNIQUE(param, valid_from)
    )
""")

# 2. Индекс
cur.execute("CREATE INDEX IF NOT EXISTS idx_wrt_param ON WaterRiskThresholds(param)")

# 3. Заполняем из WATER_RISK_THRESHOLDS
today = datetime.date.today().isoformat()
inserted = 0
for param, (low, high) in WATER_RISK_THRESHOLDS.items():
    unit = PARAM_UNITS.get(param, "")
    cur.execute(
        """
        INSERT OR IGNORE INTO WaterRiskThresholds
            (param, unit, low, high, valid_from)
        VALUES (?, ?, ?, ?, ?)
        """,
        (param, unit, low, high, today),
    )
    if cur.rowcount:
        inserted += 1

conn.commit()

# 4. Проверка
rows = cur.execute(
    "SELECT param, unit, low, high, valid_from FROM WaterRiskThresholds ORDER BY param"
).fetchall()
conn.close()

print(f"\nWaterRiskThresholds — вставлено {inserted} записей\n")
print(f"{'Параметр':<16} {'Единица':<12} {'Низкий <':<12} {'Высокий ≥':<12} {'Действует с'}")
print("-" * 65)
for param, unit, low, high, valid_from in rows:
    print(f"{param:<16} {unit:<12} {low:<12} {high:<12} {valid_from}")

print("\n✅ Миграция завершена.")
