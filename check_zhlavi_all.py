import sqlite3
conn = sqlite3.connect(r"D:\hydraulic_engineering_database\db\hydro.db")
rows = conn.execute("""
    SELECT b.well_id, b.doc_id, b.zhlavi_typ, b.zhlavi_material, d.source_filename
    FROM Boreholes b
    LEFT JOIN Documents d ON b.doc_id = d.doc_id
    ORDER BY b.doc_id, b.well_id
""").fetchall()
for r in rows:
    print(r)
conn.close()
