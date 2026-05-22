"""
export_water_html.py — w_doc *.water.processed.json -> HTML report pro validaci inzenerem.

Pouziti:
    python src/export_water_html.py data/processed/
    python src/export_water_html.py data/processed/w_doc1.water.processed.json
    python src/export_water_html.py data/processed/ --out data/reports/water/
"""

from __future__ import annotations

import argparse
import json
import sys
from html import escape
from pathlib import Path

import sys as _sys
from pathlib import Path as _Path
_ROOT_MOD = _Path(__file__).parent.parent
if str(_ROOT_MOD) not in _sys.path:
    _sys.path.insert(0, str(_ROOT_MOD))
from src.models import WATER_RISK_THRESHOLDS

_ROOT = Path(__file__).parent.parent
_DEFAULT_OUT = _ROOT / "data" / "reports" / "water"

# ── CSS (styl dle etalonu export_html.py) ────────────────────────────────────

_CSS = """
  * { box-sizing: border-box; }
  body { font-family: 'Segoe UI', Arial, sans-serif; background: #f0f2f5; margin: 0; padding: 0; color: #222; }
  .header { background: #1a3a5c; color: white; padding: 20px 32px; }
  .header h1 { margin: 0 0 6px 0; font-size: 1.3em; font-weight: 600; }
  .header .meta { font-size: 0.85em; opacity: 0.85; display: flex; flex-wrap: wrap; gap: 18px; }
  .header .meta span { display: flex; align-items: center; gap: 5px; }
  .container { max-width: 1200px; margin: 0 auto; padding: 24px 16px; }
  .toc { background: white; border-radius: 8px; padding: 16px 20px; margin-bottom: 24px;
         box-shadow: 0 1px 4px rgba(0,0,0,0.08); }
  .toc h3 { margin: 0 0 10px 0; font-size: 0.95em; color: #555; text-transform: uppercase; letter-spacing: 0.05em; }
  .toc-list { display: flex; flex-wrap: wrap; gap: 8px; }
  .toc-list a { background: #e8f0fb; color: #1a3a5c; padding: 4px 12px; border-radius: 20px;
                text-decoration: none; font-size: 0.85em; font-weight: 500; transition: background 0.2s; }
  .toc-list a:hover { background: #1a3a5c; color: white; }
  .summary-bar { display: flex; flex-wrap: wrap; gap: 12px; margin-bottom: 24px; }
  .summary-card { background: white; border-radius: 8px; padding: 14px 18px; flex: 1; min-width: 160px;
                  box-shadow: 0 1px 4px rgba(0,0,0,0.08); text-align: center; }
  .summary-num { font-size: 2em; font-weight: 700; color: #2c5282; line-height: 1; }
  .summary-label { font-size: 0.78em; color: #888; margin-top: 4px; }
  /* Sample card */
  .sample-card { background: white; border-radius: 8px; margin-bottom: 24px;
                 box-shadow: 0 1px 4px rgba(0,0,0,0.08); overflow: hidden; }
  .sample-header { background: #2c5282; color: white; padding: 14px 20px; display: flex; align-items: center; gap: 14px; }
  .sample-id { font-size: 1.2em; font-weight: 700; background: rgba(255,255,255,0.15);
               padding: 4px 14px; border-radius: 6px; white-space: nowrap; }
  .sample-name { font-size: 0.95em; opacity: 0.95; }
  .sample-date { font-size: 0.82em; opacity: 0.8; margin-left: auto; white-space: nowrap; }
  .sample-body { padding: 20px; }
  .section { margin-bottom: 20px; }
  .section-title { font-size: 0.8em; text-transform: uppercase; letter-spacing: 0.08em;
                   color: #888; margin-bottom: 10px; border-bottom: 1px solid #eee; padding-bottom: 4px; }
  /* Fields grid */
  .fields-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); gap: 10px; }
  .field { background: #f8f9fa; border-radius: 6px; padding: 10px 12px; border-left: 3px solid #ddd; }
  .field.has-value { border-left-color: #2c5282; }
  .field.missing { border-left-color: #e0e0e0; opacity: 0.6; }
  .field-label { font-size: 0.75em; color: #888; margin-bottom: 3px; }
  .field-value { font-size: 0.95em; font-weight: 600; color: #1a3a5c; }
  .field-value.null { color: #bbb; font-weight: 400; font-style: italic; }
  .quote { font-size: 0.78em; color: #666; margin-top: 4px; background: #fff8e1;
           padding: 3px 6px; border-radius: 3px; border-left: 2px solid #ffc107; }
  .quote::before { content: '"'; }
  .quote::after  { content: '"'; }
  /* Risk badges */
  .badge { display: inline-block; padding: 2px 9px; border-radius: 10px; font-size: 0.78em; font-weight: 600; }
  .risk-nizka   { background: #d4edda; color: #155724; }
  .risk-stredni { background: #fff3cd; color: #856404; }
  .risk-vysoka  { background: #fde8e8; color: #b91c1c; }
  .risk-null    { background: #f0f2f5; color: #999; }
  /* Hardness table */
  .params-table { width: 100%; border-collapse: collapse; font-size: 0.84em; margin-top: 6px; }
  .params-table th { background: #2c5282; color: white; padding: 6px 12px; text-align: left; font-weight: 600; }
  .params-table td { padding: 6px 12px; border-bottom: 1px solid #eee; vertical-align: top; }
  .params-table tr:hover td { background: #f0f5ff; }
  .params-table tr:last-child td { border-bottom: none; }
  .td-param { color: #333; font-weight: 500; width: 22%; }
  .td-value { color: #1a3a5c; font-weight: 700; width: 13%; font-variant-numeric: tabular-nums; }
  .td-limits { width: 28%; font-size: 0.78em; color: #555; }
  .td-limits .lim-nizka   { color: #155724; }
  .td-limits .lim-stredni { color: #856404; }
  .td-limits .lim-vysoka  { color: #b91c1c; }
  .td-risk  { width: 12%; }
  .td-quote { color: #777; font-style: italic; font-size: 0.9em; }
  /* Hardness badge */
  .hardness-row { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 6px; }
  .hardness-card { background: #e8f4fd; border-radius: 6px; padding: 10px 16px; border-left: 3px solid #2196f3; min-width: 160px; }
  .hardness-label { font-size: 0.75em; color: #555; }
  .hardness-value { font-size: 1.1em; font-weight: 700; color: #0d47a1; }
  .hardness-class { font-size: 0.78em; font-weight: 600; margin-top: 3px;
                    display: inline-block; background: #dbeafe; color: #1e40af;
                    padding: 2px 8px; border-radius: 10px; }
  footer { text-align: center; color: #aaa; font-size: 0.78em; padding: 20px; }
"""

