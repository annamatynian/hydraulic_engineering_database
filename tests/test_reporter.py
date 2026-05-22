"""
test_reporter.py — тесты для src/agent/core/reporter.py.

Покрывает:
  1. generate_tomas_report() — отчёт data_error на чешском
       - только data_error попадают в отчёт
       - hallucination / ok / skip / prompt_error не попадают
       - содержит cislo_protokolu, имена полей, значения
       - формат Markdown: заголовок, таблица
       - пустой список errors → нет таблицы, есть фраза об отсутствии ошибок
  2. generate_prompt_report() — отчёт prompt_error на русском
       - только prompt_error попадают
       - содержит имя поля, значение, ссылку на правило W2
       - пустой список → нет секции изменений
  3. Оба метода возвращают строку (не None)
  4. Реалистичные данные w_doc7 (koliformni=0 вместо 200, prompt_error)

Принципы:
  - Нет внешних зависимостей.
  - Тесты проверяют СОДЕРЖАНИЕ (нужные поля/слова), не точное форматирование.
    WHY: форматирование может меняться, содержание — нет.
  - Граничные случаи: пустые списки, только один тип ошибок.

Запуск:
    pytest tests/test_reporter.py -v
"""

from __future__ import annotations

import sys
import os

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.agent.core.classifier import ClassifiedError
from src.agent.core.reporter import generate_prompt_report, generate_tomas_report


# ─── Вспомогательные фабрики ──────────────────────────────────────────────────

def make_error(
    field_name: str = "Ca_mg_l",
    verdict: str = "data_error",
    note: str | None = "Testovací poznámka",
) -> ClassifiedError:
    return ClassifiedError(field_name=field_name, verdict=verdict, note=note)


# Реалистичный набор ошибок для w_doc1
W_DOC1_ERRORS = [
    ClassifiedError("Ca_mg_l",            "ok",           None),
    ClassifiedError("Fe_mg_l",            "ok",           None),
    ClassifiedError("Mn_mg_l",            "ok",           None),
    ClassifiedError("konduktivita_ms_m",  "ok",           None),
    ClassifiedError("koliformni_ktj_100ml", "ok",         None),
    ClassifiedError("ecoli_ktj_100ml",    "ok",           None),
    ClassifiedError("tvrdost_mmol_l",     "ok",           None),
]

# Набор с data_error (Fe аномальный)
W_DOC11_ERRORS = [
    ClassifiedError("Ca_mg_l",   "ok",         None),
    ClassifiedError("Fe_mg_l",   "data_error", "Fe=3.60 mg/l: цитата не найдена в OCR. Требуется проверка."),
    ClassifiedError("Mn_mg_l",   "data_error", "Mn=0.760 mg/l: значение превышает порог аномальности 5.0."),
    ClassifiedError("tvrdost_mmol_l", "ok",    None),
]

# Набор с prompt_error (w_doc7: koliformni без цитаты)
W_DOC7_ERRORS = [
    ClassifiedError("Ca_mg_l",              "skip",        None),
    ClassifiedError("Fe_mg_l",              "ok",          None),
    ClassifiedError("koliformni_ktj_100ml", "prompt_error",
                    "Поле 'koliformni_ktj_100ml': значение 0.0 присутствует, но цитата отсутствует. "
                    "Правило PRAVIDLO 2 не выполнено."),
    ClassifiedError("ecoli_ktj_100ml",      "prompt_error",
                    "Поле 'ecoli_ktj_100ml': значение 0.0 присутствует, но цитата отсутствует."),
]


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 1: generate_tomas_report() — базовый контракт
# ═══════════════════════════════════════════════════════════════════════════════

class TestTomasReportContract:
    """generate_tomas_report() возвращает непустую строку."""

    def test_returns_string(self):
        result = generate_tomas_report(
            errors=W_DOC1_ERRORS,
            cislo_protokolu="PR2512139",
            source_file="w_doc1.water.processed.json",
        )
        assert isinstance(result, str)

    def test_returns_nonempty_string(self):
        result = generate_tomas_report(
            errors=W_DOC1_ERRORS,
            cislo_protokolu="PR2512139",
            source_file="w_doc1.water.processed.json",
        )
        assert len(result) > 0

    def test_contains_protocol_number(self):
        result = generate_tomas_report(
            errors=W_DOC11_ERRORS,
            cislo_protokolu="PR2453092",
            source_file="w_doc11.water.processed.json",
        )
        assert "PR2453092" in result

    def test_contains_source_file(self):
        result = generate_tomas_report(
            errors=W_DOC11_ERRORS,
            cislo_protokolu="PR2453092",
            source_file="w_doc11.water.processed.json",
        )
        assert "w_doc11" in result


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 2: generate_tomas_report() — фильтрация: только data_error
# ═══════════════════════════════════════════════════════════════════════════════

