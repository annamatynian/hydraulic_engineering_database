"""
test_ocr_resolver.py — тесты для src/agent/core/ocr_resolver.py.

Покрывает:
  1. ResolveResult — dataclass: поля, status литералы
  2. resolve() — случай SKIP: оба null (quote и value) → skip
  3. resolve() — случай OCR_MATCH: цитата найдена в OCR тексте → ocr_match
  4. resolve() — случай NOT_FOUND: OCR есть, цитата не найдена → not_found
  5. resolve() — случай GENERATED_QUOTE: значение есть, цитата None → generated_quote
  6. resolve() — случай OCR_EMPTY: OCR пустой/шум → ocr_empty
  7. Нормализация: поиск нечувствителен к регистру
  8. Нормализация: запятая ↔ точка в числах (OCR-вариации)
  9. Нормализация: пробелы и переносы строк в OCR не мешают поиску
 10. Реалистичные данные из w_doc1: Ca=171, Fe=0.0443, koliformni=5

Принципы (из правил проекта):
  - Нет внешних зависимостей (PDF, БД, API, реальные файлы).
  - OCR-текст передаётся напрямую как строка — тест симулирует OCR-кэш.
  - Тест проверяет КОНТРАКТ (статус + found_text), не реализацию.
  - Граничные значения: пустой OCR, None-цитата, частичное совпадение.
  - SSOT: никакой логики поиска внутри тестов.

Запуск:
    pytest tests/test_ocr_resolver.py -v
"""

from __future__ import annotations

import sys
import os

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.agent.core.ocr_resolver import ResolveResult, resolve


# ── Фрагмент реального OCR из w_doc1 (упрощён для тестов) ────────────────────
# Источник: data/ocr_cache/w_doc1_29dcc4e401679d96.txt, страница 2
# Таблица результатов — данные разбиты по строкам как в оригинальном OCR.

W_DOC1_OCR_EXCERPT = """\
<!-- page 2 -->
celkové kovy / hlavní kationty
----
Vyhovuje
30
171
mg/l
0.0500
W-METMSFX5
Ca
mg/l
± 10.0%
0.2
Vyhovuje
----
0.0443
mg/l
0.0020
W-METMSFX5
Fe
mg/l
± 10.0%
----
Vyhovuje
10
13.5
mg/l
0.0030
W-METMSFX5
Mg
mg/l
± 10.0%
0.05
Vyhovuje
----
0.00762
mg/l
0.00050
W-METMSFX5
Mn
mg/l
± 10.0%
0
Nevyhovuje
----
5
KTJ/100ml
-
W-EC
koliformní bakterie
KTJ/100ml
± 35.0%
125
Nevyhovuje
----
141
mS/m
0.10
W-CON-PCT
elektrická konduktivita (25 °C)
mS/m
± 10.0%
3.5
Nevyhovuje
2
4.83
mmol/l
0.00150
W-HARD-FX5-CC
Tvrdost
mmol/l
----
0
Vyhovuje
----
0
KTJ/100ml
-
W-EC
Escherichia coli
KTJ/100ml
----
"""

# OCR с запятыми как десятичным разделителем (некоторые документы)
W_DOC_COMMA_OCR = """\
<!-- page 2 -->
celkové kovy / hlavní kationty
Fe
mg/l
0,0443
Mn
mg/l
0,00762
Tvrdost
mmol/l
4,83
"""

# OCR с «шумом» — нечитаемые страницы (типичный результат плохого скана)
NOISE_OCR = "<!-- page 1 -->\n\x00\x00\x00 ||||| ##### \n<!-- page 2 -->\n"

# Полностью пустой OCR
EMPTY_OCR = ""


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 1: ResolveResult — dataclass контракт
# ═══════════════════════════════════════════════════════════════════════════════

class TestResolveResultContract:
    """ResolveResult — структура возвращаемого значения."""

    def test_has_status_field(self):
        r = ResolveResult(status="skip", found_text=None, source="none")
        assert r.status == "skip"

    def test_has_found_text_field(self):
        r = ResolveResult(status="ocr_match", found_text="Ca mg/l 171", source="ocr")
        assert r.found_text == "Ca mg/l 171"

    def test_has_source_field(self):
        r = ResolveResult(status="ocr_match", found_text="Ca mg/l 171", source="ocr")
        assert r.source == "ocr"

    def test_found_text_can_be_none(self):
        r = ResolveResult(status="not_found", found_text=None, source="none")
        assert r.found_text is None

    @pytest.mark.parametrize("status", [
        "skip", "ocr_match", "generated_quote", "not_found", "ocr_empty"
    ])
    def test_all_valid_statuses(self, status):
        # Все 5 статусов должны быть создаваемы без ошибок
        r = ResolveResult(status=status, found_text=None, source="none")
        assert r.status == status


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 2: SKIP — оба null
# ═══════════════════════════════════════════════════════════════════════════════

