"""
test_water_verifier.py — тесты для src/agent/water/verifier.py.

Стратегия мокирования:
  _call_api() — внешний вызов LLM, имитируем через unittest.mock.patch.
  WHY: тест симулирует ответ верификатора, production-логика остаётся нетронутой.
  Аналогично мокированию fitz в test_parse_docling.py.

Покрывает:
  1. build_verify_prompt() — строит промпт из данных образца
       - содержит значения полей и цитаты
       - содержит OCR-текст (для контекста верификатора)
       - не содержит весь промпт экстрактора
  2. parse_verify_response() — парсит JSON-ответ верификатора
       - статус ok → FieldMismatch с ocr_match ResolveResult
       - статус mismatch → FieldMismatch с not_found
       - статус generated → FieldMismatch с generated_quote
       - статус skip → FieldMismatch со skip
       - неизвестный статус → data_error (safe fallback)
       - поломанный JSON → пустой список + ошибка
  3. verify_sample() — интеграция: вызов _call_api + parse
       - мок возвращает корректный JSON → список FieldMismatch
       - мок возвращает поломанный JSON → пустой список + ошибка фиксируется
       - все 7 полей образца передаются верификатору
  4. VerifyResult — dataclass: поля, has_errors

Принципы:
  - API не вызывается: patch('src.agent.water.verifier._call_api').
  - Граничные значения: пустой образец, все поля null, поломанный JSON.
  - Реалистичные данные: w_doc1 (Ca=171, Fe=0.0443), w_doc7 (koliformni=200).

Запуск:
    pytest tests/test_water_verifier.py -v
"""

from __future__ import annotations

import json
import sys
import os
from unittest.mock import patch, MagicMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.agent.water.verifier import (
    VerifyResult,
    verify_sample,
)

# ВНИМАНИЕ: build_verify_prompt и parse_verify_response относятся к старой
# архитектуре верификатора (LLM-первый шаг). В текущей архитектуре их нет.
# Тесты SECTION 1-4 помечены как xfail до рефакторинга или удаления.
try:
    from src.agent.water.verifier import build_verify_prompt, parse_verify_response
    _OLD_API_AVAILABLE = True
except ImportError:
    _OLD_API_AVAILABLE = False
    build_verify_prompt = None
    parse_verify_response = None

import pytest as _pytest
_old_api = _pytest.mark.skipif(not _OLD_API_AVAILABLE, reason="старая архитектура — build_verify_prompt/parse_verify_response не существуют")
from src.agent.core.classifier import FieldMismatch
from src.agent.water.field_rules import WATER_FIELD_RULES


# ─── Тестовые данные (реалистичные образцы) ──────────────────────────────────

# w_doc1: все поля заполнены, все цитаты есть
W_DOC1_SAMPLE = {
    "sample_ref": "PR2512139-001",
    "Ca_mg_l": 171.0,
    "Ca_mg_l_quote": "Ca mg/l 171",
    "Fe_mg_l": 0.0443,
    "Fe_mg_l_quote": "Fe mg/l 0,0443",
    "Mn_mg_l": 0.00762,
    "Mn_mg_l_quote": "Mn mg/l 0,00762",
    "konduktivita_ms_m": 141.0,
    "konduktivita_quote": "elektrická konduktivita (25 °C) mS/m 141",
    "koliformni_ktj_100ml": 5.0,
    "koliformni_quote": "koliformní bakterie KTJ/100ml 5",
    "ecoli_ktj_100ml": 0.0,
    "ecoli_quote": "Escherichia coli KTJ/100ml 0",
    "tvrdost_mmol_l": 4.83,
    "tvrdost_mmol_l_quote": "Tvrdost mmol/l 4,83",
}

# w_doc7: koliformni без цитаты (prompt_error сценарий)
W_DOC7_SAMPLE = {
    "sample_ref": "890",
    "Ca_mg_l": None,
    "Ca_mg_l_quote": None,
    "Fe_mg_l": 0.14,
    "Fe_mg_l_quote": "železo mg/l 0,14",
    "Mn_mg_l": None,
    "Mn_mg_l_quote": None,
    "konduktivita_ms_m": 185.0,
    "konduktivita_quote": "konduktivita mS/m 185,0",
    "koliformni_ktj_100ml": 200.0,
    "koliformni_quote": "koliformní bakterie KTJ/100 ml >200",
    "ecoli_ktj_100ml": 200.0,
    "ecoli_quote": "escherichia coli KTJ/100 ml >200",
    "tvrdost_mmol_l": 8.9,
    "tvrdost_mmol_l_quote": "suma Ca a Mg mmol/l 8,9",
}

