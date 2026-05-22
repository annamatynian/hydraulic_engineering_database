"""
Patch doc4.json + записать doc4 в БД напрямую через db_write.py.

Стратегия: читаем патченный doc4.json, конвертируем в ValidatedDoc,
вызываем write_to_db() — используем тот же путь что и пайплайн.
Это гарантирует 100% совместимость со схемой БД.
"""
import json
import sys
import os

# Добавляем корень проекта в путь
sys.path.insert(0, r"D:\hydraulic_engineering_database")

JSON_PATH = r"D:\hydraulic_engineering_database\data\processed\doc4.json"
DB_PATH   = r"D:\hydraulic_engineering_database\db\hydro.db"
SOURCE    = "ARCHIVNÍ_DATA.docx (ruční přepis z archivních profilů 1984/1988)"

# ── 1. ДАННЫЕ ОТ ИНЖЕНЕРА ────────────────────────────────────────────────────

HLOUBKY = {
    "V-1": 10.0, "V-2": 6.0, "V-3": 10.0, "V-4": 6.0, "V-5": 10.0,
    "V-6":  6.0, "V-7": 10.0, "V-8":  6.0, "V-9": 10.0,
    "V-221": 8.0, "V-222": 8.0, "V-223": 8.0, "V-224": 8.0,
}

