"""
test_models.py — pytest test suite for hydrogeological Pydantic v2 models.
MVP scope: strictly Parameters.docx fields only.

 ░▒▓█  HYDRO-VALIDATION SYSTEM v2.0  █▓▒░
 ▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄
 ██  PHYSICAL REALITY ENFORCEMENT    ██
 ██  Parameters.docx MVP Scope       ██
 ██  ČSN 75 5115 Compliance Layer    ██
 ▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀

Real data sources used in success cases:
  - Pardubice HDZ (HDZ Vyhodnocení Pardubice.pdf, ProfiVoda 2025-04-09):
      hloubka=6.99m, ustaljena=3.82m, Q=1.35 l/s
      cerpadlo_hloubka=5.5m, cerpadlo_prutok=4.86 m³/h, snizeni=1.13m
  - ODSZ Stránecká Zhoř (ODSZ_INŽENÝRSKOGEOLOGICKÝ_PRŮZKUM_240523.pdf):
      hloubka=9.3m, narazena=2.50m, ustaljena=1.50m
      profil: 0.00-0.15 hlína / 0.15-1.00 navážka / 1.00-1.50 jíl
              1.50-3.30 eluvium syenitu / 3.30-4.50 syenit

Run with:
    pytest tests/test_models.py -v
"""

import warnings
import pytest
from pydantic import ValidationError

import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from models import (
    DocumentModel,
    BoreholeModel,
    YieldModel,
    PumpTestModel,
    TimeSeriesPointModel,
    GeologicalLayerModel,
    ExtractionHistoryModel,
)


# ═══════════════════════════════════════════════════════════════════════════════
#  ░▒▓  SECTION 1: BOREHOLE DEPTH  ▓▒░
# ═══════════════════════════════════════════════════════════════════════════════

class TestBoreholeDepth:
    """hloubka_vrtu_m — физические ограничения глубины."""

    def test_fail_negative_depth(self):
        # [BREACH] отрицательная глубина — физически невозможно
        with pytest.raises(ValidationError):
            BoreholeModel(well_id="X", hloubka_vrtu_m=-5.0)

    def test_fail_zero_depth(self):
        # [BREACH] нулевая глубина — скважины не существует
        with pytest.raises(ValidationError):
            BoreholeModel(well_id="X", hloubka_vrtu_m=0.0)

    def test_fail_depth_above_1000m(self):
        # [BREACH] > 1000 м — за пределами ČSN 75 5115
        with pytest.raises(ValidationError):
            BoreholeModel(well_id="X", hloubka_vrtu_m=1001.0)

    def test_pass_pardubice_real_depth(self):
        # [OK] 6.99 м — реальные данные Pardubice HDZ
        b = BoreholeModel(well_id="PARDUBICE-1", hloubka_vrtu_m=6.99)
        assert b.hloubka_vrtu_m == pytest.approx(6.99)

    def test_pass_odsz_real_depth(self):
        # [OK] 9.3 м — реальные данные ODSZ Stránecká Zhoř (SM J2)
        b = BoreholeModel(well_id="J2", hloubka_vrtu_m=4.5)
        assert b.hloubka_vrtu_m == pytest.approx(4.5)

    def test_pass_deep_industrial_well(self):
        # [OK] 89 м — типичная промышленная скважина
        b = BoreholeModel(well_id="ZLIN-VRT1", hloubka_vrtu_m=89.0)
        assert b.hloubka_vrtu_m == 89.0

    def test_warn_shallow_probe_under_1m(self):
        # [WARN only] 0.5 м — допустимо для инженерных зондов,
        # но не для водозаборных скважин ČSN 75 5115
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            b = BoreholeModel(well_id="SONDA-VS", hloubka_vrtu_m=0.5)
        assert b.hloubka_vrtu_m == 0.5
        assert any("1.0" in str(w.message) for w in caught), \
            "Expected UserWarning for depth < 1.0 m"


# ═══════════════════════════════════════════════════════════════════════════════
#  ░▒▓  SECTION 2: BOREHOLE WATER LEVELS  ▓▒░
# ═══════════════════════════════════════════════════════════════════════════════

