"""Extract text from Parameters.docx and Parameters2.docx"""
import zipfile
import xml.etree.ElementTree as ET
import sys

NS = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}

def extract_text(docx_path):
    texts = []
    with zipfile.ZipFile(docx_path) as z:
        with z.open('word/document.xml') as f:
            tree = ET.parse(f)
            root = tree.getroot()
            for para in root.findall('.//w:p', NS):
                parts = []
                for t in para.findall('.//w:t', NS):
                    if t.text:
                        parts.append(t.text)
                line = ''.join(parts)
                if line.strip():
                    texts.append(line)
    return texts

base = r"D:\hydraulic_engineering_database\Docs"
p1 = extract_text(f"{base}\\Parameters.docx")
p2 = extract_text(f"{base}\\Parameters2.docx")

with open(r"D:\hydraulic_engineering_database\params1_text.txt", 'w', encoding='utf-8') as f:
    f.write('\n'.join(p1))

with open(r"D:\hydraulic_engineering_database\params2_text.txt", 'w', encoding='utf-8') as f:
    f.write('\n'.join(p2))

print("Parameters.docx lines:", len(p1))
print("Parameters2.docx lines:", len(p2))
print("\n=== Parameters.docx ===")
for line in p1:
    print(line)
print("\n=== Parameters2.docx ===")
for line in p2:
    print(line)
