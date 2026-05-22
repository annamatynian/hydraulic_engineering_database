"""
export_html.py — JSON -> HTML-otchet dlya validace inzenerem.

Cte JSON z data/processed/, vytvari HTML kopii v data/reports/.
Puvodni JSON soubory se NEMENI.

Pouziti:
    python src/export_html.py data/processed/
    python src/export_html.py "data/processed/zavere?na zprava.json"
    python src/export_html.py data/processed/ --out data/reports/
"""

from __future__ import annotations

import argparse
import json
import sys
from html import escape
from pathlib import Path

_ROOT = Path(__file__).parent.parent
_DEFAULT_OUT = _ROOT / "data" / "reports"


# ── Helpers ───────────────────────────────────────────────────────────────────

def _val(v) -> str:
    if v is None:
        return '<span class="null">&#8212;</span>'
    return escape(str(v))


def _row(label: str, value, quote=None) -> str:
    val_html = _val(value)
    q_html = ""
    if quote:
        q_html = f'<div class="quote">&#8220;{escape(str(quote))}&#8221;</div>'
    return (
        f"<tr>"
        f'<td class="label">{escape(label)}</td>'
        f'<td class="value">{val_html}{q_html}</td>'
        f"</tr>\n"
    )


# ── Sekce: vydatnost ──────────────────────────────────────────────────────────

def _render_yields(y: dict) -> str:
    if not y:
        return ""
    # Preskocit sekci pokud jsou vsechna cisla null
    num_keys = [k for k in y if not k.endswith("_quote")]
    if all(y.get(k) is None for k in num_keys):
        return ""
    rows = (
        _row("Vydatnost průměrná (l/s)", y.get("vydatnost_prumerna_ls"),
             y.get("vydatnost_prumerna_ls_quote"))
        + _row("Vydatnost max okamžitá (l/s)", y.get("vydatnost_max_ls"),
               y.get("vydatnost_max_ls_quote"))
        + _row("Vydatnost max (m³/den)", y.get("vydatnost_max_m3_den"),
               y.get("vydatnost_max_m3_den_quote"))
        + _row("Vydatnost max (m³/měs)", y.get("vydatnost_max_m3_mes"),
               y.get("vydatnost_max_m3_mes_quote"))
        + _row("Vydatnost max (m³/rok)", y.get("vydatnost_max_m3_rok"),
               y.get("vydatnost_max_m3_rok_quote"))
    )
    return (
        '\n<div class="section-title">Vydatnost</div>\n'
        f'<table class="data-table">\n{rows}</table>\n'
    )


# ── Sekce: geologicky profil ──────────────────────────────────────────────────

def _render_geo(profile: list) -> str:
    if not profile:
        return ""
    rows = ""
    for layer in profile:
        od   = layer.get("hloubka_od_m", "?")
        do_  = layer.get("hloubka_do_m", "?")
        popis = escape(layer.get("popis") or "")
        mat   = escape(layer.get("material_typ") or "")
        rows += (
            f"<tr>"
            f'<td class="depth">{od}&nbsp;&ndash;&nbsp;{do_}&nbsp;m</td>'
            f'<td class="mat">{mat}</td>'
            f"<td>{popis}</td>"
            f"</tr>\n"
        )
    return (
        '\n<div class="section-title">Geologický profil</div>\n'
        '<table class="geo-table">\n'
        "<thead><tr><th>Hloubka</th><th>Typ</th><th>Popis</th></tr></thead>\n"
        f"<tbody>\n{rows}</tbody>\n"
        "</table>\n"
    )


# ── Sekce: casova rada ────────────────────────────────────────────────────────

def _render_ts(ts: list) -> str:
    if not ts:
        return ""
    rows = ""
    for pt in ts:
        rows += (
            f"<tr>"
            f"<td>{escape(str(pt.get('cas_min', '')))}</td>"
            f"<td>{_val(pt.get('hladina_m'))}</td>"
            f"<td>{_val(pt.get('Q_ls'))}</td>"
            f"</tr>\n"
        )
    return (
        '\n<div class="ts-label">Časová řada měření</div>\n'
        '<table class="ts-table">\n'
        "<thead><tr><th>Cas (min)</th><th>Hladina (m)</th><th>Q (l/s)</th></tr></thead>\n"
        f"<tbody>\n{rows}</tbody>\n"
        "</table>\n"
    )


