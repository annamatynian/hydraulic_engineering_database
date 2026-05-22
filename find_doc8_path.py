import os

for root, dirs, files in os.walk(r"D:\hydraulic_engineering_database"):
    dirs[:] = [d for d in dirs if d not in {'.venv', '__pycache__', '.git', '.pytest_cache'}]
    for f in files:
        if 'doc8' in f.lower() or ('vyškov' in f.lower()) or ('vyskov' in f.lower()):
            print(os.path.join(root, f))