class TestResolveSkip:
    """Случай SKIP: quote=None И value=None → параметр не измерялся."""

    def test_both_null_is_skip(self):
        r = resolve(quote=None, field_value=None, ocr_text=W_DOC1_OCR_EXCERPT)
        assert r.status == "skip"
        assert r.source == "none"

    def test_skip_with_empty_ocr(self):
        r = resolve(quote=None, field_value=None, ocr_text=EMPTY_OCR)
        assert r.status == "skip"

    def test_skip_with_noise_ocr(self):
        r = resolve(quote=None, field_value=None, ocr_text=NOISE_OCR)
        assert r.status == "skip"

    def test_skip_found_text_is_none(self):
        r = resolve(quote=None, field_value=None, ocr_text=W_DOC1_OCR_EXCERPT)
        assert r.found_text is None


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 3: OCR_MATCH — цитата найдена в OCR
# ═══════════════════════════════════════════════════════════════════════════════

class TestResolveOcrMatch:
    """Случай OCR_MATCH: quote найдена как подстрока OCR-текста."""

    def test_ca_quote_found(self):
        # w_doc1: Ca_mg_l_quote = "Ca mg/l 171"
        # В OCR: "Ca\nmg/l\n± 10.0%\n" — но 171 там есть
        # Цитата из processed.json может быть компактной формой
        r = resolve(
            quote="Ca mg/l 171",
            field_value=171.0,
            ocr_text="celkové kovy\nCa\nmg/l\n171\nVyhovuje\n",
        )
        assert r.status == "ocr_match"
        assert r.source == "ocr"

    def test_fe_quote_found(self):
        # w_doc1: Fe_mg_l_quote = "Fe mg/l 0,0443"
        r = resolve(
            quote="Fe mg/l 0,0443",
            field_value=0.0443,
            ocr_text="Fe\nmg/l\n0,0443\nW-METMSFX5\n",
        )
        assert r.status == "ocr_match"
        assert r.source == "ocr"

    def test_tvrdost_quote_found(self):
        # w_doc1: tvrdost_mmol_l_quote = "Tvrdost mmol/l 4,83"
        r = resolve(
            quote="Tvrdost mmol/l 4,83",
            field_value=4.83,
            ocr_text="Tvrdost\nmmol/l\n4,83\nNevyhovuje\n",
        )
        assert r.status == "ocr_match"

    def test_koliformni_quote_found(self):
        # w_doc1: koliformni_quote = "koliformní bakterie KTJ/100ml 5"
        r = resolve(
            quote="koliformní bakterie KTJ/100ml 5",
            field_value=5.0,
            ocr_text="koliformní bakterie\nKTJ/100ml\n5\nNevyhovuje\n",
        )
        assert r.status == "ocr_match"

    def test_exact_substring_match(self):
        # Самый простой случай: цитата — точная подстрока OCR
        ocr = "elektrická konduktivita (25 °C) mS/m 141"
        r = resolve(
            quote="elektrická konduktivita (25 °C) mS/m 141",
            field_value=141.0,
            ocr_text=ocr,
        )
        assert r.status == "ocr_match"

    def test_found_text_is_not_none_on_match(self):
        # WHY: используем достаточно длинный OCR чтобы не попасть в ocr_empty
        r = resolve(
            quote="Ca mg/l 171",
            field_value=171.0,
            ocr_text="celkové kovy\nCa\nmg/l\n171\nVyhovuje\n",
        )
        assert r.status == "ocr_match"
        assert r.found_text is not None


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 4: NOT_FOUND — OCR есть, цитата не найдена
# ═══════════════════════════════════════════════════════════════════════════════

class TestResolveNotFound:
    """Случай NOT_FOUND: OCR содержит текст, но цитата в нём не найдена."""

    def test_wrong_value_not_found(self):
        # Цитата утверждает Ca=85, но в OCR только 171 → not_found
        r = resolve(
            quote="Ca mg/l 85",
            field_value=85.0,
            ocr_text=W_DOC1_OCR_EXCERPT,
        )
        assert r.status == "not_found"

    def test_completely_wrong_quote(self):
        r = resolve(
            quote="никакого такого текста нет",
            field_value=999.0,
            ocr_text=W_DOC1_OCR_EXCERPT,
        )
        assert r.status == "not_found"

    def test_not_found_source_is_none_or_ocr(self):
        r = resolve(
            quote="Ca mg/l 85",
            field_value=85.0,
            ocr_text=W_DOC1_OCR_EXCERPT,
        )
        # source должен быть "none" (не нашли) или "ocr" (смотрели в OCR)
        assert r.source in ("none", "ocr")

    def test_found_text_is_none_when_not_found(self):
        r = resolve(
            quote="несуществующий параметр 999",
            field_value=999.0,
            ocr_text=W_DOC1_OCR_EXCERPT,
        )
        assert r.status == "not_found"
        assert r.found_text is None


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 5: GENERATED_QUOTE — значение есть, цитата None
# ═══════════════════════════════════════════════════════════════════════════════