# ── Sekce: cerpaci zkousky ────────────────────────────────────────────────────

def _render_pump_tests(tests: list) -> str:
    if not tests:
        return ""
    blocks = ""
    for i, pt in enumerate(tests, 1):
        typ   = escape(pt.get("typ_zkousky") or "")
        datum = escape(pt.get("datum_zkousky") or "")
        rows = (
            _row("Statická hladina (m)",      pt.get("staticka_hladina_m"),
                 pt.get("staticka_hladina_m_quote"))
            + _row("Snížení max (m)",          pt.get("snizeni_max_m"),
                   pt.get("snizeni_max_m_quote"))
            + _row("Hladina po zkoušce (m)",   pt.get("hladina_po_zk_m"),
                   pt.get("hladina_po_zk_m_quote"))
            + _row("Doba zkoušky (min)",        pt.get("doba_zkousky_min"),
                   pt.get("doba_zkousky_min_quote"))
            + _row("Čerpadlo hloubka (m)",      pt.get("cerpadlo_hloubka_m"),
                   pt.get("cerpadlo_hloubka_m_quote"))
            + _row("Čerpadlo průtok (m³/h)",    pt.get("cerpadlo_prutok_m3_h"),
                   pt.get("cerpadlo_prutok_m3_h_quote"))
            + _row("Čerpadlo průtok (l/s)",     pt.get("cerpadlo_prutok_ls"),
                   pt.get("cerpadlo_prutok_ls_quote"))
        )
        hodnoceni = pt.get("hodnoceni") or ""
        hod_html = ""
        if hodnoceni:
            hod_html = f'<div class="hodnoceni"><b>Hodnocení:</b> {escape(hodnoceni)}</div>'

        ts_html = _render_ts(pt.get("time_series") or [])

        date_str = f' &nbsp;<span class="pump-date">{datum}</span>' if datum else ""
        blocks += (
            '\n<div class="pump-block">\n'
            f'<div class="pump-title">#{i} &mdash; {typ}{date_str}</div>\n'
            f'<table class="data-table">\n{rows}</table>\n'
            f"{hod_html}\n"
            f"{ts_html}"
            "</div>\n"
        )
    return (
        '<div class="section-title">Čerpací zkoušky</div>'
        + blocks
    )


# ── Karta vrtu ────────────────────────────────────────────────────────────────

def _render_well(well: dict) -> str:
    wid      = escape(well.get("well_id") or "")
    typ      = escape(well.get("typ_studny") or "")
    lokalita = escape(well.get("lokalita") or "")
    hloubka  = well.get("hloubka_vrtu_m")
    h_str    = f"{hloubka} m" if hloubka is not None else "hloubka nezn&aacute;m&aacute;"

    header = (
        '<div class="well-header">'
        f'<span class="well-id">{wid}</span>'
        f'<span class="well-meta">{typ}&nbsp;&middot;&nbsp;{h_str}&nbsp;&middot;&nbsp;{lokalita}</span>'
        "</div>"
    )

    main_rows = (
        _row("Hloubka vrtu (m)",         well.get("hloubka_vrtu_m"),
             well.get("hloubka_vrtu_m_quote"))
        + _row("Výstroj materiál",       well.get("vystroj_material"))
        + _row("Výstroj průměr (mm)",    well.get("vystroj_dimenze_mm"))
        + _row("Záhlaví typ",             well.get("zhlavi_typ"))
        + _row("Záhlaví materiál",         well.get("zhlavi_material"))
        + _row("Naražená hladina (m)",   well.get("narazena_hladina_m"),
               well.get("narazena_hladina_m_quote"))
        + _row("Ustálená hladina (m)",    well.get("ustaljena_hladina_m"),
               well.get("ustaljena_hladina_m_quote"))
    )
    main_html = (
        '\n<div class="section-title">Základní parametry</div>\n'
        f'<table class="data-table">\n{main_rows}</table>\n'
    )

    body = (
        main_html
        + _render_yields(well.get("yields") or {})
        + _render_pump_tests(well.get("pump_tests") or [])
        + _render_geo(well.get("geological_profile") or [])
    )

    return (
        '\n<div class="well-card">\n'
        + header + "\n"
        + f'<div class="well-body">\n{body}</div>\n'
        + "</div>\n"
    )


