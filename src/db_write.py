"""
db_write.py — Запись ValidatedDoc в SQLite БД.

Принципы (PIPELINE_PLAN.md, Этап 6):
  - Атомарность: вся запись одного документа — одна транзакция (всё или ничего)
  - Идемпотентность: повторная обработка того же file_hash не создаёт дубликат
    (Documents: INSERT OR IGNORE по UNIQUE file_hash)
  - Параметризованные запросы: SQL-инъекция через поля JSON невозможна
  - Аудит: каждая успешная запись фиксируется в ExtractionHistory

Использование:
    from src.db_write import write_to_db
    stats = write_to_db(validated_doc, db_path="db/hydro.db")
    print(stats)
"""

from __future__ import annotations

import html
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from src.db_schema import DEFAULT_DB, create_schema
from src.validate import ExtractionMeta, ValidatedDoc, ValidatedPumpTest, ValidatedWell
from src.models import WaterAnalysisProtocolModel, WaterAnalysisSampleModel


# ── Статистика записи ─────────────────────────────────────────────────────────

@dataclass
class WriteStats:
    documents:           int = 0
    boreholes:           int = 0
    water_levels:        int = 0
    yields:              int = 0
    pump_tests:          int = 0
    time_series_points:  int = 0
    geological_layers:   int = 0
    water_protocols:     int = 0
    water_samples:       int = 0
    skipped_duplicates:  int = 0
    errors:              list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return len(self.errors) == 0

    def __str__(self) -> str:
        return (
            f"WriteStats("
            f"docs={self.documents}, "
            f"boreholes={self.boreholes}, "
            f"water_levels={self.water_levels}, "
            f"yields={self.yields}, "
            f"pump_tests={self.pump_tests}, "
            f"ts_points={self.time_series_points}, "
            f"geo_layers={self.geological_layers}, "
            f"water_protocols={self.water_protocols}, "
            f"water_samples={self.water_samples}, "
            f"skipped={self.skipped_duplicates}, "
            f"errors={len(self.errors)})"
        )


# ── Вспомогательные функции ───────────────────────────────────────────────────

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _insert_history(
    cur: sqlite3.Cursor,
    *,
    well_id: Optional[str],
    table_name: str,
    field_name: str,
    new_value: Optional[str],
    meta: ExtractionMeta,
) -> None:
    cur.execute(
        """
        INSERT INTO ExtractionHistory
            (well_id, table_name, field_name, old_value, new_value,
             changed_by, model_version, pipeline_version, ts)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            well_id, table_name, field_name,
            None, new_value, "auto",
            meta.model_version, meta.pipeline_version, _now(),
        ),
    )


# ── Запись отдельных сущностей ────────────────────────────────────────────────

def _write_document(
    cur: sqlite3.Cursor,
    vdoc: ValidatedDoc,
    stats: WriteStats,
    ocr_cache_path: Optional[str] = None,
) -> bool:
    d = vdoc.document
    cur.execute(
        """
        INSERT OR IGNORE INTO Documents
            (doc_id, file_hash, nazev_akce, zpracovatel, spolecnost,
             datum, typ_zpravy, source_filename, ingestion_ts, pipeline_version,
             ocr_cache_path)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            d.doc_id, d.file_hash, d.nazev_akce, d.zpracovatel, d.spolecnost,
            d.datum, d.typ_zpravy, d.source_filename,
            d.ingestion_ts.isoformat() if d.ingestion_ts else _now(),
            d.pipeline_version,
            ocr_cache_path,
        ),
    )
    if cur.rowcount == 1:
        stats.documents += 1
        return True
    else:
        stats.skipped_duplicates += 1
        print(
            f"[db_write] Дубликат пропущен: doc_id={d.doc_id} "
            f"(file_hash уже в базе)",
            flush=True,
        )
        return False


