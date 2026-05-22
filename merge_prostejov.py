"""
Слияние двух версий парсинга Простейов:
- Основа: Rešerše geologie Prostějov 09.2023.json (структура, слои, material_typ, typ_studny)
- popis слоёв: из doc4.json (с диакритикой) по совпадению hloubka_od_m/hloubka_do_m
- hloubka_vrtu_m=8.0 для V-221..V-224 от инженера
Результат → перезаписывает doc4.json и БД.
"""
import json
import sys
import sqlite3

sys.path.insert(0, r"D:\hydraulic_engineering_database")

RE_JSON  = r"D:\hydraulic_engineering_database\data\processed\Rešerše geologie Prostějov 09.2023.json"
D4_JSON  = r"D:\hydraulic_engineering_database\data\processed\doc4.json"
DB_PATH  = r"D:\hydraulic_engineering_database\db\hydro.db"

HLOUBKY_ENGINEER = {
    "V-221": 8.0, "V-222": 8.0, "V-223": 8.0, "V-224": 8.0,
}

# ── 1. Загружаем оба JSON ────────────────────────────────────────────────────
with open(RE_JSON, encoding="utf-8") as f:
    re_data = json.load(f)

with open(D4_JSON, encoding="utf-8") as f:
    d4_data = json.load(f)

# Индекс doc4 по well_id → словарь слоёв по (od, do)
d4_wells = {w["well_id"]: w for w in d4_data["wells"]}
d4_layers_idx = {}
for wid, w in d4_wells.items():
    d4_layers_idx[wid] = {
        (l["hloubka_od_m"], l["hloubka_do_m"]): l["popis"]
        for l in w.get("geological_profile", [])
    }

# ── 2. Строим merged JSON на основе Rešerše ──────────────────────────────────
merged = {"document": re_data["document"], "wells": []}

for well in re_data["wells"]:
    wid = well["well_id"]
    w = dict(well)

    # hloubka от инженера для V-221..V-224
    if wid in HLOUBKY_ENGINEER:
        w["hloubka_vrtu_m"] = HLOUBKY_ENGINEER[wid]
        w["hloubka_vrtu_m_quote"] = "ARCHIVNÍ DATA.docx (ruční přepis z archivních profilů 1984/1988)"

    # popis с диакритикой где возможно
    new_profile = []
    for layer in w.get("geological_profile", []):
        key = (layer["hloubka_od_m"], layer["hloubka_do_m"])
        d4_popis = d4_layers_idx.get(wid, {}).get(key)
        new_layer = dict(layer)
        if d4_popis:
            new_layer["popis"] = d4_popis
            new_layer["popis_source"] = "doc4_engineer"
        else:
            new_layer["popis_source"] = "ocr_pdf"
        new_profile.append(new_layer)
    w["geological_profile"] = new_profile

    merged["wells"].append(w)

# ── 3. Отчёт по слияниям ─────────────────────────────────────────────────────
print("═══ ОТЧЁТ СЛИЯНИЯ ═══")
for w in merged["wells"]:
    wid = w["well_id"]
    layers = w["geological_profile"]
    if not layers:
        print(f"  {wid}: нет слоёв")
        continue
    eng = sum(1 for l in layers if l.get("popis_source") == "doc4_engineer")
    ocr = sum(1 for l in layers if l.get("popis_source") == "ocr_pdf")
    print(f"  {wid}: {len(layers)} слоёв | диакритика={eng} | OCR={ocr} | hloubka={w['hloubka_vrtu_m']}")

# ── 4. Сохраняем merged в doc4.json ─────────────────────────────────────────
with open(D4_JSON, "w", encoding="utf-8") as f:
    json.dump(merged, f, ensure_ascii=False, indent=2)
print(f"\n[OK] doc4.json перезаписан")

# ── 5. Удаляем старую запись из БД ──────────────────────────────────────────
con = sqlite3.connect(DB_PATH)
cur = con.cursor()
cur.execute("SELECT doc_id FROM Documents WHERE source_filename LIKE '%doc4%' OR source_filename LIKE '%Prost%'")
rows = cur.fetchall()
for (doc_id,) in rows:
    print(f"[CLEANUP] Удаляем doc_id={doc_id}")
    cur.execute("DELETE FROM GeologicalProfile WHERE well_id IN (SELECT well_id FROM Boreholes WHERE doc_id=?)", (doc_id,))
    cur.execute("DELETE FROM BoreholeWaterLevels WHERE well_id IN (SELECT well_id FROM Boreholes WHERE doc_id=?)", (doc_id,))
    cur.execute("DELETE FROM Yields WHERE well_id IN (SELECT well_id FROM Boreholes WHERE doc_id=?)", (doc_id,))
    cur.execute("DELETE FROM Boreholes WHERE doc_id=?", (doc_id,))
    cur.execute("DELETE FROM Documents WHERE doc_id=?", (doc_id,))
con.commit()
con.close()

# ── 6. Записываем в БД через пайплайн ───────────────────────────────────────
from src.validate import validate_extracted
from src.db_write import write_to_db

validated = validate_extracted(merged, source_filename="doc4.pdf")
if validated is None:
    print("[ERROR] validate_extracted вернул None")
    sys.exit(1)

print(f"[OK] Validated: {len(validated.wells)} wells")

stats = write_to_db(validated, db_path=DB_PATH)
print(f"[RESULT] {stats}")
if stats.errors:
    for e in stats.errors:
        print(f"  ERROR: {e}")
else:
    print("[OK] Простейов успешно записан в БД (merged версия)")
