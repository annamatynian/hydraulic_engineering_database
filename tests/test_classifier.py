"""
test_classifier.py — тесты для src/agent/core/classifier.py.

Покрывает:
  1. FieldMismatch — dataclass: поля, типы
  2. ClassifiedError — dataclass: verdict + note
  3. classify() — все 5 путей вердикта:
       skip            ← ResolveResult.status == 'skip'
       ok              ← ocr_match + значение совпадает с цитатой
       hallucination   ← ocr_match + значение НЕ совпадает (правило есть, модель нарушила)
       prompt_error    ← generated_quote (OCR есть, цитата отсутствует — правило W2 не сработало)
       data_error      ← not_found / ocr_empty (данных нет ни в OCR, ни верифицировать нельзя)
  4. classify() — аномальное значение при совпадающей цитате → data_error
  5. classify() — ocr_empty → data_error (нельзя верифицировать)
  6. classify() — lol_rule: ">200" в цитате при значении 200.0 → ok (не hallucination)
  7. classify() — lod_rule: "<LOQ" в цитате при значении 0.0 → ok
  8. classify() — note не пустой для нестандартных вердиктов

Принципы:
  - Нет внешних зависимостей (БД, API, файлы).
  - ResolveResult создаётся напрямую — не через вызов resolve().
    WHY: classifier тестируется изолированно от ocr_resolver.
  - Граничные значения: значение точно на границе anomaly_threshold.
  - Реалистичные данные: w_doc1 Ca=171, w_doc7 koliformni=200 (>LOQ).

Запуск:
    pytest tests/test_classifier.py -v
"""

from __future__ import annotations

import sys
import os

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.agent.core.classifier import ClassifiedError, FieldMismatch, classify
from src.agent.core.ocr_resolver import ResolveResult
from src.agent.water.field_rules import WATER_FIELD_RULES


# ─── Вспомогательные фабрики ──────────────────────────────────────────────────

def ocr_match(quote: str = "Ca mg/l 171") -> ResolveResult:
    return ResolveResult(status="ocr_match", found_text=quote, source="ocr")

def not_found() -> ResolveResult:
    return ResolveResult(status="not_found", found_text=None, source="none")

def generated_quote() -> ResolveResult:
    return ResolveResult(status="generated_quote", found_text=None, source="none")

def skip_result() -> ResolveResult:
    return ResolveResult(status="skip", found_text=None, source="none")

def ocr_empty() -> ResolveResult:
    return ResolveResult(status="ocr_empty", found_text=None, source="none")

def make_mismatch(
    field_name: str = "Ca_mg_l",
    json_value: float | None = 171.0,
    quote_text: str | None = "Ca mg/l 171",
    resolve_result: ResolveResult | None = None,
) -> FieldMismatch:
    if resolve_result is None:
        resolve_result = ocr_match(quote_text or "Ca mg/l 171")
    return FieldMismatch(
        field_name=field_name,
        json_value=json_value,
        quote_text=quote_text,
        resolve_result=resolve_result,
        field_rule=WATER_FIELD_RULES[field_name],
    )


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 1: FieldMismatch — dataclass контракт
# ═══════════════════════════════════════════════════════════════════════════════

class TestFieldMismatchContract:
    """FieldMismatch — входная структура classifier."""

    def test_has_field_name(self):
        m = make_mismatch()
        assert m.field_name == "Ca_mg_l"

    def test_has_json_value(self):
        m = make_mismatch(json_value=171.0)
        assert m.json_value == 171.0

    def test_has_quote_text(self):
        m = make_mismatch(quote_text="Ca mg/l 171")
        assert m.quote_text == "Ca mg/l 171"

    def test_has_resolve_result(self):
        m = make_mismatch()
        assert isinstance(m.resolve_result, ResolveResult)

    def test_has_field_rule(self):
        m = make_mismatch()
        assert m.field_rule is WATER_FIELD_RULES["Ca_mg_l"]

    def test_json_value_can_be_none(self):
        m = make_mismatch(json_value=None, resolve_result=skip_result())
        assert m.json_value is None

    def test_quote_text_can_be_none(self):
        m = make_mismatch(
            json_value=171.0,
            quote_text=None,
            resolve_result=generated_quote(),
        )
        assert m.quote_text is None


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 2: ClassifiedError — dataclass контракт
# ═══════════════════════════════════════════════════════════════════════════════

