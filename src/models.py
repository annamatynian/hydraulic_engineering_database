"""
models.py — Pydantic v2 models for the hydrogeological database.

Scope: strictly the fields listed in Parameters.docx (MVP).

Tables:
  1. DocumentModel        — document metadata
  2. BoreholeModel        — well passport
  2б. WaterLevelModel     — наражённые горизонты (один горизонт = одна строка)
  3. YieldModel           — yield / water demand
  4. PumpTestModel        — pumping test header
  5. TimeSeriesPointModel — čerpací / stoupací time series
  6. GeologicalLayerModel — geological profile
  7. ExtractionHistoryModel — audit log (pipeline-internal)

Архитектура narazena_hladina_m (2026-03-05):
  Одна скважина может иметь несколько наражённых водоносных горизонтов.
  Три уровня хранения:
    1. Boreholes.narazena_hladina_m TEXT  — сырой оригинал из документа,
       только для отображения ("5,0; 18,0; 40,0; 65,0; 88,0").
    2. Boreholes.narazena_min_m REAL      — первый/минимальный горизонт,
       Boreholes.narazena_max_m REAL      — последний/максимальный горизонт.
       Для быстрых запросов и фильтров без JOIN.
    3. BoreholeWaterLevels — каждый горизонт отдельной строкой с REAL,
       well_id — внешний ключ. Единственный источник истины для расчётов.

Physical guardrails:
  Boreholes:
    - hloubka_vrtu_m       : > 0, < 1000 m (ČSN 75 5115 practical limit)
    - hloubka_vrtu_m < 1.0 : WARNING only (valid for engineering probes)
    - ustaljena_hladina_m  : >= 0, <= hloubka_vrtu_m
  Yields:
    - vydatnost_prumerna_ls     : <= vydatnost_max_ls (okamžitá, l/s)
    - vydatnost_max_m3_mes      : <= vydatnost_max_m3_rok
  GeologicalProfile:
    - hloubka_do_m > hloubka_od_m (non-zero layer thickness)
"""

from __future__ import annotations

import re
import warnings
from datetime import datetime
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

# ── Reusable annotated types ─────────────────────────────────────────────────

BoreholeDepth = Annotated[
    float,
    Field(gt=0, lt=1000, description="Well depth [m], 0 < x < 1000 (ČSN 75 5115)"),
]

NonNegativeFloat = Annotated[float, Field(ge=0)]


