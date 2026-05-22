import sqlite3

db_path = r"D:\hydraulic_engineering_database\db\hydro.db"

TO_DELETE = [
    'a83285423051',  # doc2.pdf — Nymburk duplicate (0 boreholes)
    '56db14a3fd2e',  # doc3.pdf — ODSZ duplicate (0 boreholes)
]

conn = sqlite3.connect(db_path)
cur = conn.cursor()

print("=== DELETING doc2.pdf and doc3.pdf ===")

for doc_id in TO_DELETE:
    cur.execute("SELECT well_id FROM Boreholes WHERE doc_id=?", (doc_id,))
    well_ids = [r[0] for r in cur.fetchall()]
    print(f"  doc_id={doc_id}: well_ids={well_ids}")

    for well_id in well_ids:
        for tbl in ['TestTimeSeries', 'PumpTests', 'Yields', 'BoreholeWaterLevels', 'GeologicalProfile', 'ExtractionHistory']:
            try:
                cur.execute(f"DELETE FROM {tbl} WHERE well_id=?", (well_id,))
            except Exception as e:
                pass  # table may not have well_id FK — skip

    cur.execute("DELETE FROM Boreholes WHERE doc_id=?", (doc_id,))
    print(f"  Deleted {cur.rowcount} boreholes for doc_id={doc_id}")

    cur.execute("DELETE FROM Documents WHERE doc_id=?", (doc_id,))
    print(f"  Deleted {cur.rowcount} document row for doc_id={doc_id}")

conn.commit()

print("\n=== Remaining Documents ===")
cur.execute("SELECT doc_id, source_filename FROM Documents ORDER BY ingestion_ts")
for row in cur.fetchall():
    cur.execute("SELECT COUNT(*) FROM Boreholes WHERE doc_id=?", (row[0],))
    bcount = cur.fetchone()[0]
    print(f"  {row[0]} | {row[1]} | boreholes={bcount}")

conn.close()
print("\nDone.")