class TestClassifiedErrorContract:
    """ClassifiedError — выходная структура classify()."""

    def test_has_verdict(self):
        m = make_mismatch()
        result = classify(m)
        assert hasattr(result, "verdict")

    def test_has_note(self):
        m = make_mismatch()
        result = classify(m)
        assert hasattr(result, "note")

    def test_has_field_name(self):
        m = make_mismatch(field_name="Fe_mg_l",
                          resolve_result=skip_result(),
                          json_value=None,
                          quote_text=None)
        result = classify(m)
        assert result.field_name == "Fe_mg_l"

    def test_verdict_is_string(self):
        m = make_mismatch()
        result = classify(m)
        assert isinstance(result.verdict, str)

    def test_verdict_is_valid(self):
        valid = {"ok", "hallucination", "data_error", "prompt_error", "skip", "engineer_question"}
        m = make_mismatch()
        result = classify(m)
        assert result.verdict in valid


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 3: classify() — путь SKIP
# ═══════════════════════════════════════════════════════════════════════════════

class TestClassifySkip:
    """skip: оба null → параметр не измерялся."""

    def test_skip_when_resolve_skip(self):
        m = make_mismatch(
            field_name="Ca_mg_l",
            json_value=None,
            quote_text=None,
            resolve_result=skip_result(),
        )
        assert classify(m).verdict == "skip"

    def test_skip_for_all_fields(self):
        for field_name in WATER_FIELD_RULES:
            m = FieldMismatch(
                field_name=field_name,
                json_value=None,
                quote_text=None,
                resolve_result=skip_result(),
                field_rule=WATER_FIELD_RULES[field_name],
            )
            assert classify(m).verdict == "skip", \
                f"Ожидался skip для поля '{field_name}'"

    def test_skip_note_can_be_empty_or_set(self):
        m = make_mismatch(json_value=None, quote_text=None,
                          resolve_result=skip_result())
        result = classify(m)
        assert result.note is None or isinstance(result.note, str)


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 4: classify() — путь OK
# ═══════════════════════════════════════════════════════════════════════════════

class TestClassifyOk:
    """ok: ocr_match + значение соответствует цитате."""

    def test_ok_ca_171(self):
        # w_doc1: Ca=171, цитата "Ca mg/l 171" → найдена в OCR
        m = make_mismatch(
            field_name="Ca_mg_l",
            json_value=171.0,
            quote_text="Ca mg/l 171",
            resolve_result=ocr_match("Ca mg/l 171"),
        )
        assert classify(m).verdict == "ok"


