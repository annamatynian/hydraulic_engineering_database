import sqlite3

db_path = r"D:\hydraulic_engineering_database\db\hydro.db"
conn = sqlite3.connect(db_path)
cur = conn.cursor()

# Найдём doc_id для doc13
cur.execute("SELECT doc_id, source_filename FROM Documents WHERE source_filename LIKE '%doc13%'")
rows = cur.fetchall()
print("Documents:", rows)

if not rows:
    print("ERROR: doc13 not found in Documents table")
    conn.close()
    exit(1)

doc_id = rows[0][0]
print(f"doc_id = {doc_id}")

# Fix 1: typ_zpravy в Documents
cur.execute("""
    UPDATE Documents
    SET typ_zpravy = ?
    WHERE doc_id = ?
""", ("Záverečná správa hydrogeologického prieskumu", doc_id))
print(f"Documents.typ_zpravy updated: {cur.rowcount} row(s)")

# Найдём well_id для врт этого документа
cur.execute("SELECT well_id FROM Boreholes WHERE doc_id = ?", (doc_id,))
wells = cur.fetchall()
print("Boreholes:", wells)

for (well_id,) in wells:
    # Fix 2: doporucena_hloubka_cerpadla_m
    cur.execute("""
        UPDATE Boreholes
        SET doporucena_hloubka_cerpadla_m = 15.0
        WHERE well_id = ?
    """, (well_id,))
    print(f"{well_id} Boreholes.cerpadla updated: {cur.rowcount} row(s)")

    # Fix 3: vydatnost_prumerna_m3_den
    cur.execute("""
        UPDATE Yields
        SET vydatnost_prumerna_m3_den = NULL
        WHERE well_id = ?
    """, (well_id,))
    print(f"{well_id} Yields.m3_den updated: {cur.rowcount} row(s)")

conn.commit()
conn.close()
print("\nDB updated OK")
