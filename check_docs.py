import sqlite3
DB = r"D:\hydraulic_engineering_database\db\hydro.db"
con = sqlite3.connect(DB)
cur = con.cursor()
cur.execute("SELECT doc_id, source_filename, nazev_akce FROM Documents")
for r in cur.fetchall():
    print(r)
con.close()
