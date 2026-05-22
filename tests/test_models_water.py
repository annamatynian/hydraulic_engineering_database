"""
test_models_water.py — тесты для WaterAnalysisSampleModel и WaterAnalysisProtocolModel.

Покрывает:
  1. classify_rizika() — все 6 параметров, все граничные значения
  2. classify_tvrdost() — все 5 категорий, все граничные значения
  3. compute_derived() — принудительный пересчёт tvrdost_dH и klasifikace
  4. compute_derived() — нарушение промпта (модель передала dH != null)
  5. Физические ограничения (NonNegativeFloat)
  6. WaterAnalysisProtocolModel — date validation

Принципы:
  - Нет внешних зависимостей (Gemini, PDF, файлы).
  - Граничные значения: значение-ε, точно на границе, значение+ε.
  - Значения из Excel (Water_analysis_evaluation2.xlsx) — источник истины.

Запуск:
    pytest tests/test_models_water.py -v
"""

import warnings
import pytest
from pydantic import ValidationError

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.models import WaterAnalysisSampleModel, WaterAnalysisProtocolModel


# ─── Вспомогательная фабрика ──────────────────────────────────────────────────

def make_sample(**kwargs) -> WaterAnalysisSampleModel:
    """
    Создаёт минимально валидный образец с переопределением полей через kwargs.
    Все числовые поля = None по умолчанию → compute_derived() не ломается.
    """
    defaults = dict(
        protocol_id=1,
        Ca_mg_l=None, Fe_mg_l=None, Mn_mg_l=None,
        konduktivita_ms_m=None, koliformni_ktj_100ml=None,
        ecoli_ktj_100ml=None, tvrdost_mmol_l=None,
    )
    defaults.update(kwargs)
    return WaterAnalysisSampleModel(**defaults)


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 1: classify_rizika — Часть A (граничные значения из Excel)
# Источник: Water_analysis_evaluation2.xlsx, лист List1
# ═══════════════════════════════════════════════════════════════════════════════

class TestClassifyRizikaCA:
    """Ca [mg/l]: <80 → Nízká | 80–120 → Střední | ≥120 → Vysoká"""

    def test_nizka_below_boundary(self):
        s = make_sample(Ca_mg_l=79.99)
        assert s.Ca_klasifikace_rizika == "Nízká"

    def test_nizka_zero(self):
        s = make_sample(Ca_mg_l=0.0)
        assert s.Ca_klasifikace_rizika == "Nízká"

    def test_stredni_at_lower_boundary(self):
        # Граница: ровно 80 → Střední (≥80)
        s = make_sample(Ca_mg_l=80.0)
        assert s.Ca_klasifikace_rizika == "Střední"

    def test_stredni_mid(self):
        s = make_sample(Ca_mg_l=100.0)
        assert s.Ca_klasifikace_rizika == "Střední"

    def test_stredni_just_before_upper_boundary(self):
        s = make_sample(Ca_mg_l=119.99)
        assert s.Ca_klasifikace_rizika == "Střední"

    def test_vysoka_at_upper_boundary(self):
        # Граница: ровно 120 → Vysoká (≥120)
        s = make_sample(Ca_mg_l=120.0)
        assert s.Ca_klasifikace_rizika == "Vysoká"

    def test_vysoka_above(self):
        # Пример из Excel: Ca=171 → Vysoká
        s = make_sample(Ca_mg_l=171.0)
        assert s.Ca_klasifikace_rizika == "Vysoká"

    def test_none_value_gives_none_classification(self):
        s = make_sample(Ca_mg_l=None)
        assert s.Ca_klasifikace_rizika is None


