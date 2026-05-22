import json
import os

search_dirs = [
    r"D:\hydraulic_engineering_database\data\processed",
]

found = []
for d in search_dirs:
    for root, dirs, files in os.walk(d):
        for f in files:
            if f.endswith(".json"):
                path = os.path.join(root, f)
                try:
                    text = open(path, encoding="utf-8").read()
                    if "hlave" in text.lower() or "Zhlave" in text or "zhlave" in text or "\u017dhlav" in text:
                        # Find context
                        import re
                        for m in re.finditer(r'.{0,30}[Zz\u017d]hlav.{0,30}', text):
                            found.append((path, m.group()))
                except Exception as e:
                    print(f"ERR {path}: {e}")

for path, ctx in found:
    print(f"{os.path.relpath(path, r'D:\hydraulic_engineering_database')}: {repr(ctx)}")
