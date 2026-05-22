"""
Исправление: vystroj_dimenze_mm = '156 mm' для J1-J4 (ODSZ документ).
Источник: Tabulka č.1, стр.8 оригинала — Ø vrtu 156 mm для всех 4 сонд.
"""
import sqlite3

DB_PATH = r"D:\hydraulic_engineering_database\db\hydro.db"
conn = sqlite3.connect(DB_PATH)
cur = conn.cursor()

# Найти doc_id
cur.execute("SELECT doc_id, source_filename FROM Documents WHERE source_filename LIKE '%ODSZ%'")
docs = cur.fetchall()
print("Documents:", docs)
if not docs:
    print("ERROR: документ не найден")
    conn.close()
    exit(1)
doc_id = docs[0][0]

# Проверить текущее состояние
cur.execute("SELECT well_id, vystroj_dimenze_mm FROM Boreholes WHERE doc_id = ? ORDER BY well_id", (doc_id,))
print("Before:", cur.fetchall())

# Обновить все 4 скважины
cur.execute("""
    UPDATE Boreholes SET vystroj_dimenze_mm = '156 mm'
    WHERE doc_id = ? AND well_id IN ('J1', 'J2', 'J3', 'J4')
""", (doc_id,))
print(f"Updated rows: {cur.rowcount}")

conn.commit()

# Верификация
cur.execute("SELECT well_id, vystroj_dimenze_mm FROM Boreholes WHERE doc_id = ? ORDER BY well_id", (doc_id,))
print("After:", cur.fetchall())

conn.close()
print("DONE.")
