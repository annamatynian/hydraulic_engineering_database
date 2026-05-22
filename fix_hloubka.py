import sqlite3

db_path = r"D:\hydraulic_engineering_database\db\hydro.db"
conn = sqlite3.connect(db_path)
cur = conn.cursor()

# Найти запись
cur.execute("SELECT id, nazev_dokumentu, hloubka_vrtu_m FROM wells WHERE nazev_dokumentu LIKE '%záv%' OR nazev_dokumentu LIKE '%vydatnost%' OR nazev_dokumentu LIKE '%zpráva%'")
rows = cur.fetchall()
print("Найденные записи:")
for r in rows:
    print(r)

# Также поищем по значению
cur.execute("SELECT id, nazev_dokumentu, hloubka_vrtu_m FROM wells WHERE hloubka_vrtu_m = 88.5")
rows2 = cur.fetchall()
print("\nЗаписи с hloubka_vrtu_m = 88.5:")
for r in rows2:
    print(r)

conn.close()
