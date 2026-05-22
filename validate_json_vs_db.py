"""
validate_json_vs_db.py
======================
Сравнивает JSON-файлы (результат парсинга) с данными в SQLite БД (hydro.db).

Для каждого документа проверяет:
  - Documents: назев_акce, zpracovatel, spolecnost, datum, typ_zpravy
  - Boreholes: все поля паспорта скважины
  - BoreholeWaterLevels: наражённые горизонты
  - Yields: дебиты
  - PumpTests: гидродинамические испытания
  - GeologicalProfile: геологические профили

Использование:
    python validate_json_vs_db.py
    python validate_json_vs_db.py --db PATH_TO_DB --json-dir PATH_TO_JSON

Результат: консольный отчёт + файл validation_report.txt
"""

import json
import os
import sqlite3
import argparse
import sys
from pathlib import Path
from datetime import datetime

# ──────────────────────────────────────────────────────────────────────────────
# Конфигурация путей
# ──────────────────────────────────────────────────────────────────────────────
BASE_DIR = Path(r"D:\hydraulic_engineering_database")
DEFAULT_DB = BASE_DIR / "db" / "hydro.db"
DEFAULT_JSON_DIR = BASE_DIR / "data" / "processed"

# Целевые файлы (из скриншота)
TARGET_FILES = [
    "doc4.json",
]

# ──────────────────────────────────────────────────────────────────────────────
# Утилиты
# ──────────────────────────────────────────────────────────────────────────────

def _norm(v):
    """Нормализует значение для сравнения: None, пустая строка → None."""
    if v is None or (isinstance(v, str) and v.strip() == ""):
        return None
    if isinstance(v, float):
        # Округляем до 6 знаков, чтобы избежать float-шума
        return round(v, 6)
    return v


def _eq(a, b) -> bool:
    """Сравнение двух значений с нормализацией."""
    na, nb = _norm(a), _norm(b)
    if na is None and nb is None:
        return True
    if na is None or nb is None:
        return False
    # Числовое сравнение с допуском
    try:
        fa, fb = float(na), float(nb)
        return abs(fa - fb) < 1e-4
    except (TypeError, ValueError):
        return str(na).strip() == str(nb).strip()


def _fmt(v):
    """Форматирование значения для отчёта."""
    if v is None:
        return "NULL"
    return repr(v)


# ──────────────────────────────────────────────────────────────────────────────
# Загрузка данных из БД
# ──────────────────────────────────────────────────────────────────────────────

def load_db(db_path: Path) -> dict:
    """Загружает все данные из БД в словарь, ключ — doc_id и well_id."""
    if not db_path.exists():
        print(f"[ERROR] БД не найдена: {db_path}", file=sys.stderr)
        sys.exit(1)

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    db = {
        "documents": {},
        "boreholes": {},
        "water_levels": {},  # well_id → sorted list of hladina_m
        "yields": {},
        "pump_tests": {},
        "geo_profiles": {},  # well_id → sorted list of layers
    }

    # Documents
    for row in cur.execute("SELECT * FROM Documents"):
        db["documents"][row["doc_id"]] = dict(row)

    # Boreholes
    for row in cur.execute("SELECT * FROM Boreholes"):
        db["boreholes"][row["well_id"]] = dict(row)

    # BoreholeWaterLevels
    for row in cur.execute(
        "SELECT well_id, hladina_m, poradi FROM BoreholeWaterLevels ORDER BY well_id, poradi"
    ):
        db["water_levels"].setdefault(row["well_id"], []).append(row["hladina_m"])

    # Yields
    for row in cur.execute("SELECT * FROM Yields"):
        db["yields"].setdefault(row["well_id"], []).append(dict(row))

    # PumpTests
    for row in cur.execute("SELECT * FROM PumpTests ORDER BY well_id, test_id"):
        db["pump_tests"].setdefault(row["well_id"], []).append(dict(row))

    # GeologicalProfile
    for row in cur.execute(
        "SELECT * FROM GeologicalProfile ORDER BY well_id, hloubka_od_m"
    ):
        db["geo_profiles"].setdefault(row["well_id"], []).append(dict(row))

    conn.close()
    return db


# ──────────────────────────────────────────────────────────────────────────────
# Валидация одного документа
# ──────────────────────────────────────────────────────────────────────────────