W_DOC1_OCR = "celkové kovy Ca mg/l 171 Fe mg/l 0,0443 Mn mg/l 0,00762 Tvrdost mmol/l 4,83"


# ─── Валидный JSON-ответ верификатора ────────────────────────────────────────

def make_verify_response(field_statuses: dict[str, str]) -> str:
    """
    Строит JSON-ответ верификатора в формате который ожидает parse_verify_response().
    field_statuses: {field_name: status}
    """
    fields = []
    for field_name, status in field_statuses.items():
        fields.append({
            "field": field_name,
            "status": status,
            "note": f"test note for {field_name}",
        })
    return json.dumps({"fields": fields}, ensure_ascii=False)


# Ответ для w_doc1: все поля ok
W_DOC1_VERIFY_RESPONSE = make_verify_response({
    "Ca_mg_l": "ok",
    "Fe_mg_l": "ok",
    "Mn_mg_l": "ok",
    "konduktivita_ms_m": "ok",
    "koliformni_ktj_100ml": "ok",
    "ecoli_ktj_100ml": "ok",
    "tvrdost_mmol_l": "ok",
})

# Ответ с hallucination: Ca=85 вместо 171
W_DOC1_MISMATCH_RESPONSE = make_verify_response({
    "Ca_mg_l": "mismatch",
    "Fe_mg_l": "ok",
    "Mn_mg_l": "ok",
    "konduktivita_ms_m": "ok",
    "koliformni_ktj_100ml": "ok",
    "ecoli_ktj_100ml": "ok",
    "tvrdost_mmol_l": "ok",
})


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 1: build_verify_prompt() — содержание промпта
# ═══════════════════════════════════════════════════════════════════════════════

@_old_api
class TestBuildVerifyPrompt:
    """build_verify_prompt() строит корректный промпт верификатора."""

    def test_returns_nonempty_string(self):
        prompt = build_verify_prompt(W_DOC1_SAMPLE, W_DOC1_OCR)
        assert isinstance(prompt, str)
        assert len(prompt) > 0

    def test_contains_field_values(self):
        prompt = build_verify_prompt(W_DOC1_SAMPLE, W_DOC1_OCR)
        assert "171" in prompt     # Ca_mg_l
        assert "0,0443" in prompt or "0.0443" in prompt  # Fe_mg_l

    def test_contains_quotes(self):
        prompt = build_verify_prompt(W_DOC1_SAMPLE, W_DOC1_OCR)
        assert "Ca mg/l 171" in prompt
        assert "Tvrdost mmol/l 4,83" in prompt

    def test_contains_ocr_text(self):
        prompt = build_verify_prompt(W_DOC1_SAMPLE, W_DOC1_OCR)
        assert "celkové kovy" in prompt

    def test_does_not_contain_full_extraction_prompt(self):
        # Верификатор НЕ должен получать весь промпт экстрактора
        # WHY: иначе он повторит его ошибки (из архитектурного плана)
        prompt = build_verify_prompt(W_DOC1_SAMPLE, W_DOC1_OCR)
        assert "PRAVIDLO W3" not in prompt
        assert "PRAVIDLO W4" not in prompt
        assert "JSON SCHÉMA" not in prompt

    def test_contains_all_seven_field_names(self):
        prompt = build_verify_prompt(W_DOC1_SAMPLE, W_DOC1_OCR)
        for field in WATER_FIELD_RULES:
            assert field in prompt, f"Поле '{field}' отсутствует в промпте верификатора"

    def test_null_fields_represented(self):
        # Поля с null тоже должны быть в промпте (верификатор должен знать что их нет)
        prompt = build_verify_prompt(W_DOC7_SAMPLE, "ocr text")
        assert "Ca_mg_l" in prompt

    def test_prompt_contains_json_format_instruction(self):
        # Верификатор должен знать что отвечать в JSON
        prompt = build_verify_prompt(W_DOC1_SAMPLE, W_DOC1_OCR)
        assert "JSON" in prompt or "json" in prompt


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 2: parse_verify_response() — парсинг JSON-ответа
# ═══════════════════════════════════════════════════════════════════════════════