# ── Helpers ───────────────────────────────────────────────────────────────────

def _e(v) -> str:
    return escape(str(v)) if v is not None else ""

def _null_dash() -> str:
    return '<span class="field-value null">—</span>'

def _risk_badge(klasifikace) -> str:
    if klasifikace is None:
        return '<span class="badge risk-null">—</span>'
    k = klasifikace.strip()
    if k == "Nízká":
        css = "risk-nizka"
    elif k == "Střední":
        css = "risk-stredni"
    elif k == "Vysoká":
        css = "risk-vysoka"
    else:
        css = "risk-null"
    return f'<span class="badge {css}">{_e(k)}</span>'

def _field(label: str, value, unit: str = "", quote: str | None = None) -> str:
    if value is None:
        return (
            f'<div class="field missing">'
            f'<div class="field-label">{_e(label)}</div>'
            f'{_null_dash()}'
            f'</div>\n'
        )
    display = f"{_e(str(value))}{(' ' + _e(unit)) if unit else ''}"
    q_html = ""
    if quote:
        q_html = f'<div class="quote">{_e(quote)}</div>'
    return (
        f'<div class="field has-value">'
        f'<div class="field-label">{_e(label)}</div>'
        f'<span class="field-value">{display}</span>'
        f'{q_html}'
        f'</div>\n'
    )

# ── Секция: параметры воды в таблице ─────────────────────────────────────────