def _write_borehole(
    cur: sqlite3.Cursor,
    vw: ValidatedWell,
    meta: ExtractionMeta,
    stats: WriteStats,
) -> None:
    b = vw.borehole
    cur.execute(
        """
        INSERT OR REPLACE INTO Boreholes
            (well_id, doc_id, typ_studny, lokalita, hloubka_vrtu_m,
             vystroj_material, vystroj_dimenze_mm, perforace_vypaznice,
             zhlavi_typ, zhlavi_material, doporucena_hloubka_cerpadla_m,
             narazena_hladina_m, narazena_min_m, narazena_max_m,
             ustaljena_hladina_m)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            b.well_id, b.doc_id, b.typ_studny, b.lokalita, b.hloubka_vrtu_m,
            b.vystroj_material, b.vystroj_dimenze_mm, b.perforace_vypaznice,
            b.zhlavi_typ, b.zhlavi_material, b.doporucena_hloubka_cerpadla_m,
            b.narazena_hladina_m, b.narazena_min_m, b.narazena_max_m,
            b.ustaljena_hladina_m,
        ),
    )
    stats.boreholes += 1
    _insert_history(
        cur, well_id=b.well_id, table_name="Boreholes", field_name="*",
        new_value=f"hloubka={b.hloubka_vrtu_m}m typ={b.typ_studny} "
                  f"narazena_min={b.narazena_min_m} narazena_max={b.narazena_max_m}",
        meta=meta,
    )


def _write_water_levels(
    cur: sqlite3.Cursor,
    vw: ValidatedWell,
    meta: ExtractionMeta,
    stats: WriteStats,
) -> None:
    """
    Записывает горизонты наражения в BoreholeWaterLevels.

    Перед записью удаляем старые горизонты для этой скважины —
    INSERT OR REPLACE на Boreholes мог перезаписать скважину,
    поэтому горизонты тоже обновляем.
    WHY DELETE + INSERT: горизонты не имеют уникального ключа кроме
    (well_id, poradi), и количество горизонтов может измениться при
    повторной обработке документа. Проще удалить и вставить заново.
    """
    if not vw.water_levels:
        return

    well_id = vw.borehole.well_id
    cur.execute("DELETE FROM BoreholeWaterLevels WHERE well_id = ?", (well_id,))

    for lv in vw.water_levels:
        cur.execute(
            """
            INSERT INTO BoreholeWaterLevels (well_id, hladina_m, poradi)
            VALUES (?, ?, ?)
            """,
            (lv.well_id, lv.hladina_m, lv.poradi),
        )
        stats.water_levels += 1


def _write_yields(
    cur: sqlite3.Cursor,
    vw: ValidatedWell,
    meta: ExtractionMeta,
    stats: WriteStats,
) -> None:
    if vw.yields is None:
        return
    y = vw.yields
    # WHY DELETE+INSERT: INSERT OR IGNORE блокировал обновление при повторной записи.
    cur.execute("DELETE FROM Yields WHERE well_id = ?", (y.well_id,))
    cur.execute(
        """
        INSERT INTO Yields
            (well_id,
             vydatnost_prumerna_ls, vydatnost_prumerna_m3_den,
             vydatnost_max_ls,
             vydatnost_max_m3_mes, vydatnost_max_m3_rok)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            y.well_id,
            y.vydatnost_prumerna_ls, y.vydatnost_prumerna_m3_den,
            y.vydatnost_max_ls,
            y.vydatnost_max_m3_mes, y.vydatnost_max_m3_rok,
        ),
    )
    stats.yields += 1
    _insert_history(
        cur, well_id=y.well_id, table_name="Yields", field_name="*",
        new_value=(
            f"prumerna_ls={y.vydatnost_prumerna_ls} "
            f"prumerna_m3_den={y.vydatnost_prumerna_m3_den} "
            f"max_ls={y.vydatnost_max_ls}"
        ),
        meta=meta,
    )


