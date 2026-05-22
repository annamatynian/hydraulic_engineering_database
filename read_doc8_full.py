import zipfile

pdf_path = r"D:\hydraulic_engineering_database\Docs\doc8.pdf"

with zipfile.ZipFile(pdf_path) as zf:
    txt_files = sorted([n for n in zf.namelist() if n.endswith('.txt')])
    print(f"Total text pages: {len(txt_files)}")
    print("Files:", txt_files)
    print()
    for name in txt_files:
        txt = zf.read(name).decode('utf-8').strip()
        pg = name.replace('.txt', '')
        print(f"\n{'='*60}")
        print(f"PAGE {pg}")
        print('='*60)
        print(txt if txt else "[EMPTY]")