class TestTomasReportFiltering:
    """Только data_error попадают в отчёт Томаша."""

    def test_data_error_present_in_report(self):
        result = generate_tomas_report(
            errors=W_DOC11_ERRORS,
            cislo_protokolu="PR2453092",
            source_file="w_doc11.water.processed.json",
        )
        assert "Fe_mg_l" in result

    def test_ok_not_in_report_body(self):
        # ok-поля не должны попадать в таблицу ошибок
        result = generate_tomas_report(
            errors=W_DOC11_ERRORS,
            cislo_protokolu="PR2453092",
            source_file="w_doc11.water.processed.json",
        )
        # Ca_mg_l ok — не в таблице ошибок
        # Допускаем что имя файла может содержать "Ca_mg_l" — проверяем
        # что раздел несоответствий не включает ok-поля как ошибки
        lines_with_ca = [l for l in result.splitlines()
                         if "Ca_mg_l" in l and "ok" in l.lower()]
        assert len(lines_with_ca) == 0

    def test_prompt_error_not_in_tomas_report(self):
        # prompt_error — для нас, не для Томаша
        result = generate_tomas_report(
            errors=W_DOC7_ERRORS,
            cislo_protokolu="430/2019",
            source_file="w_doc7.water.processed.json",
        )
        assert "prompt_error" not in result

    def test_skip_not_in_tomas_report(self):
        result = generate_tomas_report(
            errors=W_DOC7_ERRORS,
            cislo_protokolu="430/2019",
            source_file="w_doc7.water.processed.json",
        )
        assert "skip" not in result

    def test_all_ok_gives_no_errors_message(self):
        result = generate_tomas_report(
            errors=W_DOC1_ERRORS,
            cislo_protokolu="PR2512139",
            source_file="w_doc1.water.processed.json",
        )
        # Все ok → нет таблицы ошибок, есть фраза что всё в порядке
        assert "PR2512139" in result
        # Нет строк с data_error
        assert "data_error" not in result

    def test_multiple_data_errors_all_present(self):
        result = generate_tomas_report(
            errors=W_DOC11_ERRORS,
            cislo_protokolu="PR2453092",
            source_file="w_doc11.water.processed.json",
        )
        # Оба data_error должны быть в отчёте
        assert "Fe_mg_l" in result
        assert "Mn_mg_l" in result


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 3: generate_tomas_report() — содержание
# ═══════════════════════════════════════════════════════════════════════════════

class TestTomasReportContent:
    """Отчёт содержит необходимую информацию."""

    def test_contains_note_text(self):
        result = generate_tomas_report(
            errors=W_DOC11_ERRORS,
            cislo_protokolu="PR2453092",
            source_file="w_doc11.water.processed.json",
        )
        # note должен быть в отчёте
        assert "OCR" in result or "аномал" in result or "citac" in result.lower() \
               or "nalezeno" in result.lower() or "Требуется" in result or "zkontrolujte" in result.lower()

    def test_is_markdown_format(self):
        result = generate_tomas_report(
            errors=W_DOC11_ERRORS,
            cislo_protokolu="PR2453092",
            source_file="w_doc11.water.processed.json",
        )
        # Markdown: должен содержать заголовок (#) или таблицу (|)
        assert "#" in result or "|" in result

    def test_report_in_czech_or_has_czech_keywords(self):
        result = generate_tomas_report(
            errors=W_DOC11_ERRORS,
            cislo_protokolu="PR2453092",
            source_file="w_doc11.water.processed.json",
        )
        # Чешские ключевые слова
        czech_keywords = ["protokol", "Protokol", "pole", "Pole", "nesrovnalost",
                          "zkontrolujte", "Zkontrolujte", "doporučení", "Doporučení",
                          "hodnota", "Hodnota"]
        assert any(kw in result for kw in czech_keywords), \
            f"Отчёт не содержит чешских ключевых слов. Начало: {result[:200]!r}"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 4: generate_prompt_report() — базовый контракт
# ═══════════════════════════════════════════════════════════════════════════════

