import sqlite3
db_path = r"D:\hydraulic_engineering_database\db\hydro.db"
conn = sqlite3.connect(db_path)
cur = conn.cursor()

cur.execute("SELECT doc_id, source_filename FROM Documents WHERE source_filename LIKE '%doc12%'")
docs = cur.fetchall()
print("Documents:", docs)

if docs:
    doc_id = docs[0][0]
    cur.execute("""
        UPDATE Boreholes SET vystroj_dimenze_mm = '156 mm'
        WHERE doc_id = ? AND well_id IN ('J-1', 'J-2')
    """, (doc_id,))
    print(f"Updated: {cur.rowcount} rows")
    cur.execute("SELECT well_id, vystroj_dimenze_mm FROM Boreholes WHERE doc_id = ?", (doc_id,))
    print("Result:", cur.fetchall())

conn.commit()
conn.close()
