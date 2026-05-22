"""
db_schema.py — Создание таблиц гидрогеологической БД в SpatiaLite.

Scope: строго поля из Parameters.docx (MVP v2.0, 2026-02-23).
Удалено: WaterChemistry, coord_Y/X_SJTSK, lat/lon_wgs84, protected_zone,
         ochranne_pasmo, katastralni_uzemi, parcelni_cislo, perforace_mm,
         perforace_delka_m, artesian, hladina_reference, kf_ms, T_m2s,
         polomer_deprese_m, prumer_Q_ls.

При расширении: ALTER TABLE + новые поля в models.py + обновить промпт.

Использование:
    python src/db_schema.py               # создаёт db/hydro.db
    python src/db_schema.py --db path.db  # кастомный путь

SpatiaLite на Windows:
    Скачать mod_spatialite.dll с https://www.gaia-gis.it/gaia-sins/
    Положить рядом с python.exe или добавить папку в системный PATH.

Архитектура narazena_hladina_m (2026-03-05):
    Одна скважина может иметь несколько наражённых водоносных горизонтов.
    Для полноты данных и корректных расчётов используется три уровня:

    1. Boreholes.narazena_hladina_m  TEXT  — сырой оригинал из документа
       ("5,0; 18,0; 40,0; 65,0; 88,0"). Только для отображения.

    2. Boreholes.narazena_min_m REAL        — первый/минимальный горизонт.
       Boreholes.narazena_max_m REAL        — последний/максимальный горизонт.
       Для быстрых запросов и фильтров без JOIN.

    3. BoreholeWaterLevels — каждый горизонт отдельной строкой (REAL).
       well_id — внешний ключ. Все горизонты участвуют в расчётах.
       Это единственный источник истины для статистики и аналитики.
"""

import sqlite3
import os
import argparse
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB = os.path.join(BASE_DIR, "db", "hydro.db")


def get_connection(db_path: str) -> sqlite3.Connection:
    """Открывает соединение и пытается загрузить расширение SpatiaLite."""
    conn = sqlite3.connect(db_path)
    conn.enable_load_extension(True)
    loaded = False
    for ext in ("mod_spatialite", "mod_spatialite.dll"):
        try:
            conn.load_extension(ext)
            loaded = True
            break
        except sqlite3.OperationalError:
            pass
    if not loaded:
        print(
            "[WARN] SpatiaLite не загружен — пространственные функции недоступны.\n"
            "       Все таблицы будут созданы в обычном SQLite.\n"
            "       Windows: скачать mod_spatialite.dll с gaia-gis.it\n"
            "       Linux:   sudo apt install libsqlite3-mod-spatialite",
            file=sys.stderr,
        )
    conn.enable_load_extension(False)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