@_old_api
class TestParseVerifyResponse:
    """parse_verify_response() корректно преобразует JSON-ответ в FieldMismatch."""

    def test_ok_status_returns_field_mismatch(self):
        response = make_verify_response({"Ca_mg_l": "ok"})
        sample = {**W_DOC1_SAMPLE}
        result = parse_verify_response(response, sample, "test_ocr")
        assert len(result.mismatches) >= 1
        ca = next((m for m in result.mismatches if m.field_name == "Ca_mg_l"), None)
        assert ca is not None

    def test_ok_status_gives_ocr_match_resolve(self):
        response = make_verify_response({"Ca_mg_l": "ok"})
        result = parse_verify_response(response, W_DOC1_SAMPLE, W_DOC1_OCR)
        ca = next(m for m in result.mismatches if m.field_name == "Ca_mg_l")
        assert ca.resolve_result.status == "ocr_match"

    def test_mismatch_status_gives_not_found_resolve(self):
        response = make_verify_response({"Ca_mg_l": "mismatch"})
        result = parse_verify_response(response, W_DOC1_SAMPLE, W_DOC1_OCR)
        ca = next(m for m in result.mismatches if m.field_name == "Ca_mg_l")
        assert ca.resolve_result.status == "not_found"

    def test_generated_status_gives_generated_quote_resolve(self):
        response = make_verify_response({"koliformni_ktj_100ml": "generated"})
        sample = {**W_DOC7_SAMPLE, "koliformni_quote": None}
        result = parse_verify_response(response, sample, "ocr")
        kol = next(m for m in result.mismatches if m.field_name == "koliformni_ktj_100ml")
        assert kol.resolve_result.status == "generated_quote"

    def test_skip_status_gives_skip_resolve(self):
        response = make_verify_response({"Ca_mg_l": "skip"})
        sample = {**W_DOC7_SAMPLE}  # Ca=None в w_doc7
        result = parse_verify_response(response, sample, "ocr")
        ca = next(m for m in result.mismatches if m.field_name == "Ca_mg_l")
        assert ca.resolve_result.status == "skip"

    def test_unknown_status_gives_data_error(self):
        # Неизвестный статус → безопасный fallback → not_found
        response = make_verify_response({"Fe_mg_l": "unknown_status_xyz"})
        result = parse_verify_response(response, W_DOC1_SAMPLE, W_DOC1_OCR)
        fe = next(m for m in result.mismatches if m.field_name == "Fe_mg_l")
        assert fe.resolve_result.status in ("not_found", "ocr_empty")

    def test_broken_json_returns_empty_mismatches(self):
        result = parse_verify_response("not valid json {{{{", W_DOC1_SAMPLE, W_DOC1_OCR)
        assert result.mismatches == []
        assert len(result.errors) > 0

    def test_broken_json_has_error_message(self):
        result = parse_verify_response("broken", W_DOC1_SAMPLE, W_DOC1_OCR)
        assert any("json" in e.lower() or "parse" in e.lower() or "ошибка" in e.lower()
                   for e in result.errors)

    def test_all_seven_fields_in_response_parsed(self):
        response = W_DOC1_VERIFY_RESPONSE
        result = parse_verify_response(response, W_DOC1_SAMPLE, W_DOC1_OCR)
        field_names = {m.field_name for m in result.mismatches}
        assert len(field_names) == 7

    def test_field_rule_attached_to_mismatch(self):
        response = make_verify_response({"Ca_mg_l": "ok"})
        result = parse_verify_response(response, W_DOC1_SAMPLE, W_DOC1_OCR)
        ca = next(m for m in result.mismatches if m.field_name == "Ca_mg_l")
        assert ca.field_rule is WATER_FIELD_RULES["Ca_mg_l"]

    def test_json_value_from_sample_attached(self):
        response = make_verify_response({"Ca_mg_l": "ok"})
        result = parse_verify_response(response, W_DOC1_SAMPLE, W_DOC1_OCR)
        ca = next(m for m in result.mismatches if m.field_name == "Ca_mg_l")
        assert ca.json_value == 171.0

    def test_quote_text_from_sample_attached(self):
        response = make_verify_response({"Ca_mg_l": "ok"})
        result = parse_verify_response(response, W_DOC1_SAMPLE, W_DOC1_OCR)
        ca = next(m for m in result.mismatches if m.field_name == "Ca_mg_l")
        assert ca.quote_text == "Ca mg/l 171"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 3: VerifyResult — dataclass контракт
# ═══════════════════════════════════════════════════════════════════════════════