# ── CSS ───────────────────────────────────────────────────────────────────────

_CSS = """
/* === Word-compatible HTML report === */
body {
  font-family: Calibri, Arial, sans-serif;
  font-size: 11pt;
  color: #000;
  margin: 20px 28px;
  background: #fff;
}
h1 {
  font-size: 14pt;
  color: #1a3a5c;
  margin-bottom: 8px;
}
.doc-meta {
  background: #dce8f8;
  border-left: 4px solid #1a3a5c;
  padding: 8px 14px;
  margin-bottom: 18px;
  font-size: 10pt;
  line-height: 1.8;
}
.doc-meta b { color: #1a3a5c; display: inline-block; min-width: 130px; }
.doc-meta .source { color: #888; font-size: 9pt; margin-top: 3px; }
.wells-count { font-size: 10pt; color: #444; margin-bottom: 14px; }

/* karta vrtu — bez box-shadow, bez border-radius: Word je ignoruje */
.well-card {
  border: 1px solid #1a3a5c;
  margin-bottom: 20px;
}
.well-header {
  background: #1a3a5c;
  color: #fff;
  padding: 8px 14px;
}
.well-id   { font-size: 13pt; font-weight: bold; }
.well-meta { font-size: 9pt; margin-left: 14px; }
.well-body { padding: 10px 14px 14px; }

/* sekce */
.section-title {
  font-size: 9pt;
  font-weight: bold;
  text-transform: uppercase;
  color: #1a3a5c;
  margin: 14px 0 5px;
  padding-bottom: 3px;
  border-bottom: 1px solid #1a3a5c;
}

/* datova tabulka — pevne ohraniceni, Word to zkopiruje jako tabulku */
.data-table { width: 100%; border-collapse: collapse; font-size: 10pt; }
.data-table td {
  padding: 4px 8px;
  vertical-align: top;
  border: 1px solid #c8d6e8;
}
td.label {
  width: 38%;
  background: #f0f4fa;
  color: #333;
  font-weight: normal;
  white-space: nowrap;
}
td.value { font-weight: bold; }
.null { color: #aaa; font-weight: normal; }
.quote {
  font-style: italic;
  font-size: 9pt;
  color: #5577aa;
  margin-top: 2px;
  padding-left: 5px;
  border-left: 2px solid #a8c8e8;
}

/* geologicky profil */
.geo-table { width: 100%; border-collapse: collapse; font-size: 10pt; }
.geo-table th {
  background: #1a3a5c;
  color: #fff;
  padding: 5px 8px;
  text-align: left;
  border: 1px solid #1a3a5c;
}
.geo-table td { padding: 4px 8px; border: 1px solid #c8d6e8; vertical-align: top; }
.geo-table tbody tr:nth-child(even) td { background: #f5f9ff; }
td.depth { white-space: nowrap; width: 120px; color: #1a3a5c; font-weight: bold; }
td.mat   { white-space: nowrap; width: 90px; font-style: italic; }

/* cerpaci zkousky */
.pump-block {
  border: 1px solid #c8d6e8;
  padding: 9px 12px;
  margin-bottom: 8px;
}
.pump-title { font-weight: bold; font-size: 11pt; color: #1a3a5c; margin-bottom: 7px; }
.pump-date  { font-weight: normal; color: #666; font-size: 9pt; }
.hodnoceni  {
  margin-top: 7px; font-size: 9.5pt; color: #333;
  background: #f0f5fb; padding: 6px 8px; line-height: 1.6;
}

/* casova rada */
.ts-label { font-size: 9pt; font-weight: bold; color: #1a3a5c; margin: 8px 0 4px; text-transform: uppercase; }
.ts-table { border-collapse: collapse; font-size: 9.5pt; }
.ts-table th, .ts-table td {
  padding: 3px 8px; border: 1px solid #c8d6e8; text-align: right;
}
.ts-table thead th { background: #1a3a5c; color: #fff; font-weight: bold; }
.ts-table tbody tr:nth-child(even) td { background: #f5f9ff; }
"""