class TestClassifyRizikaFe:
    """Fe [mg/l]: <0.2 → Nízká | 0.2–1.5 → Střední | ≥1.5 → Vysoká"""

    def test_nizka_below_boundary(self):
        s = make_sample(Fe_mg_l=0.1999)
        assert s.Fe_klasifikace_rizika == "Nízká"

    def test_nizka_loq(self):
        # <LOQ → 0 в JSON → Nízká
        s = make_sample(Fe_mg_l=0.0)
        assert s.Fe_klasifikace_rizika == "Nízká"

    def test_stredni_at_boundary(self):
        s = make_sample(Fe_mg_l=0.2)
        assert s.Fe_klasifikace_rizika == "Střední"

    def test_stredni_excel_example(self):
        # Пример из Excel: Fe=0.55 → Medium hazard (0,2–1,5)
        s = make_sample(Fe_mg_l=0.55)
        assert s.Fe_klasifikace_rizika == "Střední"

    def test_stredni_just_before_upper(self):
        s = make_sample(Fe_mg_l=1.4999)
        assert s.Fe_klasifikace_rizika == "Střední"

    def test_vysoka_at_upper_boundary(self):
        s = make_sample(Fe_mg_l=1.5)
        assert s.Fe_klasifikace_rizika == "Vysoká"

    def test_none_gives_none(self):
        s = make_sample(Fe_mg_l=None)
        assert s.Fe_klasifikace_rizika is None


class TestClassifyRizikaMn:
    """Mn [mg/l]: <0.1 → Nízká | 0.1–1.5 → Střední | ≥1.5 → Vysoká"""

    def test_nizka(self):
        s = make_sample(Mn_mg_l=0.0999)
        assert s.Mn_klasifikace_rizika == "Nízká"

    def test_stredni_at_boundary(self):
        s = make_sample(Mn_mg_l=0.1)
        assert s.Mn_klasifikace_rizika == "Střední"

    def test_vysoka_at_boundary(self):
        s = make_sample(Mn_mg_l=1.5)
        assert s.Mn_klasifikace_rizika == "Vysoká"

    def test_none_gives_none(self):
        s = make_sample(Mn_mg_l=None)
        assert s.Mn_klasifikace_rizika is None


class TestClassifyRizikaKonduktivita:
    """konduktivita [mS/m]: <75 → Nízká | 75–300 → Střední | ≥300 → Vysoká"""

    def test_nizka_below_boundary(self):
        s = make_sample(konduktivita_ms_m=74.99)
        assert s.konduktivita_klasifikace == "Nízká"

    def test_stredni_at_lower_boundary(self):
        s = make_sample(konduktivita_ms_m=75.0)
        assert s.konduktivita_klasifikace == "Střední"

    def test_stredni_mid(self):
        s = make_sample(konduktivita_ms_m=141.0)
        assert s.konduktivita_klasifikace == "Střední"

    def test_stredni_just_before_upper(self):
        s = make_sample(konduktivita_ms_m=299.99)
        assert s.konduktivita_klasifikace == "Střední"

    def test_vysoka_at_upper_boundary(self):
        s = make_sample(konduktivita_ms_m=300.0)
        assert s.konduktivita_klasifikace == "Vysoká"

    def test_none_gives_none(self):
        s = make_sample(konduktivita_ms_m=None)
        assert s.konduktivita_klasifikace is None


class TestClassifyRizikaKoliformni:
    """koliformní bakterie [KTJ/100ml]: <10000 → Nízká | 10000–50000 → Střední | ≥50000 → Vysoká"""

    def test_nizka_below_boundary(self):
        s = make_sample(koliformni_ktj_100ml=9999.0)
        assert s.koliformni_klasifikace == "Nízká"

    def test_nizka_zero(self):
        s = make_sample(koliformni_ktj_100ml=0.0)
        assert s.koliformni_klasifikace == "Nízká"

    def test_stredni_at_boundary(self):
        s = make_sample(koliformni_ktj_100ml=10000.0)
        assert s.koliformni_klasifikace == "Střední"

    def test_stredni_mid(self):
        s = make_sample(koliformni_ktj_100ml=30000.0)
        assert s.koliformni_klasifikace == "Střední"

    def test_vysoka_at_boundary(self):
        s = make_sample(koliformni_ktj_100ml=50000.0)
        assert s.koliformni_klasifikace == "Vysoká"

    def test_none_gives_none(self):
        s = make_sample(koliformni_ktj_100ml=None)
        assert s.koliformni_klasifikace is None


