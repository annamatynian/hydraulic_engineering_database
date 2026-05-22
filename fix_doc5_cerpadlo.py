import sqlite3

db_path = r"D:\hydraulic_engineering_database\db\hydro.db"
conn = sqlite3.connect(db_path)
cur = conn.cursor()

# Проверяем текущие значения
cur.execute("SELECT well_id, doporucena_hloubka_cerpadla_m FROM Boreholes WHERE well_id IN ('HV-01', 'HV-02')")
print("=== До исправления ===")
for row in cur.fetchall():
    print(f"  {row}")

# Обновляем оба врта
cur.execute("""
    UPDATE Boreholes
    SET doporucena_hloubka_cerpadla_m = 15.0
    WHERE well_id IN ('HV-01', 'HV-02')
""")
conn.commit()

# Пишем в ExtractionHistory
for well_id in ('HV-01', 'HV-02'):
    cur.execute("""
        INSERT INTO ExtractionHistory
            (well_id, table_name, field_name, old_value, new_value, changed_by, model_version, pipeline_version, ts)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
    """, (
        well_id,
        'Boreholes',
        'doporucena_hloubka_cerpadla_m',
        'null',
        '15.0',
        'manual_validation',
        'gemini-2.5-flash',
        'v2'
    ))
conn.commit()

# Проверяем результат
cur.execute("SELECT well_id, doporucena_hloubka_cerpadla_m FROM Boreholes WHERE well_id IN ('HV-01', 'HV-02')")
print("=== После исправления ===")
for row in cur.fetchall():
    print(f"  {row}")

print("\n[OK] ExtractionHistory обновлена для HV-01 и HV-02")
conn.close()
