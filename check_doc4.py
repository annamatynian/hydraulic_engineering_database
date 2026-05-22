import sqlite3

db_path = r"D:\hydraulic_engineering_database\db\hydro.db"
conn = sqlite3.connect(db_path)
conn.row_factory = sqlite3.Row
cur = conn.cursor()

doc_id = '79776cf03c2f'

print("=== Document ===")
cur.execute("SELECT * FROM Documents WHERE doc_id=?", (doc_id,))
print(dict(cur.fetchone()))

print("\n=== Boreholes (13) ===")
cur.execute("SELECT * FROM Boreholes WHERE doc_id=?", (doc_id,))
for row in cur.fetchall():
    print(dict(row))

conn.close()
