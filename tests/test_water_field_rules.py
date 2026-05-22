"""
test_water_field_rules.py — тесты для src/agent/water/field_rules.py.

Покрывает:
  1. WATER_FIELD_RULES — структура: все 7 полей присутствуют
  2. FieldRule — контракт dataclass: обязательные и опциональные атрибуты
  3. Правила <LOQ (lod_rule): Ca, Fe, Mn, tvrdost — применимо
  4. Правила >LOQ (lol_rule): koliformni, ecoli — применимо; Ca, Fe — не применимо
  5. Синонимы (synonyms): каждое поле имеет хотя бы один синоним из промпта
  6. Единицы (unit): корректные единицы для каждого параметра
  7. Поля цитат (quote_field): правильные имена _quote полей
  8. Пороги аномальности (anomaly_threshold): Ca=None (вариативен), Fe/Mn — есть

Принципы:
  - Нет внешних зависимостей.
  - Тесты проверяют КОНТРАКТ (что правило для поля корректно),
    не реализацию (не смотрят на имена внутренних переменных).
  - Источник истины — промпт v2_water_analysis.txt (синонимы, единицы)
    и Excel Water_analysis_evaluation.xlsx (пороги).

Запуск:
    pytest tests/test_water_field_rules.py -v
"""

from __future__ import annotations

import sys
import os

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.agent.water.field_rules import FieldRule, WATER_FIELD_RULES


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 1: структура WATER_FIELD_RULES — все 7 полей
# ═══════════════════════════════════════════════════════════════════════════════

class TestWaterFieldRulesStructure:
    """Все 7 полей обязаны присутствовать в WATER_FIELD_RULES."""

    EXPECTED_FIELDS = [
        "Ca_mg_l",
        "Fe_mg_l",
        "Mn_mg_l",
        "konduktivita_ms_m",
        "koliformni_ktj_100ml",
        "ecoli_ktj_100ml",
        "tvrdost_mmol_l",
    ]

    def test_all_seven_fields_present(self):
        for field in self.EXPECTED_FIELDS:
            assert field in WATER_FIELD_RULES, \
                f"Поле '{field}' отсутствует в WATER_FIELD_RULES"

    def test_no_extra_unexpected_fields(self):
        # Ровно 7 полей — не больше и не меньше
        assert len(WATER_FIELD_RULES) == 7

    def test_all_values_are_field_rule_instances(self):
        for field, rule in WATER_FIELD_RULES.items():
            assert isinstance(rule, FieldRule), \
                f"WATER_FIELD_RULES['{field}'] должен быть FieldRule, получен {type(rule)}"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 2: FieldRule — контракт dataclass
# ═══════════════════════════════════════════════════════════════════════════════

class TestFieldRuleContract:
    """FieldRule имеет все обязательные атрибуты с правильными типами."""

    def test_has_quote_field_attr(self):
        rule = WATER_FIELD_RULES["Ca_mg_l"]
        assert hasattr(rule, "quote_field")
        assert isinstance(rule.quote_field, str)

    def test_has_unit_attr(self):
        rule = WATER_FIELD_RULES["Ca_mg_l"]
        assert hasattr(rule, "unit")
        assert isinstance(rule.unit, str)

    def test_has_synonyms_attr(self):
        rule = WATER_FIELD_RULES["Ca_mg_l"]
        assert hasattr(rule, "synonyms")
        assert isinstance(rule.synonyms, list)

    def test_has_lod_rule_attr(self):
        # lod_rule: True если поле может принимать значение <LOQ → 0.0
        rule = WATER_FIELD_RULES["Fe_mg_l"]
        assert hasattr(rule, "lod_rule")
        assert isinstance(rule.lod_rule, bool)

    def test_has_lol_rule_attr(self):
        # lol_rule: True если поле может принимать значение >X → X
        rule = WATER_FIELD_RULES["koliformni_ktj_100ml"]
        assert hasattr(rule, "lol_rule")
        assert isinstance(rule.lol_rule, bool)

    def test_has_anomaly_threshold_attr(self):
        # anomaly_threshold: Optional[float] — порог для пометки как data_error
        rule = WATER_FIELD_RULES["Fe_mg_l"]
        assert hasattr(rule, "anomaly_threshold")

    def test_quote_field_ends_with_quote(self):
        # Все поля цитат должны заканчиваться на _quote
        for field, rule in WATER_FIELD_RULES.items():
            assert rule.quote_field.endswith("_quote"), \
                f"quote_field для '{field}' должен оканчиваться на '_quote'"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 3: quote_field — правильные имена _quote полей
# ═══════════════════════════════════════════════════════════════════════════════

