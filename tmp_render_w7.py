"""Рендерит первую страницу w_doc7.pdf в PNG для визуальной проверки."""
import sys
sys.path.insert(0, "D:\\hydraulic_engineering_database")

from pathlib import Path
from src.parse_docling import render_page_as_png

pdf = Path("D:\\hydraulic_engineering_database\\Docs\\water_analysis\\w_doc7.pdf")
png_bytes = render_page_as_png(pdf, page_index=0)

out = Path("D:\\hydraulic_engineering_database\\data\\reports\\agent\\w_doc7_page1.png")
out.write_bytes(png_bytes)
print(f"Сохранено: {out} ({len(png_bytes)} байт)")
