import sqlite3, os
DB_PATH = os.path.join(os.path.dirname(__file__), "db", "hydro.db")
conn = sqlite3.connect(DB_PATH)
cur = conn.cursor()
cur.execute("PRAGMA table_info(Boreholes)")
print("Boreholes ALL columns:")
for c in cur.fetchall():
    print(f"  {c[0]:2} {c[1]}")
conn.close()
