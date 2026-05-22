"""
test_orchestrator_w_tech4.py — сквозной тест W-TECH-4 через run_water_agent().

Кейс W-TECH-4: OCR пустой + json_value ≠ число в quote_text
  → data_error с subtype="value_quote_mismatch"

Почему этот тест нужен:
  В реальных условиях при пустом OCR агент делает fallback на PDF,
  а затем Vision-fallback (Gemini получает PNG). Если PDF доступен —
  путь ocr_empty с mismatch-subtype никогда не активируется через agent_run.
  Решение:
    Мокируем _find_pdf() → None, тем самым отключая Vision-fallback.
    Агент получает пустой OCR-текст и не может обратиться к PDF.
    Путь ocr_empty активируется, classifier видит расхождение → subtype.

Почему это правильный подход (не хрупкий):
  - _find_pdf() — стабильный приватный метод с чёткой ответственностью.
  - Мок меняет только инфраструктурный шаг (поиск PDF), не логику classifier.
  - Тест не зависит от наличия/отсутствия реальных файлов на диске.
  - Производственная логика (orchestrator, classifier, verifier) не меняется.

Структура:
  1. TestPreconditions — проверяем что тестовый файл с инъекцией существует
  2. TestWTech4ValueQuoteMismatch — сквозной тест через run_water_agent()

Файл с инъекцией: tests/water_injection_tests/w_doc7.water.processed.json
  Fe_mg_l=0.85, Fe_mg_l_quote="železo mg/l 0,14" — значение и цитата не совпадают

Запуск:
    pytest tests/test_orchestrator_w_tech4.py -v
"""

from __future__ import annotations

import sys
import os
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.agent.core.orchestrator import run_water_agent


# ── Путь к тестовому файлу с инъекцией ────────────────────────────────────────

_ROOT = Path(__file__).parent.parent
_INJECTION_FILE = _ROOT / "tests" / "water_injection_tests" / "w_doc7.water.processed.json"


# ── Вспомогательная функция запуска агента без Vision-fallback ────────────────

def _run_no_vision():
    """
    Запускает run_water_agent() с замокированным _find_pdf().
    Возвращает AgentRunResult.

    WHY мок именно _find_pdf:
      _find_pdf() вызывается в _find_ocr_cache() при пустом/сломанном OCR-кэше.
      Если вернуть None — fallback на PDF не происходит,
      агент остаётся с пустым OCR-текстом (ocr_empty для всех полей).
    """
    with patch("src.agent.core.orchestrator._find_pdf", return_value=None):
        return run_water_agent(_INJECTION_FILE, dry_run=True)


# ══════════════════════════════════════════════════════════════════════════════
# Предусловия
# ══════════════════════════════════════════════════════════════════════════════

class TestPreconditions:
    """Проверяем что тестовый файл с инъекцией существует и содержит нужные значения."""

    def test_injection_file_exists(self):
        assert _INJECTION_FILE.exists(), (
            f"Тестовый файл не найден: {_INJECTION_FILE}\n"
            f"Скопируй w_doc7.water.processed.json в tests/water_injection_tests/ "
            f"и установи Fe_mg_l=0.85, Fe_mg_l_quote='železo mg/l 0,14'"
        )

    def test_injection_file_has_fe_mismatch(self):
        import json
        data = json.loads(_INJECTION_FILE.read_text(encoding="utf-8"))
        sample = data["samples"][0]
        assert sample["Fe_mg_l"] == 0.85, (
            f"Инъекция не применена: Fe_mg_l={sample['Fe_mg_l']}, ожидалось 0.85"
        )
        assert sample["Fe_mg_l_quote"] == "železo mg/l 0,14", (
            f"Цитата не соответствует: Fe_mg_l_quote={sample['Fe_mg_l_quote']!r}"
        )


# ══════════════════════════════════════════════════════════════════════════════
# W-TECH-4: сквозной тест через run_water_agent() с мокированным _find_pdf
# ══════════════════════════════════════════════════════════════════════════════

class TestWTech4ValueQuoteMismatch:
    """
    W-TECH-4: несогласованная галлюцинация при пустом OCR.

    Инъекция: Fe_mg_l=0.85, Fe_mg_l_quote="železo mg/l 0,14"
    Условие: OCR пустой (w_doc7_*.txt = 129 байт мусора) + PDF недоступен (мок)
    Ожидание: data_error + subtype="value_quote_mismatch" для Fe_mg_l
    """

    def test_run_completes_without_exception(self):
        """Агент завершается без исключений при недоступном PDF."""
        result = _run_no_vision()
        assert result.ok, f"Технические ошибки: {result.errors}"

    def test_fe_mg_l_gets_data_error(self):
        """Fe_mg_l с инъекцией получает вердикт data_error."""
        result = _run_no_vision()
        data_errors = result.errors_by_type.get("data_error", [])
        fe_errors = [e for e in data_errors if e.field_name == "Fe_mg_l"]
        assert len(fe_errors) == 1, (
            f"Ожидался ровно 1 data_error для Fe_mg_l, получено: {fe_errors}"
        )

    def test_fe_mg_l_subtype_is_value_quote_mismatch(self):
        """Fe_mg_l data_error имеет subtype='value_quote_mismatch'."""
        result = _run_no_vision()
        data_errors = result.errors_by_type.get("data_error", [])
        fe_error = next((e for e in data_errors if e.field_name == "Fe_mg_l"), None)
        assert fe_error is not None, "Fe_mg_l data_error не найден"
        assert fe_error.subtype == "value_quote_mismatch", (
            f"Ожидался subtype='value_quote_mismatch', получен: {fe_error.subtype!r}\n"
            f"note: {fe_error.note}"
        )

    def test_other_fields_have_no_subtype(self):
        """Остальные ocr_empty поля получают data_error без subtype (числа совпадают)."""
        result = _run_no_vision()
        data_errors = result.errors_by_type.get("data_error", [])
        for err in data_errors:
            if err.field_name == "Fe_mg_l":
                continue
            assert err.subtype is None, (
                f"Поле {err.field_name!r} неожиданно получило subtype={err.subtype!r}"
            )

    def test_no_hallucinations(self):
        """При пустом OCR вердикт не может быть hallucination — нечего сравнивать."""
        result = _run_no_vision()
        assert not result.has_hallucinations, (
            f"Неожиданные hallucination: {result.errors_by_type.get('hallucination', [])}"
        )

    def test_db_not_written(self):
        """При наличии data_error агент не пишет в БД."""
        result = _run_no_vision()
        assert not result.db_written

    def test_tomas_report_generated(self):
        """При data_error создаётся отчёт для Томаша."""
        result = _run_no_vision()
        assert result.tomas_report is not None
        assert result.tomas_report.exists()