DDL_STATEMENTS = [

    # ── Таблица 1: Документы-источники ──────────────────────────────────────
    """CREATE TABLE IF NOT EXISTS Documents (
        doc_id           TEXT PRIMARY KEY,
        file_hash        TEXT UNIQUE NOT NULL,
        nazev_akce       TEXT,
        zpracovatel      TEXT,
        spolecnost       TEXT,
        datum            TEXT,
        typ_zpravy       TEXT,
        source_filename  TEXT,
        ingestion_ts     DATETIME,
        pipeline_version TEXT,
        ocr_cache_path   TEXT
    )""",

    # ── Таблица 2: Скважины ──────────────────────────────────────────────────
    # narazena_hladina_m TEXT  — сырой оригинал ("5,0; 18,0; 88,0"), только для отображения
    # narazena_min_m REAL      — минимальный (первый) горизонт, для быстрых фильтров
    # narazena_max_m REAL      — максимальный (последний) горизонт, для быстрых фильтров
    # Все горизонты для расчётов — в BoreholeWaterLevels (см. ниже)
    """CREATE TABLE IF NOT EXISTS Boreholes (
        well_id              TEXT PRIMARY KEY,
        doc_id               TEXT REFERENCES Documents(doc_id),
        typ_studny           TEXT CHECK(typ_studny IN ('vrtaná', 'kopaná', NULL)),
        lokalita             TEXT,
        hloubka_vrtu_m       REAL CHECK(hloubka_vrtu_m > 0 AND hloubka_vrtu_m < 1000),
        vystroj_material     TEXT,
        vystroj_dimenze_mm             TEXT,
        perforace_vypaznice            TEXT,
        zhlavi_typ                     TEXT CHECK(zhlavi_typ IN ('zapuštěná', 'polozapuštěná', NULL)),
        zhlavi_material                TEXT,
        doporucena_hloubka_cerpadla_m  REAL CHECK(doporucena_hloubka_cerpadla_m IS NULL OR doporucena_hloubka_cerpadla_m > 0),
        narazena_hladina_m             TEXT,
        narazena_min_m                 REAL CHECK(narazena_min_m IS NULL OR narazena_min_m >= 0),
        narazena_max_m                 REAL CHECK(narazena_max_m IS NULL OR narazena_max_m >= 0),
        ustaljena_hladina_m            REAL CHECK(ustaljena_hladina_m IS NULL OR ustaljena_hladina_m >= 0)
    )""",

    # ── Таблица 2б: Наражённые водоносные горизонты ──────────────────────────
    # Каждый горизонт — отдельная строка, привязана к well_id.
    # Это ЕДИНСТВЕННЫЙ источник истины для всех расчётов по наражённым горизонтам:
    #   AVG, MIN, MAX, WHERE, GROUP BY well_id — всё работает нативно в SQL.
    # poradi — порядковый номер горизонта в документе (1, 2, 3...)
    """CREATE TABLE IF NOT EXISTS BoreholeWaterLevels (
        level_id   INTEGER PRIMARY KEY AUTOINCREMENT,
        well_id    TEXT NOT NULL REFERENCES Boreholes(well_id),
        hladina_m  REAL NOT NULL CHECK(hladina_m >= 0),
        poradi     INTEGER NOT NULL CHECK(poradi >= 1)
    )""",

    # ── Таблица 3: Дебиты ────────────────────────────────────────────────────
    """CREATE TABLE IF NOT EXISTS Yields (
        yield_id                    INTEGER PRIMARY KEY AUTOINCREMENT,
        well_id                     TEXT REFERENCES Boreholes(well_id),
        vydatnost_prumerna_ls       REAL CHECK(vydatnost_prumerna_ls IS NULL OR vydatnost_prumerna_ls >= 0),
        vydatnost_prumerna_m3_den   REAL CHECK(vydatnost_prumerna_m3_den IS NULL OR vydatnost_prumerna_m3_den >= 0),
        vydatnost_max_ls            REAL CHECK(vydatnost_max_ls IS NULL OR vydatnost_max_ls >= 0),
        -- vydatnost_max_m3_den záměrně chybí — není v Parameters2
        vydatnost_max_m3_mes        REAL CHECK(vydatnost_max_m3_mes IS NULL OR vydatnost_max_m3_mes >= 0),
        vydatnost_max_m3_rok        REAL CHECK(vydatnost_max_m3_rok IS NULL OR vydatnost_max_m3_rok >= 0)
    )""",

    # ── Таблица 4: Гидродинамические испытания ───────────────────────────────
    """CREATE TABLE IF NOT EXISTS PumpTests (
        test_id              INTEGER PRIMARY KEY AUTOINCREMENT,
        well_id              TEXT REFERENCES Boreholes(well_id),
        datum_zkousky        TEXT,
        typ_zkousky          TEXT CHECK(typ_zkousky IN ('čerpací', 'stoupací', NULL)),
        staticka_hladina_m   REAL CHECK(staticka_hladina_m IS NULL OR staticka_hladina_m >= 0),
        snizeni_max_m        REAL CHECK(snizeni_max_m IS NULL OR snizeni_max_m >= 0),
        hladina_po_zk_m      REAL CHECK(hladina_po_zk_m IS NULL OR hladina_po_zk_m >= 0),
        doba_zkousky_min     INTEGER CHECK(doba_zkousky_min IS NULL OR doba_zkousky_min > 0),
        cerpadlo_hloubka_m   REAL CHECK(cerpadlo_hloubka_m IS NULL OR cerpadlo_hloubka_m > 0),
        cerpadlo_prutok_m3_h REAL CHECK(cerpadlo_prutok_m3_h IS NULL OR cerpadlo_prutok_m3_h >= 0),
        cerpadlo_prutok_ls   REAL CHECK(cerpadlo_prutok_ls IS NULL OR cerpadlo_prutok_ls >= 0),
        hodnoceni            TEXT
    )""",

    # ── Таблица 5: Временной ряд испытания ──────────────────────────────────
    """CREATE TABLE IF NOT EXISTS TestTimeSeries (
        ts_id       INTEGER PRIMARY KEY AUTOINCREMENT,
        test_id     INTEGER REFERENCES PumpTests(test_id),
        cas_min     REAL CHECK(cas_min >= 0),
        hladina_m   REAL,
        Q_ls        REAL CHECK(Q_ls IS NULL OR Q_ls >= 0)
    )""",

    # ── Таблица 6: Геологический профиль ────────────────────────────────────
    """CREATE TABLE IF NOT EXISTS GeologicalProfile (
        layer_id       INTEGER PRIMARY KEY AUTOINCREMENT,
        well_id        TEXT REFERENCES Boreholes(well_id),
        hloubka_od_m   REAL CHECK(hloubka_od_m >= 0),
        hloubka_do_m   REAL CHECK(hloubka_do_m > 0),
        popis          TEXT,
        material_typ   TEXT,
        CHECK(hloubka_do_m > hloubka_od_m)
    )""",

    # ── Таблица W1: Протоколы анализа воды ──────────────────────────────────
    # Один протокол = один документ лабораторного анализа (метаданные).
    # Привязка к Documents через doc_id.
    # Уникальная комбинация: (doc_id, cislo_protokolu) — один номер протокола
    # на один документ-источник. INSERT OR IGNORE + DELETE+re-INSERT в db_write.
    """CREATE TABLE IF NOT EXISTS WaterAnalysisProtocols (
        protocol_id     INTEGER PRIMARY KEY AUTOINCREMENT,
        doc_id          TEXT REFERENCES Documents(doc_id),
        cislo_protokolu TEXT,
        datum_vystaveni TEXT,
        datum_odberu    TEXT,
        laborator       TEXT,
        zakaznik        TEXT,
        misto_odberu    TEXT,
        ingestion_ts    DATETIME DEFAULT CURRENT_TIMESTAMP
    )""",

    # ── Таблица W2: Образцы анализа воды ────────────────────────────────────
    # Один образец = одна строка. Один протокол → один или несколько образцов.
    # well_id может быть NULL — образец может не иметь привязки к скважине в БД.
    # Часть A: значения параметров + классификация риска (Nízká/Střední/Vysoká).
    # Часть B: жёсткость воды (mmol/l, °dH, текстовая классификация).
    # tvrdost_dH вычисляется как tvrdost_mmol_l × 5.6 (pipeline или model_validator).
    """CREATE TABLE IF NOT EXISTS WaterAnalysisSamples (
        sample_id      INTEGER PRIMARY KEY AUTOINCREMENT,
        protocol_id    INTEGER NOT NULL REFERENCES WaterAnalysisProtocols(protocol_id),
        well_id        TEXT REFERENCES Boreholes(well_id),
        nazev_vzorku   TEXT,
        sample_ref     TEXT,
        datum_odberu   TEXT,

        Ca_mg_l                  REAL CHECK(Ca_mg_l IS NULL OR Ca_mg_l >= 0),
        Ca_klasifikace_rizika    TEXT CHECK(Ca_klasifikace_rizika IN ('Nízká','Střední','Vysoká') OR Ca_klasifikace_rizika IS NULL),

        Fe_mg_l                  REAL CHECK(Fe_mg_l IS NULL OR Fe_mg_l >= 0),
        Fe_klasifikace_rizika    TEXT CHECK(Fe_klasifikace_rizika IN ('Nízká','Střední','Vysoká') OR Fe_klasifikace_rizika IS NULL),

        Mn_mg_l                  REAL CHECK(Mn_mg_l IS NULL OR Mn_mg_l >= 0),
        Mn_klasifikace_rizika    TEXT CHECK(Mn_klasifikace_rizika IN ('Nízká','Střední','Vysoká') OR Mn_klasifikace_rizika IS NULL),

        konduktivita_ms_m        REAL CHECK(konduktivita_ms_m IS NULL OR konduktivita_ms_m >= 0),
        konduktivita_klasifikace TEXT CHECK(konduktivita_klasifikace IN ('Nízká','Střední','Vysoká') OR konduktivita_klasifikace IS NULL),

        koliformni_ktj_100ml     REAL CHECK(koliformni_ktj_100ml IS NULL OR koliformni_ktj_100ml >= 0),
        koliformni_klasifikace   TEXT CHECK(koliformni_klasifikace IN ('Nízká','Střední','Vysoká') OR koliformni_klasifikace IS NULL),

        ecoli_ktj_100ml          REAL CHECK(ecoli_ktj_100ml IS NULL OR ecoli_ktj_100ml >= 0),
        ecoli_klasifikace        TEXT CHECK(ecoli_klasifikace IN ('Nízká','Střední','Vysoká') OR ecoli_klasifikace IS NULL),

        tvrdost_mmol_l           REAL CHECK(tvrdost_mmol_l IS NULL OR tvrdost_mmol_l >= 0),
        tvrdost_dH               REAL CHECK(tvrdost_dH IS NULL OR tvrdost_dH >= 0),
        klasifikace_tvrdosti     TEXT CHECK(klasifikace_tvrdosti IN (
            'Měkká','Středně tvrdá','Tvrdá','Velmi tvrdá','Extrémně tvrdá'
        ) OR klasifikace_tvrdosti IS NULL)
    )""",

    # ── Таблица W3: Пороги риска анализа воды ─────────────────────────────────
    # Единственный источник истины для классификации уровней риска.
    # Синхронизируется с WATER_RISK_THRESHOLDS из models.py при каждом
    # запуске create_schema() через populate_risk_thresholds().
    # Агент и аналитические запросы читают пороги отсюда — не из кода.
    # valid_from — дата вступления порогов в силу (для аудита при изменении).
    """CREATE TABLE IF NOT EXISTS WaterRiskThresholds (
        threshold_id  INTEGER PRIMARY KEY AUTOINCREMENT,
        param         TEXT NOT NULL,
        unit          TEXT NOT NULL,
        low           REAL NOT NULL,
        high          REAL NOT NULL,
        valid_from    TEXT NOT NULL DEFAULT (date('now')),
        UNIQUE(param, valid_from)
    )""",

    # ── Таблица 8: Цитаты извлечения (audit trail, pipeline-internal) ────────
    # Хранит дословные цитаты из исходного документа для каждого извлечённого поля.
    # Не участвует в аналитических запросах, только для верификации и отладки.
    # source_table: 'Boreholes' | 'Yields' | 'PumpTests' | 'WaterAnalysisSamples'
    # field_name: имя поля без суффикса _quote (напр. 'hloubka_vrtu_m', 'Ca_mg_l')
    # quote_text: дословная цитата из PDF
    # well_id: для скважин — well_id; для воды — sample_ref (или cislo_protokolu)
    # pump_test_idx: порядковый номер ступени в PumpTests (NULL для остальных таблиц)
    # sample_idx: порядковый номер образца в протоколе (NULL для скважин)
    """CREATE TABLE IF NOT EXISTS ExtractionQuotes (
        quote_id      INTEGER PRIMARY KEY AUTOINCREMENT,
        well_id       TEXT NOT NULL,
        doc_id        TEXT,
        source_table  TEXT NOT NULL CHECK(source_table IN ('Boreholes', 'Yields', 'PumpTests', 'WaterAnalysisSamples')),
        field_name    TEXT NOT NULL,
        quote_text    TEXT NOT NULL,
        pump_test_idx INTEGER,
        sample_idx    INTEGER,
        model_version TEXT,
        ingestion_ts  DATETIME DEFAULT CURRENT_TIMESTAMP
    )""",

    # ── Таблица 7: Аудит / история извлечения (pipeline-internal) ───────────
    """CREATE TABLE IF NOT EXISTS ExtractionHistory (
        history_id       INTEGER PRIMARY KEY AUTOINCREMENT,
        well_id          TEXT,
        table_name       TEXT NOT NULL,
        field_name       TEXT NOT NULL,
        old_value        TEXT,
        new_value        TEXT,
        changed_by       TEXT CHECK(changed_by IN ('human', 'auto', NULL)),
        model_version    TEXT,
        pipeline_version TEXT,
        ts               DATETIME DEFAULT CURRENT_TIMESTAMP
    )""",
]

