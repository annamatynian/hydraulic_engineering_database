import json
from src.validate import validate_extracted, print_validation_report

path = r"data/processed/závěrečná zpráva včetně rozboru a vydatnosti.json"
with open(path, encoding="utf-8") as f:
    data = json.load(f)

result = validate_extracted(data, source_filename=path)
print_validation_report(result)