class TestClassifySourceConflict:
    """
    W-ENG-2: alternative_values непустой → engineer_question.

    Принципы:
      - FieldMismatch создаётся напрямую (classifier тестируется изолированно от verifier).
      - alternative_values заполняет тест вручную — это корректно
        (тест симулирует выход verifier, который в production заполнит это поле).
      - Нет логики поиска внутри тестов (SSOT).
    """

    def test_alternative_values_gives_engineer_question(self):
        # Основной кейс: одно значение нашли, но в OCR есть другое
        m = FieldMismatch(
            field_name="Ca_mg_l",
            json_value=171.0,
            quote_text="Ca mg/l 171",
            resolve_result=ResolveResult(status="ocr_match", found_text="Ca mg/l 171", source="ocr"),
            field_rule=WATER_FIELD_RULES["Ca_mg_l"],
            alternative_values=[185.0],
        )
        assert classify(m).verdict == "engineer_question"

    def test_multiple_alternatives_still_engineer_question(self):
        # Два альтернативных значения — всё равно engineer_question
        m = FieldMismatch(
            field_name="konduktivita_ms_m",
            json_value=12.0,
            quote_text="konduktivita mS/m 12",
            resolve_result=ResolveResult(status="ocr_match", found_text="konduktivita mS/m 12", source="ocr"),
            field_rule=WATER_FIELD_RULES["konduktivita_ms_m"],
            alternative_values=[18.0, 24.0],
        )
        assert classify(m).verdict == "engineer_question"

    def test_empty_alternative_values_gives_ok(self):
        # Пустой список — конфликта нет → ok
        m = FieldMismatch(
            field_name="Ca_mg_l",
            json_value=171.0,
            quote_text="Ca mg/l 171",
            resolve_result=ResolveResult(status="ocr_match", found_text="Ca mg/l 171", source="ocr"),
            field_rule=WATER_FIELD_RULES["Ca_mg_l"],
            alternative_values=[],
        )
        assert classify(m).verdict == "ok"

    def test_default_alternative_values_gives_ok(self):
        # Поле не задано — дефолт [] → ok
        m = FieldMismatch(
            field_name="Ca_mg_l",
            json_value=171.0,
            quote_text="Ca mg/l 171",
            resolve_result=ResolveResult(status="ocr_match", found_text="Ca mg/l 171", source="ocr"),
            field_rule=WATER_FIELD_RULES["Ca_mg_l"],
        )
        assert classify(m).verdict == "ok"

    def test_note_contains_alternative_value(self):
        # note должен содержать альтернативу — чтобы Томаш видел что проверять
        m = FieldMismatch(
            field_name="Ca_mg_l",
            json_value=171.0,
            quote_text="Ca mg/l 171",
            resolve_result=ResolveResult(status="ocr_match", found_text="Ca mg/l 171", source="ocr"),
            field_rule=WATER_FIELD_RULES["Ca_mg_l"],
            alternative_values=[185.0],
        )
        result = classify(m)
        assert result.note is not None
        assert "185.0" in result.note

    def test_note_contains_used_value(self):
        # note должен содержать использованное значение
        m = FieldMismatch(
            field_name="Ca_mg_l",
            json_value=171.0,
            quote_text="Ca mg/l 171",
            resolve_result=ResolveResult(status="ocr_match", found_text="Ca mg/l 171", source="ocr"),
            field_rule=WATER_FIELD_RULES["Ca_mg_l"],
            alternative_values=[185.0],
        )
        result = classify(m)
        assert "171" in result.note

    def test_conflict_takes_priority_over_ok(self):
        # Приоритет: конфликт должен перебить ok — цитата верна но альтернатива есть
        m = FieldMismatch(
            field_name="Fe_mg_l",
            json_value=0.0443,
            quote_text="Fe mg/l 0,0443",
            resolve_result=ResolveResult(status="ocr_match", found_text="Fe mg/l 0,0443", source="ocr"),
            field_rule=WATER_FIELD_RULES["Fe_mg_l"],
            alternative_values=[0.15],
        )
        assert classify(m).verdict == "engineer_question"

    def test_ok_fe_0443(self):
        m = make_mismatch(
            field_name="Fe_mg_l",
            json_value=0.0443,
            quote_text="Fe mg/l 0,0443",
            resolve_result=ocr_match("Fe mg/l 0,0443"),
        )
        assert classify(m).verdict == "ok"

    def test_ok_ecoli_zero(self):
        # E. coli = 0.0 (значение ниже LOQ) → ok если цитата найдена
        m = make_mismatch(
            field_name="ecoli_ktj_100ml",
            json_value=0.0,
            quote_text="Escherichia coli KTJ/100ml 0",
            resolve_result=ocr_match("Escherichia coli KTJ/100ml 0"),
        )
        assert classify(m).verdict == "ok"

    def test_ok_does_not_require_note(self):
        m = make_mismatch(resolve_result=ocr_match())
        result = classify(m)
        assert result.verdict == "ok"
        # Для ok note необязателен (нет проблемы — нет объяснения)


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 5: classify() — путь HALLUCINATION
# ═══════════════════════════════════════════════════════════════════════════════

