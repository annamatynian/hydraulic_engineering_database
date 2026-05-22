import sqlite3
DB_PATH = r"D:\hydraulic_engineering_database\db\hydro.db"
con = sqlite3.connect(DB_PATH)
cur = con.cursor()

print("=== All Documents ===")
cur.execute("SELECT doc_id, source_filename, nazev_akce FROM Documents")
for r in cur.fetchall():
    print(f"  {r[0]} | {r[1]} | {r[2][:50]}")

print("\n=== ExtractionHistory (last 20) ===")
cur.execute("PRAGMA table_info(ExtractionHistory)")
cols = [r[1] for r in cur.fetchall()]
print(f"Columns: {cols}")
cur.execute(f"SELECT * FROM ExtractionHistory ORDER BY rowid DESC LIMIT 20")
for r in cur.fetchall():
    print(f"  {r}")

con.close()
