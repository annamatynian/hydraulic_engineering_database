import json

path = r"D:\hydraulic_engineering_database\data\processed\doc13.json"

with open(path, "r", encoding="utf-8") as f:
    data = json.load(f)

# Fix 1: typ_zpravy
data["document"]["typ_zpravy"] = "Záverečná správa hydrogeologického prieskumu"

# Fix 2+3: oba vrty
for well in data["wells"]:
    well["doporucena_hloubka_cerpadla_m"] = 15.0
    well["yields"]["vydatnost_prumerna_m3_den"] = None
    well["yields"]["vydatnost_prumerna_m3_den_quote"] = None

with open(path, "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=2)

print("JSON updated OK")
print(f"typ_zpravy: {data['document']['typ_zpravy']}")
for well in data["wells"]:
    print(f"{well['well_id']}: cerpadlo={well['doporucena_hloubka_cerpadla_m']}, m3_den={well['yields']['vydatnost_prumerna_m3_den']}")
