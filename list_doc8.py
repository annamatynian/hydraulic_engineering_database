import zipfile, sys

pdf_path = r"D:\hydraulic_engineering_database\data\raw\doc8.pdf"

with zipfile.ZipFile(pdf_path) as zf:
    names = zf.namelist()
    print("Files in ZIP:", [n for n in names if n.endswith('.txt')])