_PARAMS = [
    ("Ca_mg_l",             "Ca_mg_l_quote",            "Ca_klasifikace_rizika",   "Vápník (Ca)",            "mg/l",      "Ca"),
    ("Fe_mg_l",             "Fe_mg_l_quote",            "Fe_klasifikace_rizika",   "Železo (Fe)",            "mg/l",      "Fe"),
    ("Mn_mg_l",             "Mn_mg_l_quote",            "Mn_klasifikace_rizika",   "Mangan (Mn)",            "mg/l",      "Mn"),
    ("konduktivita_ms_m",   "konduktivita_quote",       "konduktivita_klasifikace","Elektrická konduktivita","mS/m",      "konduktivita"),
    ("koliformni_ktj_100ml","koliformni_quote",         "koliformni_klasifikace",  "Koliformní bakterie",    "KTJ/100ml", "koliformni"),
    ("ecoli_ktj_100ml",     "ecoli_quote",              "ecoli_klasifikace",       "Escherichia coli",       "KTJ/100ml", "ecoli"),
]


def _limits_html(param_key: str, unit: str) -> str:
    """
    Renders human-readable risk thresholds for a parameter.

    Reads directly from WATER_RISK_THRESHOLDS — single source of truth.
    Example output for Ca (80/120 mg/l):
      Nízká <80 / Střední 80–120 / Vysoká ≥120 mg/l
    """
    thresholds = WATER_RISK_THRESHOLDS
    if param_key not in thresholds:
        return ""
    low, high = thresholds[param_key]
    # Format numbers: drop trailing .0 for readability (80.0 → 80, 0.2 → 0.2)
    def _fmt(v: float) -> str:
        return str(int(v)) if v == int(v) else str(v)
    u = _e(unit)
    return (
        f'<span class="lim-nizka">Nízká &lt;{_fmt(low)}</span> / '
        f'<span class="lim-stredni">Střední {_fmt(low)}\u2013{_fmt(high)}</span> / '
        f'<span class="lim-vysoka">Vysoká \u2265{_fmt(high)}</span>'
        f' <span style="color:#aaa">{u}</span>'
    )


def _assigned_limit_html(risk: str | None, param_key: str, unit: str) -> str:
    """
    Vrací limitní hodnotu přiřazené úrovně rizika.

    Příklady:
      Ca=171, Vysoká  → ≥ 120 mg/l
      Fe=0.04, Nízká  → < 0.2 mg/l
      Mn=0.5, Střední → 0.1 – 1.5 mg/l
    """
    thresholds = WATER_RISK_THRESHOLDS
    if risk is None or param_key not in thresholds:
        return ""
    low, high = thresholds[param_key]

    def _fmt(v: float) -> str:
        return str(int(v)) if v == int(v) else str(v)

    u = _e(unit)
    if risk == "Nízká":
        return f'<span class="lim-nizka">&lt; {_fmt(low)} {u}</span>'
    elif risk == "Střední":
        return f'<span class="lim-stredni">{_fmt(low)} – {_fmt(high)} {u}</span>'
    elif risk == "Vysoká":
        return f'<span class="lim-vysoka">&#8805; {_fmt(high)} {u}</span>'
    return ""


def _render_params_table(s: dict) -> str:
    rows = ""
    for val_key, quote_key, risk_key, label, unit, param_key in _PARAMS:
        val  = s.get(val_key)
        risk = s.get(risk_key)
        if val is None:
            val_html = '<span class="field-value null">—</span>'
        else:
            val_html = f'<b>{_e(str(val))}</b> <span style="color:#888;font-size:0.85em">{_e(unit)}</span>'
        rows += (
            f"<tr>"
            f'<td class="td-param">{_e(label)}</td>'
            f'<td class="td-value">{val_html}</td>'
            f'<td class="td-limits">{_limits_html(param_key, unit)}</td>'
            f'<td class="td-risk">{_risk_badge(risk)}</td>'
            f'<td class="td-quote">{_assigned_limit_html(risk, param_key, unit)}</td>'
            f"</tr>\n"
        )
    return (
        '<table class="params-table">\n'
        '<thead><tr>'
        '<th>Parametr</th><th>Hodnota</th><th>Limity rizika</th><th>Riziko</th><th>Limitní hodnoty stanoveného rizika</th>'
        '</tr></thead>\n'
        f'<tbody>{rows}</tbody>\n'
        '</table>\n'
    )