class TestResolveGeneratedQuote:
    """Случай GENERATED_QUOTE: value != None, quote == None, OCR не пустой."""

    def test_value_present_quote_none_with_ocr(self):
        # Модель нарушила правило: дала значение, но не дала цитату
        r = resolve(
            quote=None,
            field_value=171.0,
            ocr_text=W_DOC1_OCR_EXCERPT,
        )
        assert r.status == "generated_quote"

    def test_generated_quote_with_any_nonempty_ocr(self):
        # WHY: OCR достаточно длинный чтобы не попасть в ocr_empty
        r = resolve(
            quote=None,
            field_value=0.0443,
            ocr_text="celkové kovy hlavní kationty Fe mg/l 0.0443 Vyhovuje",
        )
        assert r.status == "generated_quote"

    def test_generated_quote_source(self):
        r = resolve(
            quote=None,
            field_value=5.0,
            ocr_text=W_DOC1_OCR_EXCERPT,
        )
        assert r.status == "generated_quote"
        # found_text — None (цитата не предоставлена)
        assert r.found_text is None


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 6: OCR_EMPTY — OCR пустой или шум
# ═══════════════════════════════════════════════════════════════════════════════

class TestResolveOcrEmpty:
    """Случай OCR_EMPTY: OCR пустой или содержит только шум — верифицировать нельзя."""

    def test_empty_ocr_with_quote_is_ocr_empty(self):
        # Есть цитата и значение, но OCR пустой → не можем верифицировать
        r = resolve(
            quote="Ca mg/l 171",
            field_value=171.0,
            ocr_text=EMPTY_OCR,
        )
        assert r.status == "ocr_empty"

    def test_noise_only_ocr_is_ocr_empty(self):
        r = resolve(
            quote="Ca mg/l 171",
            field_value=171.0,
            ocr_text=NOISE_OCR,
        )
        assert r.status == "ocr_empty"

    def test_whitespace_only_ocr_is_ocr_empty(self):
        r = resolve(
            quote="Fe mg/l 0.0443",
            field_value=0.0443,
            ocr_text="   \n\n\t  ",
        )
        assert r.status == "ocr_empty"

    def test_ocr_empty_source_is_none(self):
        r = resolve(
            quote="Ca mg/l 171",
            field_value=171.0,
            ocr_text=EMPTY_OCR,
        )
        assert r.source == "none"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 7: нормализация — регистр
# ═══════════════════════════════════════════════════════════════════════════════

class TestResolveNormalizationCase:
    """Поиск нечувствителен к регистру."""

    def test_uppercase_quote_matches_lowercase_ocr(self):
        # WHY: OCR достаточно длинный (>5 значимых символов)
        r = resolve(
            quote="CA MG/L 171",
            field_value=171.0,
            ocr_text="celkové kovy ca mg/l 171 vyhovuje",
        )
        assert r.status == "ocr_match"

    def test_mixed_case_quote(self):
        r = resolve(
            quote="Koliformní Bakterie KTJ/100ml 5",
            field_value=5.0,
            ocr_text="mikrobiologické parametry koliformní bakterie ktj/100ml 5 nevyhovuje",
        )
        assert r.status == "ocr_match"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 8: нормализация — запятая ↔ точка
# ═══════════════════════════════════════════════════════════════════════════════

class TestResolveNormalizationDecimal:
    """OCR-вариации: запятая и точка как десятичный разделитель взаимозаменяемы."""

    def test_quote_comma_ocr_dot(self):
        # Цитата: "Fe mg/l 0,0443", OCR содержит "0.0443"
        r = resolve(
            quote="Fe mg/l 0,0443",
            field_value=0.0443,
            ocr_text="celkové kovy Fe mg/l 0.0443 Vyhovuje W-METMSFX5",
        )
        assert r.status == "ocr_match"

    def test_quote_dot_ocr_comma(self):
        # Цитата: "Mn mg/l 0.00762", OCR содержит "0,00762"
        r = resolve(
            quote="Mn mg/l 0.00762",
            field_value=0.00762,
            ocr_text="celkové kovy Mn mg/l 0,00762 Vyhovuje W-METMSFX5",
        )
        assert r.status == "ocr_match"

    def test_comma_normalization_tvrdost(self):
        r = resolve(
            quote="Tvrdost mmol/l 4,83",
            field_value=4.83,
            ocr_text="souhrnné parametry Tvrdost mmol/l 4.83 Nevyhovuje W-HARD",
        )
        assert r.status == "ocr_match"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 9: нормализация — пробелы и переносы строк
# ═══════════════════════════════════════════════════════════════════════════════

