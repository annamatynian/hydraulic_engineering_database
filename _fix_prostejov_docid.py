import sqlite3

db = sqlite3.connect(r"D:\hydraulic_engineering_database\db\hydro.db")

# doc4.pdf = Prostějov, doc_id = 79776cf03c2f
# well_ids без doc_id принадлежат именно ему (V-1..V-9, V-221..V-224)
result = db.execute(
    """
    UPDATE ExtractionQuotes
    SET doc_id = '79776cf03c2f'
    WHERE doc_id IS NULL
    """
)
db.commit()
print(f"Обновлено записей: {result.rowcount}")

# Проверка
remaining = db.execute(
    "SELECT COUNT(*) FROM ExtractionQuotes WHERE doc_id IS NULL"
).fetchone()[0]
print(f"Осталось без doc_id: {remaining}")

db.close()