@_old_api
class TestVerifyResultContract:
    """VerifyResult — выходная структура verify_sample() и parse_verify_response()."""

    def test_has_mismatches(self):
        result = parse_verify_response(W_DOC1_VERIFY_RESPONSE, W_DOC1_SAMPLE, W_DOC1_OCR)
        assert hasattr(result, "mismatches")
        assert isinstance(result.mismatches, list)

    def test_has_errors(self):
        result = parse_verify_response(W_DOC1_VERIFY_RESPONSE, W_DOC1_SAMPLE, W_DOC1_OCR)
        assert hasattr(result, "errors")
        assert isinstance(result.errors, list)

    def test_has_errors_property(self):
        result = parse_verify_response(W_DOC1_VERIFY_RESPONSE, W_DOC1_SAMPLE, W_DOC1_OCR)
        assert hasattr(result, "has_errors")

    def test_has_errors_false_when_no_errors(self):
        result = parse_verify_response(W_DOC1_VERIFY_RESPONSE, W_DOC1_SAMPLE, W_DOC1_OCR)
        assert result.has_errors is False

    def test_has_errors_true_when_broken_json(self):
        result = parse_verify_response("broken json", W_DOC1_SAMPLE, W_DOC1_OCR)
        assert result.has_errors is True

    def test_mismatches_are_field_mismatch_instances(self):
        result = parse_verify_response(W_DOC1_VERIFY_RESPONSE, W_DOC1_SAMPLE, W_DOC1_OCR)
        for m in result.mismatches:
            assert isinstance(m, FieldMismatch)


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 4: verify_sample() — интеграция с мокированным _call_api
# ═══════════════════════════════════════════════════════════════════════════════

@_old_api
class TestVerifySample:
    """verify_sample() вызывает _call_api и парсит ответ."""

    def test_calls_api_once(self):
        with patch("src.agent.water.verifier._call_api", return_value=W_DOC1_VERIFY_RESPONSE) as mock_api:
            result = verify_sample(W_DOC1_SAMPLE, W_DOC1_OCR)
            assert mock_api.call_count == 1

    def test_returns_verify_result(self):
        with patch("src.agent.water.verifier._call_api", return_value=W_DOC1_VERIFY_RESPONSE):
            result = verify_sample(W_DOC1_SAMPLE, W_DOC1_OCR)
            assert isinstance(result, VerifyResult)

    def test_all_seven_mismatches_returned(self):
        with patch("src.agent.water.verifier._call_api", return_value=W_DOC1_VERIFY_RESPONSE):
            result = verify_sample(W_DOC1_SAMPLE, W_DOC1_OCR)
            assert len(result.mismatches) == 7

    def test_ok_response_no_errors(self):
        with patch("src.agent.water.verifier._call_api", return_value=W_DOC1_VERIFY_RESPONSE):
            result = verify_sample(W_DOC1_SAMPLE, W_DOC1_OCR)
            assert result.has_errors is False

    def test_mismatch_response_correct_status(self):
        with patch("src.agent.water.verifier._call_api", return_value=W_DOC1_MISMATCH_RESPONSE):
            result = verify_sample(W_DOC1_SAMPLE, W_DOC1_OCR)
            ca = next(m for m in result.mismatches if m.field_name == "Ca_mg_l")
            assert ca.resolve_result.status == "not_found"

    def test_broken_api_response_returns_errors(self):
        with patch("src.agent.water.verifier._call_api", return_value="{{not json}}"):
            result = verify_sample(W_DOC1_SAMPLE, W_DOC1_OCR)
            assert result.has_errors is True
            assert result.mismatches == []

    def test_api_exception_returns_errors(self):
        # API бросает исключение → результат с ошибкой, не краш
        with patch("src.agent.water.verifier._call_api", side_effect=RuntimeError("API timeout")):
            result = verify_sample(W_DOC1_SAMPLE, W_DOC1_OCR)
            assert result.has_errors is True
            assert any("timeout" in e.lower() or "api" in e.lower() or "ошибка" in e.lower()
                       for e in result.errors)

    def test_prompt_passed_to_api(self):
        with patch("src.agent.water.verifier._call_api", return_value=W_DOC1_VERIFY_RESPONSE) as mock_api:
            verify_sample(W_DOC1_SAMPLE, W_DOC1_OCR)
            # Первый аргумент вызова — строка промпта
            call_args = mock_api.call_args
            prompt_arg = call_args[0][0] if call_args[0] else call_args[1].get("prompt", "")
            assert "Ca_mg_l" in prompt_arg or "171" in prompt_arg


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 5: W-ENG-2 — конфликт источников через verify_sample()
# ═══════════════════════════════════════════════════════════════════════════════

# Импортируем реальный verify_sample из текущей архитектуры
from src.agent.water.verifier import verify_sample as _verify_sample_real


