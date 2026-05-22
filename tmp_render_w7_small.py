"""Рендерит w_doc7.pdf в PNG с меньшим DPI для проверки."""
import sys
sys.path.insert(0, "D:\\hydraulic_engineering_database")

from pathlib import Path
import fitz

pdf = Path("D:\\hydraulic_engineering_database\\Docs\\water_analysis\\w_doc7.pdf")
doc = fitz.open(str(pdf))
page = doc[0]
mat = fitz.Matrix(1.0, 1.0)  # 72 DPI — маленький файл
pix = page.get_pixmap(matrix=mat)
png_bytes = pix.tobytes("png")
doc.close()

out = Path("D:\\hydraulic_engineering_database\\data\\reports\\agent\\w_doc7_small.png")
out.write_bytes(png_bytes)
print(f"Сохранено: {out} ({len(png_bytes)} байт)")