class TestClassifyHallucination:
    """hallucination: ocr_match, но значение в JSON не соответствует найденному тексту."""

    def test_hallucination_ca_wrong_value(self):
        # Модель вернула Ca=85, но OCR подтверждает цитату "Ca mg/l 171"
        # → в JSON 85 ≠ то что в цитате (171) → hallucination
        m = make_mismatch(
            field_name="Ca_mg_l",
            json_value=85.0,
            quote_text="Ca mg/l 85",          # цитата тоже неверная
            resolve_result=not_found(),         # цитата "Ca mg/l 85" не найдена в OCR
        )
        # not_found → data_error (не hallucination — нет подтверждения)
        assert classify(m).verdict == "data_error"

    def test_hallucination_when_ocr_found_different_value(self):
        # Цитата найдена в OCR (ocr_match), но json_value расходится с found_text
        # Пример: json_value=85.0, found_text="Ca mg/l 171" (OCR нашёл 171)
        r = ResolveResult(status="ocr_match", found_text="Ca mg/l 171", source="ocr")
        m = FieldMismatch(
            field_name="Ca_mg_l",
            json_value=85.0,               # JSON утверждает 85
            quote_text="Ca mg/l 171",      # цитата утверждает 171
            resolve_result=r,
            field_rule=WATER_FIELD_RULES["Ca_mg_l"],
        )
        assert classify(m).verdict == "hallucination"

    def test_hallucination_has_note(self):
        r = ResolveResult(status="ocr_match", found_text="Ca mg/l 171", source="ocr")
        m = FieldMismatch(
            field_name="Ca_mg_l",
            json_value=85.0,
            quote_text="Ca mg/l 171",
            resolve_result=r,
            field_rule=WATER_FIELD_RULES["Ca_mg_l"],
        )
        result = classify(m)
        assert result.verdict == "hallucination"
        assert result.note is not None
        assert len(result.note) > 0

    def test_hallucination_fe_value_mismatch(self):
        # Fe в JSON = 3.6, цитата содержит 0.044 → hallucination
        r = ResolveResult(status="ocr_match", found_text="Fe mg/l 0,044", source="ocr")
        m = FieldMismatch(
            field_name="Fe_mg_l",
            json_value=3.6,
            quote_text="Fe mg/l 0,044",
            resolve_result=r,
            field_rule=WATER_FIELD_RULES["Fe_mg_l"],
        )
        assert classify(m).verdict == "hallucination"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 6: classify() — путь PROMPT_ERROR
# ═══════════════════════════════════════════════════════════════════════════════

class TestClassifyPromptError:
    """prompt_error: OCR есть, но цитата отсутствует (правило W2 не сработало)."""

    def test_prompt_error_when_generated_quote(self):
        m = make_mismatch(
            field_name="koliformni_ktj_100ml",
            json_value=0.0,
            quote_text=None,
            resolve_result=generated_quote(),
        )
        assert classify(m).verdict == "prompt_error"

    def test_prompt_error_for_fe(self):
        m = make_mismatch(
            field_name="Fe_mg_l",
            json_value=0.55,
            quote_text=None,
            resolve_result=generated_quote(),
        )
        assert classify(m).verdict == "prompt_error"

    def test_prompt_error_has_note(self):
        m = make_mismatch(
            field_name="koliformni_ktj_100ml",
            json_value=0.0,
            quote_text=None,
            resolve_result=generated_quote(),
        )
        result = classify(m)
        assert result.note is not None
        assert len(result.note) > 0

    def test_prompt_error_for_all_fields_with_generated_quote(self):
        for field_name in WATER_FIELD_RULES:
            m = FieldMismatch(
                field_name=field_name,
                json_value=1.0,
                quote_text=None,
                resolve_result=generated_quote(),
                field_rule=WATER_FIELD_RULES[field_name],
            )
            assert classify(m).verdict == "prompt_error", \
                f"Ожидался prompt_error для '{field_name}' с generated_quote"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 7: classify() — путь DATA_ERROR
