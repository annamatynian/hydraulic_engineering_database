import os, re

root = r"D:\hydraulic_engineering_database\src"
for fname in os.listdir(root):
    if not fname.endswith('.py'):
        continue
    path = os.path.join(root, fname)
    with open(path, encoding='utf-8') as f:
        for i, line in enumerate(f, 1):
            if 'Boreholes_old' in line or 'boreholes_old' in line.lower():
                print(f"{fname}:{i}: {line.rstrip()}")
