import sqlite3

db_path = r"D:\hydraulic_engineering_database\db\hydro.db"
conn = sqlite3.connect(db_path)
conn.row_factory = sqlite3.Row
cur = conn.cursor()

# List all tables
cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
tables = [r[0] for r in cur.fetchall()]
print("Tables:", tables)

# Check Documents table
print("\n=== All Documents ===")
cur.execute("SELECT * FROM Documents ORDER BY doc_id")
docs = cur.fetchall()
for d in docs:
    print(dict(d))

# Check Boreholes per document
print("\n=== Boreholes per Document ===")
cur.execute("""
    SELECT doc_id, COUNT(*) as borehole_count 
    FROM Boreholes 
    GROUP BY doc_id 
    ORDER BY doc_id
""")
for row in cur.fetchall():
    print(dict(row))

conn.close()
