"""
Проверяет что классификации в WaterAnalysisSamples соответствуют
числовым значениям и порогам из WATER_RISK_THRESHOLDS.

Запуск: python check_water_classifications.py
"""
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from src.models import WATER_RISK_THRESHOLDS, WaterAnalysisSampleModel

DB = Path(__file__).parent / "db" / "hydro.db"

def classify(value, param):
    if value is None:
        return None
    return WaterAnalysisSampleModel.classify_rizika(value, param)

CHECKS = [
    # (db_column_value, param_key, db_column_klasifikace, label)
    ("Ca_mg_l",             "Ca",           "Ca_klasifikace_rizika",    "Ca"),
    ("Fe_mg_l",             "Fe",           "Fe_klasifikace_rizika",    "Fe"),
    ("Mn_mg_l",             "Mn",           "Mn_klasifikace_rizika",    "Mn"),
    ("konduktivita_ms_m",   "konduktivita", "konduktivita_klasifikace", "Konduktivita"),
    ("koliformni_ktj_100ml","koliformni",   "koliformni_klasifikace",   "Koliformni"),
    ("ecoli_ktj_100ml",     "ecoli",        "ecoli_klasifikace",        "E.coli"),
]

conn = sqlite3.connect(DB)
conn.row_factory = sqlite3.Row
cur = conn.cursor()

cur.execute("""
    SELECT s.sample_id, s.sample_ref, s.nazev_vzorku,
           p.cislo_protokolu, p.laborator,
           s.Ca_mg_l, s.Ca_klasifikace_rizika,
           s.Fe_mg_l, s.Fe_klasifikace_rizika,
           s.Mn_mg_l, s.Mn_klasifikace_rizika,
           s.konduktivita_ms_m, s.konduktivita_klasifikace,
           s.koliformni_ktj_100ml, s.koliformni_klasifikace,
           s.ecoli_ktj_100ml, s.ecoli_klasifikace,
           s.tvrdost_mmol_l, s.tvrdost_dH, s.klasifikace_tvrdosti
    FROM WaterAnalysisSamples s
    JOIN WaterAnalysisProtocols p ON s.protocol_id = p.protocol_id
    ORDER BY p.cislo_protokolu, s.sample_ref
""")

rows = cur.fetchall()
conn.close()

if not rows:
    print("WaterAnalysisSamples пуста — данные ещё не записаны в БД.")
    sys.exit(0)

errors = []
ok_count = 0

print(f"\nПроверка {len(rows)} образцов...\n")

for row in rows:
    sample_id    = row["sample_id"]
    ref          = row["sample_ref"] or row["nazev_vzorku"] or f"id={sample_id}"
    proto        = row["cislo_protokolu"] or "?"
    label_prefix = f"[{proto} / {ref}]"

    # 1. Проверка числовых классификаций
    for val_col, param_key, klas_col, label in CHECKS:
        val_in_db     = row[val_col]
        klas_in_db    = row[klas_col]
        klas_expected = classify(val_in_db, param_key)

        if klas_expected is None and klas_in_db is None:
            continue  # оба None — OK
        if klas_expected != klas_in_db:
            errors.append(
                f"  {label_prefix} {label}: "
                f"значение={val_in_db}, "
                f"в БД={klas_in_db!r}, "
                f"ожидается={klas_expected!r}"
            )
        else:
            ok_count += 1

    # 2. Проверка tvrdost_dH = mmol * 5.6
    mmol  = row["tvrdost_mmol_l"]
    dH_db = row["tvrdost_dH"]
    if mmol is not None:
        dH_expected = round(mmol * 5.6, 2)
        if dH_db is None or abs(dH_db - dH_expected) > 0.05:
            errors.append(
                f"  {label_prefix} tvrdost_dH: "
                f"mmol={mmol}, в БД={dH_db}, ожидается={dH_expected}"
            )
        else:
            ok_count += 1

    # 3. Проверка klasifikace_tvrdosti
    dH_for_check = round(mmol * 5.6, 2) if mmol is not None else dH_db
    klas_tv_db   = row["klasifikace_tvrdosti"]
    if dH_for_check is not None:
        klas_tv_exp = WaterAnalysisSampleModel.classify_tvrdost(dH_for_check)
        if klas_tv_db != klas_tv_exp:
            errors.append(
                f"  {label_prefix} klasifikace_tvrdosti: "
                f"dH={dH_for_check}, в БД={klas_tv_db!r}, ожидается={klas_tv_exp!r}"
            )
        else:
            ok_count += 1

# ── Итог ──────────────────────────────────────────────────────────────────────
total_checks = ok_count + len(errors)
print(f"Всего проверок : {total_checks}")
print(f"Корректно      : {ok_count}")
print(f"Ошибок         : {len(errors)}")

if errors:
    print("\n❌ ОШИБКИ (классификация в БД не соответствует числовым значениям):")
    for e in errors:
        print(e)
    sys.exit(1)
else:
    print("\n✅ Все классификации в БД корректны.")