def _render_hardness(s: dict) -> str:
    tvrdost_mmol = s.get("tvrdost_mmol_l")
    tvrdost_dh   = s.get("tvrdost_dH")
    klasif       = s.get("klasifikace_tvrdosti")
    tvrdost_quote = s.get("tvrdost_mmol_l_quote")

    cards = ""
    if tvrdost_mmol is not None:
        cards += (
            f'<div class="hardness-card">'
            f'<div class="hardness-label">Tvrdost celková</div>'
            f'<div class="hardness-value">{_e(str(tvrdost_mmol))} <span style="font-size:0.75em;color:#555">mmol/l</span></div>'
            + (f'<div class="quote">{_e(tvrdost_quote)}</div>' if tvrdost_quote else "")
            + f'</div>\n'
        )
    if tvrdost_dh is not None:
        cards += (
            f'<div class="hardness-card">'
            f'<div class="hardness-label">Tvrdost (německé stupně)</div>'
            f'<div class="hardness-value">{_e(str(tvrdost_dh))} <span style="font-size:0.75em;color:#555">°dH</span></div>'
            f'</div>\n'
        )
    if klasif:
        cards += (
            f'<div class="hardness-card">'
            f'<div class="hardness-label">Klasifikace tvrdosti</div>'
            f'<div class="hardness-value" style="font-size:1em">'
            f'<span class="hardness-class">{_e(klasif)}</span>'
            f'</div>'
            f'</div>\n'
        )

    if not cards:
        return '<div style="color:#bbb;font-style:italic;font-size:0.85em">Tvrdost není k dispozici</div>'

    return f'<div class="hardness-row">{cards}</div>'

# ── Render jednoho vzorku ─────────────────────────────────────────────────────

def _render_sample(s: dict, idx: int) -> str:
    ref   = s.get("sample_ref") or f"Vzorek {idx+1}"
    name  = s.get("nazev_vzorku") or ""
    datum = s.get("datum_odberu") or ""

    anchor_id = f"sample-{_e(ref).replace(' ', '-')}"

    header_name = f'<span class="sample-name">{_e(name)}</span>' if name else ""
    header_date = f'<span class="sample-date">📅 Odběr: {_e(datum)}</span>' if datum else ""

    return (
        f'<div class="sample-card" id="{anchor_id}">\n'
        f'  <div class="sample-header">\n'
        f'    <div class="sample-id">{_e(ref)}</div>\n'
        f'    {header_name}\n'
        f'    {header_date}\n'
        f'  </div>\n'
        f'  <div class="sample-body">\n'
        f'    <div class="section">\n'
        f'      <div class="section-title">🧪 Parametry kvality vody</div>\n'
        + _render_params_table(s)
        + f'    </div>\n'
        f'    <div class="section">\n'
        f'      <div class="section-title">💧 Tvrdost vody</div>\n'
        + _render_hardness(s)
        + f'    </div>\n'
        f'  </div>\n'
        f'</div>\n'
    )

# ── Render celého dokumentu ───────────────────────────────────────────────────