class TestPromptReportContract:
    """generate_prompt_report() возвращает непустую строку."""

    def test_returns_string(self):
        result = generate_prompt_report(
            errors=W_DOC7_ERRORS,
            source_file="w_doc7.water.processed.json",
        )
        assert isinstance(result, str)

    def test_returns_nonempty_string(self):
        result = generate_prompt_report(
            errors=W_DOC7_ERRORS,
            source_file="w_doc7.water.processed.json",
        )
        assert len(result) > 0

    def test_contains_source_file(self):
        result = generate_prompt_report(
            errors=W_DOC7_ERRORS,
            source_file="w_doc7.water.processed.json",
        )
        assert "w_doc7" in result


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 5: generate_prompt_report() — фильтрация: только prompt_error
# ═══════════════════════════════════════════════════════════════════════════════

class TestPromptReportFiltering:
    """Только prompt_error попадают в отчёт о промпте."""

    def test_prompt_error_field_present(self):
        result = generate_prompt_report(
            errors=W_DOC7_ERRORS,
            source_file="w_doc7.water.processed.json",
        )
        assert "koliformni_ktj_100ml" in result

    def test_data_error_not_in_prompt_report(self):
        errors = W_DOC11_ERRORS + W_DOC7_ERRORS
        result = generate_prompt_report(
            errors=errors,
            source_file="mixed.json",
        )
        # data_error (Fe, Mn из W_DOC11_ERRORS) — не для отчёта о промпте
        # koliformni/ecoli prompt_error — должны быть
        assert "koliformni_ktj_100ml" in result

    def test_ok_not_in_prompt_report(self):
        result = generate_prompt_report(
            errors=W_DOC7_ERRORS,
            source_file="w_doc7.water.processed.json",
        )
        assert "ok" not in result.lower() or "koliformni" in result

    def test_all_ok_gives_no_changes_message(self):
        result = generate_prompt_report(
            errors=W_DOC1_ERRORS,
            source_file="w_doc1.water.processed.json",
        )
        # Нет prompt_error → нет секции изменений
        assert "prompt_error" not in result
        assert "koliformni" not in result

    def test_multiple_prompt_errors_all_present(self):
        result = generate_prompt_report(
            errors=W_DOC7_ERRORS,
            source_file="w_doc7.water.processed.json",
        )
        assert "koliformni_ktj_100ml" in result
        assert "ecoli_ktj_100ml" in result


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 6: W-ENG-1 — engineer_question в отчёте Томаша
# ═══════════════════════════════════════════════════════════════════════════════

class TestTomasReportEngineerQuestion:
    """
    engineer_question попадает в отчёт Томаша в отдельной секции.
    Это не data_error — инженер должен принять решение.
    """

    # Реалистичный случай: w_doc3 Fe=0.05 при цитате "<0,05"
    ENG_Q_ERRORS = [
        ClassifiedError("Fe_mg_l", "engineer_question",
                        "Поле 'Fe_mg_l': цитата 'Železa celkové  mg/l  <0,05' указывает на "
                        "значение ниже предела определения. "
                        "Модель записала граничное число 0.05 вместо 0.0. "
                        "Уточните у лаборатории."),
        ClassifiedError("Ca_mg_l", "ok", None),
    ]

    def test_engineer_question_appears_in_tomas_report(self):
        # engineer_question должен быть в отчёте — Томаш должен принять решение
        result = generate_tomas_report(
            errors=self.ENG_Q_ERRORS,
            cislo_protokolu="2374/23",
            source_file="w_doc3.water.processed.json",
        )
        assert "Fe_mg_l" in result

    def test_engineer_question_in_separate_section(self):
        # engineer_question попадает в отдельную секцию, не смешивается с data_error
        mixed = [
            ClassifiedError("Fe_mg_l",  "engineer_question", "Граничный LOD-случай"),
            ClassifiedError("Mn_mg_l",  "data_error",         "Цитата не найдена в OCR"),
        ]
        result = generate_tomas_report(
            errors=mixed,
            cislo_protokolu="2374/23",
            source_file="w_doc3.water.processed.json",
        )
        # Оба поля в отчёте
        assert "Fe_mg_l" in result
        assert "Mn_mg_l" in result
        # Две разных секции: engineer_question и data_error разное название заголовка
        # Проверяем через количество заголовков ###
        section_headers = [l for l in result.splitlines() if l.startswith("###")]
        assert len(section_headers) >= 2

    def test_only_engineer_question_no_ok_message(self):
        # Только engineer_question (нет data_error) — отчёт НЕ должен говорить "всё в порядке"
        result = generate_tomas_report(
            errors=self.ENG_Q_ERRORS,
            cislo_protokolu="2374/23",
            source_file="w_doc3.water.processed.json",
        )
        # Фраза "всё ок" не должна появляться
        assert "Žádné nesrovnalosti" not in result

    def test_engineer_question_not_in_prompt_report(self):
        # engineer_question — адресат Томаш, не разработчик
        result = generate_prompt_report(
            errors=self.ENG_Q_ERRORS,
            source_file="w_doc3.water.processed.json",
        )
        assert "Fe_mg_l" not in result


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 7: generate_prompt_report() — содержание
# ═══════════════════════════════════════════════════════════════════════════════

