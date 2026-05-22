"""
Check what file_hash the existing w_doc9 has vs the project file,
and render first page of each w_doc to identify document types.
"""
import sqlite3, hashlib, os

db_path = r"D:\hydraulic_engineering_database\db\hydro.db"
conn = sqlite3.connect(db_path)
cur = conn.cursor()

# Hash of the known Zlin doc
cur.execute("SELECT file_hash, source_filename FROM Documents WHERE nazev_akce LIKE '%Zlín%'")
print("Zlin in DB:", cur.fetchall())

conn.close()

# Now hash each w_doc from project folder
project_dir = r"D:\hydraulic_engineering_database"
# The w_docs are in project knowledge (mnt), but let's check if they're also here
import glob
wdocs = glob.glob(r"D:\hydraulic_engineering_database\**\w_doc*.pdf", recursive=True) + \
        glob.glob(r"D:\hydraulic_engineering_database\**\w_doc*.PDF", recursive=True)
print("\nw_docs found in project dir:", wdocs)