def _write_pump_test(
    cur: sqlite3.Cursor,
    well_id: str,
    vpt: ValidatedPumpTest,
    meta: ExtractionMeta,
    stats: WriteStats,
) -> None:
    pt = vpt.pump_test
    # WHY: вызывается в цикле — DELETE делается один раз перед первым тестом
    # в _write_all_pump_tests (см. write_to_db)
    cur.execute(
        """
        INSERT INTO PumpTests
            (well_id, datum_zkousky, typ_zkousky, staticka_hladina_m,
             snizeni_max_m, hladina_po_zk_m, doba_zkousky_min,
             cerpadlo_hloubka_m, cerpadlo_prutok_m3_h, cerpadlo_prutok_ls, hodnoceni)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            well_id, pt.datum_zkousky, pt.typ_zkousky, pt.staticka_hladina_m,
            pt.snizeni_max_m, pt.hladina_po_zk_m, pt.doba_zkousky_min,
            pt.cerpadlo_hloubka_m, pt.cerpadlo_prutok_m3_h, pt.cerpadlo_prutok_ls,
            pt.hodnoceni,
        ),
    )
    test_id = cur.lastrowid
    stats.pump_tests += 1

    for ts in vpt.time_series:
        cur.execute(
            "INSERT INTO TestTimeSeries (test_id, cas_min, hladina_m, Q_ls) VALUES (?, ?, ?, ?)",
            (test_id, ts.cas_min, ts.hladina_m, ts.Q_ls),
        )
        stats.time_series_points += 1

    _insert_history(
        cur, well_id=well_id, table_name="PumpTests", field_name="*",
        new_value=f"typ={pt.typ_zkousky} datum={pt.datum_zkousky} ts_points={len(vpt.time_series)}",
        meta=meta,
    )


def _write_geological_profile(
    cur: sqlite3.Cursor,
    vw: ValidatedWell,
    meta: ExtractionMeta,
    stats: WriteStats,
) -> None:
    # WHY DELETE+INSERT: Boreholes использует INSERT OR REPLACE — при повторной
    # записи скважина перезаписывается, но старые слои остаются → дубли.
    # Аналогично _write_water_levels.
    well_id = vw.borehole.well_id
    cur.execute("DELETE FROM GeologicalProfile WHERE well_id = ?", (well_id,))

    for layer in vw.geological_profile:
        cur.execute(
            """
            INSERT INTO GeologicalProfile
                (well_id, hloubka_od_m, hloubka_do_m, popis, material_typ)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                layer.well_id, layer.hloubka_od_m, layer.hloubka_do_m,
                html.unescape(layer.popis or ""), layer.material_typ,
            ),
        )
        stats.geological_layers += 1


# ── Запись цитат извлечения ─────────────────────────────────────────────────────

def _write_quotes(
    cur: sqlite3.Cursor,
    vw: ValidatedWell,
    doc_id: str,
    meta: ExtractionMeta,
) -> int:
    """
    Записывает все _quote поля из JSON в ExtractionQuotes.

    Принцип: перебираем известные числовые поля каждой таблицы,
    ищем соответствующий _quote ключ в модели и пишем строку.
    WHY: quote хранится только в JSON — эта функция делает их
    доступными через SQL для будущего RAG и верификации.
    """
    written = 0
    b = vw.borehole
    q = vw.raw_quotes
    if not q:
        return 0

    # 1. Boreholes — все ключи кроме yields/pump_tests
    for fname, quote in q.items():
        if fname in ("yields", "pump_tests"):
            continue
        if quote:
            cur.execute(
                """INSERT INTO ExtractionQuotes
                    (well_id, doc_id, source_table, field_name, quote_text,
                     pump_test_idx, model_version, ingestion_ts)
                   VALUES (?, ?, 'Boreholes', ?, ?, NULL, ?, ?)""",
                (b.well_id, doc_id, fname, str(quote), meta.model_version, _now()),
            )
            written += 1

    # 2. Yields
    for fname, quote in (q.get("yields") or {}).items():
        if quote:
            cur.execute(
                """INSERT INTO ExtractionQuotes
                    (well_id, doc_id, source_table, field_name, quote_text,
                     pump_test_idx, model_version, ingestion_ts)
                   VALUES (?, ?, 'Yields', ?, ?, NULL, ?, ?)""",
                (b.well_id, doc_id, fname, str(quote), meta.model_version, _now()),
            )
            written += 1

    # 3. PumpTests
    for idx, pq in enumerate(q.get("pump_tests") or []):
        for fname, quote in (pq or {}).items():
            if quote:
                cur.execute(
                    """INSERT INTO ExtractionQuotes
                        (well_id, doc_id, source_table, field_name, quote_text,
                         pump_test_idx, model_version, ingestion_ts)
                       VALUES (?, ?, 'PumpTests', ?, ?, ?, ?, ?)""",
                    (b.well_id, doc_id, fname, str(quote), idx, meta.model_version, _now()),
                )
                written += 1

    return written


