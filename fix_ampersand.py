import sqlite3

conn = sqlite3.connect("db/hydro.db")
rows = conn.execute("SELECT popis FROM GeologicalProfile WHERE popis LIKE '%&%'").fetchall()
print(f"Строк с '&': {len(rows)}")
for r in rows:
    print(r[0])
conn.close()
