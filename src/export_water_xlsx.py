"""
export_water_xlsx.py — *.water.processed.json -> Excel pro inzenera.

Generuje dva listy:
  1. "Metadata"  — udaje protokolu
  2. "Analyza"   — vsechny parametry vody jako sloupce (jeden radek = jeden vzorek)

Pouziti:
    python src/export_water_xlsx.py data/processed/
    python src/export_water_xlsx.py data/processed/w_doc1.water.processed.json
    python src/export_water_xlsx.py data/processed/ --out data/reports/
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

try:
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
except ImportError:
    print("ERROR: openpyxl neni nainstalovano. Spustte: pip install openpyxl", file=sys.stderr)
    sys.exit(1)

_ROOT = Path(__file__).parent.parent
_DEFAULT_OUT = _ROOT / "data" / "reports"

# ── Barvy ─────────────────────────────────────────────────────────────────────
_BLUE_DARK   = "1A3A5C"
_BLUE_MED    = "2E6DA4"
_BLUE_LIGHT  = "DCE8F8"
_GREY_ROW    = "F5F9FF"
_WHITE       = "FFFFFF"
_NULL_COLOR  = "AAAAAA"

_RISK_COLORS = {
    "Nízká":   "D6F0D6",   # zelena
    "Střední": "FFF3CD",   # zluta
    "Vysoká":  "FDDCDC",   # cervena
}
_HARDNESS_COLORS = {
    "Měkká":           "E8F5E9",
    "Středně tvrdá":   "F9FBE7",
    "Tvrdá":           "FFF9C4",
    "Velmi tvrdá":     "FFE0B2",
    "Extrémně tvrdá":  "FDDCDC",
}

def _fill(hex_color): return PatternFill("solid", fgColor=hex_color)
def _thin():
    s = Side(style="thin", color="C8D6E8")
    return Border(left=s, right=s, top=s, bottom=s)

def _hf():  return Font(bold=True, color=_WHITE, name="Calibri", size=10)
def _bf():  return Font(name="Calibri", size=10)
def _nf():  return Font(name="Calibri", size=10, color=_NULL_COLOR, italic=True)
def _shf(): return Font(bold=True, color=_BLUE_DARK, name="Calibri", size=10)

def _wrap(): return Alignment(wrap_text=True, vertical="top")
def _cent(): return Alignment(horizontal="center", vertical="center")
def _top():  return Alignment(vertical="top")

def _apply_header(ws, row, values, fill_color=_BLUE_DARK):
    for col, val in enumerate(values, 1):
        c = ws.cell(row=row, column=col, value=val)
        c.font = _hf(); c.fill = _fill(fill_color)
        c.border = _thin(); c.alignment = _cent()

def _set_widths(ws, widths):
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w

def _stripe(ws, ri, ncols):
    if ri % 2 == 0:
        for col in range(1, ncols + 1):
            ws.cell(row=ri, column=col).fill = _fill(_GREY_ROW)


# ── Sheet: Metadata ───────────────────────────────────────────────────────────

def _build_meta(ws, proto: dict, source: str):
    ws.title = "Metadata"
    ws.column_dimensions["A"].width = 22
    ws.column_dimensions["B"].width = 60
    _apply_header(ws, 1, ["Pole", "Hodnota"], fill_color=_BLUE_MED)

    pairs = [
        ("Číslo protokolu",  proto.get("cislo_protokolu")),
        ("Datum vystavení",  proto.get("datum_vystaveni")),
        ("Datum odběru",     proto.get("datum_odberu")),
        ("Laboratoř",        proto.get("laborator")),
        ("Zákazník",         proto.get("zakaznik")),
        ("Místo odběru",     proto.get("misto_odberu")),
        ("Zdrojový JSON",    source),
    ]
    for ri, (k, v) in enumerate(pairs, 2):
        lc = ws.cell(row=ri, column=1, value=k)
        lc.font = _shf(); lc.fill = _fill(_BLUE_LIGHT); lc.border = _thin()
        vc = ws.cell(row=ri, column=2, value=v if v is not None else "—")
        vc.font = _bf() if v else _nf(); vc.border = _thin()
        _stripe(ws, ri, 2)


# ── Sheet: Analyza ────────────────────────────────────────────────────────────

# (nazev_sloupce, klic_v_sample, sirka, show_risk_color)
_ANALYZA_COLS = [
    ("Vzorek ref",            "sample_ref",                    20, False),
    ("Název vzorku",          "nazev_vzorku",                  18, False),
    ("Datum odběru",          "datum_odberu",                  13, False),
    ("Ca (mg/l)",             "Ca_mg_l",                       11, False),
    ("Ca riziko",             "Ca_klasifikace_rizika",         12, True),
    ("Fe (mg/l)",             "Fe_mg_l",                       11, False),
    ("Fe riziko",             "Fe_klasifikace_rizika",         12, True),
    ("Mn (mg/l)",             "Mn_mg_l",                       11, False),
    ("Mn riziko",             "Mn_klasifikace_rizika",         12, True),
    ("Konduktivita (mS/m)",   "konduktivita_ms_m",             16, False),
    ("Konduktivita riziko",   "konduktivita_klasifikace",      16, True),
    ("Koliform. (KTJ/100ml)", "koliformni_ktj_100ml",          17, False),
    ("Koliform. riziko",      "koliformni_klasifikace",        14, True),
    ("E.coli (KTJ/100ml)",    "ecoli_ktj_100ml",               15, False),
    ("E.coli riziko",         "ecoli_klasifikace",             12, True),
    ("Tvrdost (mmol/l)",      "tvrdost_mmol_l",                14, False),
    ("Tvrdost (°dH)",         "tvrdost_dH",                    11, False),
    ("Klasif. tvrdosti",      "klasifikace_tvrdosti",          16, False),
]


def _risk_fill(val):
    if val in _RISK_COLORS:
        return _fill(_RISK_COLORS[val])
    return None

def _hardness_fill(val):
    if val in _HARDNESS_COLORS:
        return _fill(_HARDNESS_COLORS[val])
    return None


def _build_analyza(ws, samples: list[dict]):
    ws.title = "Analyza"
    ws.freeze_panes = "A2"

    _apply_header(ws, 1, [c[0] for c in _ANALYZA_COLS])
    ws.row_dimensions[1].height = 30

    for ri, sample in enumerate(samples, 2):
        for ci, (_, key, _, is_risk) in enumerate(_ANALYZA_COLS, 1):
            val = sample.get(key)
            display = val if val is not None else "—"
            c = ws.cell(row=ri, column=ci, value=display)
            c.border = _thin()
            c.alignment = _top()

            if val is None:
                c.font = _nf()
            else:
                c.font = _bf()

            # Barvy rizika / tvrdosti
            if is_risk and isinstance(val, str):
                f = _risk_fill(val)
                if f:
                    c.fill = f
            elif key == "klasifikace_tvrdosti" and isinstance(val, str):
                f = _hardness_fill(val)
                if f:
                    c.fill = f

        _stripe(ws, ri, len(_ANALYZA_COLS))
        ws.row_dimensions[ri].height = 16

    _set_widths(ws, [c[2] for c in _ANALYZA_COLS])


# ── Render ────────────────────────────────────────────────────────────────────

def render_water_xlsx(data: dict, source_filename: str) -> openpyxl.Workbook:
    proto   = data.get("protokol") or {}
    samples = data.get("samples") or []

    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    _build_meta(wb.create_sheet("Metadata"), proto, source_filename)
    _build_analyza(wb.create_sheet("Analyza"), samples)

    return wb


# ── I/O ───────────────────────────────────────────────────────────────────────

def export_file(json_path: Path, out_dir: Path) -> Path:
    data = json.loads(json_path.read_text(encoding="utf-8"))
    wb   = render_water_xlsx(data, json_path.name)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / (json_path.stem + ".xlsx")
    wb.save(str(out_path))
    return out_path


def export_folder(folder: Path, out_dir: Path) -> None:
    jsons = sorted(folder.glob("*.water.processed.json"))
    if not jsons:
        print(f"[export_water_xlsx] *.water.processed.json nenalezeny v: {folder}")
        return
    ok = 0
    for jp in jsons:
        try:
            out = export_file(jp, out_dir)
            print(f"  OK  {jp.name}  ->  {out.name}")
            ok += 1
        except Exception as e:
            print(f"  ERR {jp.name}  --  {e}", file=sys.stderr)
    print(f"[export_water_xlsx] Hotovo: {ok}/{len(jsons)}")


# ── CLI ───────────────────────────────────────────────────────────────────────

def main() -> None:
    ap = argparse.ArgumentParser(
        description="Konvertuje water.processed.json -> Excel pro inzenera."
    )
    ap.add_argument("path", help="JSON soubor nebo slozka s JSON soubory")
    ap.add_argument("--out", default=str(_DEFAULT_OUT),
                    help=f"Vystupni slozka (default: {_DEFAULT_OUT})")
    args = ap.parse_args()

    target  = Path(args.path)
    out_dir = Path(args.out)

    if target.is_dir():
        print(f"[export_water_xlsx] {target}  ->  {out_dir}")
        export_folder(target, out_dir)
    elif target.is_file() and target.suffix.lower() == ".json":
        out = export_file(target, out_dir)
        print(f"[export_water_xlsx] Hotovo: {out}")
    else:
        print(f"[export_water_xlsx] CHYBA: {target} neni JSON ani slozka", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