# ── Запись лабораторных анализов воды ────────────────────────────────────────

def _write_water_quotes(
    cur: sqlite3.Cursor,
    *,
    doc_id: str,
    sample_idx: int,
    sample_ref: Optional[str],
    raw_sample: dict,
    meta: ExtractionMeta,
) -> int:
    """
    Записывает _quote цитаты одного образца воды в ExtractionQuotes.

    well_id заполняется как sample_ref (или 'sample_{idx}' если sample_ref=None)
    — поле NOT NULL в схеме, для воды используется как идентификатор образца.
    source_table = 'WaterAnalysisSamples' — добавлено в CHECK-констрейнт db_schema.py.
    sample_idx: 0-based порядковый номер образца, для связи с WaterAnalysisSamples.
    """
    QUOTE_FIELDS = [
        "Ca_mg_l_quote",
        "Fe_mg_l_quote",
        "Mn_mg_l_quote",
        "konduktivita_quote",
        "koliformni_quote",
        "ecoli_quote",
        "tvrdost_mmol_l_quote",
    ]
    well_id_key = sample_ref or f"sample_{sample_idx}"
    written = 0
    for quote_field in QUOTE_FIELDS:
        quote_text = raw_sample.get(quote_field)
        if not quote_text:
            continue
        field_name = quote_field.removesuffix("_quote")
        cur.execute(
            """
            INSERT INTO ExtractionQuotes
                (well_id, doc_id, source_table, field_name, quote_text,
                 pump_test_idx, sample_idx, model_version, ingestion_ts)
            VALUES (?, ?, 'WaterAnalysisSamples', ?, ?, NULL, ?, ?, ?)
            """,
            (
                well_id_key, doc_id, field_name, str(quote_text),
                sample_idx, meta.model_version, _now(),
            ),
        )
        written += 1
    return written


