"""
test_w_ingest_water.py — тесты для w_ingest.py: конвертация единиц и валидация JSON.

Покрывает:
  1. _convert_konduktivita() — mS/m, µS/cm, неизвестная единица, None
  2. _validate_water_json() — корректный JSON, пустой protokol, пустые samples
  3. _validate_water_json() — классификации из JSON игнорируются
  4. _validate_water_json() — konduktivita_raw + jednotka → ms_m конвертация
  5. _validate_water_json() — tvrdost_dH и klasifikace вычисляются кодом
  6. _validate_water_json() — невалидный образец пропускается, остальные проходят
  7. Интеграция: compute_derived вызывается через _validate_water_json

Принципы:
  - Нет внешних зависимостей (API, файлы, БД).
  - Тесты проверяют поведение, не реализацию.
  - Граничные значения конвертации: mS/m, µS/cm, uS/cm, μS/cm (разные Unicode).

Запуск:
    pytest tests/test_w_ingest_water.py -v
"""

import pytest

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.w_ingest import _convert_konduktivita, _validate_water_json


# ─── Минимально валидный raw JSON для тестов ──────────────────────────────────

def _make_raw(
    *,
    cislo_protokolu: str = "PR-TEST-001",
    Ca_mg_l: float | None = 50.0,
    Fe_mg_l: float | None = 0.05,
    Mn_mg_l: float | None = 0.01,
    konduktivita_raw: float | None = 141.0,
    konduktivita_jednotka: str | None = "mS/m",
    koliformni_ktj_100ml: float | None = 5.0,
    ecoli_ktj_100ml: float | None = 0.0,
    tvrdost_mmol_l: float | None = 4.83,
    extra_sample_fields: dict | None = None,
) -> dict:
    """Строит минимально корректный raw JSON такой как отдаёт модель (v2 промпт)."""
    sample = {
        "sample_id": "TEST-001",
        "nazev_vzorku": "Surová voda",
        "datum_odberu": "2025-02-10",
        "Ca_mg_l": Ca_mg_l,
        "Ca_mg_l_quote": f"Ca  mg/l  {Ca_mg_l}" if Ca_mg_l is not None else None,
        "Fe_mg_l": Fe_mg_l,
        "Fe_mg_l_quote": None,
        "Mn_mg_l": Mn_mg_l,
        "Mn_mg_l_quote": None,
        "konduktivita_raw": konduktivita_raw,
        "konduktivita_jednotka": konduktivita_jednotka,
        "konduktivita_quote": None,
        "koliformni_ktj_100ml": koliformni_ktj_100ml,
        "koliformni_quote": None,
        "ecoli_ktj_100ml": ecoli_ktj_100ml,
        "ecoli_quote": None,
        "tvrdost_mmol_l": tvrdost_mmol_l,
        "tvrdost_mmol_l_quote": None,
        "tvrdost_dH": None,            # v2: модель всегда отдаёт null
        "klasifikace_tvrdosti": None,  # v2: модель всегда отдаёт null
    }
    if extra_sample_fields:
        sample.update(extra_sample_fields)

    return {
        "protokol": {
            "cislo_protokolu": cislo_protokolu,
            "datum_vystaveni": "2025-02-13",
            "datum_odberu": "2025-02-10",
            "laborator": "ALS Czech Republic, s.r.o.",
            "zakaznik": "ProfiVoda s.r.o.",
            "misto_odberu": "Pardubice, parc. c. 2400/1",
        },
        "samples": [sample],
    }


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 1: _convert_konduktivita()
# ═══════════════════════════════════════════════════════════════════════════════