class TestBoreholeWaterLevels:
    """
    narazena/ustaljena hladina vs. hloubka_vrtu_m.

    Архитектура narazena_hladina_m (models.py):
      narazena_hladina_m — Optional[str], сырой текст из документа,
                           только для отображения, не для расчётов.
      narazena_min_m     — Optional[float], числовой минимальный горизонт.
      narazena_max_m     — Optional[float], числовой максимальный горизонт.
    Валидация физических ограничений идёт через narazena_min_m / narazena_max_m.
    """

    def test_fail_narazena_max_exceeds_depth(self):
        # [BREACH] числовой горизонт ниже дна скважины — физически невозможно
        # WHY narazena_max_m: это числовое поле для валидации (не str narazena_hladina_m)
        with pytest.raises(ValidationError, match="narazena_max_m"):
            BoreholeModel(
                well_id="X",
                hloubka_vrtu_m=10.0,
                narazena_max_m=15.0,
            )

    def test_fail_ustaljena_exceeds_depth(self):
        # [BREACH] стабилизированный уровень ниже дна
        with pytest.raises(ValidationError, match="ustaljena_hladina_m"):
            BoreholeModel(
                well_id="X",
                hloubka_vrtu_m=10.0,
                ustaljena_hladina_m=12.0,
            )

    def test_fail_negative_narazena_min(self):
        # [BREACH] отрицательный числовой горизонт — невозможно (NonNegativeFloat)
        with pytest.raises(ValidationError):
            BoreholeModel(well_id="X", narazena_min_m=-1.0)

    def test_pass_narazena_max_equals_depth(self):
        # [OK] G2: горизонт вскрытия точно на дне — допустимо
        b = BoreholeModel(
            well_id="X",
            hloubka_vrtu_m=9.3,
            narazena_max_m=9.3,
        )
        assert b.narazena_max_m == pytest.approx(9.3)

    def test_pass_narazena_at_surface(self):
        # [OK] G1: горизонт 0 м — вода у поверхности (артезиан)
        b = BoreholeModel(
            well_id="X",
            hloubka_vrtu_m=15.0,
            narazena_min_m=0.0,
            ustaljena_hladina_m=0.0,
        )
        assert b.narazena_min_m == 0.0

    def test_pass_odsz_real_water_levels(self):
        # [OK] Реальные данные ODSZ J2 (Stránecká Zhoř):
        #   hloubka=4.50m, narazena=2.50m, ustaljena=1.50m
        b = BoreholeModel(
            well_id="J2",
            hloubka_vrtu_m=4.50,
            narazena_min_m=2.50,
            narazena_max_m=2.50,
            ustaljena_hladina_m=1.50,
        )
        assert b.ustaljena_hladina_m == pytest.approx(1.50)

    def test_pass_pardubice_real_water_levels(self):
        # [OK] Реальные данные Pardubice HDZ:
        #   hloubka=6.99m, narazena=3.82m, ustaljena=3.82m
        b = BoreholeModel(
            well_id="PARDUBICE-1",
            hloubka_vrtu_m=6.99,
            narazena_min_m=3.82,
            narazena_max_m=3.82,
            ustaljena_hladina_m=3.82,
        )
        assert b.narazena_max_m == pytest.approx(3.82)


# ═══════════════════════════════════════════════════════════════════════════════
#  ░▒▓  SECTION 3: YIELDS  ▓▒░
# ═══════════════════════════════════════════════════════════════════════════════

