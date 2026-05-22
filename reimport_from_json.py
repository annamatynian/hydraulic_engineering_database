"""
reimport_from_json.py — Повторный импорт данных из JSON в БД.

НАЗНАЧЕНИЕ:
    JSON-файлы в data/processed/ являются ИСТОЧНИКОМ ИСТИНЫ.
    Этот скрипт удаляет старые данные из БД по doc_id и записывает
    свежие данные из JSON, обходя блокировку INSERT OR IGNORE на Documents.

ПРИЧИНЫ РАСХОЖДЕНИЙ JSON ↔ БД:
    1. INSERT OR IGNORE на Documents блокирует перезапись при повторном парсе
    2. INSERT (без REPLACE) на GeologicalProfile/PumpTests создаёт дубли
    3. Старые данные в БД написаны другой версией пайплайна (без нормализации)

ЗАПУСК:
    python reimport_from_json.py                    # все JSON из data/processed/
    python reimport_from_json.py --file "závěrečná" # один файл (часть имени)
    python reimport_from_json.py --db db/hydro.db   # другая БД
"""

import argparse
import hashlib
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data" / "processed"
DB_PATH  = BASE_DIR / "db" / "hydro.db"

sys.path.insert(0, str(BASE_DIR))

from src.db_write import write_to_db
from src.models import (
    BoreholeModel,
    DocumentModel,
    GeologicalLayerModel,
    PumpTestModel,
    TimeSeriesPointModel,
    WaterLevelModel,
    YieldModel,
)
from src.validate import (
    ExtractionMeta,
    ValidatedDoc,
    ValidatedPumpTest,
    ValidatedWell,
)


# ── Парсинг JSON → ValidatedDoc ───────────────────────────────────────────────

def load_json_as_validated(json_path: Path) -> ValidatedDoc:
    """Загружает JSON и конвертирует в ValidatedDoc используя реальные модели."""
    raw       = json.loads(json_path.read_text(encoding="utf-8"))
    file_hash = hashlib.sha256(json_path.read_bytes()).hexdigest()
    doc_id    = file_hash[:12]

    meta = ExtractionMeta(
        model_version="reimport_v1",
        pipeline_version="reimport_v1",
        parser_used="reimport",
        processed_by_fallback=False,
    )

    # --- DocumentModel ---
    d = raw.get("document", {})
    document = DocumentModel(
        doc_id=doc_id,
        file_hash=file_hash,
        nazev_akce=d.get("nazev_akce"),
        zpracovatel=d.get("zpracovatel"),
        spolecnost=d.get("spolecnost"),
        datum=d.get("datum"),
        typ_zpravy=d.get("typ_zpravy"),
        source_filename=json_path.stem,
        ingestion_ts=datetime.now(timezone.utc),
        pipeline_version="reimport_v1",
    )

    # --- Wells ---
    wells_out = []
    for w in raw.get("wells", []):
        well_id = w.get("well_id", "UNKNOWN")
        vw = _parse_well(w, well_id, doc_id)
        if vw:
            wells_out.append(vw)

    return ValidatedDoc(
        document=document,
        wells=wells_out,
        extraction_meta=meta,
    )


