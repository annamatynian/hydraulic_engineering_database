"""
fix_doc9.py — Исправление двух ошибок в doc9 (HV-2, Kostelec nad Orlicí):

1. narazena_hladina_m: "11-13" → "12,0; 22,0"
   + narazena_min_m: 12.0, narazena_max_m: 22.0
   + BoreholeWaterLevels: удалить старые, вставить 12.0 и 22.0
   + narazena_hladina_m_quote: обновить на GDO-источник

2. PumpTests стoupací hodnoceni: "35 %" → "55 %"
"""

import json
import sqlite3
import os

BASE = r"D:\hydraulic_engineering_database"
JSON_PATH = os.path.join(BASE, "data", "processed", "doc9.json")
DB_PATH   = os.path.join(BASE, "db", "hydro.db")

# ── 1. Исправление JSON ──────────────────────────────────────────────────────
with open(JSON_PATH, encoding="utf-8") as f:
    doc = json.load(f)

well = doc["wells"][0]  # единственная скважина HV-2

# Исправление 1: narazena_hladina_m
well["narazena_hladina_m"] = "12,0; 22,0"
well["narazena_hladina_m_quote"] = (
    "Hladina podz. vody: naražená [m]: Hl.= 12,00, Z = 281.00; "
    "naražená [m]: Hl.= 22,00, Z = 271.00"
)

# Исправление 2: hodnoceni стoupací (pump_tests[1])
for pt in well["pump_tests"]:
    if pt["typ_zkousky"] == "stoupací":
        pt["hodnoceni"] = pt["hodnoceni"].replace("35 %", "55 %")
        break

with open(JSON_PATH, "w", encoding="utf-8") as f:
    json.dump(doc, f, ensure_ascii=False, indent=2)

print("✅ JSON исправлен")

# ── 2. Исправление БД ────────────────────────────────────────────────────────
conn = sqlite3.connect(DB_PATH)
conn.execute("PRAGMA foreign_keys = ON")
cur = conn.cursor()

well_id = "HV-2"

# Проверяем что скважина существует
cur.execute("SELECT well_id FROM Boreholes WHERE well_id = ?", (well_id,))
row = cur.fetchone()
if not row:
    print(f"⚠️  Скважина {well_id} не найдена в БД — только JSON обновлён")
    conn.close()
    exit(0)

# Исправление 1a: Boreholes
cur.execute("""
    UPDATE Boreholes
    SET narazena_hladina_m = ?,
        narazena_min_m     = ?,
        narazena_max_m     = ?
    WHERE well_id = ?
""", ("12,0; 22,0", 12.0, 22.0, well_id))
print(f"   Boreholes обновлено: {cur.rowcount} строк")

# Исправление 1b: BoreholeWaterLevels — удалить старые, вставить новые
cur.execute("DELETE FROM BoreholeWaterLevels WHERE well_id = ?", (well_id,))
print(f"   BoreholeWaterLevels удалено: {cur.rowcount} старых строк")

cur.execute(
    "INSERT INTO BoreholeWaterLevels (well_id, hladina_m, poradi) VALUES (?, ?, ?)",
    (well_id, 12.0, 1)
)
cur.execute(
    "INSERT INTO BoreholeWaterLevels (well_id, hladina_m, poradi) VALUES (?, ?, ?)",
    (well_id, 22.0, 2)
)
print(f"   BoreholeWaterLevels вставлено: 2 новых строки (12.0 и 22.0 м)")

# Исправление 2: PumpTests hodnoceni — стoupací
cur.execute("""
    UPDATE PumpTests
    SET hodnoceni = REPLACE(hodnoceni, '35 %', '55 %')
    WHERE well_id = ? AND typ_zkousky = 'stoupací'
""", (well_id,))
print(f"   PumpTests обновлено: {cur.rowcount} строк")

conn.commit()
conn.close()
print("✅ БД исправлена")

# ── 3. Верификация ────────────────────────────────────────────────────────────
conn = sqlite3.connect(DB_PATH)
cur = conn.cursor()

cur.execute("SELECT narazena_hladina_m, narazena_min_m, narazena_max_m FROM Boreholes WHERE well_id = ?", (well_id,))
b = cur.fetchone()
print(f"\nВерификация Boreholes HV-2:")
print(f"  narazena_hladina_m = {b[0]}")
print(f"  narazena_min_m     = {b[1]}")
print(f"  narazena_max_m     = {b[2]}")

cur.execute("SELECT poradi, hladina_m FROM BoreholeWaterLevels WHERE well_id = ? ORDER BY poradi", (well_id,))
levels = cur.fetchall()
print(f"BoreholeWaterLevels HV-2: {levels}")

cur.execute("SELECT typ_zkousky, hodnoceni FROM PumpTests WHERE well_id = ? AND typ_zkousky = 'stoupací'", (well_id,))
pt = cur.fetchone()
if pt:
    print(f"PumpTests stoupací hodnoceni (фрагмент): ...{pt[1][40:100]}...")

conn.close()