class TestYields:
    """Vydatnost — cross-field validation."""

    def test_fail_monthly_exceeds_annual(self):
        # [BREACH] месячный > годового — физически невозможно
        with pytest.raises(ValidationError, match="vydatnost_max_m3_mes"):
            YieldModel(
                well_id="X",
                vydatnost_max_m3_mes=500.0,
                vydatnost_max_m3_rok=100.0,
            )

    def test_fail_average_ls_exceeds_max_ls(self):
        # [BREACH] средний мгновенный дебит (l/s) > максимального — физически невозможно
        # WHY prumerna_ls/max_ls: vydatnost_max_m3_den намеренно отсутствует в модели
        # (не в Parameters2). Валидация реализована для пары l/s в check_yield_consistency.
        with pytest.raises(ValidationError, match="vydatnost_prumerna_ls"):
            YieldModel(
                well_id="X",
                vydatnost_prumerna_ls=5.0,
                vydatnost_max_ls=3.0,
            )

    def test_fail_negative_yield(self):
        # [BREACH] отрицательный дебит — невозможно
        with pytest.raises(ValidationError):
            YieldModel(well_id="X", vydatnost_prumerna_m3_den=-1.0)

    def test_pass_ruzynye_real_yields(self):
        # [OK] Реальные данные studna Ruzyně (A pruvodni list):
        #   max měsíční=94 m³/měsíc, max roční=440 m³/rok
        y = YieldModel(
            well_id="RUZYNYE-1",
            vydatnost_max_m3_mes=94.0,
            vydatnost_max_m3_rok=440.0,
        )
        assert y.vydatnost_max_m3_mes == pytest.approx(94.0)
        assert y.vydatnost_max_m3_rok == pytest.approx(440.0)

    def test_pass_full_yield_set(self):
        # [OK] полный набор данных — все значения согласованы
        y = YieldModel(
            well_id="TEST-1",
            vydatnost_prumerna_m3_den=80.0,
            vydatnost_max_m3_den=116.0,
            vydatnost_max_m3_mes=500.0,
            vydatnost_max_m3_rok=6000.0,
        )
        assert y.vydatnost_prumerna_m3_den == pytest.approx(80.0)


# ═══════════════════════════════════════════════════════════════════════════════
#  ░▒▓  SECTION 4: PUMP TESTS  ▓▒░
# ═══════════════════════════════════════════════════════════════════════════════

class TestPumpTests:
    """PumpTest — Parameters.docx fields validation."""

    def test_fail_negative_drawdown(self):
        # [BREACH] отрицательное снижение уровня — физически невозможно
        with pytest.raises(ValidationError):
            PumpTestModel(well_id="X", snizeni_max_m=-2.0)

    def test_fail_zero_test_duration(self):
        # [BREACH] 0 минут — испытание не проводилось
        with pytest.raises(ValidationError):
            PumpTestModel(well_id="X", doba_zkousky_min=0)

    def test_fail_negative_pump_depth(self):
        # [BREACH] отрицательная глубина насоса
        with pytest.raises(ValidationError):
            PumpTestModel(well_id="X", cerpadlo_hloubka_m=-1.0)

    def test_fail_negative_pump_flow(self):
        # [BREACH] отрицательный расход насоса
        with pytest.raises(ValidationError):
            PumpTestModel(well_id="X", cerpadlo_prutok_m3_h=-5.0)

    def test_pass_pardubice_real_pump_test(self):
        # [OK] Реальные данные Pardubice HDZ:
        #   datum=2025-04-09, cerpadlo na 5.5m, prutok=4.86 m³/h
        #   snizeni=1.13m, staticka=3.82m, doba=90min
        pt = PumpTestModel(
            well_id="PARDUBICE-1",
            typ_zkousky="čerpací",
            datum_zkousky="2025-04-09",
            staticka_hladina_m=3.82,
            snizeni_max_m=1.13,
            hladina_po_zk_m=3.92,
            doba_zkousky_min=90,
            cerpadlo_hloubka_m=5.5,
            cerpadlo_prutok_m3_h=4.86,
            hodnoceni="Studna vyhovuje pro zásobování pitnou vodou.",
        )
        assert pt.cerpadlo_hloubka_m == pytest.approx(5.5)
        assert pt.cerpadlo_prutok_m3_h == pytest.approx(4.86)

    def test_pass_stoupaci_zkouska(self):
        # [OK] stoupací zkouška — данные восстановления
        pt = PumpTestModel(
            well_id="J2",
            typ_zkousky="stoupací",
            datum_zkousky="2024-04-24",
            hladina_po_zk_m=1.50,
            doba_zkousky_min=60,
            hodnoceni="Hladina se stabilizovala po 60 minutách.",
        )
        assert pt.typ_zkousky == "stoupací"