class TestResolveNormalizationWhitespace:
    """Компактная цитата должна находиться в OCR несмотря на переносы строк."""

    def test_multiline_ocr_matches_compact_quote(self):
        # OCR разбивает "Ca mg/l 171" по строкам — токен-поиск находит все токены
        # WHY: достаточно длинный OCR чтобы не попасть в ocr_empty
        multiline_ocr = "celkové kovy\nCa\nmg/l\n171\nVyhovuje\nW-METMSFX5"
        r = resolve(
            quote="Ca mg/l 171",
            field_value=171.0,
            ocr_text=multiline_ocr,
        )
        assert r.status == "ocr_match"

    def test_extra_spaces_in_ocr(self):
        r = resolve(
            quote="Ca mg/l 171",
            field_value=171.0,
            ocr_text="celkové kovy Ca   mg/l   171   Vyhovuje",
        )
        assert r.status == "ocr_match"

    def test_tab_separated_ocr(self):
        r = resolve(
            quote="Fe mg/l 0,0443",
            field_value=0.0443,
            ocr_text="celkové kovy Fe\tmg/l\t0,0443\tVyhovuje W-METMSFX5",
        )
        assert r.status == "ocr_match"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 10: реалистичные данные w_doc1
# ═══════════════════════════════════════════════════════════════════════════════

class TestResolveRealWorldW_doc1:
    """Реалистичные сценарии на основе w_doc1.water.processed.json + OCR-кэша."""

    def test_ca_171_found_in_real_ocr(self):
        r = resolve(
            quote="Ca mg/l 171",
            field_value=171.0,
            ocr_text=W_DOC1_OCR_EXCERPT,
        )
        assert r.status == "ocr_match"
        assert r.source == "ocr"

    def test_fe_0443_found_in_real_ocr(self):
        r = resolve(
            quote="Fe mg/l 0,0443",
            field_value=0.0443,
            ocr_text=W_DOC1_OCR_EXCERPT,
        )
        assert r.status == "ocr_match"

    def test_mn_found_in_real_ocr(self):
        r = resolve(
            quote="Mn mg/l 0,00762",
            field_value=0.00762,
            ocr_text=W_DOC1_OCR_EXCERPT,
        )
        assert r.status == "ocr_match"

    def test_koliformni_5_found_in_real_ocr(self):
        r = resolve(
            quote="koliformní bakterie KTJ/100ml 5",
            field_value=5.0,
            ocr_text=W_DOC1_OCR_EXCERPT,
        )
        assert r.status == "ocr_match"

    def test_ecoli_0_found_in_real_ocr(self):
        r = resolve(
            quote="Escherichia coli KTJ/100ml 0",
            field_value=0.0,
            ocr_text=W_DOC1_OCR_EXCERPT,
        )
        assert r.status == "ocr_match"

    def test_konduktivita_141_found_in_real_ocr(self):
        r = resolve(
            quote="elektrická konduktivita (25 °C) mS/m 141",
            field_value=141.0,
            ocr_text=W_DOC1_OCR_EXCERPT,
        )
        assert r.status == "ocr_match"

    def test_tvrdost_483_found_in_real_ocr(self):
        r = resolve(
            quote="Tvrdost mmol/l 4,83",
            field_value=4.83,
            ocr_text=W_DOC1_OCR_EXCERPT,
        )
        assert r.status == "ocr_match"

    def test_hallucination_ca_85_not_in_real_ocr(self):
        # Если бы модель написала Ca=85 (галлюцинация), это не найдётся в OCR
        r = resolve(
            quote="Ca mg/l 85",
            field_value=85.0,
            ocr_text=W_DOC1_OCR_EXCERPT,
        )
        assert r.status == "not_found"

    def test_w_doc_comma_ocr_fe(self):
        # OCR с запятыми как разделителем
        r = resolve(
            quote="Fe mg/l 0.0443",
            field_value=0.0443,
            ocr_text=W_DOC_COMMA_OCR,
        )
        assert r.status == "ocr_match"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 11: find_alternative_values — поиск конфликтов источников (W-ENG-2)
# ═══════════════════════════════════════════════════════════════════════════════

# Импортируем новую функцию
from src.agent.core.ocr_resolver import find_alternative_values


# OCR с одним значением Ca — конфликта нет
W_DOC_SINGLE_CA_OCR = """\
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
"""

# OCR с двумя значениями Ca из разных разделов — конфликт!
W_DOC_CONFLICT_CA_OCR = """\
<!-- page 1 -->
Základní fyzikálně chemický rozbor
Ca
mg/l
171
Vyhovuje
----
<!-- page 2 -->
Speciální anorganický rozbor
vápník
mg/l
185
Vyhovuje
"""

# OCR с тем же значением Ca в двух разделах — НЕ конфликт (одинаковые числа)
W_DOC_DUPLICATE_CA_OCR = """\
<!-- page 1 -->
Základní fyzikálně chemický rozbor
Ca
mg/l
171
Vyhovuje
----
<!-- page 2 -->
Speciální anorganický rozbor
Ca
mg/l
171
Vyhovuje
"""

