import sqlite3
DB = r"D:\hydraulic_engineering_database\db\hydro.db"
con = sqlite3.connect(DB)
cur = con.cursor()

cur.execute("""
    UPDATE Documents 
    SET source_filename = 'doc4.pdf'
    WHERE source_filename = 'doc4.json'
""")
print(f"Обновлено строк: {cur.rowcount}")
con.commit()

# Проверка
cur.execute("SELECT doc_id, source_filename FROM Documents WHERE source_filename LIKE '%Prost%'")
print(cur.fetchall())
con.close()