# ═══════════════════════════════════════════════════════════════════════════════
#  ░▒▓  SECTION 5: TIME SERIES  ▓▒░
# ═══════════════════════════════════════════════════════════════════════════════

class TestTimeSeries:
    """TestTimeSeries — průběh čerpací/stoupací zkoušky."""

    def test_fail_negative_time(self):
        # [BREACH] отрицательное время — до начала теста
        with pytest.raises(ValidationError):
            TimeSeriesPointModel(test_id=1, cas_min=-1.0, hladina_m=5.0)

    def test_pass_time_zero(self):
        # [OK] t=0 — начальный замер (до откачки)
        ts = TimeSeriesPointModel(test_id=1, cas_min=0.0, hladina_m=3.82)
        assert ts.cas_min == 0.0

    def test_pass_typical_series(self):
        # [OK] типичный ряд замеров čerpací zkoušky
        series = [
            TimeSeriesPointModel(test_id=1, cas_min=0.0,  hladina_m=3.82),
            TimeSeriesPointModel(test_id=1, cas_min=1.0,  hladina_m=4.10),
            TimeSeriesPointModel(test_id=1, cas_min=5.0,  hladina_m=4.60),
            TimeSeriesPointModel(test_id=1, cas_min=10.0, hladina_m=4.82),
            TimeSeriesPointModel(test_id=1, cas_min=30.0, hladina_m=4.95),
            TimeSeriesPointModel(test_id=1, cas_min=60.0, hladina_m=4.95),
            TimeSeriesPointModel(test_id=1, cas_min=90.0, hladina_m=4.95),
        ]
        assert len(series) == 7
        assert series[-1].hladina_m == pytest.approx(4.95)

    def test_pass_stoupaci_series(self):
        # [OK] stoupací zkouška — уровень восстанавливается (уменьшается)
        series = [
            TimeSeriesPointModel(test_id=2, cas_min=0.0,  hladina_m=4.95),
            TimeSeriesPointModel(test_id=2, cas_min=5.0,  hladina_m=4.20),
            TimeSeriesPointModel(test_id=2, cas_min=30.0, hladina_m=3.90),
            TimeSeriesPointModel(test_id=2, cas_min=60.0, hladina_m=3.82),
        ]
        assert series[-1].hladina_m == pytest.approx(3.82)


# ═══════════════════════════════════════════════════════════════════════════════
#  ░▒▓  SECTION 6: GEOLOGICAL PROFILE  ▓▒░
# ═══════════════════════════════════════════════════════════════════════════════

