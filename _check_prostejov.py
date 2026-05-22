import sqlite3
from pathlib import Path

db = sqlite3.connect(r"D:\hydraulic_engineering_database\db\hydro.db")
db.row_factory = sqlite3.Row

print("=== Все документы в Documents ===")
for row in db.execute("SELECT doc_id, source_filename, nazev_akce FROM Documents ORDER BY source_filename"):
    print(f"  {row['doc_id']} | {row['source_filename']} | {row['nazev_akce']}")

print("\n=== Prostějov в ExtractionQuotes (doc_id=NULL) ===")
well_ids = [r[0] for r in db.execute(
    "SELECT DISTINCT well_id FROM ExtractionQuotes WHERE doc_id IS NULL"
).fetchall()]
print(f"  well_ids без doc_id: {well_ids}")
db.close()