def _parse_well(w: dict, well_id: str, doc_id: str) -> ValidatedWell | None:
    # Borehole
    try:
        borehole = BoreholeModel(
            well_id=well_id,
            doc_id=doc_id,
            typ_studny=w.get("typ_studny"),
            lokalita=w.get("lokalita"),
            hloubka_vrtu_m=w.get("hloubka_vrtu_m"),
            vystroj_material=w.get("vystroj_material"),
            vystroj_dimenze_mm=w.get("vystroj_dimenze_mm"),
            perforace_vypaznice=w.get("perforace_vypaznice"),
            zhlavi_typ=w.get("zhlavi_typ"),
            zhlavi_material=w.get("zhlavi_material"),
            doporucena_hloubka_cerpadla_m=w.get("doporucena_hloubka_cerpadla_m"),
            narazena_hladina_m=w.get("narazena_hladina_m"),
            narazena_min_m=w.get("narazena_min_m"),
            narazena_max_m=w.get("narazena_max_m"),
            ustaljena_hladina_m=w.get("ustaljena_hladina_m"),
        )
    except Exception as e:
        print(f"    ⚠️  BoreholeModel {well_id}: {e}", flush=True)
        return None

    # Water levels — из поля narazene_hladiny или из narazena_hladina_m текстом
    water_levels = []
    raw_levels = w.get("narazene_hladiny", [])
    if raw_levels:
        for i, lv in enumerate(raw_levels, 1):
            val = lv if isinstance(lv, (int, float)) else (
                lv.get("hladina_m") if isinstance(lv, dict) else None
            )
            if val is not None:
                try:
                    water_levels.append(WaterLevelModel(
                        well_id=well_id, hladina_m=float(val), poradi=i
                    ))
                except Exception:
                    pass
    elif w.get("narazena_hladina_m"):
        # Парсим из текстового поля "5,0; 18,0; 40,0"
        from src.sanitize import parse_narazena_hladina
        lvls = parse_narazena_hladina(w["narazena_hladina_m"])
        for i, val in enumerate(lvls, 1):
            if val is not None:
                try:
                    water_levels.append(WaterLevelModel(
                        well_id=well_id, hladina_m=val, poradi=i
                    ))
                except Exception:
                    pass

    # Yields
    yields = None
    ydata = w.get("yields")
    if ydata:
        try:
            yields = YieldModel(
                well_id=well_id,
                vydatnost_prumerna_ls=ydata.get("vydatnost_prumerna_ls"),
                vydatnost_prumerna_m3_den=ydata.get("vydatnost_prumerna_m3_den"),
                vydatnost_max_ls=ydata.get("vydatnost_max_ls"),
                vydatnost_max_m3_mes=ydata.get("vydatnost_max_m3_mes"),
                vydatnost_max_m3_rok=ydata.get("vydatnost_max_m3_rok"),
            )
        except Exception as e:
            print(f"    ⚠️  YieldModel {well_id}: {e}", flush=True)

    # PumpTests
    pump_tests = []
    for pt in w.get("pump_tests", []):
        try:
            pt_model = PumpTestModel(
                well_id=well_id,
                datum_zkousky=pt.get("datum_zkousky"),
                typ_zkousky=pt.get("typ_zkousky"),
                staticka_hladina_m=pt.get("staticka_hladina_m"),
                snizeni_max_m=pt.get("snizeni_max_m"),
                hladina_po_zk_m=pt.get("hladina_po_zk_m"),
                doba_zkousky_min=pt.get("doba_zkousky_min"),
                cerpadlo_hloubka_m=pt.get("cerpadlo_hloubka_m"),
                cerpadlo_prutok_m3_h=pt.get("cerpadlo_prutok_m3_h"),
                cerpadlo_prutok_ls=pt.get("cerpadlo_prutok_ls"),
                hodnoceni=pt.get("hodnoceni"),
            )
            ts_list = []
            for ts in pt.get("time_series", []):
                try:
                    ts_list.append(TimeSeriesPointModel(
                        cas_min=ts.get("cas_min"),
                        hladina_m=ts.get("hladina_m"),
                        Q_ls=ts.get("Q_ls"),
                    ))
                except Exception:
                    pass
            pump_tests.append(ValidatedPumpTest(pump_test=pt_model, time_series=ts_list))
        except Exception as e:
            print(f"    ⚠️  PumpTestModel {well_id}: {e}", flush=True)

    # GeologicalProfile
    geo = []
    for layer in w.get("geological_profile", []):
        try:
            geo.append(GeologicalLayerModel(
                well_id=well_id,
                hloubka_od_m=layer.get("hloubka_od_m"),
                hloubka_do_m=layer.get("hloubka_do_m"),
                popis=layer.get("popis"),
                material_typ=layer.get("material_typ"),
            ))
        except Exception as e:
            print(f"    ⚠️  GeologicalLayer {well_id}: {e}", flush=True)

    return ValidatedWell(
        borehole=borehole,
        water_levels=water_levels,
        yields=yields,
        pump_tests=pump_tests,
        geological_profile=geo,
    )


# ── Удаление старых данных по doc_id ─────────────────────────────────────────

def delete_doc_from_db(conn: sqlite3.Connection, doc_id: str) -> int:
    """
    Каскадно удаляет все данные документа. Возвращает кол-во удалённых скважин.
    Порядок важен: сначала дочерние таблицы, потом родительские.
    """
    cur = conn.cursor()
    cur.execute("SELECT well_id FROM Boreholes WHERE doc_id = ?", (doc_id,))
    well_ids = [r[0] for r in cur.fetchall()]

    if well_ids:
        ph = ",".join("?" * len(well_ids))
        cur.execute(
            f"DELETE FROM TestTimeSeries WHERE test_id IN "
            f"(SELECT test_id FROM PumpTests WHERE well_id IN ({ph}))", well_ids
        )
        cur.execute(f"DELETE FROM PumpTests           WHERE well_id IN ({ph})", well_ids)
        cur.execute(f"DELETE FROM BoreholeWaterLevels WHERE well_id IN ({ph})", well_ids)
        cur.execute(f"DELETE FROM Yields              WHERE well_id IN ({ph})", well_ids)
        cur.execute(f"DELETE FROM GeologicalProfile   WHERE well_id IN ({ph})", well_ids)
        cur.execute(f"DELETE FROM Boreholes           WHERE well_id IN ({ph})", well_ids)

    cur.execute("DELETE FROM Documents WHERE doc_id = ?", (doc_id,))
    conn.commit()
    print(f"  [delete] doc_id={doc_id}: удалено {len(well_ids)} скважин", flush=True)
    return len(well_ids)