# ═══════════════════════════════════════════════════════════════════════════════

class TestClassifyDataError:
    """data_error: данные реальны но не верифицируемы → Томашу."""

    def test_data_error_when_not_found(self):
        # Цитата не найдена в OCR — возможная ошибка документа
        m = make_mismatch(
            field_name="Ca_mg_l",
            json_value=171.0,
            quote_text="Ca mg/l 171",
            resolve_result=not_found(),
        )
        assert classify(m).verdict == "data_error"

    def test_data_error_when_ocr_empty(self):
        # OCR пустой — нельзя верифицировать
        m = make_mismatch(
            field_name="Fe_mg_l",
            json_value=3.6,
            quote_text="Fe mg/l 3,60",
            resolve_result=ocr_empty(),
        )
        assert classify(m).verdict == "data_error"

    def test_data_error_has_note(self):
        m = make_mismatch(
            field_name="Mn_mg_l",
            json_value=0.76,
            quote_text="Mn mg/l 0,760",
            resolve_result=not_found(),
        )
        result = classify(m)
        assert result.verdict == "data_error"
        assert result.note is not None

    def test_data_error_for_ocr_empty_all_fields(self):
        for field_name in WATER_FIELD_RULES:
            m = FieldMismatch(
                field_name=field_name,
                json_value=1.0,
                quote_text="some quote",
                resolve_result=ocr_empty(),
                field_rule=WATER_FIELD_RULES[field_name],
            )
            assert classify(m).verdict == "data_error", \
                f"Ожидался data_error для '{field_name}' с ocr_empty"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 8: аномальные значения → data_error
# ═══════════════════════════════════════════════════════════════════════════════

class TestClassifyAnomalyThreshold:
    """Значение выше anomaly_threshold при совпадающей цитате → data_error."""

    def test_fe_above_threshold_is_data_error(self):
        # Fe > 50 mg/l (порог) при совпадающей цитате → реальные данные, аномалия → Томашу
        m = FieldMismatch(
            field_name="Fe_mg_l",
            json_value=75.0,           # > anomaly_threshold=50
            quote_text="Fe mg/l 75",
            resolve_result=ocr_match("Fe mg/l 75"),
            field_rule=WATER_FIELD_RULES["Fe_mg_l"],
        )
        assert classify(m).verdict == "data_error"

    def test_fe_below_threshold_is_ok(self):
        # Fe = 3.6 (< 50) при совпадающей цитате → ok
        m = FieldMismatch(
            field_name="Fe_mg_l",
            json_value=3.6,
            quote_text="Fe mg/l 3,6",
            resolve_result=ocr_match("Fe mg/l 3,6"),
            field_rule=WATER_FIELD_RULES["Fe_mg_l"],
        )
        assert classify(m).verdict == "ok"

    def test_fe_exactly_at_threshold_is_data_error(self):
        # Fe = 50.0 (точно на границе) → data_error (граница принадлежит высшей категории)
        m = FieldMismatch(
            field_name="Fe_mg_l",
            json_value=50.0,
            quote_text="Fe mg/l 50",
            resolve_result=ocr_match("Fe mg/l 50"),
            field_rule=WATER_FIELD_RULES["Fe_mg_l"],
        )
        assert classify(m).verdict == "data_error"

    def test_mn_above_threshold_is_data_error(self):
        # Mn > 5 mg/l (w_doc11: 0.76 — высокое, но < 5)
        m = FieldMismatch(
            field_name="Mn_mg_l",
            json_value=6.0,
            quote_text="Mn mg/l 6",
            resolve_result=ocr_match("Mn mg/l 6"),
            field_rule=WATER_FIELD_RULES["Mn_mg_l"],
        )
        assert classify(m).verdict == "data_error"

    def test_ca_no_threshold_is_ok_regardless(self):
        # Ca = 445 (w_doc11) — anomaly_threshold=None → не data_error по порогу
        m = FieldMismatch(
            field_name="Ca_mg_l",
            json_value=445.0,
            quote_text="Ca mg/l 445",
            resolve_result=ocr_match("Ca mg/l 445"),
            field_rule=WATER_FIELD_RULES["Ca_mg_l"],
        )
        assert classify(m).verdict == "ok"

    def test_tvrdost_above_threshold_is_data_error(self):
        m = FieldMismatch(
            field_name="tvrdost_mmol_l",
            json_value=55.0,           # > anomaly_threshold=50
            quote_text="Tvrdost mmol/l 55",
            resolve_result=ocr_match("Tvrdost mmol/l 55"),
            field_rule=WATER_FIELD_RULES["tvrdost_mmol_l"],
        )
        assert classify(m).verdict == "data_error"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 9: LOL rule — >X → X float (PRAVIDLO W2b)
