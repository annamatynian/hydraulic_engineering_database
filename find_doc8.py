import zipfile

pdf_path = r"D:\hydraulic_engineering_database\data\raw\doc8.pdf"
import os

# Find where doc8.pdf actually is
for root, dirs, files in os.walk(r"D:\hydraulic_engineering_database\data"):
    dirs[:] = [d for d in dirs if d not in {'.venv', '__pycache__'}]
    for f in files:
        if 'doc8' in f.lower() or 'vyškov' in f.lower() or 'vyskov' in f.lower():
            print(os.path.join(root, f))