# ── Table 1: Documents ───────────────────────────────────────────────────────
class DocumentModel(BaseModel):
    """
    Source document metadata.
    Parameters.docx: Specifikace výchozího dokumentu
    """
    doc_id:           str            = Field(..., min_length=1, max_length=12,
                                             description="First 12 chars of SHA-256")
    file_hash:        str            = Field(..., min_length=64, max_length=64,
                                             description="Full SHA-256 hex digest")
    nazev_akce:       Optional[str]      = None
    zpracovatel:      Optional[str]      = None
    spolecnost:       Optional[str]      = None
    datum:            Optional[str]      = None   # ISO 8601
    typ_zpravy:       Optional[str]      = None
    source_filename:  Optional[str]      = None
    ingestion_ts:     Optional[datetime] = None
    pipeline_version: Optional[str]      = None

    @field_validator("datum")
    @classmethod
    def validate_datum_format(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        if not re.match(r"^\d{4}(-\d{2}(-\d{2})?)?$", v):
            raise ValueError(
                f"datum must be ISO date (YYYY, YYYY-MM, or YYYY-MM-DD), got: {v!r}"
            )
        return v


# ── Table 2: Boreholes ───────────────────────────────────────────────────────
class BoreholeModel(BaseModel):
    """
    Well passport — strictly Parameters.docx fields only.

    narazena_hladina_m  — сырой текст из документа ("5,0; 18,0; 88,0"),
                          только для отображения, не для расчётов.
    narazena_min_m      — числовой минимальный горизонт, для быстрых
    narazena_max_m        фильтров без JOIN.
    Все горизонты для расчётов — в BoreholeWaterLevels (WaterLevelModel).
    """
    well_id:             str
    doc_id:              Optional[str] = None

    typ_studny:          Optional[Literal["vrtaná", "kopaná"]] = None
    lokalita:            Optional[str] = None
    hloubka_vrtu_m:      Optional[BoreholeDepth] = None

    vystroj_material:    Optional[str] = None
    vystroj_dimenze_mm:  Optional[str] = None
    perforace_vypaznice: Optional[str] = None

    zhlavi_typ:          Optional[Literal["zapuštěná", "polozapuštěná"]] = None
    zhlavi_material:     Optional[str] = None

    doporucena_hloubka_cerpadla_m: Optional[BoreholeDepth] = None

    # Сырой текст — только для отображения
    narazena_hladina_m:  Optional[str]             = None
    # Числовые поля — для быстрых запросов без JOIN
    narazena_min_m:      Optional[NonNegativeFloat] = None
    narazena_max_m:      Optional[NonNegativeFloat] = None
    # Устоявшийся уровень
    ustaljena_hladina_m: Optional[NonNegativeFloat] = None

    @field_validator("narazena_hladina_m", mode="before")
    @classmethod
    def coerce_narazena_to_str(cls, v: object) -> object:
        """
        Gemini иногда возвращает narazena_hladina_m как число (2.9) вместо
        строки ("2,9"). Перехватываем до Pydantic-коерции и конвертируем
        в чешский строковый формат с запятой.
        """
        if isinstance(v, (int, float)):
            warnings.warn(
                f"[SCHEMA] narazena_hladina_m received a number ({v!r}) — "
                "expected a string. Gemini violated the schema. "
                f"Auto-converting: {str(v).replace('.', ',')}",
                UserWarning,
                stacklevel=2,
            )
            return str(v).replace(".", ",")
        return v

    @model_validator(mode="after")
    def check_borehole_physics(self) -> "BoreholeModel":
        h  = self.hloubka_vrtu_m
        us = self.ustaljena_hladina_m
        mn = self.narazena_min_m
        mx = self.narazena_max_m

        if h is not None and h < 1.0:
            warnings.warn(
                f"[WARN] well_id='{self.well_id}': hloubka_vrtu_m={h} m < 1.0 m. "
                "Valid for engineering probes, not for ČSN 75 5115 water-supply wells.",
                UserWarning,
                stacklevel=2,
            )

        if h is not None and us is not None and us > h:
            raise ValueError(
                f"ustaljena_hladina_m ({us} m) cannot exceed hloubka_vrtu_m ({h} m)"
            )

        if h is not None and us is not None and us == h:
            warnings.warn(
                f"[WARN] well_id='{self.well_id}': ustaljena_hladina_m == hloubka_vrtu_m "
                f"({us} m) — свободный столб воды = 0. "
                "Вероятно напорная вода (уровень напора ниже дна скважины). "
                "Любые расчёты вида (hloubka - ustaljena) вернут 0 — "
                "защитить делители от деления на ноль.",
                UserWarning,
                stacklevel=2,
            )

        # narazena_max <= hloubka_vrtu_m
        if h is not None and mx is not None and mx > h:
            raise ValueError(
                f"narazena_max_m ({mx} m) cannot exceed hloubka_vrtu_m ({h} m)"
            )

        # narazena_min <= narazena_max
        if mn is not None and mx is not None and mn > mx:
            raise ValueError(
                f"narazena_min_m ({mn}) cannot exceed narazena_max_m ({mx})"
            )

        return self


# ── Table 2б: BoreholeWaterLevels ────────────────────────────────────────────
class WaterLevelModel(BaseModel):
    """
    Один наражённый водоносный горизонт скважины.

    Каждый горизонт — отдельная строка с REAL, привязанная к well_id.
    Единственный источник истины для всех расчётов по наражённым горизонтам:
      AVG, MIN, MAX, WHERE, GROUP BY well_id — всё работает нативно в SQL.

    Пример ZSS 1 с 5 горизонтами (в документе: "5,0; 18,0; 40,0; 65,0; 88,0"):
      WaterLevelModel(well_id='ZSS 1', hladina_m=5.0,  poradi=1)
      WaterLevelModel(well_id='ZSS 1', hladina_m=18.0, poradi=2)
      WaterLevelModel(well_id='ZSS 1', hladina_m=40.0, poradi=3)
      WaterLevelModel(well_id='ZSS 1', hladina_m=65.0, poradi=4)
      WaterLevelModel(well_id='ZSS 1', hladina_m=88.0, poradi=5)

    Все 5 значений привязаны к well_id='ZSS 1' и участвуют в расчётах.
    """
    level_id:  Optional[int] = None
    well_id:   str
    hladina_m: float = Field(ge=0, description="Глубина горизонта [m ниже поверхности терена]")
    poradi:    int   = Field(ge=1, description="Порядковый номер горизонта в документе (1, 2, 3...)")


# ── Table 3: Yields ──────────────────────────────────────────────────────────
class YieldModel(BaseModel):
    """
    Parameters-2.docx fields:
      - Průměrná okamžitá vydatnost (l/s)      → vydatnost_prumerna_ls
      - Průměrná denní vydatnost (m³/den)       → vydatnost_prumerna_m3_den
      - Maximální okamžitá vydatnost (l/s)      → vydatnost_max_ls
      - Maximální měsíční vydatnost (m³/měsíc)  → vydatnost_max_m3_mes
      - Maximální roční vydatnost (m³/rok)      → vydatnost_max_m3_rok
    """
    yield_id:                   Optional[int]              = None
    well_id:                    str

    vydatnost_prumerna_ls:      Optional[NonNegativeFloat] = None
    vydatnost_prumerna_m3_den:  Optional[NonNegativeFloat] = None
    vydatnost_max_ls:           Optional[NonNegativeFloat] = None
    # vydatnost_max_m3_den záměrně chybí — není v Parameters2
    vydatnost_max_m3_mes:       Optional[NonNegativeFloat] = None
    vydatnost_max_m3_rok:       Optional[NonNegativeFloat] = None

    @field_validator("vydatnost_max_m3_mes", "vydatnost_max_m3_rok", mode="before")
    @classmethod
    def warn_if_model_filled_pipeline_fields(
        cls, v: object, info: object
    ) -> object:
        """
        Эти поля должны всегда приходить как null от модели —
        pipeline считает их сам в compute_yield_calculations().
        Если Gemini всё-таки заполнил — предупреждаем, но значение сохраняем
        (pipeline не будет его перезаписывать благодаря условию «if ... is None»).
        """
        if v is not None:
            field_name = getattr(info, "field_name", "vydatnost_max_m3_*")
            warnings.warn(
                f"[SCHEMA] {field_name}={v!r} — это поле должно быть null от модели, "
                "pipeline считает его сам. Gemini нарушил инструкцию промпта.",
                UserWarning,
                stacklevel=2,
            )
        return v

    @model_validator(mode="after")
    def check_yield_consistency(self) -> "YieldModel":
        avg_ls = self.vydatnost_prumerna_ls
        max_ls = self.vydatnost_max_ls
        mes    = self.vydatnost_max_m3_mes
        rok    = self.vydatnost_max_m3_rok

        if avg_ls is not None and max_ls is not None and avg_ls > max_ls:
            raise ValueError(
                f"vydatnost_prumerna_ls ({avg_ls}) cannot exceed "
                f"vydatnost_max_ls ({max_ls})"
            )
        if mes is not None and rok is not None and mes > rok:
            raise ValueError(
                f"vydatnost_max_m3_mes ({mes}) cannot exceed "
                f"vydatnost_max_m3_rok ({rok}) — month > year is physically impossible"
            )
        return self


# ── Table 4: PumpTests ───────────────────────────────────────────────────────
class PumpTestModel(BaseModel):
    """
    Parameters.docx fields:
      - Datum provedení zkoušky
      - Čerpadlo umístěno v hloubce (m)
      - Průtok čerpadla (m³/h nebo l/s)
      - Vyhodnocení zkoušek (text)
    """
    test_id:              Optional[int]  = None
    well_id:              str

    datum_zkousky:        Optional[str]  = None
    typ_zkousky:          Optional[Literal["čerpací", "stoupací"]] = None

    staticka_hladina_m:   Optional[NonNegativeFloat] = None
    snizeni_max_m:        Optional[NonNegativeFloat] = None
    hladina_po_zk_m:      Optional[NonNegativeFloat] = None
    doba_zkousky_min:     Optional[int]  = Field(default=None, gt=0)

    cerpadlo_hloubka_m:   Optional[BoreholeDepth]    = None
    cerpadlo_prutok_m3_h: Optional[NonNegativeFloat] = None
    cerpadlo_prutok_ls:   Optional[NonNegativeFloat] = None

    hodnoceni:            Optional[str]  = None

    @model_validator(mode="after")
    def check_pump_test_physics(self) -> "PumpTestModel":
        # Верхняя граница времени: 30 дней = 43 200 минут
        if self.doba_zkousky_min is not None and self.doba_zkousky_min > 43_200:
            warnings.warn(
                f"[WARN] doba_zkousky_min={self.doba_zkousky_min} > 43 200 min (30 дней) "
                "— физически маловероятно",
                UserWarning,
                stacklevel=2,
            )
        return self


# ── Table 5: TestTimeSeries ──────────────────────────────────────────────────
class TimeSeriesPointModel(BaseModel):
    """One row per time step in a pumping/recovery test."""
    ts_id:     Optional[int]              = None
    test_id:   int
    cas_min:   float = Field(ge=0, description="Time since test start [minutes]")
    hladina_m: float
    Q_ls:      Optional[NonNegativeFloat] = None


# ── Table 6: GeologicalProfile ───────────────────────────────────────────────
class GeologicalLayerModel(BaseModel):
    """One row per lithological layer."""
    layer_id:     Optional[int] = None
    well_id:      str
    hloubka_od_m: float = Field(ge=0, description="Layer top [m below surface]")
    hloubka_do_m: float = Field(gt=0, description="Layer bottom [m below surface]")
    popis:        Optional[str] = None
    material_typ: Optional[str] = None

    _ALLOWED_MATERIAL_TYPES: set[str] = {
        "navážka", "písek", "štěrk", "jíl", "hlína",
        "slín", "slínovec", "jílovec", "jiné",
    }

    @field_validator("material_typ")
    @classmethod
    def validate_material_typ(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        allowed = {
            "navážka", "písek", "štěrk", "jíl", "hlína",
            "slín", "slínovec", "jílovec", "jiné",
        }
        if v not in allowed:
            warnings.warn(
                f"[SCHEMA] material_typ={v!r} není v povoleném seznamu "
                f"{sorted(allowed)} — nastaveno na 'jiné'",
                UserWarning,
                stacklevel=2,
            )
            return "jiné"
        return v

    @model_validator(mode="after")
    def check_layer_thickness(self) -> "GeologicalLayerModel":
        if self.hloubka_do_m <= self.hloubka_od_m:
            raise ValueError(
                f"hloubka_do_m ({self.hloubka_do_m}) must be > "
                f"hloubka_od_m ({self.hloubka_od_m}) — zero-thickness layer"
            )
        return self


# ── Table 7: ExtractionHistory (pipeline-internal audit log) ─────────────────
class ExtractionHistoryModel(BaseModel):
    """Pipeline audit — tracks all extractions and human corrections."""
    history_id:       Optional[int]      = None
    well_id:          Optional[str]      = None
    table_name:       str
    field_name:       str
    old_value:        Optional[str]      = None
    new_value:        Optional[str]      = None
    changed_by:       Optional[Literal["human", "auto"]] = None
    model_version:    Optional[str]      = None
    pipeline_version: Optional[str]      = None
    ts:               Optional[datetime] = None


# ── Tables W1–W2: Water Analysis ──────────────────────────────────────────

class WaterAnalysisProtocolModel(BaseModel):
    """
    Metadata of a laboratory water analysis protocol.
    One protocol = one row in WaterAnalysisProtocols.
    Linked to Documents via doc_id.

    Unique key: (doc_id, cislo_protokolu) — same protocol number
    from the same source document = duplicate.
    """
    protocol_id:     Optional[int] = None
    doc_id:          Optional[str] = None
    cislo_protokolu: Optional[str] = None
    datum_vystaveni: Optional[str] = None
    datum_odberu:    Optional[str] = None
    laborator:       Optional[str] = None
    zakaznik:        Optional[str] = None
    misto_odberu:    Optional[str] = None

    @field_validator("datum_vystaveni", "datum_odberu", mode="before")
    @classmethod
    def validate_date_format(cls, v: object) -> object:
        if v is None:
            return v
        if not re.match(r"^\d{4}(-\d{2}(-\d{2})?)?$", str(v)):
            raise ValueError(
                f"Date must be ISO (YYYY, YYYY-MM or YYYY-MM-DD), got: {v!r}"
            )
        return v


# ── Единый источник порогов риска (Water_analysis_evaluation2.xlsx) ──────────
# WHY: модульная константа, а не атрибут класса — Pydantic v2 перехватывает
# __getattr__ на BaseModel и не разрешает обращение к class-level dict снаружи.
# Импортируй напрямую: from src.models import WATER_RISK_THRESHOLDS
# Формат: param → (low, high)
#   значение < low           → Nízká
#   low <= значение < high   → Střední
#   значение >= high         → Vysoká
WATER_RISK_THRESHOLDS: dict[str, tuple[float, float]] = {
    "Ca":           (80.0,    120.0),   # mg/l
    "Fe":           (0.2,     1.5),     # mg/l
    "Mn":           (0.1,     1.5),     # mg/l
    "konduktivita": (75.0,    300.0),   # mS/m
    "koliformni":   (10000.0, 50000.0), # KTJ/100ml
    "ecoli":        (10000.0, 50000.0), # KTJ/100ml
}


class WaterAnalysisSampleModel(BaseModel):
    """
    Results of one water sample analysis.
    One sample = one row in WaterAnalysisSamples.
    One protocol → one or more samples.

    Part A: measured parameter values + risk classification
            (Nízká / Střední / Vysoká) for:
            Ca, Fe, Mn, konduktivita, koliformní bakterie, E. coli.
    Part B: water hardness in mmol/l and °dH with textual classification.

    Physics guardrails (model_validator):
      - tvrdost_dH is auto-calculated as tvrdost_mmol_l × 5.6 if missing.
      - If both are given but differ by more than ±0.2, warn and recalculate.
      - klasifikace_tvrdosti is auto-set if tvrdost_dH is computed and
        klasifikace_tvrdosti was None.
    """
    sample_id:      Optional[int] = None
    protocol_id:    int
    well_id:        Optional[str] = None
    nazev_vzorku:   Optional[str] = None
    sample_ref:     Optional[str] = None
    datum_odberu:   Optional[str] = None

    # ── Part A: measured values + risk classification ──────────────────────
    Ca_mg_l:                 Optional[NonNegativeFloat] = None
    Ca_klasifikace_rizika:   Optional[Literal["Nízká", "Střední", "Vysoká"]] = None

    Fe_mg_l:                 Optional[NonNegativeFloat] = None
    Fe_klasifikace_rizika:   Optional[Literal["Nízká", "Střední", "Vysoká"]] = None

    Mn_mg_l:                 Optional[NonNegativeFloat] = None
    Mn_klasifikace_rizika:   Optional[Literal["Nízká", "Střední", "Vysoká"]] = None

    konduktivita_ms_m:       Optional[NonNegativeFloat] = None
    konduktivita_klasifikace: Optional[Literal["Nízká", "Střední", "Vysoká"]] = None

    koliformni_ktj_100ml:    Optional[NonNegativeFloat] = None
    koliformni_klasifikace:  Optional[Literal["Nízká", "Střední", "Vysoká"]] = None

    ecoli_ktj_100ml:         Optional[NonNegativeFloat] = None
    ecoli_klasifikace:       Optional[Literal["Nízká", "Střední", "Vysoká"]] = None

    # ── Part B: water hardness ──────────────────────────────────────────
    tvrdost_mmol_l:       Optional[NonNegativeFloat] = None
    tvrdost_dH:           Optional[NonNegativeFloat] = None
    klasifikace_tvrdosti: Optional[Literal[
        "Měkká", "Středně tvrdá", "Tvrdá", "Velmi tvrdá", "Extrémně tvrdá"
    ]] = None

    # ── Static helpers ──────────────────────────────────────────────────

    @staticmethod
    def classify_tvrdost(dH: float) -> str:
        """
        Classify water hardness by °dH value.

        Thresholds per Water_analysis_evaluation2.xlsx (Část B):
          [0,  8) °dH → Měkká
          [8, 12) °dH → Středně tvrdá
          [12, 18) °dH → Tvrdá
          [18, 30) °dH → Velmi tvrdá
          ≥ 30    °dH → Extrémně tvrdá

        Boundary belongs to the HIGHER category (e.g. exactly 8 °dH → Středně tvrdá).
        Verified against Excel example: 5 mmol/l × 5.6 = 28.0 °dH → Velmi tvrdá ✓
        """
        if dH < 8:
            return "Měkká"
        elif dH < 12:
            return "Středně tvrdá"
        elif dH < 18:
            return "Tvrdá"
        elif dH < 30:
            return "Velmi tvrdá"
        else:
            return "Extrémně tvrdá"

    @staticmethod
    def classify_rizika(value: float, param: str) -> str:
        """
        Classify risk level for a measured water parameter.

        Thresholds (from Water_analysis_evaluation2.xlsx) — see RISK_THRESHOLDS.
          Ca [mg/l]:           < 80 → Nízká | 80–120 → Střední | >= 120 → Vysoká
          Fe [mg/l]:           < 0.2 → Nízká | 0.2–1.5 → Střední | >= 1.5 → Vysoká
          Mn [mg/l]:           < 0.1 → Nízká | 0.1–1.5 → Střední | >= 1.5 → Vysoká
          konduktivita [mS/m]: < 75  → Nízká | 75–300 → Střední | >= 300 → Vysoká
          koliformni [KTJ/100ml]: < 10000 → Nízká | 10000–50000 → Střední | >= 50000 → Vysoká
          ecoli [KTJ/100ml]:   < 10000 → Nízká | 10000–50000 → Střední | >= 50000 → Vysoká
        """
        thresholds = WATER_RISK_THRESHOLDS
        if param not in thresholds:
            raise ValueError(
                f"Unknown param {param!r}. "
                f"Allowed: {sorted(thresholds)}"
            )
        low, high = thresholds[param]
        if value < low:
            return "Nízká"
        elif value < high:
            return "Střední"
        else:
            return "Vysoká"

    # ── Physics validator ─────────────────────────────────────────────────

    @model_validator(mode="after")
    def compute_derived(self) -> "WaterAnalysisSampleModel":
        """
        Принудительно вычисляет ВСЕ производные поля независимо от того,
        что передала модель.

        Архитектура (v2): модель возвращает только сырые числа и цитаты.
        Весь расчёт (tvrdost_dH, все klasifikace) выполняется здесь.
        Значения из JSON модели для этих полей игнорируются.

        tvrdost_dH:
          Всегда пересчитывается из tvrdost_mmol_l × 5.6.
          Если модель передала tvrdost_dH != null — предупреждаем (нарушение промпта),
          но всё равно перезаписываем правильным значением.

        klasifikace_*:
          Всегда вычисляются из числовых значений через classify_rizika / classify_tvrdost.
          Значения классификаций из JSON модели игнорируются полностью.
        """
        mmol = self.tvrdost_mmol_l
        dH   = self.tvrdost_dH

        # ── tvrdost_dH: принудительный пересчёт ────────────────────────────
        if mmol is not None:
            computed_dH = round(mmol * 5.6, 2)
            if dH is not None and abs(dH - computed_dH) > 0.05:
                warnings.warn(
                    f"[SCHEMA] Промпт нарушен: модель вернула tvrdost_dH={dH}, "
                    f"ожидался null. Перезаписываем правильным значением {computed_dH}.",
                    UserWarning,
                    stacklevel=2,
                )
            self.tvrdost_dH = computed_dH
        else:
            self.tvrdost_dH = None

        # ── klasifikace_tvrdosti: всегда из кода ───────────────────────────
        if self.tvrdost_dH is not None:
            self.klasifikace_tvrdosti = self.classify_tvrdost(self.tvrdost_dH)
        else:
            self.klasifikace_tvrdosti = None

        # ── klasifikace_rizika: всегда из кода ────────────────────────────
        pairs = [
            ("Ca",           self.Ca_mg_l,              "Ca_klasifikace_rizika"),
            ("Fe",           self.Fe_mg_l,              "Fe_klasifikace_rizika"),
            ("Mn",           self.Mn_mg_l,              "Mn_klasifikace_rizika"),
            ("konduktivita", self.konduktivita_ms_m,    "konduktivita_klasifikace"),
            ("koliformni",   self.koliformni_ktj_100ml, "koliformni_klasifikace"),
            ("ecoli",        self.ecoli_ktj_100ml,       "ecoli_klasifikace"),
        ]
        for param, value, attr in pairs:
            if value is not None:
                object.__setattr__(self, attr, self.classify_rizika(value, param))
            else:
                object.__setattr__(self, attr, None)

        return self
