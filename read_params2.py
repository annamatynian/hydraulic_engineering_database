"""Read Parameters2.docx and print its text content"""
import zipfile
import xml.etree.ElementTree as ET

NS = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}

def extract_text(docx_path):
    with zipfile.ZipFile(docx_path) as z:
        with z.open('word/document.xml') as f:
            root = ET.parse(f).getroot()
    lines = []
    for para in root.findall('.//w:p', NS):
        text = ''.join(t.text for t in para.findall('.//w:t', NS) if t.text)
        if text.strip():
            lines.append(text)
    return lines

p2 = extract_text(r"D:\hydraulic_engineering_database\Docs\Parameters2.docx")
print('\n'.join(p2))