# ── Render dokumentu ──────────────────────────────────────────────────────────

def render_html(data: dict, source_filename: str) -> str:
    doc   = data.get("document") or {}
    wells = data.get("wells") or []

    nazev       = escape(doc.get("nazev_akce") or "")
    zpracovatel = escape(doc.get("zpracovatel") or "")
    spolecnost  = escape(doc.get("spolecnost") or "")
    datum       = escape(doc.get("datum") or "")
    typ_zpravy  = escape(doc.get("typ_zpravy") or "")
    source      = escape(source_filename)
    n_wells     = len(wells)

    wells_html = "".join(_render_well(w) for w in wells)

    return (
        "<!DOCTYPE html>\n"
        '<html lang="cs">\n'
        "<head>\n"
        '<meta charset="UTF-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        f"<title>{nazev}</title>\n"
        f"<style>{_CSS}</style>\n"
        "</head>\n"
        "<body>\n"
        f"<h1>{nazev}</h1>\n"
        '<div class="doc-meta">\n'
        f"  <div><b>Typ zpravy:</b> {typ_zpravy}</div>\n"
        f"  <div><b>Zpracovatel:</b> {zpracovatel}</div>\n"
        f"  <div><b>Spolecnost:</b> {spolecnost}</div>\n"
        f"  <div><b>Datum:</b> {datum}</div>\n"
        f'  <div class="source">Zdroj JSON: {source}</div>\n'
        "</div>\n"
        f'<div class="wells-count">Celkem vrtů / sond: <b>{n_wells}</b></div>\n'
        + wells_html
        + "</body>\n</html>"
    )


# ── I/O ───────────────────────────────────────────────────────────────────────

def export_file(json_path: Path, out_dir: Path) -> Path:
    data = json.loads(json_path.read_text(encoding="utf-8"))
    html = render_html(data, json_path.name)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / (json_path.stem + ".html")
    out_path.write_text(html, encoding="utf-8")
    return out_path


def export_folder(folder: Path, out_dir: Path) -> None:
    jsons = sorted(folder.glob("*.json"))
    if not jsons:
        print(f"[export_html] JSON soubory nenalezeny v: {folder}")
        return
    ok = 0
    for jp in jsons:
        try:
            out = export_file(jp, out_dir)
            print(f"  OK  {jp.name}  ->  {out.name}")
            ok += 1
        except Exception as e:
            print(f"  ERR {jp.name}  --  {e}", file=sys.stderr)
    print(f"[export_html] Hotovo: {ok}/{len(jsons)}")


# ── CLI ───────────────────────────────────────────────────────────────────────

def main() -> None:
    ap = argparse.ArgumentParser(
        description="Konvertuje JSON z data/processed/ na HTML pro validaci.",
    )
    ap.add_argument("path", help="JSON soubor nebo slozka s JSON soubory")
    ap.add_argument("--out", default=str(_DEFAULT_OUT),
                    help=f"Vystupni slozka (default: {_DEFAULT_OUT})")
    args = ap.parse_args()

    target  = Path(args.path)
    out_dir = Path(args.out)

    if target.is_dir():
        print(f"[export_html] {target}  ->  {out_dir}")
        export_folder(target, out_dir)
    elif target.is_file() and target.suffix.lower() == ".json":
        out = export_file(target, out_dir)
        print(f"[export_html] Hotovo: {out}")
    else:
        print(f"[export_html] CHYBA: {target} neni JSON ani slozka", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