class TestClassifyRizikaEcoli:
    """E. coli [KTJ/100ml]: <10000 → Nízká | 10000–50000 → Střední | ≥50000 → Vysoká"""

    def test_nizka_loq(self):
        s = make_sample(ecoli_ktj_100ml=0.0)
        assert s.ecoli_klasifikace == "Nízká"

    def test_stredni_at_boundary(self):
        s = make_sample(ecoli_ktj_100ml=10000.0)
        assert s.ecoli_klasifikace == "Střední"

    def test_vysoka_at_boundary(self):
        s = make_sample(ecoli_ktj_100ml=50000.0)
        assert s.ecoli_klasifikace == "Vysoká"

    def test_none_gives_none(self):
        s = make_sample(ecoli_ktj_100ml=None)
        assert s.ecoli_klasifikace is None


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 2: classify_tvrdost — Часть B (границы из Excel)
# Excel: 0–8 / 8–12 / 12–18 / 18–30 / >30 °dH
# Граница принадлежит ВЫСШЕЙ категории (8.0 → Středně tvrdá)
# ═══════════════════════════════════════════════════════════════════════════════

class TestClassifyTvrdost:
    """Прямое тестирование статического метода classify_tvrdost."""

    @pytest.mark.parametrize("dH,expected", [
        (0.0,   "Měkká"),
        (7.99,  "Měkká"),
        (8.0,   "Středně tvrdá"),   # граница → высшая категория
        (11.99, "Středně tvrdá"),
        (12.0,  "Tvrdá"),           # граница → высшая категория
        (17.99, "Tvrdá"),
        (18.0,  "Velmi tvrdá"),     # граница → высшая категория
        (28.0,  "Velmi tvrdá"),     # пример из Excel: 5 mmol/l × 5.6 = 28 → Velmi tvrdá
        (29.99, "Velmi tvrdá"),
        (30.0,  "Extrémně tvrdá"),  # граница → высшая категория
        (35.0,  "Extrémně tvrdá"),
    ])
    def test_boundary(self, dH, expected):
        result = WaterAnalysisSampleModel.classify_tvrdost(dH)
        assert result == expected, f"classify_tvrdost({dH}) = {result!r}, expected {expected!r}"

    def test_excel_example(self):
        # Контрольный пример из Excel: 5 mmol/l × 5.6 = 28.0 → Velmi tvrdá
        assert WaterAnalysisSampleModel.classify_tvrdost(28.0) == "Velmi tvrdá"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 3: compute_derived() — tvrdost_dH вычисляется принудительно
# ═══════════════════════════════════════════════════════════════════════════════