PROFILY = {
    "V-1": [
        {"hloubka_od_m": 0.0,  "hloubka_do_m": 1.7,  "popis": "Hlína silně písčitá, příměs štěrku do 30 mm (35 %), tuhá."},
        {"hloubka_od_m": 1.7,  "hloubka_do_m": 4.6,  "popis": "Štěrk písčitý, silně zahliněný, hlinitá výplň šedohnědá, tuhá, ulehlý."},
        {"hloubka_od_m": 4.6,  "hloubka_do_m": 5.2,  "popis": "Jílovitá hlína silně písčitá, žlutohnědá, tuhá."},
        {"hloubka_od_m": 5.2,  "hloubka_do_m": 5.9,  "popis": "Jíl písčitý, hnědošedý, tuhý až pevný."},
        {"hloubka_od_m": 5.9,  "hloubka_do_m": 10.0, "popis": "Neogenní jíl, šedý, tuhý až pevný."},
    ],
    "V-2": [
        {"hloubka_od_m": 0.0,  "hloubka_do_m": 0.9,  "popis": "Hlína silně písčitá, světlehnědá s org. příměsí, pevná."},
        {"hloubka_od_m": 0.9,  "hloubka_do_m": 3.2,  "popis": "Štěrk písčitý zahliněný, výplň světlehnědá, tuhá, středně ulehlý."},
        {"hloubka_od_m": 3.2,  "hloubka_do_m": 4.1,  "popis": "Jílovitá hlína písčitá, žlutohnědá, tuhá."},
        {"hloubka_od_m": 4.1,  "hloubka_do_m": 6.0,  "popis": "Neogenní jíl, šedý tuhý až pevný."},
    ],
    "V-3": [
        {"hloubka_od_m": 0.0,  "hloubka_do_m": 0.6,  "popis": "Hlína písčitá, světle hnědá s org. příměsí, tuhá až pevná."},
        {"hloubka_od_m": 0.6,  "hloubka_do_m": 1.1,  "popis": "Hlína silně písčitá, hnědá, příměs štěrku (30 %), středně ulehlé."},
        {"hloubka_od_m": 1.1,  "hloubka_do_m": 1.7,  "popis": "Hlína písčitá, tmavě hnědá, tuhá až pevná."},
        {"hloubka_od_m": 1.7,  "hloubka_do_m": 3.9,  "popis": "Štěrk písčitý silně zajílovaný, jíl. výplň světle šedá, tuhá, ulehlý."},
        {"hloubka_od_m": 3.9,  "hloubka_do_m": 10.0, "popis": "Neogenní jíl šedý, tuhý až pevný."},
    ],
    "V-4": [
        {"hloubka_od_m": 0.0,  "hloubka_do_m": 1.2,  "popis": "Hlína silně písčitá, hnědošedá, tuhá."},
        {"hloubka_od_m": 1.2,  "hloubka_do_m": 4.3,  "popis": "Štěrk silně zahliněný, výplň hlína písčitá tuhá, ulehlý."},
        {"hloubka_od_m": 4.3,  "hloubka_do_m": 5.2,  "popis": "Jílovitá hlína silně písčitá, okrově hnědá, tuhá až pevná."},
        {"hloubka_od_m": 5.2,  "hloubka_do_m": 6.0,  "popis": "Neogenní jíl šedý, tuhý až pevný."},
    ],
    "V-5": [
        {"hloubka_od_m": 0.0,  "hloubka_do_m": 0.8,  "popis": "Hlína písčitá, tmavě hnědá, org. zbytky, tuhá."},
        {"hloubka_od_m": 0.8,  "hloubka_do_m": 4.3,  "popis": "Štěrk písčitý, silně zahliněný, výplň hlína hnědá tuhá, středně ulehlý."},
        {"hloubka_od_m": 4.3,  "hloubka_do_m": 5.1,  "popis": "Jílovitá hlína písčitá, žlutohnědá, tuhá."},
        {"hloubka_od_m": 5.1,  "hloubka_do_m": 5.7,  "popis": "Jíl písčitý, žlutošedý, tuhý až pevný."},
        {"hloubka_od_m": 5.7,  "hloubka_do_m": 10.0, "popis": "Neogenní jíl šedý, tuhý až pevný."},
    ],
    "V-6": [
        {"hloubka_od_m": 0.0,  "hloubka_do_m": 1.1,  "popis": "Hlína písčitá s org. zbytky, tuhá."},
        {"hloubka_od_m": 1.1,  "hloubka_do_m": 3.4,  "popis": "Štěrk písčitý silně zahliněný, výplň hlína šedohnědá tuhá, ulehlý."},
        {"hloubka_od_m": 3.4,  "hloubka_do_m": 4.7,  "popis": "Jílovitá hlína silně písčitá, tuhá až pevná."},
        {"hloubka_od_m": 4.7,  "hloubka_do_m": 6.0,  "popis": "Neogenní jíl šedý, tuhý až pevný."},
    ],
    "V-7": [
        {"hloubka_od_m": 0.0,  "hloubka_do_m": 1.7,  "popis": "Hlína písčitá, tmavě hnědá, tuhá."},
        {"hloubka_od_m": 1.7,  "hloubka_do_m": 4.2,  "popis": "Hlinitopísčitý štěrk tmavě hnědý, středně ulehlý."},
        {"hloubka_od_m": 4.2,  "hloubka_do_m": 4.9,  "popis": "Jílovitá hlína písčitá, žlutohnědá, tuhá až pevná."},
        {"hloubka_od_m": 4.9,  "hloubka_do_m": 10.0, "popis": "Neogenní jíl šedý, tuhý až pevný."},
    ],
    "V-8": [
        {"hloubka_od_m": 0.0,  "hloubka_do_m": 1.7,  "popis": "Hlína silně písčitá, hnědá s org. zbytky, tuhá."},
        {"hloubka_od_m": 1.7,  "hloubka_do_m": 3.8,  "popis": "Štěrk hlinitopísčitý, výplň písčitá hlína tuhá, ulehlý."},
        {"hloubka_od_m": 3.8,  "hloubka_do_m": 5.0,  "popis": "Jílovitá hlína silně písčitá, okrově hnědá, tuhá až pevná."},
        {"hloubka_od_m": 5.0,  "hloubka_do_m": 6.0,  "popis": "Neogenní jíl šedý, tuhý až pevný."},
    ],
    "V-9": [
        {"hloubka_od_m": 0.0,  "hloubka_do_m": 0.7,  "popis": "Hnědá hlína s org. příměsí, tuhá až pevná."},
        {"hloubka_od_m": 0.7,  "hloubka_do_m": 1.6,  "popis": "Hlína silně písčitá světle hnědá, tuhá."},
        {"hloubka_od_m": 1.6,  "hloubka_do_m": 3.8,  "popis": "Štěrk písčitý silně zahliněný, výplň žlutohnědá, ulehlý."},
        {"hloubka_od_m": 3.8,  "hloubka_do_m": 4.7,  "popis": "Hlína písčitá černě hnědá, tuhá až pevná."},
        {"hloubka_od_m": 4.7,  "hloubka_do_m": 10.0, "popis": "Neogenní jíl šedý, tuhý až pevný."},
    ],
    "V-221": [], "V-222": [], "V-223": [], "V-224": [],
}