# OCR с одним значением Ca — конфликта нет
OCR_CA_SINGLE = """\
<!-- page 1 -->
Základní fyzikálně chemický rozbor
Ca
mg/l
171
Vyhovuje
Fe
mg/l
0,0443
Vyhovuje
Mn
mg/l
0,00762
Vyhovuje
Tvrdost
mmol/l
4,83
Vyhovuje
"""

# OCR с двумя значениями Ca в разных разделах — конфликт!
OCR_CA_CONFLICT = """\
<!-- page 1 -->
Základní fyzikálně chemický rozbor
Ca
mg/l
171
Vyhovuje
Fe
mg/l
0,0443
Vyhovuje
----
<!-- page 2 -->
Speciální anorganický rozbor
vápník
mg/l
185
Vyhovuje
"""

# Образец w_doc1 — Ca=171, цитата есть
SAMPLE_CA_171 = {
    "sample_ref": "PR2512139-001",
    "Ca_mg_l": 171.0,
    "Ca_mg_l_quote": "Ca mg/l 171",
    "Fe_mg_l": 0.0443,
    "Fe_mg_l_quote": "Fe mg/l 0,0443",
    "Mn_mg_l": 0.00762,
    "Mn_mg_l_quote": "Mn mg/l 0,00762",
    "konduktivita_ms_m": None,
    "konduktivita_quote": None,
    "koliformni_ktj_100ml": None,
    "koliformni_quote": None,
    "ecoli_ktj_100ml": None,
    "ecoli_quote": None,
    "tvrdost_mmol_l": 4.83,
    "tvrdost_mmol_l_quote": "Tvrdost mmol/l 4,83",
}


class TestVerifySampleSourceConflict:
    """
    W-ENG-2: verify_sample() заполняет alternative_values в FieldMismatch
    когда в OCR есть два значения для одного поля.

    Принципы:
      - verify_sample() вызывается напрямую (без LLM на шаге 1 — детерминированно).
      - _call_api мокается чтобы не вызывать Gemini (fallback шаг 2).
        WHY: тест проверяет определённое поведение _resolve_all_fields(),
        не поведение Gemini-fallback.
      - OCR передаётся напрямую — тест симулирует OCR-кэш.
      - Нет логики поиска внутри тестов (SSOT).
    """

    def test_no_conflict_alternative_values_empty(self):
        # OCR с одним Ca=171 → alternative_values должен быть пустым
        with patch("src.agent.water.verifier._call_api", return_value='{"found": []}'):
            result = _verify_sample_real(SAMPLE_CA_171, OCR_CA_SINGLE)
        ca = next(m for m in result.mismatches if m.field_name == "Ca_mg_l")
        assert ca.alternative_values == []

    def test_conflict_alternative_values_nonempty(self):
        # OCR с Ca=171 и vápník=185 → alternative_values должен содержать 185.0
        with patch("src.agent.water.verifier._call_api", return_value='{"found": []}'):
            result = _verify_sample_real(SAMPLE_CA_171, OCR_CA_CONFLICT)
        ca = next(m for m in result.mismatches if m.field_name == "Ca_mg_l")
        assert 185.0 in ca.alternative_values

    def test_conflict_field_found_value_not_in_alternatives(self):
        # found_value=171.0 НЕ должен появляться в alternative_values
        with patch("src.agent.water.verifier._call_api", return_value='{"found": []}'):
            result = _verify_sample_real(SAMPLE_CA_171, OCR_CA_CONFLICT)
        ca = next(m for m in result.mismatches if m.field_name == "Ca_mg_l")
        assert 171.0 not in ca.alternative_values

    def test_no_conflict_field_has_ok_resolve(self):
        # Без конфликта — resolve_result.status == ocr_match
        with patch("src.agent.water.verifier._call_api", return_value='{"found": []}'):
            result = _verify_sample_real(SAMPLE_CA_171, OCR_CA_SINGLE)
        ca = next(m for m in result.mismatches if m.field_name == "Ca_mg_l")
        assert ca.resolve_result.status == "ocr_match"

    def test_skip_fields_have_empty_alternatives(self):
        # Поля с None (пропущенные) — alternative_values всегда пустой
        with patch("src.agent.water.verifier._call_api", return_value='{"found": []}'):
            result = _verify_sample_real(SAMPLE_CA_171, OCR_CA_CONFLICT)
        kol = next(m for m in result.mismatches if m.field_name == "koliformni_ktj_100ml")
        assert kol.alternative_values == []