class TestGeologicalProfile:
    """GeologicalLayer — Layer depth ordering."""

    def test_fail_layer_inverted(self):
        # [BREACH] низ < верха — слой заканчивается раньше чем начинается
        with pytest.raises(ValidationError, match="hloubka_do_m"):
            GeologicalLayerModel(well_id="X", hloubka_od_m=10.0, hloubka_do_m=5.0)

    def test_fail_layer_zero_thickness(self):
        # [BREACH] низ == верх — нулевая толщина
        with pytest.raises(ValidationError, match="hloubka_do_m"):
            GeologicalLayerModel(well_id="X", hloubka_od_m=5.0, hloubka_do_m=5.0)

    def test_fail_negative_layer_top(self):
        # [BREACH] верх < 0 — выше поверхности
        with pytest.raises(ValidationError):
            GeologicalLayerModel(well_id="X", hloubka_od_m=-1.0, hloubka_do_m=5.0)

    def test_pass_surface_layer(self):
        # [OK] первый слой начинается от поверхности (0 м)
        layer = GeologicalLayerModel(
            well_id="J2",
            hloubka_od_m=0.0,
            hloubka_do_m=0.15,
            popis="Humózní hlína: hnědá, písčitá, s travním drnem",
            material_typ="Kvartér",
        )
        assert layer.hloubka_od_m == 0.0

    def test_pass_odsz_real_geological_profile(self):
        # [OK] Реальные данные ODSZ J2 (Stránecká Zhoř):
        #   0.00-0.15 humózní hlína
        #   0.15-1.00 navážka (stavební suť)
        #   1.00-1.50 jíl písčitý
        #   1.50-3.30 eluvium syenitu
        #   3.30-4.50 syenit mírně zvětralý
        layers = [
            GeologicalLayerModel(well_id="J2", hloubka_od_m=0.00, hloubka_do_m=0.15,
                                 popis="Humózní hlína: hnědá, písčitá, s travním drnem",
                                 material_typ="Kvartér"),
            GeologicalLayerModel(well_id="J2", hloubka_od_m=0.15, hloubka_do_m=1.00,
                                 popis="Navážka: stavební suť převážně cihelného charakteru",
                                 material_typ="Kvartér"),
            GeologicalLayerModel(well_id="J2", hloubka_od_m=1.00, hloubka_do_m=1.50,
                                 popis="Jíl písčitý: sedohnědé barvy, pevné konzistence",
                                 material_typ="Kvartér"),
            GeologicalLayerModel(well_id="J2", hloubka_od_m=1.50, hloubka_do_m=3.30,
                                 popis="Eluvium: syenitu, zcela zvětralá hornina",
                                 material_typ="Paleozoikum"),
            GeologicalLayerModel(well_id="J2", hloubka_od_m=3.30, hloubka_do_m=4.50,
                                 popis="Syenit: mírně zvětralý, amfibolický, biotitický",
                                 material_typ="Paleozoikum"),
        ]
        assert len(layers) == 5
        assert layers[-1].hloubka_do_m == pytest.approx(4.50)
        # Контроль непрерывности профиля
        for i in range(len(layers) - 1):
            assert layers[i].hloubka_do_m == pytest.approx(layers[i + 1].hloubka_od_m), \
                f"Gap between layer {i} and {i+1}"


# ═══════════════════════════════════════════════════════════════════════════════
#  ░▒▓  SECTION 7: DOCUMENTS  ▓▒░
# ═══════════════════════════════════════════════════════════════════════════════

class TestDocuments:
    """DocumentModel — metadata validation."""

    def test_fail_invalid_date_format(self):
        # [BREACH] неверный формат даты
        with pytest.raises(ValidationError, match="datum"):
            DocumentModel(
                doc_id="abc123",
                file_hash="a" * 64,
                datum="23.04.2024",   # чешский формат — не ISO
            )

    def test_fail_short_hash(self):
        # [BREACH] хэш слишком короткий
        with pytest.raises(ValidationError):
            DocumentModel(doc_id="abc", file_hash="tooshort")

    def test_pass_full_document_metadata(self):
        # [OK] полные метаданные документа
        doc = DocumentModel(
            doc_id="abc123def456",
            file_hash="a" * 64,
            nazev_akce="Novostavba obecního domu, rekonstrukce obecního úřadu",
            zpracovatel="Mgr. Aleš Grünwald",
            spolecnost="HIG geologická služba, spol. s r.o.",
            datum="2024-04-24",
            typ_zpravy="ODSZ",
            source_filename="ODSZ_INŽENÝRSKOGEOLOGICKÝ_PRŮZKUM_240523.pdf",
        )
        assert doc.datum == "2024-04-24"
        assert doc.typ_zpravy == "ODSZ"

    def test_pass_year_only_date(self):
        # [OK] только год — допустимый ISO формат
        doc = DocumentModel(
            doc_id="abc123def456",
            file_hash="b" * 64,
            datum="2023",
        )
        assert doc.datum == "2023"


# ═══════════════════════════════════════════════════════════════════════════════
#  ░▒▓  SECTION 8: FULL END-TO-END — PARDUBICE HDZ  ▓▒░
# ═══════════════════════════════════════════════════════════════════════════════