# ═══════════════════════════════════════════════════════════════════════════════

class TestClassifyLolRule:
    """lol_rule=True: значение X при цитате '>X' — это валидно, не hallucination."""

    def test_lol_koliformni_200_with_gt200_quote(self):
        # w_doc7: koliformni=200.0, цитата ">200" — это корректная кодировка W2b
        r = ResolveResult(status="ocr_match", found_text="koliformní bakterie KTJ/100 ml >200", source="ocr")
        m = FieldMismatch(
            field_name="koliformni_ktj_100ml",
            json_value=200.0,
            quote_text="koliformní bakterie KTJ/100 ml >200",
            resolve_result=r,
            field_rule=WATER_FIELD_RULES["koliformni_ktj_100ml"],
        )
        # ">200" → 200.0 — правило W2b соблюдено → ok (не hallucination)
        assert classify(m).verdict == "ok"

    def test_lol_ecoli_with_gt200(self):
        r = ResolveResult(status="ocr_match", found_text="escherichia coli KTJ/100 ml >200", source="ocr")
        m = FieldMismatch(
            field_name="ecoli_ktj_100ml",
            json_value=200.0,
            quote_text="escherichia coli KTJ/100 ml >200",
            resolve_result=r,
            field_rule=WATER_FIELD_RULES["ecoli_ktj_100ml"],
        )
        assert classify(m).verdict == "ok"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 10: LOD rule — <LOQ → 0.0 (PRAVIDLO W2)
# ═══════════════════════════════════════════════════════════════════════════════

# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 11: W-ENG-1 — LOD граничный случай → engineer_question
# ═══════════════════════════════════════════════════════════════════════════════

