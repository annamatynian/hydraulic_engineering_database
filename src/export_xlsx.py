"""
export_xlsx.py — JSON -> Excel (.xlsx) pro inzenyra.

Generuje dva listy:
  1. "Vrty"   — jeden radek na vrt, vsechny zakladni parametry jako sloupce
  2. "Vydatnosti" — vydatnosti vsech vrtu (pokud existuji)
  3. "Geologie"   — geologicky profil vsech vrtu (pokud existuji)
  4. "Zkousky"    — cerpaci zkousky (pokud existuji)

Pouziti:
    python src/export_xlsx.py data/processed/
    python src/export_xlsx.py "data/processed/doc11.json"
    python src/export_xlsx.py data/processed/ --out data/reports/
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

# ── Styly ─────────────────────────────────────────────────────────────────────

_BLUE_DARK  = "1A3A5C"
_BLUE_MED   = "2E6DA4"
_BLUE_LIGHT = "DCE8F8"
_GREY_ROW   = "F5F9FF"
_WHITE      = "FFFFFF"
_NULL_COLOR = "AAAAAA"

def _header_font():   return Font(bold=True, color=_WHITE, name="Calibri", size=10)
def _subhead_font():  return Font(bold=True, color=_BLUE_DARK, name="Calibri", size=10)
def _body_font():     return Font(name="Calibri", size=10)
def _null_font():     return Font(name="Calibri", size=10, color=_NULL_COLOR, italic=True)

def _fill(hex_color): return PatternFill("solid", fgColor=hex_color)

def _thin_border():
    s = Side(style="thin", color="C8D6E8")
    return Border(left=s, right=s, top=s, bottom=s)

def _wrap_align():   return Alignment(wrap_text=True, vertical="top")
def _center_align(): return Alignment(horizontal="center", vertical="center")


def _apply_header_row(ws, row_idx: int, values: list[str], fill_color=_BLUE_DARK):
    """Zapise radek zahlavi a nastavi styly."""
    for col, val in enumerate(values, 1):
        c = ws.cell(row=row_idx, column=col, value=val)
        c.font   = _header_font()
        c.fill   = _fill(fill_color)
        c.border = _thin_border()
        c.alignment = _center_align()


def _set_col_widths(ws, widths: list[int]):
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w


def _cell(ws, row, col, value, is_null=False, wrap=False):
    c = ws.cell(row=row, column=col, value=value)
    c.font   = _null_font() if is_null else _body_font()
    c.border = _thin_border()
    c.alignment = _wrap_align() if wrap else Alignment(vertical="top")
    return c


def _stripe(ws, row_idx: int, ncols: int):
    """Kazdy druhy radek svetle modry."""
    if row_idx % 2 == 0:
        for col in range(1, ncols + 1):
            ws.cell(row=row_idx, column=col).fill = _fill(_GREY_ROW)


# ── Sheet 1: Vrty ─────────────────────────────────────────────────────────────

_VRTY_COLS = [
    ("ID vrtu",                    "well_id",              14),
    ("Typ studny",                 "typ_studny",           14),
    ("Lokalita",                   "lokalita",             22),
    ("Hloubka vrtu (m)",           "hloubka_vrtu_m",       13),
    ("Výstroj materiál",           "vystroj_material",     18),
    ("Výstroj průměr (mm)",        "vystroj_dimenze_mm",   14),
    ("Záhlaví typ",                "zhlavi_typ",           14),
    ("Záhlaví materiál",           "zhlavi_material",      16),
    ("Naražená hladina (m)",       "narazena_hladina_m",   14),
    ("Ustálená hladina (m)",       "ustaljena_hladina_m",  14),
    ("Vydatnost prům. (l/s)",      "_y_vydatnost_prumerna_ls",    13),
    ("Vydatnost prům. (m³/den)",   "_y_vydatnost_prumerna_m3_den",13),
    ("Vydatnost max (l/s)",        "_y_vydatnost_max_ls",         12),
    ("Vydatnost max (m³/den)",     "_y_vydatnost_max_m3_den",     13),
    ("Vydatnost max (m³/měs)",     "_y_vydatnost_max_m3_mes",     13),
    ("Vydatnost max (m³/rok)",     "_y_vydatnost_max_m3_rok",     13),
    ("Počet čerp. zkoušek",        "_pump_count",                 10),
    ("Počet vrstev geologie",      "_geo_count",                  10),
]


def _build_vrty_sheet(ws, wells: list[dict], doc: dict):
    ws.title = "Vrty"
    ws.freeze_panes = "A3"

    # Radek 1 — nazev dokumentu
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(_VRTY_COLS))
    title_cell = ws.cell(row=1, column=1,
        value=f"{doc.get('nazev_akce','—')}  |  {doc.get('zpracovatel','—')}  |  {doc.get('datum','—')}")
    title_cell.font  = Font(bold=True, color=_BLUE_DARK, name="Calibri", size=11)
    title_cell.fill  = _fill(_BLUE_LIGHT)
    title_cell.alignment = Alignment(vertical="center", horizontal="left")
    ws.row_dimensions[1].height = 22

    # Radek 2 — zahlavi sloupcu
    _apply_header_row(ws, 2, [c[0] for c in _VRTY_COLS])
    ws.row_dimensions[2].height = 30

    # Data
    for ri, well in enumerate(wells, 3):
        y = well.get("yields") or {}

        def _get(key):
            if key.startswith("_y_"):
                return y.get(key[3:])
            if key == "_pump_count":
                return len(well.get("pump_tests") or [])
            if key == "_geo_count":
                return len(well.get("geological_profile") or [])
            return well.get(key)

        for ci, (_, field, _) in enumerate(_VRTY_COLS, 1):
            val = _get(field)
            _cell(ws, ri, ci, val if val is not None else "—", is_null=(val is None))

        _stripe(ws, ri, len(_VRTY_COLS))
        ws.row_dimensions[ri].height = 16

    _set_col_widths(ws, [c[2] for c in _VRTY_COLS])


# ── Sheet 2: Vydatnosti ───────────────────────────────────────────────────────

_YLD_COLS = [
    ("ID vrtu",               18),
    ("Lokalita",              22),
    ("Vydatnost prům. (l/s)", 14),
    ("Vydatnost prům. (m³/d)",14),
    ("Vydatnost max (l/s)",   14),
    ("Vydatnost max (m³/d)",  14),
    ("Vydatnost max (m³/měs)",14),
    ("Vydatnost max (m³/rok)",14),
    ("Citát z dokumentu",     55),
]

def _build_vydatnosti_sheet(ws, wells: list[dict]):
    ws.title = "Vydatnosti"
    ws.freeze_panes = "A2"
    _apply_header_row(ws, 1, [c[0] for c in _YLD_COLS])
    ws.row_dimensions[1].height = 28

    ri = 2
    for well in wells:
        y = well.get("yields") or {}
        # Preskocit vrty bez vydatnosti
        if all(y.get(k) is None for k in [
            "vydatnost_prumerna_ls","vydatnost_prumerna_m3_den",
            "vydatnost_max_ls","vydatnost_max_m3_den",
            "vydatnost_max_m3_mes","vydatnost_max_m3_rok"
        ]):
            continue

        quote = (y.get("vydatnost_prumerna_ls_quote")
                 or y.get("vydatnost_max_ls_quote") or "")
        row_vals = [
            well.get("well_id","—"),
            well.get("lokalita","—"),
            y.get("vydatnost_prumerna_ls"),
            y.get("vydatnost_prumerna_m3_den"),
            y.get("vydatnost_max_ls"),
            y.get("vydatnost_max_m3_den"),
            y.get("vydatnost_max_m3_mes"),
            y.get("vydatnost_max_m3_rok"),
            quote,
        ]
        for ci, val in enumerate(row_vals, 1):
            _cell(ws, ri, ci, val if val is not None else "—",
                  is_null=(val is None), wrap=(ci == len(_YLD_COLS)))
        _stripe(ws, ri, len(_YLD_COLS))
        ws.row_dimensions[ri].height = 16
        ri += 1

    _set_col_widths(ws, [c[1] for c in _YLD_COLS])


# ── Sheet 3: Geologie ─────────────────────────────────────────────────────────

_GEO_COLS = [
    ("ID vrtu",       14),
    ("Lokalita",      22),
    ("Hloubka od (m)",12),
    ("Hloubka do (m)",12),
    ("Typ materiálu", 16),
    ("Popis vrstvy",  55),
]

def _build_geologie_sheet(ws, wells: list[dict]):
    ws.title = "Geologie"
    ws.freeze_panes = "A2"
    _apply_header_row(ws, 1, [c[0] for c in _GEO_COLS])
    ws.row_dimensions[1].height = 28

    ri = 2
    for well in wells:
        profile = well.get("geological_profile") or []
        if not profile:
            continue
        wid   = well.get("well_id","—")
        lok   = well.get("lokalita","—")
        for layer in profile:
            row_vals = [
                wid, lok,
                layer.get("hloubka_od_m"),
                layer.get("hloubka_do_m"),
                layer.get("material_typ","—"),
                layer.get("popis","—"),
            ]
            for ci, val in enumerate(row_vals, 1):
                _cell(ws, ri, ci, val if val is not None else "—",
                      is_null=(val is None), wrap=(ci == 6))
            _stripe(ws, ri, len(_GEO_COLS))
            ws.row_dimensions[ri].height = 16
            ri += 1

    _set_col_widths(ws, [c[1] for c in _GEO_COLS])


# ── Sheet 4: Zkousky ──────────────────────────────────────────────────────────

_ZK_COLS = [
    ("ID vrtu",                16),
    ("Typ zkoušky",            20),
    ("Datum zkoušky",          14),
    ("Statická hladina (m)",   14),
    ("Snížení max (m)",        14),
    ("Hladina po zkoušce (m)", 16),
    ("Doba zkoušky (min)",     14),
    ("Čerpadlo hloubka (m)",   14),
    ("Čerpadlo průtok (m³/h)", 14),
    ("Čerpadlo průtok (l/s)",  14),
    ("Hodnocení",              55),
]

def _build_zkousky_sheet(ws, wells: list[dict]):
    ws.title = "Zkousky"
    ws.freeze_panes = "A2"
    _apply_header_row(ws, 1, [c[0] for c in _ZK_COLS])
    ws.row_dimensions[1].height = 28

    ri = 2
    for well in wells:
        tests = well.get("pump_tests") or []
        if not tests:
            continue
        wid = well.get("well_id","—")
        for pt in tests:
            row_vals = [
                wid,
                pt.get("typ_zkousky","—"),
                pt.get("datum_zkousky","—"),
                pt.get("staticka_hladina_m"),
                pt.get("snizeni_max_m"),
                pt.get("hladina_po_zk_m"),
                pt.get("doba_zkousky_min"),
                pt.get("cerpadlo_hloubka_m"),
                pt.get("cerpadlo_prutok_m3_h"),
                pt.get("cerpadlo_prutok_ls"),
                pt.get("hodnoceni",""),
            ]
            for ci, val in enumerate(row_vals, 1):
                _cell(ws, ri, ci, val if val is not None else "—",
                      is_null=(val is None), wrap=(ci == 11))
            _stripe(ws, ri, len(_ZK_COLS))
            ws.row_dimensions[ri].height = 16
            ri += 1

    _set_col_widths(ws, [c[1] for c in _ZK_COLS])


# ── Metadata sheet ────────────────────────────────────────────────────────────

def _build_meta_sheet(ws, doc: dict, source: str):
    ws.title = "Metadata"
    pairs = [
        ("Název akce",    doc.get("nazev_akce")),
        ("Zpracovatel",   doc.get("zpracovatel")),
        ("Společnost",    doc.get("spolecnost")),
        ("Datum",         doc.get("datum")),
        ("Typ zprávy",    doc.get("typ_zpravy")),
        ("Zdrojový JSON", source),
    ]
    ws.column_dimensions["A"].width = 18
    ws.column_dimensions["B"].width = 60
    _apply_header_row(ws, 1, ["Pole", "Hodnota"], fill_color=_BLUE_MED)
    for ri, (k, v) in enumerate(pairs, 2):
        ws.cell(row=ri, column=1, value=k).font = _subhead_font()
        ws.cell(row=ri, column=1).fill = _fill(_BLUE_LIGHT)
        ws.cell(row=ri, column=1).border = _thin_border()
        vc = ws.cell(row=ri, column=2, value=v if v is not None else "—")
        vc.font   = _body_font() if v else _null_font()
        vc.border = _thin_border()
        _stripe(ws, ri, 2)


# ── Render ────────────────────────────────────────────────────────────────────

def render_xlsx(data: dict, source_filename: str) -> openpyxl.Workbook:
    doc   = data.get("document") or {}
    wells = data.get("wells") or []

    wb = openpyxl.Workbook()
    # Odebrat vychozi list
    wb.remove(wb.active)

    _build_meta_sheet(wb.create_sheet("Metadata"), doc, source_filename)
    _build_vrty_sheet(wb.create_sheet("Vrty"), wells, doc)

    # Volitelne listy — jen kdyz existuji data
    has_yields = any(
        any((w.get("yields") or {}).get(k) is not None
            for k in ["vydatnost_prumerna_ls","vydatnost_max_ls"])
        for w in wells
    )
    has_geo  = any(w.get("geological_profile") for w in wells)
    has_pump = any(w.get("pump_tests")         for w in wells)

    if has_yields:
        _build_vydatnosti_sheet(wb.create_sheet("Vydatnosti"), wells)
    if has_geo:
        _build_geologie_sheet(wb.create_sheet("Geologie"), wells)
    if has_pump:
        _build_zkousky_sheet(wb.create_sheet("Zkousky"), wells)

    return wb


# ── I/O ───────────────────────────────────────────────────────────────────────

def export_file(json_path: Path, out_dir: Path) -> Path:
    data = json.loads(json_path.read_text(encoding="utf-8"))
    wb   = render_xlsx(data, json_path.name)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / (json_path.stem + ".xlsx")
    wb.save(str(out_path))
    return out_path


def export_folder(folder: Path, out_dir: Path) -> None:
    # Pouze borehole JSONy (ne water)
    jsons = sorted(
        jp for jp in folder.glob("*.json")
        if ".water" not in jp.name
    )
    if not jsons:
        print(f"[export_xlsx] JSON soubory nenalezeny v: {folder}")
        return
    ok = 0
    for jp in jsons:
        try:
            out = export_file(jp, out_dir)
            print(f"  OK  {jp.name}  ->  {out.name}")
            ok += 1
        except Exception as e:
            print(f"  ERR {jp.name}  --  {e}", file=sys.stderr)
    print(f"[export_xlsx] Hotovo: {ok}/{len(jsons)}")


# ── CLI ───────────────────────────────────────────────────────────────────────

def main() -> None:
    ap = argparse.ArgumentParser(
        description="Konvertuje borehole JSON -> Excel pro inzenera."
    )
    ap.add_argument("path", help="JSON soubor nebo slozka s JSON soubory")
    ap.add_argument("--out", default=str(_DEFAULT_OUT),
                    help=f"Vystupni slozka (default: {_DEFAULT_OUT})")
    args = ap.parse_args()

    target  = Path(args.path)
    out_dir = Path(args.out)

    if target.is_dir():
        print(f"[export_xlsx] {target}  ->  {out_dir}")
        export_folder(target, out_dir)
    elif target.is_file() and target.suffix.lower() == ".json":
        out = export_file(target, out_dir)
        print(f"[export_xlsx] Hotovo: {out}")
    else:
        print(f"[export_xlsx] CHYBA: {target} neni JSON ani slozka", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