# ── 2. PATCH JSON ────────────────────────────────────────────────────────────

with open(JSON_PATH, encoding="utf-8") as f:
    data = json.load(f)

for well in data["wells"]:
    wid = well["well_id"]
    if wid in HLOUBKY:
        well["hloubka_vrtu_m"] = HLOUBKY[wid]
        well["hloubka_vrtu_m_quote"] = SOURCE
    if wid in PROFILY and PROFILY[wid]:
        # Сохраняем с правильными ключами — validate.py ждёт hloubka_od_m/hloubka_do_m
        well["geological_profile"] = PROFILY[wid]

with open(JSON_PATH, "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=2)

print(f"[OK] JSON patched: {len(data['wells'])} wells")

# ── 3. ЗАПИСАТЬ В БД через validate + write_to_db ───────────────────────────

from src.validate import validate_extracted
from src.db_write import write_to_db

# Удаляем старую запись doc4 из БД чтобы write_to_db не пропустил как дубликат
import sqlite3 as _sqlite3
_con = _sqlite3.connect(DB_PATH)
_cur = _con.cursor()
_cur.execute("SELECT doc_id, file_hash FROM Documents WHERE source_filename LIKE '%Prost%' OR source_filename = 'doc4.json'")
_rows = _cur.fetchall()
if _rows:
    for _doc_id, _fh in _rows:
        print(f"[CLEANUP] Удаляем doc_id={_doc_id} из БД перед повторной записью")
        _cur.execute("DELETE FROM GeologicalProfile WHERE well_id IN (SELECT well_id FROM Boreholes WHERE doc_id=?)", (_doc_id,))
        _cur.execute("DELETE FROM BoreholeWaterLevels WHERE well_id IN (SELECT well_id FROM Boreholes WHERE doc_id=?)", (_doc_id,))
        _cur.execute("DELETE FROM Yields WHERE well_id IN (SELECT well_id FROM Boreholes WHERE doc_id=?)", (_doc_id,))
        _cur.execute("DELETE FROM Boreholes WHERE doc_id=?", (_doc_id,))
        _cur.execute("DELETE FROM Documents WHERE doc_id=?", (_doc_id,))
    _con.commit()
else:
    print("[INFO] doc4 в БД не найден — чистая запись")
_con.close()

# DEBUG: проверим что реально передаётся в GeologicalLayerModel
from src.models import GeologicalLayerModel
from pydantic import ValidationError
print("\n── DEBUG GeologicalLayerModel ──")
test_well = next((w for w in data["wells"] if w["well_id"] == "V-1"), None)
if test_well:
    for i, layer in enumerate(test_well.get("geological_profile", [])):
        print(f"  layer[{i}] raw: {layer}")
        try:
            m = GeologicalLayerModel(well_id="V-1", **layer)
            print(f"  layer[{i}] OK: od={m.hloubka_od_m} do={m.hloubka_do_m}")
        except Exception as e:
            print(f"  layer[{i}] ERROR: {e}")
print("──────────────────────────────\n")

validated = validate_extracted(data, source_filename="doc4.json")
if validated is None:
    print("[ERROR] validate_extracted вернул None — проверь validate.py")
    sys.exit(1)

print(f"[OK] Validated: {len(validated.wells)} wells")

stats = write_to_db(validated, db_path=DB_PATH)
print(f"[RESULT] {stats}")

if stats.errors:
    print("[ERRORS]:")
    for e in stats.errors:
        print(f"  {e}")
else:
    print("[OK] doc4 успешно записан в БД")
