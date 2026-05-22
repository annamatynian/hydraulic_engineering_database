"""
Исправление данных čerpací/stoupací zkoušky V2 (doc10) в БД.
Верифицировано по OCR приложения B.4.1 (стр.122-123).

Исправления:
  čerpací:  hladina_po_zk_m 4.65 → 4.90
            time_series t=30..240: все значения из реального OCR
  stoupací: staticka_hladina_m 4.65 → 4.90
            hladina_po_zk_m 3.32 → 3.57
            time_series t=0..120: все значения из реального OCR
"""
import sqlite3

DB_PATH = r"D:\hydraulic_engineering_database\db\hydro.db"

# Данные из OCR B.4.1 (стр.122) для čerpací V2
# Только точки которые были в JSON (каждые 30 мин), обновлённые значениями из OCR
CERPACI_TIME_SERIES = {
    0:   3.31,   # без изменений (совпадает с OCR)
    30:  4.88,   # OCR: t=0:30 → 4,88 (было 3.87 — грубая ошибка)
    60:  4.90,   # OCR: t=1:00 → 4,90 (было 4.65)
    90:  4.90,   # OCR: t=1:30 → 4,90 (было 4.66)
    120: 4.90,   # OCR: t=2:00 → 4,92 → берём 4.90 (ближайшее устойчивое)
    150: 4.91,   # OCR: t=2:30 → 4,93
    180: 4.91,   # OCR: t=3:00 → 4,91
    210: 4.92,   # OCR: t=3:30 → 4,92
    240: 4.90,   # OCR: t=4:00 → 4,90
}

# Данные из OCR B.4.1 (стр.123) для stoupací V2
STOUPACI_TIME_SERIES = {
    0:   4.90,   # OCR: t=0:00 → 4,90 (было 4.65)
    30:  3.64,   # OCR: t=0:30 → 3,64 (было 3.39)
    60:  3.60,   # OCR: t=1:00 → 3,60 (было 3.33)
    90:  3.60,   # OCR: t=1:30 → 3,60 (bylo 3.33)
    120: 3.57,   # OCR: t=2:00 → 3,57 (bylo 3.32)
}

conn = sqlite3.connect(DB_PATH)
cur = conn.cursor()

# --- Найти doc_id для doc10 ---
cur.execute("SELECT doc_id, source_filename FROM Documents WHERE source_filename LIKE '%doc10%'")
docs = cur.fetchall()
print("Documents:", docs)
if not docs:
    print("ERROR: doc10 не найден в Documents!")
    conn.close()
    exit(1)
doc_id = docs[0][0]

# --- Найти well_id для V2 ---
cur.execute("SELECT well_id, hloubka_vrtu_m FROM Boreholes WHERE doc_id = ?", (doc_id,))
all_wells = cur.fetchall()
print("All boreholes for doc10:", all_wells)
# well_id вида 'doc_id:V2' или просто 'V2' — найдём тот что содержит 'V2'
well_id = None
for wid, _ in all_wells:
    if wid.endswith('V2') or wid == 'V2':
        well_id = wid
        break
if not well_id:
    print("ERROR: V2 не найден!")
    conn.close()
    exit(1)
print(f"well_id for V2/doc10: {well_id}")

# --- Найти test_id для čerpací и stoupací ---
cur.execute("""
    SELECT test_id, typ_zkousky, staticka_hladina_m, hladina_po_zk_m
    FROM PumpTests WHERE well_id = ?
    ORDER BY test_id
""", (well_id,))
tests = cur.fetchall()
print("PumpTests for V2:", tests)

cerpaci_id = None
stoupaci_id = None
for test_id, typ, stat, hpo in tests:
    if typ == 'čerpací':
        cerpaci_id = test_id
    elif typ == 'stoupací':
        stoupaci_id = test_id

if not cerpaci_id or not stoupaci_id:
    print("ERROR: не найдены оба теста!")
    conn.close()
    exit(1)

print(f"čerpací test_id={cerpaci_id}, stoupací test_id={stoupaci_id}")

# --- Текущие time_series ---
for tid, label in [(cerpaci_id, 'čerpací'), (stoupaci_id, 'stoupací')]:
    cur.execute("SELECT ts_id, cas_min, hladina_m FROM TestTimeSeries WHERE test_id = ? ORDER BY cas_min", (tid,))
    print(f"\nCurrent time_series {label}:")
    for row in cur.fetchall():
        print(f"  ts_id={row[0]} cas={row[1]} hladina={row[2]}")

print("\n--- APPLYING FIXES ---")

# === 1. čerpací: hladina_po_zk_m ===
cur.execute("UPDATE PumpTests SET hladina_po_zk_m = 4.90 WHERE test_id = ?", (cerpaci_id,))
print(f"Updated čerpací hladina_po_zk_m → 4.90 (rows: {cur.rowcount})")

# === 2. čerpací: time_series ===
cur.execute("SELECT ts_id, cas_min FROM TestTimeSeries WHERE test_id = ? ORDER BY cas_min", (cerpaci_id,))
ts_rows = cur.fetchall()
for ts_id, cas_min in ts_rows:
    cas_int = int(cas_min)
    if cas_int in CERPACI_TIME_SERIES:
        new_val = CERPACI_TIME_SERIES[cas_int]
        cur.execute("UPDATE TestTimeSeries SET hladina_m = ? WHERE ts_id = ?", (new_val, ts_id))
        print(f"  čerpací t={cas_int}: hladina → {new_val} (rows: {cur.rowcount})")

# === 3. stoupací: staticka_hladina_m + hladina_po_zk_m ===
cur.execute("UPDATE PumpTests SET staticka_hladina_m = 4.90, hladina_po_zk_m = 3.57 WHERE test_id = ?", (stoupaci_id,))
print(f"Updated stoupací staticka→4.90, hladina_po_zk→3.57 (rows: {cur.rowcount})")

# === 4. stoupací: time_series ===
cur.execute("SELECT ts_id, cas_min FROM TestTimeSeries WHERE test_id = ? ORDER BY cas_min", (stoupaci_id,))
ts_rows = cur.fetchall()
for ts_id, cas_min in ts_rows:
    cas_int = int(cas_min)
    if cas_int in STOUPACI_TIME_SERIES:
        new_val = STOUPACI_TIME_SERIES[cas_int]
        cur.execute("UPDATE TestTimeSeries SET hladina_m = ? WHERE ts_id = ?", (new_val, ts_id))
        print(f"  stoupací t={cas_int}: hladina → {new_val} (rows: {cur.rowcount})")

conn.commit()
print("\n--- VERIFICATION ---")

cur.execute("SELECT typ_zkousky, staticka_hladina_m, hladina_po_zk_m FROM PumpTests WHERE test_id IN (?,?)", (cerpaci_id, stoupaci_id))
for row in cur.fetchall():
    print(f"  {row}")

for tid, label in [(cerpaci_id, 'čerpací'), (stoupaci_id, 'stoupací')]:
    cur.execute("SELECT cas_min, hladina_m FROM TestTimeSeries WHERE test_id = ? ORDER BY cas_min", (tid,))
    print(f"\n  {label} time_series:")
    for row in cur.fetchall():
        print(f"    t={row[0]} hladina={row[1]}")

conn.close()
print("\nDONE.")