class TestClassifyEngineerQuestion:
    """
    W-ENG-1: модель записала граничное число X вместо 0.0 при цитате "<X".
    Это не галлюцинация (число реально есть в тексте),
    а инженерная неоднозначность — Томаш решает.

    Тесты:
      1. Fe=0.05 при "<0,05" → engineer_question (реальный w_doc3)
      2. Mn=0.010 при "<0,010" → engineer_question (реальный w_doc12)
      3. Fe=0.0 при "<0,05" → ok (нормальный lod_rule, не должен стать engineer_question)
      4. Поле без lod_rule при цитате с '<' → hallucination (правило не действует)
    """

    def test_lod_boundary_fe_engineer_question(self):
        # Реальный w_doc3: Fe=0.05, цитата "<0,05"
        # Число 0.05 реально есть в тексте — это не галлюцинация, а неоднозначность
        r = ResolveResult(status="ocr_match", found_text="Železa celkové  mg/l  <0,05", source="ocr")
        m = FieldMismatch(
            field_name="Fe_mg_l",
            json_value=0.05,
            quote_text="Železa celkové  mg/l  <0,05",
            resolve_result=r,
            field_rule=WATER_FIELD_RULES["Fe_mg_l"],
        )
        assert classify(m).verdict == "engineer_question"

    def test_lod_boundary_mn_engineer_question(self):
        # Реальный w_doc12: Mn=0.010, цитата "Mangan mg/l <0,010"
        r = ResolveResult(status="ocr_match", found_text="Mangan mg/l <0,010", source="ocr")
        m = FieldMismatch(
            field_name="Mn_mg_l",
            json_value=0.010,
            quote_text="Mangan mg/l <0,010",
            resolve_result=r,
            field_rule=WATER_FIELD_RULES["Mn_mg_l"],
        )
        assert classify(m).verdict == "engineer_question"

    def test_lod_normal_zero_is_still_ok(self):
        # Fe=0.0 при "<0,05" — это нормальное выполнение lod_rule
        # НЕ должно стать engineer_question
        r = ResolveResult(status="ocr_match", found_text="Železa celkové  mg/l  <0,05", source="ocr")
        m = FieldMismatch(
            field_name="Fe_mg_l",
            json_value=0.0,
            quote_text="Železa celkové  mg/l  <0,05",
            resolve_result=r,
            field_rule=WATER_FIELD_RULES["Fe_mg_l"],
        )
        assert classify(m).verdict == "ok"

    def test_lod_boundary_without_lod_rule_is_not_engineer_question(self):
        # Поле с lod_rule=False: даже если цитата содержит '<', ГРАНИЧНЫЙ случай НЕ должен
        # давать engineer_question. Чтобы проверить именно это, берём значение
        # равное граничному числу из цитаты (126.0 == 126 из "<126")
        from src.agent.water.field_rules import FieldRule
        rule_no_lod = FieldRule(
            quote_field="Ca_mg_l_quote",
            unit="mg/l",
            synonyms=["Ca"],
            lod_rule=False,
            lol_rule=False,
        )
        r = ResolveResult(status="ocr_match", found_text="Ca mg/l <126", source="ocr")
        m = FieldMismatch(
            field_name="Ca_mg_l",
            json_value=126.0,
            quote_text="Ca mg/l <126",
            resolve_result=r,
            field_rule=rule_no_lod,
        )
        # lod_rule=False → путь engineer_question не должен сработать
        assert classify(m).verdict != "engineer_question"

    def test_engineer_question_has_note(self):
        # Убеждаемся что note не пустой — инженер должен понять что делать
        r = ResolveResult(status="ocr_match", found_text="Železa celkové  mg/l  <0,05", source="ocr")
        m = FieldMismatch(
            field_name="Fe_mg_l",
            json_value=0.05,
            quote_text="Železa celkové  mg/l  <0,05",
            resolve_result=r,
            field_rule=WATER_FIELD_RULES["Fe_mg_l"],
        )
        result = classify(m)
        assert result.verdict == "engineer_question"
        assert result.note is not None
        assert len(result.note) > 0


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 12: W-TECH-4 — ocr_empty + расхождение значения и цитаты
# ═══════════════════════════════════════════════════════════════════════════════

