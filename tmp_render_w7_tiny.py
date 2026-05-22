import sys
sys.path.insert(0, "D:\\hydraulic_engineering_database")
from pathlib import Path
import fitz

pdf = Path("D:\\hydraulic_engineering_database\\Docs\\water_analysis\\w_doc7.pdf")
doc = fitz.open(str(pdf))
page = doc[0]
mat = fitz.Matrix(0.5, 0.5)  # 36 DPI
pix = page.get_pixmap(matrix=mat)
png_bytes = pix.tobytes("jpeg", jpg_quality=60)
doc.close()

out = Path("D:\\hydraulic_engineering_database\\data\\reports\\agent\\w_doc7_tiny.jpg")
out.write_bytes(png_bytes)
print(f"{out} ({len(png_bytes)} байт)")