INDEX_STATEMENTS = [
    "CREATE INDEX IF NOT EXISTS idx_boreholes_doc ON Boreholes(doc_id)",
    "CREATE INDEX IF NOT EXISTS idx_boreholes_typ ON Boreholes(typ_studny)",
    "CREATE INDEX IF NOT EXISTS idx_boreholes_narazena_min ON Boreholes(narazena_min_m)",
    "CREATE INDEX IF NOT EXISTS idx_boreholes_narazena_max ON Boreholes(narazena_max_m)",
    "CREATE INDEX IF NOT EXISTS idx_waterlevels_well ON BoreholeWaterLevels(well_id)",
    "CREATE INDEX IF NOT EXISTS idx_waterlevels_hladina ON BoreholeWaterLevels(hladina_m)",
    "CREATE INDEX IF NOT EXISTS idx_yields_well ON Yields(well_id)",
    "CREATE INDEX IF NOT EXISTS idx_pumptests_well ON PumpTests(well_id)",
    "CREATE INDEX IF NOT EXISTS idx_tts_test ON TestTimeSeries(test_id)",
    "CREATE INDEX IF NOT EXISTS idx_geo_well ON GeologicalProfile(well_id)",
    "CREATE INDEX IF NOT EXISTS idx_history_well ON ExtractionHistory(well_id)",
    "CREATE INDEX IF NOT EXISTS idx_quotes_well ON ExtractionQuotes(well_id)",
    "CREATE INDEX IF NOT EXISTS idx_quotes_field ON ExtractionQuotes(field_name)",
    "CREATE INDEX IF NOT EXISTS idx_wap_doc ON WaterAnalysisProtocols(doc_id)",
    "CREATE INDEX IF NOT EXISTS idx_was_protocol ON WaterAnalysisSamples(protocol_id)",
    "CREATE INDEX IF NOT EXISTS idx_was_well ON WaterAnalysisSamples(well_id)",
    "CREATE INDEX IF NOT EXISTS idx_was_Ca_risk ON WaterAnalysisSamples(Ca_klasifikace_rizika)",
    "CREATE INDEX IF NOT EXISTS idx_was_Fe_risk ON WaterAnalysisSamples(Fe_klasifikace_rizika)",
    "CREATE INDEX IF NOT EXISTS idx_wrt_param ON WaterRiskThresholds(param)",
]

