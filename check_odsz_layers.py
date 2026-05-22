import sqlite3
conn = sqlite3.connect(r"D:\hydraulic_engineering_database\db\hydro.db")
cur = conn.cursor()

# Сколько doc_id связано со скважиной J1?
cur.execute("SELECT well_id, doc_id FROM Boreholes WHERE well_id IN ('J1','J2','J3','J4')")
for r in cur.fetchall():
    print(r)

print()

# Сколько слоёв у J1?
cur.execute("SELECT COUNT(*) FROM GeologicalProfile WHERE well_id='J1'")
print("J1 layers:", cur.fetchone()[0])

# Показать все слои J1
cur.execute("SELECT hloubka_od_m, hloubka_do_m, popis FROM GeologicalProfile WHERE well_id='J1' ORDER BY hloubka_od_m")
for r in cur.fetchall():
    print(r)

print()
# Все документы в БД
cur.execute("SELECT doc_id, source_filename, nazev_akce FROM Documents")
for r in cur.fetchall():
    print(r)

conn.close()
