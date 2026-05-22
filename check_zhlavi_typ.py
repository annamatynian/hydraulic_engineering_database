import sqlite3
conn = sqlite3.connect(r"D:\hydraulic_engineering_database\db\hydro.db")
rows = conn.execute("SELECT well_id, zhlavi_typ FROM Boreholes ORDER BY well_id").fetchall()
for r in rows:
    print(r)
conn.close()