def render_html(data: dict, source_name: str) -> str:
    proto   = data.get("protokol", {})
    samples = data.get("samples", [])

    cislo    = proto.get("cislo_protokolu") or "—"
    dat_vyst = proto.get("datum_vystaveni") or "—"
    dat_odb  = proto.get("datum_odberu") or "—"
    lab      = proto.get("laborator") or "—"
    zakaznik = proto.get("zakaznik") or "—"
    misto    = proto.get("misto_odberu") or "—"

    title = f"Protokol {_e(cislo)} · {_e(zakaznik)}"

    # Summary stats
    n_samples = len(samples)
    n_high_risk = sum(
        1 for s in samples
        if any(s.get(k) == "Vysoká" for k in
               ["Ca_klasifikace_rizika", "Fe_klasifikace_rizika",
                "Mn_klasifikace_rizika", "konduktivita_klasifikace"])
    )
    n_bio_issue = sum(
        1 for s in samples
        if (s.get("koliformni_ktj_100ml") or 0) > 0
        or (s.get("ecoli_ktj_100ml") or 0) > 0
    )

    summary_html = (
        f'<div class="summary-bar">\n'
        f'  <div class="summary-card"><div class="summary-num">{n_samples}</div>'
        f'<div class="summary-label">Vzorků</div></div>\n'
        f'  <div class="summary-card"><div class="summary-num">{n_high_risk}</div>'
        f'<div class="summary-label">Vzorků s vysokým rizikem (chemie)</div></div>\n'
        f'  <div class="summary-card"><div class="summary-num">{n_bio_issue}</div>'
        f'<div class="summary-label">Vzorků s biol. znečištěním</div></div>\n'
        f'</div>\n'
    )

    # TOC
    toc_items = ""
    for i, s in enumerate(samples):
        ref = s.get("sample_ref") or f"Vzorek {i+1}"
        anchor = f"sample-{escape(ref).replace(' ', '-')}"
        name = s.get("nazev_vzorku") or ""
        label = f"{_e(ref)}" + (f" – {_e(name)}" if name else "")
        toc_items += f'<a href="#{anchor}">{label}</a>'

    toc_html = (
        f'<div class="toc">\n'
        f'  <h3>Přehled vzorků</h3>\n'
        f'  <div class="toc-list">{toc_items}</div>\n'
        f'</div>\n'
    ) if toc_items else ""

    # Samples
    samples_html = "".join(_render_sample(s, i) for i, s in enumerate(samples))
    if not samples_html:
        samples_html = '<div style="color:#bbb;font-style:italic;padding:20px">Žádné vzorky</div>'

    return (
        "<!DOCTYPE html>\n"
        '<html lang="cs">\n'
        "<head>\n"
        '<meta charset="UTF-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        f"<title>{title}</title>\n"
        f"<style>{_CSS}</style>\n"
        "</head>\n"
        "<body>\n"
        f'<div class="header">\n'
        f'  <h1>🔵 Protokol o rozboru vody · {_e(cislo)}</h1>\n'
        f'  <div class="meta">\n'
        f'    <span>🏢 {_e(lab)}</span>\n'
        f'    <span>👤 {_e(zakaznik)}</span>\n'
        f'    <span>📍 {_e(misto)}</span>\n'
        f'    <span>📅 Odběr: {_e(dat_odb)}</span>\n'
        f'    <span>📋 Vystaveno: {_e(dat_vyst)}</span>\n'
        f'    <span>🧪 {n_samples} vzorek/vzorků</span>\n'
        f'  </div>\n'
        f'</div>\n'
        f'<div class="container">\n'
        + summary_html
        + toc_html
        + samples_html
        + f'  <div style="color:#aaa;font-size:0.75em;margin-top:8px">Zdroj JSON: {_e(source_name)}</div>\n'
        + '</div>\n'
        '<footer>Vygenerováno automaticky z JSON exportu · hydraulic_engineering_database</footer>\n'
        "</body>\n</html>"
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
    jsons = sorted(folder.glob("*.water.processed.json"))
    if not jsons:
        print(f"[export_water_html] Soubory *.water.processed.json nenalezeny v: {folder}")
        return
    ok = 0
    for jp in jsons:
        try:
            out = export_file(jp, out_dir)
            print(f"  OK  {jp.name}  ->  {out.name}")
            ok += 1
        except Exception as e:
            print(f"  ERR {jp.name}  --  {e}", file=sys.stderr)
    print(f"[export_water_html] Hotovo: {ok}/{len(jsons)}")


# ── CLI ───────────────────────────────────────────────────────────────────────

def main() -> None:
    ap = argparse.ArgumentParser(
        description="Konvertuje w_doc JSON na HTML pro validaci.",
    )
    ap.add_argument("path", help="JSON soubor nebo slozka s *.water.processed.json")
    ap.add_argument("--out", default=str(_DEFAULT_OUT),
                    help=f"Vystupni slozka (default: {_DEFAULT_OUT})")
    args = ap.parse_args()

    target  = Path(args.path)
    out_dir = Path(args.out)

    if target.is_dir():
        print(f"[export_water_html] {target}  ->  {out_dir}")
        export_folder(target, out_dir)
    elif target.is_file() and target.suffix.lower() == ".json":
        out = export_file(target, out_dir)
        print(f"[export_water_html] Hotovo: {out}")
    else:
        print(f"[export_water_html] CHYBA: {target} neni JSON ani slozka", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
