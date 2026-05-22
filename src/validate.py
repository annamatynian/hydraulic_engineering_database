"""
validate.py — Raw JSON dict → типизированные Pydantic-модели.

Принимает dict из extract.py, возвращает ValidatedDoc.

Принципы (PIPELINE_PLAN.md, Раздел 3.1):
  - Мягкая валидация: поля с ошибками → None, ошибки собираются в .errors
  - Hard block на уровне Pydantic НЕ ОБХОДИТСЯ даже HITL-подтверждением.
    Физически невозможная запись не попадёт в базу ни при каких условиях.
  - confidence = NULL в MVP (калибруется после пилота на 50-100 документах)
  - extraction_meta генерируется на стороне Python, не запрашивается у Gemini

Использование:
    from src.validate import validate_extracted, print_validation_report
    result = validate_extracted(raw_dict, source_filename="zpráva.pdf",
                                file_bytes=pdf_bytes, parser_used="docling",
                                source_text=clean_text)
    print_validation_report(result)
"""

from __future__ import annotations

import hashlib
import re as _re
import warnings
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import yaml
from pydantic import ValidationError

from src.models import (
    BoreholeModel,
    DocumentModel,
    GeologicalLayerModel,
    PumpTestModel,
    TimeSeriesPointModel,
    WaterLevelModel,
    YieldModel,
)
from src.sanitize import parse_narazena_hladina

# -- Конфигурация --------------------------------------------------------------
_CONFIG_PATH = Path(__file__).parent.parent / "config" / "thresholds.yaml"