class TestComputeDerivedTvrdost:
    """model_validator.compute_derived() — tvrdost_dH = mmol × 5.6"""

    def test_dh_computed_when_mmol_given(self):
        # Стандартный случай: модель вернула mmol, dH = null
        s = make_sample(tvrdost_mmol_l=4.83)
        # WHY abs=0.1: 4.83 * 5.6 = 27.048, не 27.0 — допуск должен покрывать реальный результат
        assert s.tvrdost_dH == pytest.approx(27.0, abs=0.1)
        assert s.klasifikace_tvrdosti == "Velmi tvrdá"

    def test_excel_example_5mmol(self):
        # Пример из Excel: 5 mmol/l → 28.0 °dH → Velmi tvrdá
        s = make_sample(tvrdost_mmol_l=5.0)
        assert s.tvrdost_dH == pytest.approx(28.0)
        assert s.klasifikace_tvrdosti == "Velmi tvrdá"

    def test_soft_water(self):
        # Мягкая вода: 1.0 mmol/l × 5.6 = 5.6 → Měkká
        s = make_sample(tvrdost_mmol_l=1.0)
        assert s.tvrdost_dH == pytest.approx(5.6)
        assert s.klasifikace_tvrdosti == "Měkká"

    def test_hard_boundary(self):
        # Граница Tvrdá/Velmi tvrdá: 18/5.6 = 3.214 mmol/l → dH = 18.0 → Velmi tvrdá
        s = make_sample(tvrdost_mmol_l=round(18.0 / 5.6, 6))
        assert s.tvrdost_dH == pytest.approx(18.0, abs=0.05)
        assert s.klasifikace_tvrdosti == "Velmi tvrdá"

    def test_none_mmol_gives_none_dh(self):
        s = make_sample(tvrdost_mmol_l=None)
        assert s.tvrdost_dH is None
        assert s.klasifikace_tvrdosti is None

    def test_prompt_violation_model_sends_dh(self):
        # Нарушение промпта: модель передала tvrdost_dH != null.
        # Ожидаем: предупреждение + значение перезаписано правильным.
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            s = WaterAnalysisSampleModel(
                protocol_id=1,
                tvrdost_mmol_l=5.0,
                tvrdost_dH=99.0,   # модель нарушила промпт
            )
        # dH должен быть перезаписан: 5.0 × 5.6 = 28.0
        assert s.tvrdost_dH == pytest.approx(28.0)
        assert s.klasifikace_tvrdosti == "Velmi tvrdá"
        # Должно быть предупреждение
        assert any("промпт нарушен" in str(w.message).lower() or
                   "99" in str(w.message)
                   for w in caught), "Ожидалось UserWarning о нарушении промпта"

    def test_prompt_ok_model_sends_null_dh(self):
        # Нормальная работа: модель отдала null (как и должна)
        s = WaterAnalysisSampleModel(
            protocol_id=1,
            tvrdost_mmol_l=5.0,
            tvrdost_dH=None,  # правильное поведение модели
        )
        assert s.tvrdost_dH == pytest.approx(28.0)


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 4: compute_derived() — все klasifikace вычисляются из чисел
# ═══════════════════════════════════════════════════════════════════════════════

class TestComputeDerivedAllKlasifikace:
    """Все классификации вычисляются принудительно, значения из JSON игнорируются."""

    def test_full_sample_all_parameters(self):
        # Реалистичный образец — все параметры заданы
        s = make_sample(
            Ca_mg_l=171.0,
            Fe_mg_l=0.0443,
            Mn_mg_l=0.00762,
            konduktivita_ms_m=141.0,
            koliformni_ktj_100ml=5.0,
            ecoli_ktj_100ml=0.0,
            tvrdost_mmol_l=4.83,
        )
        assert s.Ca_klasifikace_rizika == "Vysoká"      # 171 ≥ 120
        assert s.Fe_klasifikace_rizika == "Nízká"       # 0.0443 < 0.2
        assert s.Mn_klasifikace_rizika == "Nízká"       # 0.00762 < 0.1
        assert s.konduktivita_klasifikace == "Střední"  # 75 ≤ 141 < 300
        assert s.koliformni_klasifikace == "Nízká"      # 5 < 10000
        assert s.ecoli_klasifikace == "Nízká"           # 0 < 10000
        # WHY abs=0.1: 4.83 * 5.6 = 27.048, не 27.0 — допуск должен покрывать реальный результат
        assert s.tvrdost_dH == pytest.approx(27.0, abs=0.1)
        assert s.klasifikace_tvrdosti == "Velmi tvrdá"

    def test_model_returned_wrong_classifications_are_ignored(self):
        # Модель вернула неверные классификации — compute_derived их заменяет
        s = WaterAnalysisSampleModel(
            protocol_id=1,
            Ca_mg_l=171.0,
            Ca_klasifikace_rizika="Nízká",   # НЕВЕРНО от модели — должно стать Vysoká
            Fe_mg_l=0.05,
            Fe_klasifikace_rizika="Vysoká",  # НЕВЕРНО от модели — должно стать Nízká
        )
        assert s.Ca_klasifikace_rizika == "Vysoká"
        assert s.Fe_klasifikace_rizika == "Nízká"

    def test_all_none_all_classifications_none(self):
        s = make_sample()  # все числа = None
        assert s.Ca_klasifikace_rizika is None
        assert s.Fe_klasifikace_rizika is None
        assert s.Mn_klasifikace_rizika is None
        assert s.konduktivita_klasifikace is None
        assert s.koliformni_klasifikace is None
        assert s.ecoli_klasifikace is None
        assert s.tvrdost_dH is None
        assert s.klasifikace_tvrdosti is None


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 5: физические ограничения (NonNegativeFloat)
# ═══════════════════════════════════════════════════════════════════════════════