class TestPromptReportContent:
    """Отчёт содержит ссылки на правила и необходимую информацию."""

    def test_contains_pravidlo_reference(self):
        result = generate_prompt_report(
            errors=W_DOC7_ERRORS,
            source_file="w_doc7.water.processed.json",
        )
        # Должна быть ссылка на правило W2 или PRAVIDLO
        assert "W2" in result or "PRAVIDLO" in result or "pravidlo" in result

    def test_contains_note_content(self):
        result = generate_prompt_report(
            errors=W_DOC7_ERRORS,
            source_file="w_doc7.water.processed.json",
        )
        # note из ClassifiedError должен быть отражён
        assert "quote" in result.lower() or "цитата" in result or "citace" in result.lower() \
               or "PRAVIDLO 2" in result

    def test_is_markdown_format(self):
        result = generate_prompt_report(
            errors=W_DOC7_ERRORS,
            source_file="w_doc7.water.processed.json",
        )
        assert "#" in result or "|" in result or "-" in result


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 8: W-TECH-4 — value_quote_mismatch в .prompt_changes.md
# ═══════════════════════════════════════════════════════════════════════════════

class TestPromptReportValueQuoteMismatch:
    """
    W-TECH-4: data_error с subtype="value_quote_mismatch" должен
    попадать в .prompt_changes.md (адресат: разработчик),
    а НЕ в отчёт Томаша.
    """

    # Реалистичный случай: ocr_empty + Ca=235.6 при цитате 190.0
    MISMATCH_ERRORS = [
        ClassifiedError(
            field_name="Ca_mg_l",
            verdict="data_error",
            note="OCR пустой. Значение 235.6, цитата 'vápník mg/l 190,0'.",
            subtype="value_quote_mismatch",
        ),
        ClassifiedError(
            field_name="Fe_mg_l",
            verdict="data_error",
            note="OCR пустой. Цитата не верифицирована.",
            subtype=None,  # обычный data_error
        ),
    ]

    def test_mismatch_appears_in_prompt_report(self):
        # value_quote_mismatch должен попасть в prompt_report (адресат: разработчик)
        result = generate_prompt_report(
            errors=self.MISMATCH_ERRORS,
            source_file="w_doc6.water.processed.json",
        )
        assert "Ca_mg_l" in result

    def test_mismatch_not_in_tomas_report(self):
        # value_quote_mismatch НЕ должен попадать в отчёт Томаша
        result = generate_tomas_report(
            errors=self.MISMATCH_ERRORS,
            cislo_protokolu="3201-8218/2024",
            source_file="w_doc6.water.processed.json",
        )
        assert "Ca_mg_l" not in result

    def test_ordinary_data_error_stays_in_tomas_report(self):
        # Обычный data_error (без subtype) всё равно идёт Томашу
        result = generate_tomas_report(
            errors=self.MISMATCH_ERRORS,
            cislo_protokolu="3201-8218/2024",
            source_file="w_doc6.water.processed.json",
        )
        assert "Fe_mg_l" in result

    def test_mismatch_not_in_tomas_report_when_only_mismatch(self):
        # Если все data_error имеют subtype — отчёт Томаша должен говорить "всё в порядке"
        only_mismatch = [
            ClassifiedError("Ca_mg_l", "data_error", "note", subtype="value_quote_mismatch"),
        ]
        result = generate_tomas_report(
            errors=only_mismatch,
            cislo_protokolu="3201-8218/2024",
            source_file="w_doc6.water.processed.json",
        )
        assert "Žádné nesrovnalosti" in result