def _load_pipeline_version() -> str:
    if _CONFIG_PATH.exists():
        with open(_CONFIG_PATH, encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
        return cfg.get("pipeline", {}).get("version", "1.0.0")
    return "1.0.0"


PIPELINE_VERSION = _load_pipeline_version()


# -- Выходные структуры данных -------------------------------------------------

@dataclass
class ExtractionMeta:
    """
    Метаданные извлечения — генерируются на стороне Python.
    confidence = None в MVP (PIPELINE_PLAN.md 2.2: калибруется на пилоте).
    """
    model_version:         str
    pipeline_version:      str
    parser_used:           str             # docling | pymupdf | pdfminer
    processed_by_fallback: bool            # True если parser != docling
    confidence:            None = None     # MVP: не запрашиваем у Gemini
    selfcheck_applied:     list[str] = field(default_factory=list)
    selfcheck_divergence:  bool = False


@dataclass
class ValidatedPumpTest:
    pump_test:   PumpTestModel
    time_series: list[TimeSeriesPointModel] = field(default_factory=list)


@dataclass
class ValidatedWell:
    borehole:           BoreholeModel
    water_levels:       list[WaterLevelModel]       = field(default_factory=list)
    yields:             Optional[YieldModel]         = None
    pump_tests:         list[ValidatedPumpTest]      = field(default_factory=list)
    geological_profile: list[GeologicalLayerModel]   = field(default_factory=list)
    # WHY: _quote поля из JSON не проходят через Pydantic — храним рядом
    # структура: {"hloubka_vrtu_m": "...", "yields": {"vydatnost_max_ls": "..."}, "pump_tests": [{...}, ...]}
    raw_quotes:         dict                         = field(default_factory=dict)


@dataclass
class ValidatedDoc:
    document:        DocumentModel
    wells:           list[ValidatedWell]
    extraction_meta: ExtractionMeta
    warnings:        list[str] = field(default_factory=list)
    errors:          list[str] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0

    @property
    def has_data(self) -> bool:
        return len(self.wells) > 0


# -- Вспомогательные функции ---------------------------------------------------

def _compute_hashes(
    source_filename: Optional[str],
    file_bytes: Optional[bytes],
) -> tuple[str, str]:
    if file_bytes:
        full_hash = hashlib.sha256(file_bytes).hexdigest()
    else:
        seed = (source_filename or "unknown").encode()
        full_hash = hashlib.sha256(seed).hexdigest()
    return full_hash, full_hash[:12]


def _collect_warn(msg: str, collected: list[str]) -> None:
    collected.append(msg)
    warnings.warn(msg, UserWarning, stacklevel=3)


# -- Разбор горизонтов наражения -----------------------------------------------

def _parse_water_levels(
    well_id: str,
    narazena_text: Optional[str],
    hloubka_vrtu_m: Optional[float],
    warns: list[str],
    errors: list[str],
) -> tuple[list[WaterLevelModel], Optional[float], Optional[float]]:
    """
    Разбирает narazena_hladina_m TEXT в список WaterLevelModel.

    Возвращает:
      (water_levels, narazena_min_m, narazena_max_m)

    Физические проверки:
      - каждый горизонт >= 0
      - каждый горизонт <= hloubka_vrtu_m (если известна)

    WHY: parse_narazena_hladina() из sanitize.py обрабатывает чешскую запятую
    и разделитель "; ". Здесь добавляем физическую валидацию и создаём модели.
    """
    values = parse_narazena_hladina(narazena_text)
    if not values:
        return [], None, None

    levels: list[WaterLevelModel] = []
    for i, val in enumerate(values, start=1):
        # Физическая проверка: горизонт не может быть глубже скважины
        if hloubka_vrtu_m is not None and val > hloubka_vrtu_m:
            warns.append(
                f"{well_id}.narazena_hladina_m: горизонт {val} m "
                f"превышает hloubka_vrtu_m ({hloubka_vrtu_m} m) — пропущен"
            )
            continue
        try:
            levels.append(WaterLevelModel(well_id=well_id, hladina_m=val, poradi=i))
        except Exception as e:
            errors.append(f"WaterLevel {well_id}[{i}]: {e}")

    if not levels:
        return [], None, None

    hladiny = [lv.hladina_m for lv in levels]
    return levels, min(hladiny), max(hladiny)


# -- Quote-санитизация ---------------------------------------------------------

_QUOTE_NUMERIC_FIELDS = [
    "hloubka_vrtu_m",
    "ustaljena_hladina_m",
    "vystroj_dimenze_mm",
    "doporucena_hloubka_cerpadla_m",
]


def _ws_strip(s: str) -> str:
    s = _re.sub(r'[|]', '', s)
    return _re.sub(r'\s+', '', s)


def _quote_found_in_text(quote_val: str, source_text: str) -> bool:
    snippet_raw = str(quote_val)[:25].strip()
    if not snippet_raw:
        return True
    if snippet_raw in source_text:
        return True
    snippet_ws = _ws_strip(str(quote_val)[:40])
    source_ws  = _ws_strip(source_text)
    if len(snippet_ws) >= 6 and snippet_ws in source_ws:
        return True
    return False


def _sanitize_quotes(raw_well: dict, source_text: str, warns: list[str]) -> dict:
    if not source_text:
        return raw_well

    well_id = raw_well.get("well_id", "?")
    result = dict(raw_well)

    for fld in _QUOTE_NUMERIC_FIELDS:
        quote_key = f"{fld}_quote"
        quote_val = result.get(quote_key)
        num_val   = result.get(fld)

        if num_val is None or quote_val is None:
            continue

        if not _quote_found_in_text(str(quote_val), source_text):
            warns.append(
                f"{well_id}.{fld}: quote «{str(quote_val)[:60]}» "
                f"не найдена в тексте — галлюцинация, поле сброшено в null"
            )
            result[fld]       = None
            result[quote_key] = None

    return result


_QUOTE_YIELDS_FIELDS = [
    "vydatnost_prumerna_ls",
    "vydatnost_prumerna_m3_den",
    "vydatnost_max_ls",
    "vydatnost_max_m3_mes",
    "vydatnost_max_m3_rok",
]


def _sanitize_yields_quotes(
    raw_yields: dict, source_text: str, well_id: str, warns: list[str]
) -> dict:
    if not source_text or not raw_yields:
        return raw_yields

    result = dict(raw_yields)
    for fld in _QUOTE_YIELDS_FIELDS:
        quote_key = f"{fld}_quote"
        quote_val = result.get(quote_key)
        num_val   = result.get(fld)

        if num_val is None or quote_val is None:
            continue

        if not _quote_found_in_text(str(quote_val), source_text):
            warns.append(
                f"{well_id}.yields.{fld}: quote «{str(quote_val)[:60]}» "
                f"не найдена в тексте — галлюцинация, поле сброшено в null"
            )
            result[fld]       = None
            result[quote_key] = None

    return result


# -- Главная функция валидации -------------------------------------------------

def validate_extracted(
    raw: dict[str, Any],
    *,
    source_filename: Optional[str] = None,
    file_bytes: Optional[bytes] = None,
    parser_used: str = "unknown",
    model_version: str = "gemini-2.5-flash",
    source_text: str = "",
) -> ValidatedDoc:
    """
    Валидирует dict из Gemini через Pydantic-модели.

    Параметры
    ---------
    raw             : распарсенный JSON-ответ Gemini
    source_filename : имя исходного PDF (для doc_id и аудита)
    file_bytes      : байты PDF для точного SHA-256 (None → хэш из имени)
    parser_used     : "docling" | "pymupdf" | "pdfminer"
    model_version   : версия модели
    source_text     : санированный текст документа для проверки quote-полей
    """
    warns:  list[str] = []
    errors: list[str] = []

    full_hash, doc_id = _compute_hashes(source_filename, file_bytes)

    extraction_meta = ExtractionMeta(
        model_version=model_version,
        pipeline_version=PIPELINE_VERSION,
        parser_used=parser_used,
        processed_by_fallback=(parser_used != "docling"),
    )

    # -- Документ --------------------------------------------------------------
    raw_doc = raw.get("document") or {}
    try:
        document = DocumentModel(
            doc_id=doc_id,
            file_hash=full_hash,
            nazev_akce=raw_doc.get("nazev_akce"),
            zpracovatel=raw_doc.get("zpracovatel"),
            spolecnost=raw_doc.get("spolecnost"),
            datum=raw_doc.get("datum"),
            typ_zpravy=raw_doc.get("typ_zpravy"),
            source_filename=source_filename,
            ingestion_ts=datetime.now(timezone.utc),
            pipeline_version=PIPELINE_VERSION,
        )
    except ValidationError as e:
        errors.append(f"Document: {e}")
        document = DocumentModel(doc_id=doc_id, file_hash=full_hash)

    # -- Скважины --------------------------------------------------------------
    raw_wells: list[dict] = raw.get("wells") or []
    if not raw_wells:
        _collect_warn(
            "Gemini не вернул ни одной скважины — возможно пустой или нераспознанный документ",
            warns,
        )

    validated_wells: list[ValidatedWell] = []

    for i, rw in enumerate(raw_wells):
        if not isinstance(rw, dict):
            errors.append(f"wells[{i}]: ожидался dict, получен {type(rw).__name__}")
            continue

        well_id = str(rw.get("well_id") or f"UNKNOWN_{i + 1}")
        rw = _sanitize_quotes(rw, source_text, warns)

        # -- Горизонты наражения -----------------------------------------------
        # WHY: разбираем ПЕРЕД созданием BoreholeModel, чтобы передать
        # narazena_min_m и narazena_max_m в модель.
        water_levels, narazena_min, narazena_max = _parse_water_levels(
            well_id=well_id,
            narazena_text=rw.get("narazena_hladina_m"),
            hloubka_vrtu_m=rw.get("hloubka_vrtu_m"),
            warns=warns,
            errors=errors,
        )

        # -- Borehole ----------------------------------------------------------
        try:
            borehole = BoreholeModel(
                well_id=well_id,
                doc_id=doc_id,
                typ_studny=rw.get("typ_studny"),
                lokalita=rw.get("lokalita"),
                hloubka_vrtu_m=rw.get("hloubka_vrtu_m"),
                vystroj_material=rw.get("vystroj_material"),
                vystroj_dimenze_mm=rw.get("vystroj_dimenze_mm"),
                perforace_vypaznice=rw.get("perforace_vypaznice"),
                zhlavi_typ=rw.get("zhlavi_typ"),
                zhlavi_material=rw.get("zhlavi_material"),
                doporucena_hloubka_cerpadla_m=rw.get("doporucena_hloubka_cerpadla_m"),
                narazena_hladina_m=rw.get("narazena_hladina_m"),
                narazena_min_m=narazena_min,
                narazena_max_m=narazena_max,
                ustaljena_hladina_m=rw.get("ustaljena_hladina_m"),
            )
        except ValidationError as e:
            errors.append(f"Borehole {well_id}: {e}")
            borehole = BoreholeModel(well_id=well_id, doc_id=doc_id)

        # -- Yields ------------------------------------------------------------
        yields_model: Optional[YieldModel] = None
        raw_yields: dict = rw.get("yields") or {}
        raw_yields = _sanitize_yields_quotes(raw_yields, source_text, well_id, warns)
        if isinstance(raw_yields, dict) and any(
            v is not None for v in raw_yields.values()
        ):
            try:
                yields_model = YieldModel(well_id=well_id, **raw_yields)
            except (ValidationError, TypeError) as e:
                errors.append(f"Yields {well_id}: {e}")
                _collect_warn(f"Yields для {well_id} не прошли валидацию и пропущены", warns)

        # -- PumpTests ---------------------------------------------------------
        validated_pump_tests: list[ValidatedPumpTest] = []
        for j, rpt in enumerate(rw.get("pump_tests") or []):
            if not isinstance(rpt, dict):
                errors.append(f"pump_tests[{j}] for {well_id}: ожидался dict")
                continue

            time_series_raw: list[dict] = rpt.pop("time_series", None) or []

            # Кросс-проверка: cerpadlo_hloubka_m ≤ hloubka_vrtu_m скважины
            pump_depth = rpt.get("cerpadlo_hloubka_m")
            hloubka_vrtu = rw.get("hloubka_vrtu_m")
            if (
                pump_depth is not None
                and hloubka_vrtu is not None
                and isinstance(pump_depth, (int, float))
                and isinstance(hloubka_vrtu, (int, float))
                and pump_depth > hloubka_vrtu
            ):
                warns.append(
                    f"{well_id}.pump_tests[{j}].cerpadlo_hloubka_m={pump_depth} m "
                    f"превышает hloubka_vrtu_m={hloubka_vrtu} m "
                    f"— физически невозможно, сброшено в null"
                )
                rpt["cerpadlo_hloubka_m"] = None

            try:
                pt_model = PumpTestModel(well_id=well_id, **rpt)
            except (ValidationError, TypeError) as e:
                errors.append(f"PumpTest {well_id}[{j}]: {e}")
                pt_model = PumpTestModel(well_id=well_id)

            ts_points: list[TimeSeriesPointModel] = []
            for k, ts in enumerate(time_series_raw):
                if not isinstance(ts, dict):
                    continue
                try:
                    ts_points.append(TimeSeriesPointModel(test_id=0, **ts))
                except (ValidationError, TypeError) as e:
                    errors.append(f"TimeSeries {well_id}[{j}][{k}]: {e}")

            validated_pump_tests.append(ValidatedPumpTest(pt_model, ts_points))

        # -- GeologicalProfile -------------------------------------------------
        geo_layers: list[GeologicalLayerModel] = []
        for k, layer in enumerate(rw.get("geological_profile") or []):
            if not isinstance(layer, dict):
                continue
            try:
                geo_layers.append(GeologicalLayerModel(well_id=well_id, **layer))
            except (ValidationError, TypeError) as e:
                errors.append(f"GeologicalProfile {well_id}[{k}]: {e}")

        # -- Сбор _quote полей для RAG/ExtractionQuotes --------------------------------
        # WHY: Pydantic отфильтровывает неизвестные поля — храним в raw_quotes
        raw_quotes: dict = {}
        for k, v in rw.items():
            if k.endswith("_quote") and v is not None:
                raw_quotes[k[:-6]] = v  # "hloubka_vrtu_m_quote" -> "hloubka_vrtu_m"
        raw_yields_q = (rw.get("yields") or {})
        yields_quotes = {k[:-6]: v for k, v in raw_yields_q.items()
                        if k.endswith("_quote") and v is not None}
        if yields_quotes:
            raw_quotes["yields"] = yields_quotes
        pump_quotes_list = []
        for rpt_q in (rw.get("pump_tests") or []):
            if isinstance(rpt_q, dict):
                pq = {k[:-6]: v for k, v in rpt_q.items()
                      if k.endswith("_quote") and v is not None}
                pump_quotes_list.append(pq)
            else:
                pump_quotes_list.append({})
        if any(pump_quotes_list):
            raw_quotes["pump_tests"] = pump_quotes_list

        validated_wells.append(ValidatedWell(
            borehole=borehole,
            water_levels=water_levels,
            yields=yields_model,
            pump_tests=validated_pump_tests,
            geological_profile=geo_layers,
            raw_quotes=raw_quotes,
        ))

    return ValidatedDoc(
        document=document,
        wells=validated_wells,
        extraction_meta=extraction_meta,
        warnings=warns,
        errors=errors,
    )


# -- Отчёт для консоли ---------------------------------------------------------

def print_validation_report(result: ValidatedDoc) -> None:
    print("\n-- VALIDATION REPORT -------------------------------------------------")
    print(f"  Документ  : {result.document.nazev_akce or '(без названия)'}")
    print(f"  doc_id    : {result.document.doc_id}")
    print(f"  Парсер    : {result.extraction_meta.parser_used}"
          + (" [FALLBACK]" if result.extraction_meta.processed_by_fallback else ""))
    print(f"  Модель    : {result.extraction_meta.model_version}")
    print(f"  Скважин   : {len(result.wells)}")

    for vw in result.wells:
        b = vw.borehole
        print(f"\n  [{b.well_id}]")
        print(f"    typ_studny           = {b.typ_studny}")
        print(f"    hloubka_vrtu_m       = {b.hloubka_vrtu_m} m")
        print(f"    narazena_hladina_m   = {b.narazena_hladina_m!r}  "
              f"(min={b.narazena_min_m}, max={b.narazena_max_m})")
        print(f"    water_levels         = {len(vw.water_levels)} горизонт(ов)")
        for lv in vw.water_levels:
            print(f"      [{lv.poradi}] {lv.hladina_m} m")
        print(f"    ustaljena_hladina_m  = {b.ustaljena_hladina_m} m")
        if vw.yields:
            y = vw.yields
            print(f"    vydatnost_prumerna_ls    = {y.vydatnost_prumerna_ls} l/s")
            print(f"    vydatnost_prumerna_m3den = {y.vydatnost_prumerna_m3_den} m³/d")
            print(f"    vydatnost_max_ls         = {y.vydatnost_max_ls} l/s")
        print(f"    pump_tests           = {len(vw.pump_tests)}")
        for pt in vw.pump_tests:
            print(f"      typ={pt.pump_test.typ_zkousky} "
                  f"datum={pt.pump_test.datum_zkousky} "
                  f"ts_points={len(pt.time_series)}")
        print(f"    geological_layers    = {len(vw.geological_profile)}")

    print()
    if result.warnings:
        print(f"  Предупреждения ({len(result.warnings)}):")
        for w in result.warnings:
            print(f"    [WARN]  {w}")

    if result.errors:
        print(f"\n  Ошибки валидации ({len(result.errors)}):")
        for e in result.errors:
            print(f"    [ERROR] {e}")
    else:
        print("  [OK] Ошибок валидации нет.")

    print("----------------------------------------------------------------------\n")