class TestFullSuccessCasePardubice:
    """
    End-to-end success case — реальные данные
    HDZ Vyhodnocení Pardubice.pdf (ProfiVoda, 09.04.2025).

     ██████╗  █████╗ ██████╗ ██████╗ ██╗   ██╗ ██████╗███████╗
     ██╔══██╗██╔══██╗██╔══██╗██╔══██╗██║   ██║██╔════╝██╔════╝
     ██████╔╝███████║██████╔╝██║  ██║██║   ██║██║     █████╗
     ██╔═══╝ ██╔══██║██╔══██╗██║  ██║██║   ██║██║     ██╔══╝
     ██║     ██║  ██║██║  ██║██████╔╝╚██████╔╝╚██████╗███████╗
     ╚═╝     ╚═╝  ╚═╝╚═╝  ╚═╝╚═════╝  ╚═════╝  ╚═════╝╚══════╝
    """

    WELL_ID = "PARDUBICE-2400-1"

    def test_borehole(self):
        # [OK] паспорт скважины — строго Parameters.docx поля
        b = BoreholeModel(
            well_id=self.WELL_ID,
            typ_studny="vrtaná",
            lokalita="k. ú. Pardubice, parc. č. 2400/1",
            hloubka_vrtu_m=6.99,
            vystroj_material="PVC-U",
            vystroj_dimenze_mm="160/6.7",
            zhlavi_typ="zapuštěná",
            zhlavi_material="železobetonová",
            narazena_hladina_m=3.82,
            ustaljena_hladina_m=3.82,
        )
        assert b.hloubka_vrtu_m == pytest.approx(6.99)
        assert b.ustaljena_hladina_m == pytest.approx(3.82)
        assert b.typ_studny == "vrtaná"

    def test_yields(self):
        # [OK] дебиты — только Parameters.docx поля
        y = YieldModel(
            well_id=self.WELL_ID,
            vydatnost_prumerna_m3_den=100.0,
            vydatnost_max_m3_den=116.0,
            vydatnost_max_m3_mes=580.0,
            vydatnost_max_m3_rok=6960.0,
        )
        assert y.vydatnost_max_m3_mes < y.vydatnost_max_m3_rok

    def test_pump_test(self):
        # [OK] испытание — только Parameters.docx поля
        pt = PumpTestModel(
            well_id=self.WELL_ID,
            typ_zkousky="čerpací",
            datum_zkousky="2025-04-09",
            staticka_hladina_m=3.82,
            snizeni_max_m=1.13,
            hladina_po_zk_m=3.92,
            doba_zkousky_min=90,
            cerpadlo_hloubka_m=5.5,
            cerpadlo_prutok_m3_h=4.86,
            hodnoceni=(
                "Při provozu studny se předpokládá reálný depresní kužel "
                "o poloměru přibližně 24 m při čerpání s průtokem Q = 1,34 l/s."
            ),
        )
        assert pt.cerpadlo_hloubka_m == pytest.approx(5.5)
        assert pt.cerpadlo_prutok_m3_h == pytest.approx(4.86)
        assert pt.snizeni_max_m == pytest.approx(1.13)

    def test_time_series_fragment(self):
        # [OK] фрагмент временного ряда čerpací zkoušky
        series = [
            TimeSeriesPointModel(test_id=1, cas_min=0.0,  hladina_m=3.82),
            TimeSeriesPointModel(test_id=1, cas_min=1.0,  hladina_m=4.20),
            TimeSeriesPointModel(test_id=1, cas_min=5.0,  hladina_m=4.65),
            TimeSeriesPointModel(test_id=1, cas_min=10.0, hladina_m=4.82),
            TimeSeriesPointModel(test_id=1, cas_min=30.0, hladina_m=4.95),
            TimeSeriesPointModel(test_id=1, cas_min=60.0, hladina_m=4.95),
            TimeSeriesPointModel(test_id=1, cas_min=90.0, hladina_m=4.95),
        ]
        assert series[0].hladina_m == pytest.approx(3.82)
        assert series[-1].cas_min == pytest.approx(90.0)