EXPECTED_TABLES = {
    "Documents", "Boreholes", "BoreholeWaterLevels", "Yields", "PumpTests",
    "TestTimeSeries", "GeologicalProfile", "ExtractionHistory", "ExtractionQuotes",
    "WaterAnalysisProtocols", "WaterAnalysisSamples", "WaterRiskThresholds",
}

# Единицы для каждого параметра (param → unit)
_PARAM_UNITS: dict[str, str] = {
    "Ca":           "mg/l",
    "Fe":           "mg/l",
    "Mn":           "mg/l",
    "konduktivita": "mS/m",
    "koliformni":   "KTJ/100ml",
    "ecoli":        "KTJ/100ml",
}


def populate_risk_thresholds(conn: sqlite3.Connection) -> None:
    """
    Синхронизирует WaterRiskThresholds с WATER_RISK_THRESHOLDS из models.py.

    Использует INSERT OR IGNORE — существующие записи для той же даты
    не перезаписываются. Если порог изменился — новая запись
    создаётся с текущей датой, старая сохраняется (аудит).
    """
    from src.models import WATER_RISK_THRESHOLDS
    import datetime
    today = datetime.date.today().isoformat()
    cur = conn.cursor()
    for param, (low, high) in WATER_RISK_THRESHOLDS.items():
        unit = _PARAM_UNITS.get(param, "")
        cur.execute(
            """
            INSERT OR IGNORE INTO WaterRiskThresholds
                (param, unit, low, high, valid_from)
            VALUES (?, ?, ?, ?, ?)
            """,
            (param, unit, low, high, today),
        )
    conn.commit()
    print(f"[OK]   WaterRiskThresholds синхронизирована ({len(WATER_RISK_THRESHOLDS)} параметров).")


def create_schema(db_path: str = DEFAULT_DB) -> sqlite3.Connection:
    """Создаёт все таблицы и индексы. Возвращает открытое соединение."""
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = get_connection(db_path)
    cur = conn.cursor()

    print(f"[INFO] Создание схемы в: {db_path}")
    for stmt in DDL_STATEMENTS + INDEX_STATEMENTS:
        cur.execute(stmt)
    conn.commit()

    tables = {
        t[0] for t in cur.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
    }
    print(f"[OK]   Таблицы: {sorted(tables)}")
    missing = EXPECTED_TABLES - tables
    if missing:
        raise RuntimeError(f"Не созданы таблицы: {missing}")
    print(f"[OK]   Все {len(EXPECTED_TABLES)} таблицы/таблиц созданы успешно.")
    populate_risk_thresholds(conn)
    return conn


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Создать схему гидрогеологической БД (MVP v2.0)")
    parser.add_argument("--db", default=DEFAULT_DB, help="Путь к .db файлу")
    args = parser.parse_args()
    conn = create_schema(args.db)
    conn.close()