class TestConvertKonduktivita:
    """Конвертация единиц konduktivita: источник истины — Excel (mS/m эталон)."""

    def test_ms_m_no_conversion(self):
        val, warns = _convert_konduktivita(141.0, "mS/m")
        assert val == pytest.approx(141.0)
        assert warns == []

    def test_us_cm_divided_by_10(self):
        # 1410 µS/cm ÷ 10 = 141.0 mS/m
        val, warns = _convert_konduktivita(1410.0, "µS/cm")
        assert val == pytest.approx(141.0)
        assert len(warns) == 1
        assert "141" in warns[0]

    def test_us_cm_ascii_variant(self):
        # uS/cm — ASCII вариант (без диакритики µ)
        val, warns = _convert_konduktivita(1410.0, "uS/cm")
        assert val == pytest.approx(141.0)
        assert len(warns) == 1

    def test_us_cm_unicode_mu_variant(self):
        # μS/cm — греческая µ (U+03BC, отличается от U+00B5)
        val, warns = _convert_konduktivita(1410.0, "\u03bcS/cm")
        assert val == pytest.approx(141.0)

    def test_none_value_returns_none(self):
        val, warns = _convert_konduktivita(None, "mS/m")
        assert val is None
        assert warns == []

    def test_none_value_none_unit(self):
        val, warns = _convert_konduktivita(None, None)
        assert val is None
        assert warns == []

    def test_none_unit_warns_and_passes_through(self):
        # Единица не указана — предупреждение, значение без изменений
        val, warns = _convert_konduktivita(141.0, None)
        assert val == pytest.approx(141.0)
        assert len(warns) == 1
        assert "mS/m" in warns[0].lower() or "jednotka" in warns[0].lower()

    def test_empty_string_unit_warns(self):
        val, warns = _convert_konduktivita(141.0, "")
        assert val == pytest.approx(141.0)
        assert len(warns) == 1

    def test_unknown_unit_warns_and_passes_through(self):
        val, warns = _convert_konduktivita(141.0, "pS/m")
        assert val == pytest.approx(141.0)
        assert len(warns) == 1
        assert "pS/m" in warns[0] or "unknown" in warns[0].lower() or "neizvestna" in warns[0].lower() or "jednotka" in warns[0].lower()

    def test_small_value_ms_m(self):
        # Маленькое значение — проверяем что нет ложной конвертации
        val, warns = _convert_konduktivita(14.1, "mS/m")
        assert val == pytest.approx(14.1)
        assert warns == []

    def test_us_cm_small_value(self):
        # 100 µS/cm ÷ 10 = 10.0 mS/m
        val, warns = _convert_konduktivita(100.0, "µS/cm")
        assert val == pytest.approx(10.0)


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 2: _validate_water_json() — структурная валидация
# ═══════════════════════════════════════════════════════════════════════════════

class TestValidateWaterJsonStructure:
    """Проверка структуры JSON: protokol, samples, обработка ошибок."""

    def test_valid_minimal_json(self):
        raw = _make_raw()
        result = _validate_water_json(raw, doc_id="abc123")
        assert result.protocol is not None
        assert len(result.samples) == 1
        assert result.errors == []

    def test_missing_protokol_key(self):
        raw = {"samples": []}
        result = _validate_water_json(raw, doc_id="abc123")
        # Пустой protokol {} допустим, но результат — протокол без данных
        assert result.protocol is not None   # {} → WaterAnalysisProtocolModel()
        assert result.warnings               # должно быть предупреждение об отсутствии номера

    def test_protokol_wrong_type(self):
        raw = {"protokol": "not a dict", "samples": []}
        result = _validate_water_json(raw, doc_id="abc123")
        assert result.protocol is None
        assert result.errors

    def test_samples_wrong_type(self):
        raw = _make_raw()
        raw["samples"] = "not a list"
        result = _validate_water_json(raw, doc_id="abc123")
        assert result.protocol is not None
        assert result.samples == []
        assert result.errors

    def test_empty_samples_list(self):
        raw = {"protokol": {"cislo_protokolu": "PR-001"}, "samples": []}
        result = _validate_water_json(raw, doc_id="abc123")
        assert result.protocol is not None
        assert result.samples == []
        assert result.warnings  # предупреждение о пустом списке

    def test_has_data_true_when_samples_exist(self):
        raw = _make_raw()
        result = _validate_water_json(raw, doc_id="abc123")
        assert result.has_data is True

    def test_has_data_false_when_no_samples(self):
        raw = {"protokol": {"cislo_protokolu": "PR-001"}, "samples": []}
        result = _validate_water_json(raw, doc_id="abc123")
        assert result.has_data is False

    def test_invalid_sample_skipped_valid_passes(self):
        # Один образец с ошибкой (отрицательное Ca), второй — валидный
        raw = _make_raw()
        raw["samples"] = [
            {
                "sample_id": "BAD-001",
                "Ca_mg_l": -999.0,  # физически невозможно → ValidationError
                "Fe_mg_l": None, "Mn_mg_l": None, "konduktivita_raw": None,
                "konduktivita_jednotka": None, "koliformni_ktj_100ml": None,
                "ecoli_ktj_100ml": None, "tvrdost_mmol_l": None,
            },
            {
                "sample_id": "GOOD-001",
                "Ca_mg_l": 50.0,
                "Fe_mg_l": None, "Mn_mg_l": None, "konduktivita_raw": None,
                "konduktivita_jednotka": None, "koliformni_ktj_100ml": None,
                "ecoli_ktj_100ml": None, "tvrdost_mmol_l": None,
            },
        ]
        result = _validate_water_json(raw, doc_id="abc123")
        # Валидный образец должен пройти
        assert len(result.samples) == 1
        assert result.samples[0].sample_ref == "GOOD-001"
        # Ошибка должна быть зафиксирована
        assert any("BAD-001" in e or "samples[0]" in e for e in result.errors)

    def test_doc_id_propagated_to_protocol(self):
        raw = _make_raw()
        result = _validate_water_json(raw, doc_id="deadbeef1234")
        assert result.protocol.doc_id == "deadbeef1234"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 3: конвертация konduktivita через _validate_water_json