def find_existing_doc_id(conn: sqlite3.Connection, stem: str) -> str | None:
    """Ищет doc_id по source_filename в БД."""
    cur = conn.cursor()
    # Точное совпадение
    cur.execute("SELECT doc_id FROM Documents WHERE source_filename = ?", (stem,))
    row = cur.fetchone()
    if row:
        return row[0]
    # Частичное совпадение (первые 40 символов)
    prefix = stem[:40]
    cur.execute(
        "SELECT doc_id FROM Documents WHERE source_filename LIKE ?",
        (f"%{prefix}%",)
    )
    row = cur.fetchone()
    return row[0] if row else None


# ── Главный цикл ─────────────────────────────────────────────────────────────

def reimport_file(json_path: Path, db_path: Path) -> dict:
    print(f"\n{'='*60}", flush=True)
    print(f"  Файл: {json_path.name}", flush=True)

    # 1. Загрузить JSON
    try:
        vdoc = load_json_as_validated(json_path)
    except Exception as e:
        import traceback
        print(f"  ❌ Ошибка парсинга JSON: {e}", flush=True)
        traceback.print_exc()
        return {"file": json_path.name, "status": "error", "msg": str(e)}

    print(f"  JSON: doc_id={vdoc.document.doc_id}, "
          f"скважин={len(vdoc.wells)}", flush=True)

    # 2. Найти и удалить старые данные
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys = OFF")

    existing = find_existing_doc_id(conn, json_path.stem)
    if not existing:
        # Попробуем по новому file_hash
        cur = conn.cursor()
        cur.execute(
            "SELECT doc_id FROM Documents WHERE file_hash = ?",
            (vdoc.document.file_hash,)
        )
        row = cur.fetchone()
        existing = row[0] if row else None

    if existing:
        print(f"  Найден в БД: doc_id={existing} → удаляем...", flush=True)
        delete_doc_from_db(conn, existing)
    else:
        print(f"  Не найден в БД — добавляем как новый", flush=True)

    conn.execute("PRAGMA foreign_keys = ON")
    conn.close()

    # 3. Записать заново
    try:
        stats = write_to_db(vdoc, db_path=db_path)
        if stats.ok:
            print(f"  ✅ OK: {stats}", flush=True)
            return {"file": json_path.name, "status": "ok", "stats": str(stats)}
        else:
            print(f"  ❌ Ошибки записи: {stats.errors}", flush=True)
            return {"file": json_path.name, "status": "error", "msg": str(stats.errors)}
    except Exception as e:
        import traceback
        print(f"  ❌ Исключение: {e}", flush=True)
        traceback.print_exc()
        return {"file": json_path.name, "status": "error", "msg": str(e)}


def main():
    parser = argparse.ArgumentParser(description="Reimport JSON → SQLite")
    parser.add_argument("--file", help="Часть имени JSON файла")
    parser.add_argument("--db", default=str(DB_PATH), help="Путь к БД")
    parser.add_argument("--dry-run", action="store_true",
                        help="Только показать что будет сделано, без изменений")
    args = parser.parse_args()

    db_path = Path(args.db)
    print(f"БД: {db_path}", flush=True)

    if not db_path.exists():
        print(f"❌ БД не найдена: {db_path}")
        sys.exit(1)

    if args.file:
        json_files = [f for f in DATA_DIR.glob("*.json") if args.file in f.name]
        if not json_files:
            print(f"❌ Файл с '{args.file}' не найден в {DATA_DIR}")
            sys.exit(1)
    else:
        json_files = sorted(DATA_DIR.glob("*.json"))

    print(f"Файлов для реимпорта: {len(json_files)}", flush=True)
    for f in json_files:
        print(f"  - {f.name}", flush=True)

    if args.dry_run:
        print("\n[dry-run] Выход без изменений")
        return

    results = []
    for jf in json_files:
        results.append(reimport_file(jf, db_path))

    print(f"\n{'='*60}", flush=True)
    print("ИТОГО:", flush=True)
    ok  = [r for r in results if r["status"] == "ok"]
    err = [r for r in results if r["status"] == "error"]
    print(f"  ✅ Успешно: {len(ok)}", flush=True)
    print(f"  ❌ Ошибок:  {len(err)}", flush=True)
    for r in err:
        print(f"     - {r['file']}: {r['msg']}", flush=True)


if __name__ == "__main__":
    main()
