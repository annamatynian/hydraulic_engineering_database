import os

root = r"D:\hydraulic_engineering_database"
skip = {'.venv', '__pycache__', '.pytest_cache', '.git'}

for dirpath, dirnames, filenames in os.walk(root):
    dirnames[:] = [d for d in dirnames if d not in skip]
    for fname in filenames:
        if not fname.endswith('.py'):
            continue
        path = os.path.join(dirpath, fname)
        with open(path, encoding='utf-8', errors='ignore') as f:
            for i, line in enumerate(f, 1):
                if 'Boreholes_old' in line:
                    print(f"{path}:{i}: {line.rstrip()}")