# ═══════════════════════════════════════════════════════════════════════════════

class TestValidateWaterJsonKonduktivita:
    """Конвертация µS/cm → mS/m выполняется в _validate_water_json, до Pydantic."""

    def test_ms_m_stored_as_is(self):
        raw = _make_raw(konduktivita_raw=141.0, konduktivita_jednotka="mS/m")
        result = _validate_water_json(raw, doc_id="abc123")
        assert result.samples[0].konduktivita_ms_m == pytest.approx(141.0)
        assert result.samples[0].konduktivita_klasifikace == "Střední"

    def test_us_cm_converted_before_classification(self):
        # 1410 µS/cm → 141.0 mS/m → Střední
        raw = _make_raw(konduktivita_raw=1410.0, konduktivita_jednotka="µS/cm")
        result = _validate_water_json(raw, doc_id="abc123")
        s = result.samples[0]
        assert s.konduktivita_ms_m == pytest.approx(141.0)
        assert s.konduktivita_klasifikace == "Střední"
        # Предупреждение о конвертации должно быть зафиксировано
        assert any("141" in w or "1410" in w for w in result.warnings)

    def test_us_cm_high_value_becomes_vysoka(self):
        # 3100 µS/cm ÷ 10 = 310 mS/m → Vysoká (≥300)
        raw = _make_raw(konduktivita_raw=3100.0, konduktivita_jednotka="µS/cm")
        result = _validate_water_json(raw, doc_id="abc123")
        assert result.samples[0].konduktivita_ms_m == pytest.approx(310.0)
        assert result.samples[0].konduktivita_klasifikace == "Vysoká"

    def test_konduktivita_none_stays_none(self):
        raw = _make_raw(konduktivita_raw=None, konduktivita_jednotka=None)
        result = _validate_water_json(raw, doc_id="abc123")
        assert result.samples[0].konduktivita_ms_m is None
        assert result.samples[0].konduktivita_klasifikace is None


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 4: tvrdost_dH и klasifikace вычисляются кодом через _validate_water_json
# ═══════════════════════════════════════════════════════════════════════════════