class ValidationReport:
    def __init__(self, filename: str):
        self.filename = filename
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.ok_count: int = 0

    def error(self, msg: str):
        self.errors.append(f"  ❌ {msg}")

    def warn(self, msg: str):
        self.warnings.append(f"  ⚠️  {msg}")

    def ok(self):
        self.ok_count += 1

    def summary(self) -> str:
        lines = [f"\n{'='*70}"]
        lines.append(f"📄 {self.filename}")
        lines.append(f"   Совпадений: {self.ok_count} | Ошибок: {len(self.errors)} | Предупреждений: {len(self.warnings)}")
        if self.errors:
            lines.append("\n  ОШИБКИ (данные не совпадают с БД):")
            lines.extend(self.errors)
        if self.warnings:
            lines.append("\n  ПРЕДУПРЕЖДЕНИЯ:")
            lines.extend(self.warnings)
        if not self.errors and not self.warnings:
            lines.append("  ✅ Все проверенные поля совпадают с БД")
        lines.append(f"{'='*70}")
        return "\n".join(lines)


def validate_document(json_path: Path, db: dict) -> ValidationReport:
    rpt = ValidationReport(json_path.name)

    # Загрузка JSON
    try:
        with open(json_path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        rpt.error(f"Не удалось загрузить JSON: {e}")
        return rpt

    doc_meta = data.get("document", {})
    wells_json = data.get("wells", [])

    # ── 1. Найти doc_id в БД ──────────────────────────────────────────────────
    # Ищем по совпадению nazev_akce или source_filename
    nazev = doc_meta.get("nazev_akce", "")
    fname_stem = json_path.stem

    doc_db = None
    doc_id = None
    for did, ddoc in db["documents"].items():
        sf = ddoc.get("source_filename", "") or ""
        na = ddoc.get("nazev_akce", "") or ""
        if fname_stem in sf or sf.replace(".pdf", "") == fname_stem or na == nazev:
            doc_db = ddoc
            doc_id = did
            break

    if doc_db is None:
        # Попробуем мягкий поиск по части nazev_akce
        for did, ddoc in db["documents"].items():
            na = ddoc.get("nazev_akce", "") or ""
            if nazev and nazev[:30] in na:
                doc_db = ddoc
                doc_id = did
                break

    if doc_db is None:
        rpt.warn(f"Документ не найден в таблице Documents (nazev_akce='{nazev[:60]}'). "
                 "Возможно, ещё не загружен в БД.")
        # Валидируем только скважины по well_id
    else:
        # ── 2. Метаданные документа ───────────────────────────────────────────
        for field in ["nazev_akce", "zpracovatel", "spolecnost", "datum", "typ_zpravy"]:
            jval = doc_meta.get(field)
            dval = doc_db.get(field)
            if _eq(jval, dval):
                rpt.ok()
            else:
                rpt.error(
                    f"Documents.{field}: JSON={_fmt(jval)} ≠ DB={_fmt(dval)}"
                )

    # ── 3. Скважины ───────────────────────────────────────────────────────────
    if not wells_json:
        rpt.warn("wells[] пуст в JSON — нечего валидировать")
        return rpt

    json_well_ids = [w.get("well_id") for w in wells_json]
    db_well_ids_for_doc = set()
    if doc_id:
        db_well_ids_for_doc = {
            wid for wid, bh in db["boreholes"].items()
            if bh.get("doc_id") == doc_id
        }

    # Проверяем наличие в БД
    for wid in json_well_ids:
        if wid not in db["boreholes"]:
            rpt.warn(f"Скважина '{wid}' есть в JSON, но отсутствует в Boreholes")

    for well_json in wells_json:
        wid = well_json.get("well_id")
        if not wid or wid not in db["boreholes"]:
            continue

        bh_db = db["boreholes"][wid]

        # ── 3a. Паспорт скважины ──────────────────────────────────────────────
        borehole_fields = [
            ("typ_studny", "typ_studny"),
            ("lokalita", "lokalita"),
            ("hloubka_vrtu_m", "hloubka_vrtu_m"),
            ("vystroj_material", "vystroj_material"),
            ("vystroj_dimenze_mm", "vystroj_dimenze_mm"),
            ("perforace_vypaznice", "perforace_vypaznice"),
            ("zhlavi_typ", "zhlavi_typ"),
            ("zhlavi_material", "zhlavi_material"),
            ("narazena_hladina_m", "narazena_hladina_m"),
            ("ustaljena_hladina_m", "ustaljena_hladina_m"),
            ("doporucena_hloubka_cerpadla_m", "doporucena_hloubka_cerpadla_m"),
        ]
        for jf, dbf in borehole_fields:
            jval = well_json.get(jf)
            dval = bh_db.get(dbf)
            if _eq(jval, dval):
                rpt.ok()
            else:
                rpt.error(
                    f"Boreholes['{wid}'].{dbf}: JSON={_fmt(jval)} ≠ DB={_fmt(dval)}"
                )

        # ── 3b. BoreholeWaterLevels ───────────────────────────────────────────
        # Парсим JSON narazena_hladina_m → список float
        raw_nar = well_json.get("narazena_hladina_m")
        json_levels = []
        if raw_nar:
            import re
            parts = re.split(r"[;,\s]+", str(raw_nar).replace(",", "."))
            for p in parts:
                try:
                    json_levels.append(round(float(p), 4))
                except ValueError:
                    pass

        db_levels = [round(v, 4) for v in db["water_levels"].get(wid, [])]

        if json_levels or db_levels:
            if sorted(json_levels) == sorted(db_levels):
                rpt.ok()
            else:
                rpt.error(
                    f"BoreholeWaterLevels['{wid}']: JSON={json_levels} ≠ DB={db_levels}"
                )

        # ── 3c. Yields ────────────────────────────────────────────────────────
        yields_json = well_json.get("yields", {})
        if yields_json:
            db_yields_list = db["yields"].get(wid, [])
            if not db_yields_list:
                # Проверяем: есть ли хоть одно ненулевое значение в JSON
                yield_fields = [
                    "vydatnost_prumerna_ls", "vydatnost_prumerna_m3_den",
                    "vydatnost_max_ls", "vydatnost_max_m3_mes", "vydatnost_max_m3_rok"
                ]
                has_data = any(
                    yields_json.get(f) is not None for f in yield_fields
                )
                if has_data:
                    rpt.warn(f"Yields['{wid}']: данные есть в JSON, но запись отсутствует в БД")
            else:
                db_y = db_yields_list[0]
                yield_fields = [
                    "vydatnost_prumerna_ls", "vydatnost_prumerna_m3_den",
                    "vydatnost_max_ls", "vydatnost_max_m3_mes", "vydatnost_max_m3_rok"
                ]
                for yf in yield_fields:
                    jval = yields_json.get(yf)
                    dval = db_y.get(yf)
                    if _eq(jval, dval):
                        rpt.ok()
                    else:
                        rpt.error(
                            f"Yields['{wid}'].{yf}: JSON={_fmt(jval)} ≠ DB={_fmt(dval)}"
                        )

        # ── 3d. PumpTests ─────────────────────────────────────────────────────
        pump_tests_json = well_json.get("pump_tests", [])
        db_pts = db["pump_tests"].get(wid, [])

        if len(pump_tests_json) != len(db_pts):
            rpt.warn(
                f"PumpTests['{wid}']: количество записей JSON={len(pump_tests_json)} ≠ DB={len(db_pts)}"
            )
        else:
            pt_fields = [
                "datum_zkousky", "typ_zkousky", "staticka_hladina_m",
                "snizeni_max_m", "hladina_po_zk_m", "doba_zkousky_min",
                "cerpadlo_hloubka_m", "cerpadlo_prutok_m3_h",
                "cerpadlo_prutok_ls", "hodnoceni",
            ]
            for i, (pt_j, pt_db) in enumerate(zip(pump_tests_json, db_pts)):
                for pf in pt_fields:
                    jval = pt_j.get(pf)
                    dval = pt_db.get(pf)
                    if not _eq(jval, dval):
                        rpt.error(
                            f"PumpTests['{wid}'][{i}].{pf}: JSON={_fmt(jval)} ≠ DB={_fmt(dval)}"
                        )
                    else:
                        rpt.ok()

        # ── 3e. GeologicalProfile ─────────────────────────────────────────────
        geo_json = well_json.get("geological_profile", [])
        db_geo = db["geo_profiles"].get(wid, [])

        if len(geo_json) != len(db_geo):
            rpt.warn(
                f"GeologicalProfile['{wid}']: слоёв JSON={len(geo_json)} ≠ DB={len(db_geo)}"
            )
        else:
            geo_fields = ["hloubka_od_m", "hloubka_do_m", "popis", "material_typ"]
            for i, (gl_j, gl_db) in enumerate(zip(
                sorted(geo_json, key=lambda x: x.get("hloubka_od_m", 0)),
                sorted(db_geo, key=lambda x: x.get("hloubka_od_m", 0))
            )):
                for gf in geo_fields:
                    jval = gl_j.get(gf)
                    dval = gl_db.get(gf)
                    if not _eq(jval, dval):
                        rpt.error(
                            f"GeologicalProfile['{wid}'][layer {i+1}].{gf}: "
                            f"JSON={_fmt(jval)} ≠ DB={_fmt(dval)}"
                        )
                    else:
                        rpt.ok()

    return rpt


# ──────────────────────────────────────────────────────────────────────────────
# Главная функция
# ──────────────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Валидация JSON-парсинга vs SQLite БД (hydro.db)"
    )
    parser.add_argument(
        "--db", default=str(DEFAULT_DB),
        help=f"Путь к hydro.db (по умолчанию: {DEFAULT_DB})"
    )
    parser.add_argument(
        "--json-dir", default=str(DEFAULT_JSON_DIR),
        help=f"Папка с JSON-файлами (по умолчанию: {DEFAULT_JSON_DIR})"
    )
    parser.add_argument(
        "--files", nargs="*", default=None,
        help="Конкретные файлы для проверки (имена без пути). "
             "По умолчанию — 4 файла из скриншота."
    )
    parser.add_argument(
        "--all", action="store_true",
        help="Валидировать все JSON-файлы в папке"
    )
    args = parser.parse_args()

    db_path = Path(args.db)
    json_dir = Path(args.json_dir)

    print(f"\n🔍 Загрузка БД: {db_path}")
    db = load_db(db_path)
    print(f"   Документов в БД: {len(db['documents'])}")
    print(f"   Скважин в БД:    {len(db['boreholes'])}")

    # Определяем файлы для проверки
    if args.all:
        files_to_check = list(json_dir.glob("*.json"))
    elif args.files:
        files_to_check = [json_dir / f for f in args.files]
    else:
        files_to_check = [json_dir / f for f in TARGET_FILES]

    # Проверяем существование
    files_to_check = [f for f in files_to_check if f.suffix == ".json"]
    missing = [f for f in files_to_check if not f.exists()]
    if missing:
        for m in missing:
            print(f"[WARN] Файл не найден: {m}", file=sys.stderr)
    files_to_check = [f for f in files_to_check if f.exists()]

    if not files_to_check:
        print("[ERROR] Нет файлов для проверки", file=sys.stderr)
        sys.exit(1)

    print(f"\n📁 Файлов для валидации: {len(files_to_check)}")

    # Валидация
    reports = []
    total_errors = 0
    total_warnings = 0
    total_ok = 0

    for json_path in files_to_check:
        rpt = validate_document(json_path, db)
        reports.append(rpt)
        total_errors += len(rpt.errors)
        total_warnings += len(rpt.warnings)
        total_ok += rpt.ok_count

    # Итоговый отчёт
    output_lines = []
    output_lines.append(f"\n{'#'*70}")
    output_lines.append(f"  ОТЧЁТ ВАЛИДАЦИИ JSON ↔ БД")
    output_lines.append(f"  Дата: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    output_lines.append(f"  БД: {db_path}")
    output_lines.append(f"{'#'*70}")

    for rpt in reports:
        output_lines.append(rpt.summary())

    output_lines.append(f"\n{'#'*70}")
    output_lines.append(f"  ИТОГО по всем файлам:")
    output_lines.append(f"  ✅ Совпадений: {total_ok}")
    output_lines.append(f"  ❌ Ошибок:     {total_errors}")
    output_lines.append(f"  ⚠️  Предупреждений: {total_warnings}")

    if total_errors == 0:
        output_lines.append(f"\n  🎉 ВСЕ ДАННЫЕ СОВПАДАЮТ С БД")
    else:
        output_lines.append(f"\n  ⚠️  ОБНАРУЖЕНЫ РАСХОЖДЕНИЯ — требуется проверка")
    output_lines.append(f"{'#'*70}")

    full_report = "\n".join(output_lines)
    print(full_report)

    # Сохранение отчёта
    report_path = BASE_DIR / "validation_report.txt"
    try:
        with open(report_path, "w", encoding="utf-8") as f:
            f.write(full_report)
        print(f"\n📄 Отчёт сохранён: {report_path}")
    except Exception as e:
        print(f"[WARN] Не удалось сохранить отчёт: {e}")

    sys.exit(1 if total_errors > 0 else 0)


if __name__ == "__main__":
    main()