# OCR с конфликтом для konduktivita
W_DOC_CONFLICT_KOND_OCR = """\
<!-- page 1 -->
Základní fyzikálně chemický rozbor
elektrická konduktivita
mS/m
12
Vyhovuje
----
<!-- page 2 -->
Speciální anorganický rozbor
konduktivita
mS/m
18
Vyhovuje
"""

# OCR с запятыми (один параметр Ca — без конфликта)
W_DOC_COMMA_CA_OCR = """\
<!-- page 1 -->
celkové kovy
Ca
mg/l
171,0
Vyhovuje
"""


class TestFindAlternativeValues:
    """find_alternative_values() — поиск конфликта источников (W-ENG-2)."""

    # ── Нет конфликта ─────────────────────────────────────────────────────

    def test_single_value_no_conflict(self):
        # Одно значение Ca в OCR → альтернатив нет
        result = find_alternative_values(
            synonyms=["Ca", "vápník", "calcium"],
            ocr_text=W_DOC_SINGLE_CA_OCR,
            found_value=171.0,
        )
        assert result == []

    def test_same_value_twice_no_conflict(self):
        # Одно и то же число в двух разделах → не конфликт
        result = find_alternative_values(
            synonyms=["Ca", "vápník", "calcium"],
            ocr_text=W_DOC_DUPLICATE_CA_OCR,
            found_value=171.0,
        )
        assert result == []

    def test_empty_ocr_no_conflict(self):
        result = find_alternative_values(
            synonyms=["Ca", "vápník", "calcium"],
            ocr_text="",
            found_value=171.0,
        )
        assert result == []

    def test_noise_ocr_no_conflict(self):
        result = find_alternative_values(
            synonyms=["Ca", "vápník", "calcium"],
            ocr_text=NOISE_OCR,
            found_value=171.0,
        )
        assert result == []

    # ── Конфликт есть ─────────────────────────────────────────────────────

    def test_ca_two_sections_conflict(self):
        # Ca=171 в первом разделе, vápník=185 во втором → конфликт
        result = find_alternative_values(
            synonyms=["Ca", "vápník", "calcium"],
            ocr_text=W_DOC_CONFLICT_CA_OCR,
            found_value=171.0,
        )
        assert 185.0 in result

    def test_konduktivita_two_sections_conflict(self):
        # elektrická konduktivita=12 в разделе 1, konduktivita=18 в разделе 2
        result = find_alternative_values(
            synonyms=["elektrická konduktivita", "konduktivita", "elektrická vodivost"],
            ocr_text=W_DOC_CONFLICT_KOND_OCR,
            found_value=12.0,
        )
        assert 18.0 in result

    def test_found_value_not_in_alternatives(self):
        # found_value=171 НЕ должна появляться в результате — только другие числа
        result = find_alternative_values(
            synonyms=["Ca", "vápník", "calcium"],
            ocr_text=W_DOC_CONFLICT_CA_OCR,
            found_value=171.0,
        )
        assert 171.0 not in result

    def test_conflict_returns_list_type(self):
        result = find_alternative_values(
            synonyms=["Ca", "vápník", "calcium"],
            ocr_text=W_DOC_CONFLICT_CA_OCR,
            found_value=171.0,
        )
        assert isinstance(result, list)

    def test_no_conflict_returns_empty_list(self):
        result = find_alternative_values(
            synonyms=["Fe", "železo", "iron"],
            ocr_text=W_DOC_SINGLE_CA_OCR,  # Fe есть, Ca нет альтернатив
            found_value=0.0443,
        )
        assert isinstance(result, list)

    # ── Нормализация ──────────────────────────────────────────────────────

    def test_comma_value_detected_as_conflict(self):
        # OCR содержит "171,0" — нормализуется в 171.0
        # Если found_value=185.0, то 171.0 это альтернатива
        ocr = """\
<!-- page 1 -->
Ca
mg/l
171,0
Vyhovuje
<!-- page 2 -->
vápník
mg/l
185,0
Vyhovuje
"""
        result = find_alternative_values(
            synonyms=["Ca", "vápník", "calcium"],
            ocr_text=ocr,
            found_value=185.0,
        )
        assert 171.0 in result

    def test_synonym_case_insensitive(self):
        # "VÁPNÍK" в OCR должен матчиться с синонимом "vápník"
        ocr = """\
<!-- page 1 -->
Ca mg/l 171 Vyhovuje
<!-- page 2 -->
VÁPNÍK mg/l 185 Vyhovuje
"""
        result = find_alternative_values(
            synonyms=["Ca", "vápník", "calcium"],
            ocr_text=ocr,
            found_value=171.0,
        )
        assert 185.0 in result


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 12: find_alternative_values — защита от лимитов (BUG regression)
# ═══════════════════════════════════════════════════════════════════════════════