class TestPhysicalConstraints:
    """Отрицательные значения измеренных параметров физически невозможны."""

    @pytest.mark.parametrize("field,value", [
        ("Ca_mg_l",              -0.001),
        ("Fe_mg_l",              -0.001),
        ("Mn_mg_l",              -0.001),
        ("konduktivita_ms_m",    -1.0),
        ("koliformni_ktj_100ml", -1.0),
        ("ecoli_ktj_100ml",      -1.0),
        ("tvrdost_mmol_l",       -0.001),
    ])
    def test_negative_value_rejected(self, field, value):
        with pytest.raises(ValidationError):
            WaterAnalysisSampleModel(protocol_id=1, **{field: value})

    @pytest.mark.parametrize("field", [
        "Ca_mg_l", "Fe_mg_l", "Mn_mg_l",
        "konduktivita_ms_m", "koliformni_ktj_100ml",
        "ecoli_ktj_100ml", "tvrdost_mmol_l",
    ])
    def test_zero_value_accepted(self, field):
        # 0 — валидно (значение <LOQ кодируется как 0)
        s = WaterAnalysisSampleModel(protocol_id=1, **{field: 0.0})
        assert getattr(s, field) == 0.0


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 6: WaterAnalysisProtocolModel
# ═══════════════════════════════════════════════════════════════════════════════

class TestWaterAnalysisProtocolModel:
    """Метаданные протокола — date validation и nullable поля."""

    def test_valid_protocol_full(self):
        p = WaterAnalysisProtocolModel(
            doc_id="abc123def456",
            cislo_protokolu="PR2512139",
            datum_vystaveni="2025-02-13",
            datum_odberu="2025-02-10",
            laborator="ALS Czech Republic, s.r.o.",
            zakaznik="ProfiVoda s.r.o.",
            misto_odberu="Pardubice, parc. č. 2400/1",
        )
        assert p.cislo_protokolu == "PR2512139"
        assert p.datum_vystaveni == "2025-02-13"

    def test_valid_protocol_minimal(self):
        # Все поля Optional — минимальный протокол без данных валиден
        p = WaterAnalysisProtocolModel(protocol_id=None)
        assert p.cislo_protokolu is None

    def test_invalid_date_format_czech(self):
        # Чешский формат даты — не ISO → ValidationError
        with pytest.raises(ValidationError):
            WaterAnalysisProtocolModel(datum_vystaveni="13.2.2025")

    def test_invalid_date_format_slash(self):
        with pytest.raises(ValidationError):
            WaterAnalysisProtocolModel(datum_vystaveni="2025/02/13")

    def test_valid_date_year_only(self):
        p = WaterAnalysisProtocolModel(datum_vystaveni="2025")
        assert p.datum_vystaveni == "2025"

    def test_valid_date_year_month(self):
        p = WaterAnalysisProtocolModel(datum_vystaveni="2025-02")
        assert p.datum_vystaveni == "2025-02"

    def test_both_date_fields_validated(self):
        # Оба поля валидируются одним @field_validator
        with pytest.raises(ValidationError):
            WaterAnalysisProtocolModel(datum_odberu="13.2.2025")
