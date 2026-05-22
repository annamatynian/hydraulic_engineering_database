import os
import hashlib

files = [
    r"D:\hydraulic_engineering_database\docs\doc4.pdf",
    r"D:\hydraulic_engineering_database\docs\Rešerše geologie Prostějov 09.2023.pdf",
]

for f in files:
    size = os.path.getsize(f)
    with open(f, "rb") as fh:
        md5 = hashlib.md5(fh.read()).hexdigest()
    print(f"{os.path.basename(f)}")
    print(f"  Размер: {size:,} байт ({size/1024:.1f} KB)")
    print(f"  MD5:    {md5}")
    print()