def write_water_analysis(
    conn: sqlite3.Connection,
    protocol_data: WaterAnalysisProtocolModel,
    samples: list[WaterAnalysisSampleModel],
    *,
    doc_id: str,
    meta: ExtractionMeta,
    stats: WriteStats,
    raw_samples: list[dict] | None = None,
) -> None:
    """
    Записывает один протокол анализа воды вместе со всеми его образцами.

    Идемпотентность (upsert по ключу doc_id + cislo_protokolu):
      При повторном парсинге того же документа старые данные перезаписываются:
        1. Находим существующий protocol_id по (doc_id, cislo_protokolu).
        2. Удаляем его образцы и цитаты.
        3. Обновляем поля протокола через UPDATE.
        4. Вставляем образцы и цитаты заново.
      Новый документ — обычный INSERT.
      Результат: всегда ровно одна запись на (doc_id, cislo_protokolu).

    Требует открытой транзакции со стороны вызывающего кода.
    """
    cur = conn.cursor()

    # 1. Upsert протокола по (doc_id, cislo_protokolu)
    existing = cur.execute(
        "SELECT protocol_id FROM WaterAnalysisProtocols "
        "WHERE doc_id = ? AND cislo_protokolu = ?",
        (doc_id, protocol_data.cislo_protokolu),
    ).fetchone()

    if existing:
        protocol_id = existing[0]
        # Удаляем старые образцы и цитаты перед обновлением
        cur.execute(
            "DELETE FROM WaterAnalysisSamples WHERE protocol_id = ?",
            (protocol_id,),
        )
        cur.execute(
            "DELETE FROM ExtractionQuotes "
            "WHERE doc_id = ? AND source_table = 'WaterAnalysisSamples'",
            (doc_id,),
        )
        # Обновляем поля протокола
        cur.execute(
            """
            UPDATE WaterAnalysisProtocols
               SET datum_vystaveni = ?, datum_odberu = ?,
                   laborator = ?, zakaznik = ?, misto_odberu = ?,
                   ingestion_ts = ?
             WHERE protocol_id = ?
            """,
            (
                protocol_data.datum_vystaveni, protocol_data.datum_odberu,
                protocol_data.laborator, protocol_data.zakaznik,
                protocol_data.misto_odberu, _now(),
                protocol_id,
            ),
        )
        print(f"[db_write] Протокол обновлён (upsert): protocol_id={protocol_id} "
              f"cislo={protocol_data.cislo_protokolu}", flush=True)
    else:
        cur.execute(
            """
            INSERT INTO WaterAnalysisProtocols
                (doc_id, cislo_protokolu, datum_vystaveni, datum_odberu,
                 laborator, zakaznik, misto_odberu)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                doc_id, protocol_data.cislo_protokolu,
                protocol_data.datum_vystaveni, protocol_data.datum_odberu,
                protocol_data.laborator, protocol_data.zakaznik, protocol_data.misto_odberu,
            ),
        )
        protocol_id = cur.lastrowid
        print(f"[db_write] Новый протокол записан: protocol_id={protocol_id} "
              f"cislo={protocol_data.cislo_protokolu}", flush=True)

    stats.water_protocols += 1

    _insert_history(
        cur,
        well_id=None,
        table_name="WaterAnalysisProtocols",
        field_name="*",
        new_value=(
            f"doc_id={doc_id} "
            f"cislo={protocol_data.cislo_protokolu} "
            f"datum_vystaveni={protocol_data.datum_vystaveni}"
        ),
        meta=meta,
    )

    # 2. Удаление старых образцов протокола
    cur.execute(
        "DELETE FROM WaterAnalysisSamples WHERE protocol_id = ?",
        (protocol_id,),
    )

    # 3. Вставка образцов
    for s in samples:
        cur.execute(
            """
            INSERT INTO WaterAnalysisSamples (
                protocol_id, well_id, nazev_vzorku, sample_ref, datum_odberu,
                Ca_mg_l, Ca_klasifikace_rizika,
                Fe_mg_l, Fe_klasifikace_rizika,
                Mn_mg_l, Mn_klasifikace_rizika,
                konduktivita_ms_m, konduktivita_klasifikace,
                koliformni_ktj_100ml, koliformni_klasifikace,
                ecoli_ktj_100ml, ecoli_klasifikace,
                tvrdost_mmol_l, tvrdost_dH, klasifikace_tvrdosti
            ) VALUES (
                ?, ?, ?, ?, ?,
                ?, ?,
                ?, ?,
                ?, ?,
                ?, ?,
                ?, ?,
                ?, ?,
                ?, ?, ?
            )
            """,
            (
                protocol_id, s.well_id, s.nazev_vzorku, s.sample_ref, s.datum_odberu,
                s.Ca_mg_l, s.Ca_klasifikace_rizika,
                s.Fe_mg_l, s.Fe_klasifikace_rizika,
                s.Mn_mg_l, s.Mn_klasifikace_rizika,
                s.konduktivita_ms_m, s.konduktivita_klasifikace,
                s.koliformni_ktj_100ml, s.koliformni_klasifikace,
                s.ecoli_ktj_100ml, s.ecoli_klasifikace,
                s.tvrdost_mmol_l, s.tvrdost_dH, s.klasifikace_tvrdosti,
            ),
        )
        stats.water_samples += 1

    # 4. Цитаты в ExtractionQuotes
    raw_list: list[dict] = raw_samples if isinstance(raw_samples, list) else []
    for idx, s in enumerate(samples):
        if idx < len(raw_list):
            _write_water_quotes(
                cur,
                doc_id=doc_id,
                sample_idx=idx,
                sample_ref=s.sample_ref,
                raw_sample=raw_list[idx],
                meta=meta,
            )


# ── Главная функция записи ────────────────────────────────────────────────────

def _clear_document(cur: sqlite3.Cursor, doc_id: str) -> None:
    """
    Удаляет все данные документа из всех связанных таблиц.
    Используется при force-перезаписи (--force / force=True).
    WHY: каскадное DELETE не настроено в схеме — удаляем руками по порядку
    чтобы не нарушить FK-целостность.
    """
    # Временные ряды → через PumpTests
    cur.execute(
        "DELETE FROM TestTimeSeries WHERE test_id IN "
        "(SELECT test_id FROM PumpTests WHERE well_id IN "
        "(SELECT well_id FROM Boreholes WHERE doc_id=?))",
        (doc_id,),
    )
    cur.execute(
        "DELETE FROM PumpTests WHERE well_id IN "
        "(SELECT well_id FROM Boreholes WHERE doc_id=?)",
        (doc_id,),
    )
    cur.execute(
        "DELETE FROM GeologicalProfile WHERE well_id IN "
        "(SELECT well_id FROM Boreholes WHERE doc_id=?)",
        (doc_id,),
    )
    cur.execute(
        "DELETE FROM BoreholeWaterLevels WHERE well_id IN "
        "(SELECT well_id FROM Boreholes WHERE doc_id=?)",
        (doc_id,),
    )
    cur.execute(
        "DELETE FROM Yields WHERE well_id IN "
        "(SELECT well_id FROM Boreholes WHERE doc_id=?)",
        (doc_id,),
    )
    cur.execute(
        "DELETE FROM ExtractionQuotes WHERE well_id IN "
        "(SELECT well_id FROM Boreholes WHERE doc_id=?) OR doc_id=?",
        (doc_id, doc_id),
    )
    cur.execute(
        "DELETE FROM ExtractionHistory WHERE well_id IN "
        "(SELECT well_id FROM Boreholes WHERE doc_id=?)",
        (doc_id,),
    )
    cur.execute("DELETE FROM Boreholes WHERE doc_id=?", (doc_id,))
    cur.execute("DELETE FROM Documents WHERE doc_id=?", (doc_id,))
    print(f"[db_write] force-очистка: doc_id={doc_id} удалён полностью", flush=True)


def write_to_db(
    validated: ValidatedDoc,
    *,
    db_path: str | Path = DEFAULT_DB,
    ocr_cache_path: Optional[str] = None,
    force: bool = False,
) -> WriteStats:
    """
    Записывает ValidatedDoc в БД одной атомарной транзакцией.

    Порядок записи:
      1. Documents     — дедупликация по file_hash
      2. Boreholes     — основные данные скважины
      3. BoreholeWaterLevels — горизонты наражения (REAL, один горизонт = строка)
      4. Yields        — дебиты
      5. PumpTests     — испытания
      6. TestTimeSeries — временные ряды испытаний
      7. GeologicalProfile — геологический профиль

    force=True: перед записью удаляет все старые данные документа (по doc_id),
      даже если file_hash совпадает. Используется при повторном парсинге
      после исправления промпта.
    """
    db_path = Path(db_path)
    stats   = WriteStats()
    meta    = validated.extraction_meta

    conn = create_schema(str(db_path))

    try:
        with conn:
            cur = conn.cursor()

            if force:
                doc_id = validated.document.doc_id
                _clear_document(cur, doc_id)

            is_new = _write_document(cur, validated, stats, ocr_cache_path)
            if not is_new:
                return stats

            for vw in validated.wells:
                _write_borehole(cur, vw, meta, stats)
                _write_water_levels(cur, vw, meta, stats)
                _write_yields(cur, vw, meta, stats)

                # WHY DELETE: PumpTests/TestTimeSeries не имеют уникального ключа кроме
                # well_id + порядкового номера — при повторной записи дают дубли.
                if vw.pump_tests:
                    wid = vw.borehole.well_id
                    cur.execute(
                        "DELETE FROM TestTimeSeries WHERE test_id IN "
                        "(SELECT test_id FROM PumpTests WHERE well_id = ?)", (wid,)
                    )
                    cur.execute("DELETE FROM PumpTests WHERE well_id = ?", (wid,))

                for vpt in vw.pump_tests:
                    _write_pump_test(cur, vw.borehole.well_id, vpt, meta, stats)

                _write_geological_profile(cur, vw, meta, stats)
                _write_quotes(cur, vw, validated.document.doc_id, meta)

        print(f"[db_write] Записано: {stats}", flush=True)


    except sqlite3.Error as e:
        import traceback
        stats.errors.append(f"SQLite error: {e}")
        print(f"[db_write] ОШИБКА — транзакция откатана: {e}", flush=True)
        traceback.print_exc()
    finally:
        conn.close()

    return stats
