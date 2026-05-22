"""
test_verifier_p3_eng2_vision.py — тест P3: W-ENG-2 для Vision-документов.

Проблема: find_alternative_values() не работает для Vision-документов (OCR пустой).
Фикс: _build_vision_prompt() добавляет вопрос об альтернативных значениях,
_gemini_fallback() устанавливает alternative_values если alt_value != None.

Стратегия: мокируем _call_api, симулируем Vision-ответ с alt_value.

Запуск:
    pytest tests/test_verifier_p3_eng2_vision.py -v
"""

from __future__ import annotations

import json
import sys
import os
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.agent.water.verifier import verify_sample


_FAKE_PNG = b"\x89PNG\r\n\x1a\n"
_PAGE_IMAGES = {0: _FAKE_PNG}

_SAMPLE_WITH_ALT = {
    "Ca_mg_l":                 101.0,
    "Ca_mg_l_quote":           "vápník mg/l 101",
    "Fe_mg_l":                 None,
    "Fe_mg_l_quote":           None,
    "Mn_mg_l":                 None,
    "Mn_mg_l_quote":           None,
    "konduktivita_ms_m":       None,
    "konduktivita_ms_m_quote": None,
    "koliformni_ktj_100ml":    None,
    "koliformni_ktj_100ml_quote": None,
    "ecoli_ktj_100ml":         None,
    "ecoli_ktj_100ml_quote":   None,
    "tvrdost_mmol_l":          None,
    "tvrdost_mmol_l_quote":    None,
}

_SAMPLE_NO_ALT = dict(_SAMPLE_WITH_ALT)  # идентичная структура


class TestVisionEng2:
    """P3: W-ENG-2 генерируется для Vision-документов при alt_value в ответе."""

    def test_alt_value_present_sets_alternative_values(self):
        """
        Если Vision-ответ содержит alt_value — alternative_values должен быть
        непустым → classify_mismatch выдаст engineer_question.
        """
        vision_response = json.dumps({"found": [{
            "field":      "Ca_mg_l",
            "read_value": 101.0,
            "found_text": "vápník mg/l 101",
            "alt_value":  98.0,
        }]})

        with patch("src.agent.water.verifier._call_api", return_value=vision_response):
            result = verify_sample(_SAMPLE_WITH_ALT, ocr_text="", page_images=_PAGE_IMAGES)

        assert not result.errors, f"Неожиданные ошибки: {result.errors}"

        ca = next(m for m in result.mismatches if m.field_name == "Ca_mg_l")

        assert ca.alternative_values, (
            "alternative_values пустой — W-ENG-2 не сработал для Vision-документа"
        )
        assert 98.0 in ca.alternative_values, (
            f"alt_value=98.0 не попал в alternative_values: {ca.alternative_values}"
        )
        assert ca.resolve_result.status == "ocr_match"

    def test_alt_value_absent_no_alternative_values(self):
        """Нет alt_value в ответе → alternative_values пустой. Нет ложных W-ENG-2."""
        vision_response = json.dumps({"found": [{
            "field":      "Ca_mg_l",
            "read_value": 101.0,
            "found_text": "vápník mg/l 101",
        }]})

        with patch("src.agent.water.verifier._call_api", return_value=vision_response):
            result = verify_sample(_SAMPLE_NO_ALT, ocr_text="", page_images=_PAGE_IMAGES)

        ca = next(m for m in result.mismatches if m.field_name == "Ca_mg_l")
        assert ca.alternative_values == [], (
            f"Ложный W-ENG-2: {ca.alternative_values}"
        )

    def test_alt_value_null_no_alternative_values(self):
        """alt_value: null → alternative_values пустой."""
        vision_response = json.dumps({"found": [{
            "field":      "Ca_mg_l",
            "read_value": 101.0,
            "found_text": "vápník mg/l 101",
            "alt_value":  None,
        }]})

        with patch("src.agent.water.verifier._call_api", return_value=vision_response):
            result = verify_sample(_SAMPLE_NO_ALT, ocr_text="", page_images=_PAGE_IMAGES)

        ca = next(m for m in result.mismatches if m.field_name == "Ca_mg_l")
        assert ca.alternative_values == []