class TestValidateWaterJsonTvrdost:
    """tvrdost_dH = mmol × 5.6 вычисляется кодом; модель отдаёт null."""

    def test_dh_computed_from_mmol(self):
        raw = _make_raw(tvrdost_mmol_l=4.83)
        result = _validate_water_json(raw, doc_id="abc123")
        s = result.samples[0]
        assert s.tvrdost_dH == pytest.approx(27.0, abs=0.05)
        assert s.klasifikace_tvrdosti == "Velmi tvrdá"

    def test_excel_example_5mmol(self):
        raw = _make_raw(tvrdost_mmol_l=5.0)
        result = _validate_water_json(raw, doc_id="abc123")
        assert result.samples[0].tvrdost_dH == pytest.approx(28.0)
        assert result.samples[0].klasifikace_tvrdosti == "Velmi tvrdá"

    def test_tvrdost_none_gives_none(self):
        raw = _make_raw(tvrdost_mmol_l=None)
        result = _validate_water_json(raw, doc_id="abc123")
        assert result.samples[0].tvrdost_dH is None
        assert result.samples[0].klasifikace_tvrdosti is None

    def test_model_sent_dh_is_overwritten(self):
        # v2: модель должна отдать null для tvrdost_dH.
        # _validate_water_json явно передаёт None в Pydantic,
        # поэтому значение из JSON вообще не достигает compute_derived.
        raw = _make_raw(tvrdost_mmol_l=5.0)
        raw["samples"][0]["tvrdost_dH"] = 99.0  # модель нарушила промпт
        result = _validate_water_json(raw, doc_id="abc123")
        # tvrdost_dH в JSON игнорируется, вычисляется из mmol
        assert result.samples[0].tvrdost_dH == pytest.approx(28.0)
        assert result.samples[0].klasifikace_tvrdosti == "Velmi tvrdá"

    def test_model_sent_klasifikace_is_overwritten(self):
        # Аналогично: klasifikace_tvrdosti из JSON игнорируется
        raw = _make_raw(tvrdost_mmol_l=5.0)
        raw["samples"][0]["klasifikace_tvrdosti"] = "Měkká"  # неверное значение
        result = _validate_water_json(raw, doc_id="abc123")
        assert result.samples[0].klasifikace_tvrdosti == "Velmi tvrdá"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 5: классификации rizika вычисляются кодом через _validate_water_json
# ═══════════════════════════════════════════════════════════════════════════════

class TestValidateWaterJsonKlasifikaceRizika:
    """Все *_klasifikace_rizika вычисляются кодом; значения из JSON игнорируются."""

    def test_ca_classification_computed(self):
        raw = _make_raw(Ca_mg_l=171.0)
        result = _validate_water_json(raw, doc_id="abc123")
        assert result.samples[0].Ca_klasifikace_rizika == "Vysoká"

    def test_model_wrong_ca_classification_overwritten(self):
        raw = _make_raw(Ca_mg_l=171.0)
        raw["samples"][0]["Ca_klasifikace_rizika"] = "Nízká"  # неверно от модели
        result = _validate_water_json(raw, doc_id="abc123")
        assert result.samples[0].Ca_klasifikace_rizika == "Vysoká"

    def test_all_classifications_from_one_sample(self):
        raw = _make_raw(
            Ca_mg_l=50.0,          # Nízká  (<80)
            Fe_mg_l=0.55,          # Střední (0.2–1.5)
            Mn_mg_l=0.01,          # Nízká  (<0.1)
            konduktivita_raw=141.0,
            konduktivita_jednotka="mS/m",  # Střední (75–300)
            koliformni_ktj_100ml=5.0,      # Nízká  (<10000)
            ecoli_ktj_100ml=0.0,           # Nízká  (<10000)
            tvrdost_mmol_l=4.83,           # Velmi tvrdá
        )
        result = _validate_water_json(raw, doc_id="abc123")
        s = result.samples[0]
        assert s.Ca_klasifikace_rizika == "Nízká"
        assert s.Fe_klasifikace_rizika == "Střední"
        assert s.Mn_klasifikace_rizika == "Nízká"
        assert s.konduktivita_klasifikace == "Střední"
        assert s.koliformni_klasifikace == "Nízká"
        assert s.ecoli_klasifikace == "Nízká"
        assert s.klasifikace_tvrdosti == "Velmi tvrdá"