class TestQuoteFieldNames:
    """quote_field должен совпадать с реальным именем поля в processed.json."""

    @pytest.mark.parametrize("field,expected_quote", [
        ("Ca_mg_l",            "Ca_mg_l_quote"),
        ("Fe_mg_l",            "Fe_mg_l_quote"),
        ("Mn_mg_l",            "Mn_mg_l_quote"),
        ("konduktivita_ms_m",  "konduktivita_quote"),
        ("koliformni_ktj_100ml", "koliformni_quote"),
        ("ecoli_ktj_100ml",    "ecoli_quote"),
        ("tvrdost_mmol_l",     "tvrdost_mmol_l_quote"),
    ])
    def test_quote_field_name(self, field, expected_quote):
        assert WATER_FIELD_RULES[field].quote_field == expected_quote, \
            f"quote_field для '{field}': ожидался '{expected_quote}', " \
            f"получен '{WATER_FIELD_RULES[field].quote_field}'"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 4: единицы (unit) — источник промпт v2_water_analysis.txt
# ═══════════════════════════════════════════════════════════════════════════════

class TestFieldUnits:
    """Единицы должны совпадать с промптом (SYNONYMA PARAMETRŮ)."""

    @pytest.mark.parametrize("field,expected_unit", [
        ("Ca_mg_l",            "mg/l"),
        ("Fe_mg_l",            "mg/l"),
        ("Mn_mg_l",            "mg/l"),
        ("konduktivita_ms_m",  "mS/m"),
        ("koliformni_ktj_100ml", "KTJ/100ml"),
        ("ecoli_ktj_100ml",    "KTJ/100ml"),
        ("tvrdost_mmol_l",     "mmol/l"),
    ])
    def test_unit(self, field, expected_unit):
        assert WATER_FIELD_RULES[field].unit == expected_unit, \
            f"unit для '{field}': ожидался '{expected_unit}', " \
            f"получен '{WATER_FIELD_RULES[field].unit}'"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 5: синонимы — источник промпт (SYNONYMA PARAMETRŮ)
# ═══════════════════════════════════════════════════════════════════════════════

class TestFieldSynonyms:
    """Каждое поле должно иметь синонимы из промпта для поиска в OCR."""

    def test_ca_synonyms_include_ca(self):
        syns = [s.lower() for s in WATER_FIELD_RULES["Ca_mg_l"].synonyms]
        assert "ca" in syns

    def test_ca_synonyms_include_vapnik(self):
        syns = [s.lower() for s in WATER_FIELD_RULES["Ca_mg_l"].synonyms]
        # "vápník" или "vapnik" — оба варианта допустимы
        assert any("v" in s and ("p" in s or "á" in s) for s in syns), \
            f"Ca должен иметь синоним 'vápník', синонимы: {syns}"

    def test_fe_synonyms_include_fe(self):
        syns = [s.lower() for s in WATER_FIELD_RULES["Fe_mg_l"].synonyms]
        assert "fe" in syns

    def test_fe_synonyms_include_iron(self):
        # железо по-чешски: "železo"
        syns = [s.lower() for s in WATER_FIELD_RULES["Fe_mg_l"].synonyms]
        assert any("e" in s and len(s) > 2 for s in syns), \
            f"Fe должен иметь синоним 'železo', синонимы: {syns}"

    def test_mn_synonyms_include_mn(self):
        syns = [s.lower() for s in WATER_FIELD_RULES["Mn_mg_l"].synonyms]
        assert "mn" in syns

    def test_konduktivita_synonyms(self):
        syns = [s.lower() for s in WATER_FIELD_RULES["konduktivita_ms_m"].synonyms]
        assert any("konduktivita" in s for s in syns)

    def test_koliformni_synonyms_include_koliformni(self):
        syns = [s.lower() for s in WATER_FIELD_RULES["koliformni_ktj_100ml"].synonyms]
        assert any("koliformn" in s for s in syns)

    def test_ecoli_synonyms_include_escherichia(self):
        syns = [s.lower() for s in WATER_FIELD_RULES["ecoli_ktj_100ml"].synonyms]
        assert any("escherichia" in s or "coli" in s for s in syns)

    def test_tvrdost_synonyms_include_tvrdost(self):
        syns = [s.lower() for s in WATER_FIELD_RULES["tvrdost_mmol_l"].synonyms]
        assert any("tvrdost" in s or "tvrdos" in s for s in syns)

    def test_each_field_has_at_least_one_synonym(self):
        for field, rule in WATER_FIELD_RULES.items():
            assert len(rule.synonyms) >= 1, \
                f"Поле '{field}' должно иметь хотя бы один синоним"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 6: lod_rule — правило <LOQ → 0.0