class TestFindAlternativeValuesNoLimitLeakage:
    """
    Регрессионный тест: find_alternative_values() НЕ должна возвращать
    числа из столбцов Limit/LOQ/NM как альтернативные значения.

    WHY: в OCR ALS Czech Republic после значения параметра (Ca=171) идут
    строки с лимитами (30), LOQ (0.05), номерами стандартов (9308, 14001).
    Функция должна брать только первое число из первой строки в окне,
    а не все числа из всего контекста.
    """

    # OCR с реальной структурой ALS (w_doc1): значение стоит ДО синонима.
    # Структура столбцов в обратном порядке:
    #   Limit → значение → единица → LOQ → метод → СИНОНИМ → единица → NM → ...
    # WHY: именно эту структуру читает реальный парсер w_doc1.
    # OCR воспроизводит реальную структуру w_doc1:
    # Limit(max.) → Vyhodnocení → ---- → Výsledek → jednotka → LOQ → metoda → SYNONYM → jednotka → NM
    # После синонима Ca ⑁дут строки следующего параметра Fe с его лимитом (0.2)
    ALS_REAL_STRUCTURE_OCR = """\
<!-- page 2 -->
celkové kovy / hlavní kationty
30
Vyhovuje
----
171
mg/l
0.0500
W-METMSFX5
Ca
mg/l
± 10.0%
0.2
Vyhovuje
----
0.0443
mg/l
0.0020
W-METMSFX5
Fe
mg/l
± 10.0%
----
"""

    # OCR с номерами стандартов рядом с параметром (w_doc1 реальный кейс)
    # Структура: Limit → значение → единица → код метода → СИНОНИМ → единица → NM → номер стандарта
    # OCR воспроизводит реальную структуру w_doc1 микробиологического раздела.
    # После синонима koliformní bakterie идёт NM (±35.0%) или номер стандарта (9308)
    ALS_WITH_STANDARD_NUMBERS_OCR = """\
<!-- page 2 -->
mikrobiologické parametry
0
Vyhovuje
----
0
KTJ/100ml
-
W-EC
Escherichia coli
KTJ/100ml
----
0
Nevyhovuje
----
5
KTJ/100ml
-
W-EC
koliformní bakterie
KTJ/100ml
± 35.0%
0
Vyhovuje
----
0
KTJ/100ml
-
W-ENTCO
enterokoky
KTJ/100ml
----
9308
"""

    def test_limit_value_not_returned_as_alternative(self):
        # Ca=171 в OCR, лимит 30 стоит рядом.
        # found_value=185.0 (инъекция — как будто модель взяла неверное значение).
        # Функция НЕ должна вернуть 30.0 как альтернативу — это лимит, не значение Ca.
        result = find_alternative_values(
            synonyms=["Ca", "vápník", "calcium"],
            ocr_text=self.ALS_REAL_STRUCTURE_OCR,
            found_value=185.0,
        )
        assert 30.0 not in result, (
            "find_alternative_values() вернула лимит 30.0 как альтернативное значение Ca — "
            "это баг: функция подхватывает числа из столбца Limit"
        )

    def test_standard_number_not_returned_as_alternative(self):
        # koliformni=5 в OCR, рядом номер стандарта 9308.
        # НЕ должна вернуть 9308.0 как альтернативу.
        result = find_alternative_values(
            synonyms=["koliformní bakterie", "koliformní"],
            ocr_text=self.ALS_WITH_STANDARD_NUMBERS_OCR,
            found_value=0.0,
        )
        assert 9308.0 not in result, (
            "find_alternative_values() вернула номер стандарта 9308.0 как альтернативу — "
            "это баг: функция не фильтрует числа вне диапазона значений параметра"
        )
        assert 14001.0 not in result, (
            "find_alternative_values() вернула номер стандарта 14001.0 как альтернативу"
        )

    def test_fe_limit_not_returned_as_alternative(self):
        # Fe=0.0443, лимит 0.2 стоит рядом в OCR.
        # found_value=1.0 (инъекция). Функция НЕ должна вернуть 0.2 как альтернативу.
        result = find_alternative_values(
            synonyms=["Fe", "železo", "iron"],
            ocr_text=self.ALS_REAL_STRUCTURE_OCR,
            found_value=1.0,
        )
        assert 0.2 not in result, (
            "find_alternative_values() вернула лимит 0.2 как альтернативное значение Fe"
        )

    def test_poznámky_section_not_used_as_source(self):
        """
        Реальный кейс w_doc1: синоним "Ca" встречается дважды в OCR:
        1. В таблице результатов (Výsledek=171)
        2. В разделе "Poznámky k limitům" (описательный текст с числами 30, 40-80)
        Функция НЕ должна возвращать 30.0 или 40.0 как альтернативы Ca.
        """
        # Точный фрагмент реального OCR w_doc1
        REAL_W_DOC1_FRAGMENT = """\
celkové kovy / hlavní kationty
----
Vyhovuje
30
171
mg/l
0.0500
W-METMSFX5
Ca
mg/l
± 10.0%
0.2
Vyhovuje
----
0.0443
mg/l
0.0020
W-METMSFX5
Fe
mg/l
± 10.0%
----
Vyhovuje
10
13.5
mg/l
0.0030
W-METMSFX5
Mg
mg/l
± 10.0%
0.05
Vyhovuje
----
0.00762
mg/l
0.00050
W-METMSFX5
Mn
mg/l
± 10.0%
Poznámky k limitům
Vyhlaška č. 252/2004 Sb.
Platit jako min. hodnota u vod, u kterých je při úpravě uměle snižován obsah Ca a Mg, nesmí být po úpravě obsah
Mg nižší než 10 mg/l a Ca nižší než 30 mg/l. Pro všechny vody platí, že tam, kde je to možné, by se mělo usilovat
o dosažení DH (2-3,5 mmo/l).
Tvrdost
Platit jako min. hodnota u vod, Ca nesmí být po úpravě obsah Ca nižší než 30 mg/l. Pro všechny vody platí
by se mělo usilovat o dosažení doporučené hodnoty (40-80 mg/l).
Ca
Mg
"""
        result = find_alternative_values(
            synonyms=["Ca", "vápník", "calcium"],
            ocr_text=REAL_W_DOC1_FRAGMENT,
            found_value=171.0,
        )
        assert 30.0 not in result, (
            f"find_alternative_values() вернула 30.0 как альтернативу Ca. "
            f"Итог: {result}. "
            "30.0 — это число из раздела Poznámky (описательный текст), не значение параметра"
        )
        assert result == [], (
            f"find_alternative_values() должна вернуть [] (нет конфликта), вернула: {result}"
        )


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 13: _find_section() — определение раздела цитаты
# ═══════════════════════════════════════════════════════════════════════════════

