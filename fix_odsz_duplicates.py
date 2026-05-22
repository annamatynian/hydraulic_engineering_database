"""Удаляет дублированные слои GeologicalProfile для скважин J1-J4."""
import sqlite3

conn = sqlite3.connect(r"D:\hydraulic_engineering_database\db\hydro.db")
cur = conn.cursor()

for well_id in ('J1', 'J2', 'J3', 'J4'):
    # Получаем уникальные слои (по rowid минимальному)
    cur.execute("""
        DELETE FROM GeologicalProfile
        WHERE well_id = ?
          AND rowid NOT IN (
            SELECT MIN(rowid)
            FROM GeologicalProfile
            WHERE well_id = ?
            GROUP BY hloubka_od_m, hloubka_do_m, popis
          )
    """, (well_id, well_id))
    print(f"{well_id}: удалено {cur.rowcount} дублей")

conn.commit()

# Проверка
for well_id in ('J1', 'J2', 'J3', 'J4'):
    cur.execute("SELECT COUNT(*) FROM GeologicalProfile WHERE well_id=?", (well_id,))
    print(f"{well_id}: слоёв после = {cur.fetchone()[0]}")

conn.close()