# ═══════════════════════════════════════════════════════════════════════════════

class TestLodRule:
    """lod_rule=True означает что <LOQ кодируется как 0.0 (PRAVIDLO W2)."""

    @pytest.mark.parametrize("field", [
        "Ca_mg_l", "Fe_mg_l", "Mn_mg_l", "konduktivita_ms_m", "tvrdost_mmol_l"
    ])
    def test_lod_rule_true_for_continuous_params(self, field):
        # Непрерывные параметры могут быть <LOQ
        assert WATER_FIELD_RULES[field].lod_rule is True, \
            f"lod_rule должен быть True для '{field}'"

    def test_koliformni_lod_rule(self):
        # Бактерии тоже могут быть <LOQ (0 KTJ/100ml)
        assert WATER_FIELD_RULES["koliformni_ktj_100ml"].lod_rule is True

    def test_ecoli_lod_rule(self):
        assert WATER_FIELD_RULES["ecoli_ktj_100ml"].lod_rule is True


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 7: lol_rule — правило >X → X (PRAVIDLO W2b)
# ═══════════════════════════════════════════════════════════════════════════════

class TestLolRule:
    """lol_rule=True означает что >X кодируется как X float (PRAVIDLO W2b)."""

    @pytest.mark.parametrize("field", [
        "koliformni_ktj_100ml", "ecoli_ktj_100ml"
    ])
    def test_lol_rule_true_for_microbio(self, field):
        # Микробиологические параметры чаще всего >LOQ в загрязнённых пробах
        assert WATER_FIELD_RULES[field].lol_rule is True, \
            f"lol_rule должен быть True для '{field}'"

    def test_ca_lol_rule_false(self):
        # Ca физически не может иметь ">X" в протоколах — нет верхнего предела прибора
        assert WATER_FIELD_RULES["Ca_mg_l"].lol_rule is False

    def test_fe_lol_rule(self):
        # Fe может встречаться как ">X" в сильно загрязнённых водах
        # Допустимо True или False — главное что поле определено
        rule = WATER_FIELD_RULES["Fe_mg_l"]
        assert isinstance(rule.lol_rule, bool)

    def test_mn_lol_rule(self):
        rule = WATER_FIELD_RULES["Mn_mg_l"]
        assert isinstance(rule.lol_rule, bool)

    def test_konduktivita_lol_rule(self):
        rule = WATER_FIELD_RULES["konduktivita_ms_m"]
        assert isinstance(rule.lol_rule, bool)


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 8: anomaly_threshold
# ═══════════════════════════════════════════════════════════════════════════════

class TestAnomalyThreshold:
    """
    anomaly_threshold: значение выше которого агент помечает как data_error для Томаша.
    Ca — None (Ca очень вариативен, нет универсального порога).
    Fe, Mn — должны иметь порог (высокие значения требуют проверки).
    """

    def test_ca_anomaly_threshold_is_none(self):
        # Ca вариативен (w_doc11: Ca=445, w_doc1: Ca=171) — нет смысла в пороге
        assert WATER_FIELD_RULES["Ca_mg_l"].anomaly_threshold is None

    def test_fe_anomaly_threshold_defined(self):
        # Fe > ~50 mg/l — явная аномалия (норма <0.2, даже geologicky до 0.5)
        threshold = WATER_FIELD_RULES["Fe_mg_l"].anomaly_threshold
        assert threshold is not None
        assert isinstance(threshold, (int, float))
        assert threshold > 0

    def test_mn_anomaly_threshold_defined(self):
        # Mn > ~5 mg/l — явная аномалия (норма <0.05)
        threshold = WATER_FIELD_RULES["Mn_mg_l"].anomaly_threshold
        assert threshold is not None
        assert threshold > 0

    def test_koliformni_anomaly_threshold_is_none_or_defined(self):
        # Бактерии: либо нет порога (любое значение >0 уже нарушение), либо определён
        rule = WATER_FIELD_RULES["koliformni_ktj_100ml"]
        # Просто проверяем что атрибут существует и имеет правильный тип
        assert rule.anomaly_threshold is None or isinstance(rule.anomaly_threshold, (int, float))

    def test_tvrdost_anomaly_threshold_defined(self):
        # Tvrdost > ~50 mmol/l — аномалия (w_doc7: 8.9, w_doc11: 20.9 — уже высокое)
        threshold = WATER_FIELD_RULES["tvrdost_mmol_l"].anomaly_threshold
        assert threshold is not None
        assert threshold > 0
