import json

with open(r"D:\hydraulic_engineering_database\data\processed\doc4.json", encoding="utf-8") as f:
    d4 = {w["well_id"]: w for w in json.load(f)["wells"]}

with open(r"D:\hydraulic_engineering_database\data\processed\Rešerše geologie Prostějov 09.2023.json", encoding="utf-8") as f:
    re = {w["well_id"]: w for w in json.load(f)["wells"]}

print("═══ 1. material_typ ═══")
for wid in ["V-1", "V-2", "V-3"]:
    d4_layers = d4[wid]["geological_profile"]
    re_layers = re[wid]["geological_profile"]
    d4_has = any("material_typ" in l for l in d4_layers)
    re_has = any("material_typ" in l for l in re_layers)
    print(f"  {wid}: doc4={d4_has}, Rešerše={re_has}")
    if re_has:
        print(f"    Rešerše material_typy: {[l.get('material_typ') for l in re_layers]}")

print("\n═══ 2. Количество слоёв V-2 ═══")
print(f"  doc4:    {len(d4['V-2']['geological_profile'])} слоёв")
for l in d4["V-2"]["geological_profile"]:
    print(f"    {l['hloubka_od_m']}→{l['hloubka_do_m']}: {l['popis'][:50]}")
print(f"  Rešerše: {len(re['V-2']['geological_profile'])} слоёв")
for l in re["V-2"]["geological_profile"]:
    print(f"    {l['hloubka_od_m']}→{l['hloubka_do_m']}: {l['popis'][:50]}")

print("\n═══ 3. Количество слоёв V-5 ═══")
print(f"  doc4:    {len(d4['V-5']['geological_profile'])} слоёв")
for l in d4["V-5"]["geological_profile"]:
    print(f"    {l['hloubka_od_m']}→{l['hloubka_do_m']}: {l['popis'][:50]}")
print(f"  Rešerše: {len(re['V-5']['geological_profile'])} слоёв")
for l in re["V-5"]["geological_profile"]:
    print(f"    {l['hloubka_od_m']}→{l['hloubka_do_m']}: {l['popis'][:50]}")

print("\n═══ 4. hloubka_vrtu_m V-221..V-224 ═══")
for wid in ["V-221", "V-222", "V-223", "V-224"]:
    print(f"  {wid}: doc4={d4[wid]['hloubka_vrtu_m']}, Rešerše={re[wid]['hloubka_vrtu_m']}")

print("\n═══ 5. typ_studny ═══")
for wid in ["V-1", "V-221"]:
    print(f"  {wid}: doc4={d4[wid]['typ_studny']}, Rešerše={re[wid]['typ_studny']}")

print("\n═══ 6. Диакритика — пример popis V-1 слой 1 ═══")
print(f"  doc4:    {d4['V-1']['geological_profile'][0]['popis']}")
print(f"  Rešerše: {re['V-1']['geological_profile'][0]['popis']}")