class TestClassifyOcrEmptyMismatch:
    """
    W-TECH-4: OCR пустой + json_value и число в quote_text расходятся.

    Вердикт data_error остаётся (нельзя доказать галлюцинацию без OCR).
    Но subtype="value_quote_mismatch" позволяет reporterу направить
    случай разработчику (в .prompt_changes.md), а не Томашу.
    """

    def test_ocr_empty_mismatch_verdict_is_data_error(self):
        # Вердикт не меняется — всё равно data_error
        m = FieldMismatch(
            field_name="Ca_mg_l",
            json_value=235.6,
            quote_text="vápník\tmg/l\t190,0",  # 190.0 ≠ 235.6
            resolve_result=ResolveResult(status="ocr_empty", found_text=None, source="none"),
            field_rule=WATER_FIELD_RULES["Ca_mg_l"],
        )
        result = classify(m)
        assert result.verdict == "data_error"

    def test_ocr_empty_mismatch_subtype_is_set(self):
        # subtype должен быть "value_quote_mismatch" при расхождении чисел
        m = FieldMismatch(
            field_name="Ca_mg_l",
            json_value=235.6,
            quote_text="vápník\tmg/l\t190,0",  # 190.0 ≠ 235.6
            resolve_result=ResolveResult(status="ocr_empty", found_text=None, source="none"),
            field_rule=WATER_FIELD_RULES["Ca_mg_l"],
        )
        result = classify(m)
        assert result.subtype == "value_quote_mismatch"

    def test_ocr_empty_matching_numbers_subtype_is_none(self):
        # Числа совпадают — обычный data_error без subtype
        m = FieldMismatch(
            field_name="Ca_mg_l",
            json_value=235.6,
            quote_text="vápník\tmg/l\t235,6",  # 235.6 == 235.6
            resolve_result=ResolveResult(status="ocr_empty", found_text=None, source="none"),
            field_rule=WATER_FIELD_RULES["Ca_mg_l"],
        )
        result = classify(m)
        assert result.verdict == "data_error"
        assert result.subtype is None

    def test_ocr_empty_null_quote_subtype_is_none(self):
        # quote_text=None — нечего сравнивать, subtype=None
        m = FieldMismatch(
            field_name="Ca_mg_l",
            json_value=235.6,
            quote_text=None,
            resolve_result=ResolveResult(status="ocr_empty", found_text=None, source="none"),
            field_rule=WATER_FIELD_RULES["Ca_mg_l"],
        )
        result = classify(m)
        assert result.verdict == "data_error"
        assert result.subtype is None

    def test_not_found_mismatch_subtype_is_none(self):
        # not_found + расхождение — subtype НЕ устанавливается
        # WHY: при not_found OCR есть, просто цитата не найдена — это другой случай
        m = FieldMismatch(
            field_name="Ca_mg_l",
            json_value=235.6,
            quote_text="vápník\tmg/l\t190,0",
            resolve_result=ResolveResult(status="not_found", found_text=None, source="none"),
            field_rule=WATER_FIELD_RULES["Ca_mg_l"],
        )
        result = classify(m)
        assert result.verdict == "data_error"
        assert result.subtype is None


class TestClassifyLodRule:
    """lod_rule=True: значение 0.0 при цитате '<X' — это валидно."""

    def test_lod_fe_zero_with_lt_quote(self):
        # Fe = 0.0 при цитате "Fe mg/l <0,040" — корректная кодировка W2
        r = ResolveResult(status="ocr_match", found_text="Fe mg/l <0,040", source="ocr")
        m = FieldMismatch(
            field_name="Fe_mg_l",
            json_value=0.0,
            quote_text="Fe mg/l <0,040",
            resolve_result=r,
            field_rule=WATER_FIELD_RULES["Fe_mg_l"],
        )
        assert classify(m).verdict == "ok"

    def test_lod_ecoli_zero_with_zero_quote(self):
        # E. coli = 0.0 при цитате "Escherichia coli KTJ/100ml 0" → ok
        r = ResolveResult(status="ocr_match", found_text="Escherichia coli KTJ/100ml 0", source="ocr")
        m = FieldMismatch(
            field_name="ecoli_ktj_100ml",
            json_value=0.0,
            quote_text="Escherichia coli KTJ/100ml 0",
            resolve_result=r,
            field_rule=WATER_FIELD_RULES["ecoli_ktj_100ml"],
        )
        assert classify(m).verdict == "ok"