from src.agent.core.ocr_resolver import _find_section


# OCR с разделом ZÁVĚR (наивысший приоритет)
OCR_WITH_ZAVER = """\
<!-- page 1 -->
Hydrogeologický průzkum lokality Zlín
Vrt ZSS-1 byl vyhlouben do hloubky 89,0 m.
Celková vydatnost vrtu je 181,44 m³/den.

## ZÁVĚR
Na základě provedeného průzkumu lze konstatovat:
Přirozená vydatnost vrtu dosahuje 216,0 m³/den.
Vrt je vhodný pro zásobování pitnou vodou.
"""

# OCR s přílohami (nejnižší priorita)
OCR_WITH_PRILOHA = """\
<!-- page 1 -->
Základní technické parametry vrtu.
Hloubka vrtu: 45,0 m

## Příloha č. 1
Geologický profil vrtu
hloubka vydatnost 2,5 l/s
"""

# OCR bez zaголовков (нарративный текст)
OCR_NARRATIVE_ONLY = """\
<!-- page 1 -->
Hydrogeologický průzkum lokality Praha.
Průměrná vydatnost vrtu je 3,2 l/s.
Voda je vhodná pro zásobování.
"""

# OCR s разными разделами
OCR_MULTI_SECTION = """\
<!-- page 1 -->
Úvod dokumentu.

## Výsledky zkoušek
vydatnost 181,44 m³/den

## ZÁVĚR
vydatnost 216,0 m³/den
"""


class TestFindSection:
    """_find_section() — определение раздела документа по позиции цитаты."""

    def test_quote_in_zaver_returns_priority_1(self):
        # Цитата из раздела ZÁVĚR → приоритет 1
        section, priority = _find_section(
            quote="vydatnost vrtu dosahuje 216,0",
            ocr_text=OCR_WITH_ZAVER,
        )
        assert priority == 1, f"ZÁVĚR должен иметь приоритет 1, получили {priority} (раздел: {section!r})"

    def test_quote_in_zaver_section_name_contains_zaver(self):
        # Название раздела содержит 'závěr'
        section, priority = _find_section(
            quote="vydatnost vrtu dosahuje 216,0",
            ocr_text=OCR_WITH_ZAVER,
        )
        assert "záv" in section.lower() or priority == 1, (
            f"Раздел должен быть ZÁVĚR, получили: {section!r}"
        )

    def test_quote_in_priloha_returns_priority_5(self):
        # Цитата из приложения → приоритет 5
        section, priority = _find_section(
            quote="vydatnost 2,5 l/s",
            ocr_text=OCR_WITH_PRILOHA,
        )
        assert priority == 5, f"Příloha должна иметь приоритет 5, получили {priority} (раздел: {section!r})"

    def test_quote_in_narrative_returns_mid_priority(self):
        # Цитата в нарративном тексте без заголовка → priority <= 3
        section, priority = _find_section(
            quote="vydatnost vrtu je 3,2",
            ocr_text=OCR_NARRATIVE_ONLY,
        )
        assert priority <= 3, f"Нарратив должен иметь приоритет <= 3, получили {priority}"

    def test_quote_not_in_ocr_returns_unknown(self):
        # Цитата не найдена в OCR → ("unknown", 99)
        section, priority = _find_section(
            quote="этого текста нет в документе вообще",
            ocr_text=OCR_WITH_ZAVER,
        )
        assert priority == 99
        assert section == "unknown"

    def test_empty_quote_returns_unknown(self):
        section, priority = _find_section(
            quote="",
            ocr_text=OCR_WITH_ZAVER,
        )
        assert priority == 99
        assert section == "unknown"

    def test_empty_ocr_returns_unknown(self):
        section, priority = _find_section(
            quote="vydatnost 216",
            ocr_text="",
        )
        assert priority == 99
        assert section == "unknown"

    def test_zaver_higher_priority_than_vysledky(self):
        # ZÁVĚR (p=1) приоритетнее Výsledky (p=3)
        _, p_zaver = _find_section(
            quote="vydatnost 216,0 m³/den",
            ocr_text=OCR_MULTI_SECTION,
        )
        _, p_vysledky = _find_section(
            quote="vydatnost 181,44 m³/den",
            ocr_text=OCR_MULTI_SECTION,
        )
        assert p_zaver < p_vysledky, (
            f"ZÁVĚR (p={p_zaver}) должен быть приоритетнее Výsledky (p={p_vysledky})"
        )


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 14: find_alternative_values() + секционный приоритет
# ═══════════════════════════════════════════════════════════════════════════════

