import sqlite3

db_path = r"D:\hydraulic_engineering_database\db\hydro.db"
conn = sqlite3.connect(db_path)
cur = conn.cursor()

doc_id = "3e838c1d8920"

cur.execute("SELECT well_id, hloubka_vrtu_m, narazena_hladina_m, ustaljena_hladina_m FROM Boreholes WHERE doc_id=?", (doc_id,))
wells = cur.fetchall()
print(f"=== Boreholes for doc_14 ({len(wells)} скважин) ===")
for w in wells:
    print(f"  {w}")

cur.execute("SELECT COUNT(*) FROM GeologicalProfile WHERE well_id IN (SELECT well_id FROM Boreholes WHERE doc_id=?)", (doc_id,))
print(f"\nGeologicalProfile layers: {cur.fetchone()[0]}")

cur.execute("SELECT COUNT(*) FROM Yields WHERE well_id IN (SELECT well_id FROM Boreholes WHERE doc_id=?)", (doc_id,))
print(f"Yields records: {cur.fetchone()[0]}")

conn.close()
