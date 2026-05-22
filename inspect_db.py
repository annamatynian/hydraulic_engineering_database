import sqlite3
DB_PATH = r"D:\hydraulic_engineering_database\db\hydro.db"
con = sqlite3.connect(DB_PATH)
cur = con.cursor()

print("=== Documents ===")
cur.execute("PRAGMA table_info(Documents)")
for r in cur.fetchall(): print(r)

print("\n=== Boreholes ===")
cur.execute("PRAGMA table_info(Boreholes)")
for r in cur.fetchall(): print(r)

print("\n=== GeologicalProfile ===")
cur.execute("PRAGMA table_info(GeologicalProfile)")
for r in cur.fetchall(): print(r)

print("\n=== Documents sample ===")
cur.execute("SELECT * FROM Documents LIMIT 5")
for r in cur.fetchall(): print(r)

print("\n=== Boreholes doc4 sample ===")
cur.execute("SELECT * FROM Boreholes LIMIT 3")
for r in cur.fetchall(): print(r)

con.close()