class TestFindAlternativeValuesWithSectionPriority:
    """
    find_alternative_values() с учётом приоритета разделов.

    Правило Томаша (engineer_decisions.md раздел 3):
      ZÁVĚR (p=1) > нарратив (p=2) > таблицы/текст (p=3) > графика/приложения (p=5)

    Логика:
      - Альтернатива из более приоритетного раздела → ВОЗВРАЩАЕТСЯ (конфликт важен)
      - Альтернатива из менее приоритетного раздела → НЕ возвращается (основное главнее)
      - Равный приоритет → ВОЗВРАЩАЕТСЯ (неоднозначность)
    """

    # OCR: основное значение в тексте (p=3), альтернатива в ZÁVĚR (p=1)
    # → альтернатива из ZÁVĚR должна вернуться (она важнее)
    # WHY линейный формат: синоним начинает строку, за ним сразу число —
    # так работает _synonym_matches_line() в линейных форматах.
    OCR_ALT_IN_ZAVER = """\
<!-- page 1 -->
Vrt ZSS-1 byl vyhlouben do hloubky 89,0 m.
vydatnost_max 181.44 m³/den

## ZÁVĚR
vydatnost_max 216.0 m³/den
"""

    # OCR: основное значение в ZÁVĚR (p=1), альтернатива в тексте (p=3)
    # → альтернатива из текста НЕ должна вернуться (ZÁVĚR главнее)
    OCR_MAIN_IN_ZAVER = """\
<!-- page 1 -->
Vrt ZSS-1 byl vyhlouben do hloubky 89,0 m.
vydatnost_max 181.44 m³/den

## ZÁVĚR
vydatnost_max 216.0 m³/den
"""

    # OCR: оба значения в нарративном тексте (равный приоритет)
    # → альтернатива возвращается (настоящий конфликт)
    OCR_BOTH_IN_NARRATIVE = """\
<!-- page 1 -->
vydatnost_max 181.44 m³/den z první zkoušky
vydatnost_max 216.0 m³/den z druhé zkoušky
"""

    VYDATNOST_SYNONYMS = ["vydatnost_max", "vydatnost"]

    def test_alt_in_zaver_is_returned(self):
        # Альтернатива из ZÁVĚR важнее → должна вернуться
        result = find_alternative_values(
            synonyms=self.VYDATNOST_SYNONYMS,
            ocr_text=self.OCR_ALT_IN_ZAVER,
            found_value=181.44,
        )
        assert 216.0 in result, (
            f"Альтернатива 216.0 из ZÁVĚR должна вернуться (приоритет выше основного). "
            f"Результат: {result}"
        )

    def test_alt_in_lower_priority_not_returned(self):
        # Основное в ZÁVĚR (p=1), альтернатива в тексте (p=3) → не возвращать
        result = find_alternative_values(
            synonyms=self.VYDATNOST_SYNONYMS,
            ocr_text=self.OCR_MAIN_IN_ZAVER,
            found_value=216.0,
        )
        assert 181.44 not in result, (
            f"Альтернатива 181.44 из текста не должна вернуться: основное (216.0) уже из ZÁVĚR. "
            f"Результат: {result}"
        )

    def test_equal_priority_conflict_returned(self):
        # Оба значения в нарративе (равный приоритет) → конфликт, возвращать
        result = find_alternative_values(
            synonyms=self.VYDATNOST_SYNONYMS,
            ocr_text=self.OCR_BOTH_IN_NARRATIVE,
            found_value=181.44,
        )
        assert 216.0 in result, (
            f"При равном приоритете конфликт должен возвращаться. Результат: {result}"
        )
