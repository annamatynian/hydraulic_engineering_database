import sqlite3

db_path = r"D:\hydraulic_engineering_database\db\hydro.db"
conn = sqlite3.connect(db_path)
cur = conn.cursor()

# Tables
cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
tables = [r[0] for r in cur.fetchall()]
print("Tables:", tables)

# Show all columns for each table
for tbl in tables:
    cur.execute(f"PRAGMA table_info({tbl})")
    cols = [c[1] for c in cur.fetchall()]
    print(f"\n{tbl}: {cols}")

# Search for Zlin across likely columns
print("\n--- Searching for Zlin ---")
for tbl in tables:
    cur.execute(f"PRAGMA table_info({tbl})")
    cols = [c[1] for c in cur.fetchall()]
    for col in cols:
        if any(k in col.lower() for k in ("nazev","source","file","name","akce","zprac")):
            try:
                cur.execute(f"SELECT DISTINCT [{col}] FROM [{tbl}] WHERE LOWER([{col}]) LIKE '%zl%'")
                rows = cur.fetchall()
                if rows:
                    print(f"  {tbl}.{col}: {rows}")
            except:
                pass

# Show all unique source files / report names
print("\n--- All source documents in DB ---")
for tbl in tables:
    cur.execute(f"PRAGMA table_info({tbl})")
    cols = [c[1] for c in cur.fetchall()]
    for col in cols:
        if any(k in col.lower() for k in ("source","file","nazev_akce")):
            try:
                cur.execute(f"SELECT DISTINCT [{col}] FROM [{tbl}]")
                rows = cur.fetchall()
                print(f"  {tbl}.{col}: {rows}")
            except:
                pass

conn.close()
