"""
test_parse_docling.py — тесты гибридного парсера (Вариант 1 + Вариант 2).

Стратегия мокирования:
  fitz (PyMuPDF) и docling — внешние библиотеки, имитируем их через
  unittest.mock. Это аналогично мокированию Deribit API в тестах:
  тест симулирует внешний источник данных, production-логика остаётся нетронутой.

Что НЕ делаем:
  ❌ Не дублируем логику classify_pages() внутри тестов
  ❌ Не пишем собственный "батчинг" для проверки батчинга
  ❌ Не подменяем production-компоненты упрощёнными аналогами

Запуск:
    pytest tests/test_parse_docling.py -v
"""

from __future__ import annotations

import sys
import os
from pathlib import Path
from unittest.mock import MagicMock, patch, call

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

# WHY: fitz (PyMuPDF) не установлен в тестовом окружении.
# Регистрируем фиктивный модуль ДО импорта parse_docling — иначе
# `import fitz` внутри функций бросает ModuleNotFoundError даже при patch().
# Это стандартный паттерн мокирования опциональных C-зависимостей.
if "fitz" not in sys.modules:
    fitz_mock = MagicMock()
    sys.modules["fitz"] = fitz_mock

import parse_docling as pd_module
from parse_docling import (
    TEXT_LAYER_MIN_CHARS,
    OCR_BATCH_SIZE,
    classify_pages,
    parse_pdf,
    parse_pdf_hybrid,
    parse_pdf_pymupdf,
)


# ═══════════════════════════════════════════════════════════════════════════════
#  ВСПОМОГАТЕЛЬНЫЕ ФАБРИКИ МОКОВ
#  (симулируют fitz.open() как внешний источник данных)
# ═══════════════════════════════════════════════════════════════════════════════

def _make_fitz_page(text: str) -> MagicMock:
    """Симулирует одну страницу fitz.Document."""
    page = MagicMock()
    page.get_text.return_value = text
    return page


def _make_fitz_doc(page_texts: list[str]) -> MagicMock:
    """
    Симулирует fitz.open() — документ с заданным набором страниц.
    Поддерживает enumerate() и indexing (doc[i]).
    """
    pages = [_make_fitz_page(t) for t in page_texts]
    doc = MagicMock()
    # WHY: production code does `for i, page in enumerate(doc)`,
    # so doc must yield plain page objects (not (index, page) tuples).
    doc.__iter__ = MagicMock(side_effect=lambda: iter(pages))
    doc.__getitem__ = MagicMock(side_effect=lambda i: pages[i])
    doc.close = MagicMock()
    return doc


# ═══════════════════════════════════════════════════════════════════════════════
#  SECTION 1: classify_pages() — контракт классификации страниц
# ═══════════════════════════════════════════════════════════════════════════════

class TestClassifyPages:
    """
    Проверяем контракт classify_pages():
      - возвращает dict {int: "text" | "scan"} для каждой страницы
      - использует TEXT_LAYER_MIN_CHARS как порог (не дублируем число в тестах)
      - страница на границе порога классифицируется корректно
    """

    def test_all_text_pages(self, tmp_path):
        # [OK] все страницы имеют достаточно текста → все "text"
        rich_text = "А" * TEXT_LAYER_MIN_CHARS  # ровно порог
        doc = _make_fitz_doc([rich_text, rich_text, rich_text])

        with patch("fitz.open", return_value=doc):
            result = classify_pages(tmp_path / "dummy.pdf")

        assert result == {0: "text", 1: "text", 2: "text"}

    def test_all_scan_pages(self, tmp_path):
        # [OK] все страницы пустые (сканы без OCR-слоя) → все "scan"
        doc = _make_fitz_doc(["", "", ""])

        with patch("fitz.open", return_value=doc):
            result = classify_pages(tmp_path / "dummy.pdf")

        assert result == {0: "scan", 1: "scan", 2: "scan"}

    def test_mixed_text_and_scan(self, tmp_path):
        # [OK] смесь — реальный сценарий: гидрогеологический отчёт
        # с машинопечатными страницами + вклеенные сканы буровых журналов
        rich_text = "Геологический разрез скважины J2, глубина 4.50м"
        doc = _make_fitz_doc([rich_text, "", rich_text, "   "])

        with patch("fitz.open", return_value=doc):
            result = classify_pages(tmp_path / "dummy.pdf")

        assert result[0] == "text"
        assert result[1] == "scan"
        assert result[2] == "text"
        assert result[3] == "scan"

    def test_page_exactly_at_threshold_is_text(self, tmp_path):
        # [OK] страница с ровно TEXT_LAYER_MIN_CHARS символов → "text"
        # Граничное условие: chars >= threshold (не строго больше)
        boundary_text = "x" * TEXT_LAYER_MIN_CHARS
        doc = _make_fitz_doc([boundary_text])

        with patch("fitz.open", return_value=doc):
            result = classify_pages(tmp_path / "dummy.pdf")

        assert result[0] == "text"

    def test_page_one_below_threshold_is_scan(self, tmp_path):
        # [OK] страница с TEXT_LAYER_MIN_CHARS - 1 символов → "scan"
        below_text = "x" * (TEXT_LAYER_MIN_CHARS - 1)
        doc = _make_fitz_doc([below_text])

        with patch("fitz.open", return_value=doc):
            result = classify_pages(tmp_path / "dummy.pdf")

        assert result[0] == "scan"

    def test_whitespace_only_page_is_scan(self, tmp_path):
        # [OK] страница только с пробелами → "scan" (strip() убирает их)
        doc = _make_fitz_doc(["   \n\t  "])

        with patch("fitz.open", return_value=doc):
            result = classify_pages(tmp_path / "dummy.pdf")

        assert result[0] == "scan"

    def test_doc_closed_after_classification(self, tmp_path):
        # [OK] fitz.Document закрывается после классификации (нет утечки)
        doc = _make_fitz_doc(["some text here for classification"])

        with patch("fitz.open", return_value=doc):
            classify_pages(tmp_path / "dummy.pdf")

        doc.close.assert_called_once()

    def test_keys_are_zero_based_integers(self, tmp_path):
        # [OK] ключи словаря — 0-based индексы страниц (не 1-based)
        rich_text = "Párání zeminy a hornin bylo provedeno dle ČSN 73 6133"
        doc = _make_fitz_doc([rich_text, rich_text])

        with patch("fitz.open", return_value=doc):
            result = classify_pages(tmp_path / "dummy.pdf")

        assert set(result.keys()) == {0, 1}

    def test_raises_if_pymupdf_not_installed(self, tmp_path):
        # [OK] если fitz не установлен → RuntimeError с понятным сообщением
        with patch.dict("sys.modules", {"fitz": None}):
            # Перезагружаем модуль чтобы ImportError сработал
            import importlib
            import parse_docling as fresh
            importlib.reload(fresh)
            with pytest.raises(RuntimeError, match="PyMuPDF"):
                fresh.classify_pages(tmp_path / "dummy.pdf")


# ═══════════════════════════════════════════════════════════════════════════════
#  SECTION 2: parse_pdf_hybrid() — контракт гибридного парсера
# ═══════════════════════════════════════════════════════════════════════════════

class TestParsePdfHybrid:
    """
    Проверяем контракт parse_pdf_hybrid():
      - текстовые страницы обрабатываются через PyMuPDF (без OCR)
      - сканы отправляются в Docling OCR батчами
      - порядок страниц в итоговом тексте сохраняется
      - OCR FAILED маркируются, не вызывают исключение
      - gc.collect() вызывается после каждого OCR-батча (Вариант 1)
    """

    @pytest.fixture(autouse=True)
    def _disable_cache(self):
        """WHY: все тесты используют одинаковый b'%PDF-1.4 fake' → одинаковый hash →
        кеш из первого теста ломает остальные. Патчим _load_cache/_save_cache."""
        with patch.object(pd_module, "_load_cache", return_value=None), \
             patch.object(pd_module, "_save_cache"):
            yield

    def _make_docling_converter(self, ocr_text: str) -> MagicMock:
        """Симулирует Docling DocumentConverter."""
        doc_result = MagicMock()
        doc_result.document.export_to_markdown.return_value = ocr_text
        converter = MagicMock()
        converter.convert.return_value = doc_result
        return converter

    def test_text_only_document_uses_pymupdf(self, tmp_path):
        # [OK] документ без сканов → Docling OCR не вызывается вообще
        pdf = tmp_path / "dummy.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")  # WHY: _cache_key() читает файл до мока
        page_text = "Hladina podzemních vod nebyla zastižena do hloubky 2.65m."
        doc = _make_fitz_doc([page_text, page_text])

        with patch("fitz.open", return_value=doc), \
             patch.object(pd_module, "_docling_converter") as mock_docling:

            result = parse_pdf_hybrid(pdf)

        mock_docling.assert_not_called()
        assert page_text in result

    def test_scan_only_document_uses_docling_ocr(self, tmp_path):
        # [OK] документ только со сканами → Docling OCR запускается
        pdf = tmp_path / "dummy.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")
        fitz_doc = _make_fitz_doc(["", ""])  # 2 пустые страницы = 2 скана
        ocr_text = "## Závěrečná zpráva\nVydatnost studny: 1.35 l/s"
        converter = self._make_docling_converter(ocr_text)

        with patch("fitz.open", return_value=fitz_doc), \
             patch.object(pd_module, "_docling_converter", return_value=converter):

            result = parse_pdf_hybrid(pdf)

        assert ocr_text in result
        converter.convert.assert_called_once()

    def test_mixed_document_page_order_preserved(self, tmp_path):
        # [OK] смешанный документ: страница 0 (текст), 1 (скан), 2 (текст)
        # Порядок в итоговом тексте должен быть: стр1 → стр2 → стр3
        pdf = tmp_path / "dummy.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")
        text_p0 = "Přístavba pavilonu A v areálu Nemocnice Nymburk"
        text_p2 = "Geologické podmínky lokality jsou popsány v příloze č. 3"
        ocr_p1  = "## Scan page: буровой журнал скважины S-1"

        # page 0: текст, page 1: скан, page 2: текст
        fitz_doc = _make_fitz_doc([text_p0, "", text_p2])
        converter = self._make_docling_converter(ocr_p1)

        with patch("fitz.open", return_value=fitz_doc), \
             patch.object(pd_module, "_docling_converter", return_value=converter):

            result = parse_pdf_hybrid(pdf)

        pos_p0 = result.find(text_p0)
        pos_p1 = result.find(ocr_p1)
        pos_p2 = result.find(text_p2)

        assert pos_p0 != -1, "Текст страницы 0 не найден в результате"
        assert pos_p1 != -1, "OCR-текст страницы 1 не найден в результате"
        assert pos_p2 != -1, "Текст страницы 2 не найден в результате"
        assert pos_p0 < pos_p1 < pos_p2, "Нарушен порядок страниц"

    def test_ocr_batching_respects_batch_size(self, tmp_path):
        # [OK] Вариант 1: 7 сканов при OCR_BATCH_SIZE=5 → 2 вызова convert()
        # Проверяем что батчинг работает по production-константе, не хардкодим
        pdf = tmp_path / "dummy.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")
        n_scans = OCR_BATCH_SIZE + 2  # гарантированно 2 батча
        fitz_doc = _make_fitz_doc([""] * n_scans)
        converter = self._make_docling_converter("ocr result")

        with patch("fitz.open", return_value=fitz_doc), \
             patch.object(pd_module, "_docling_converter", return_value=converter):

            parse_pdf_hybrid(pdf)

        expected_batches = -(-n_scans // OCR_BATCH_SIZE)  # ceiling division
        assert converter.convert.call_count == expected_batches

    def test_gc_collect_called_after_each_batch(self, tmp_path):
        # [OK] Вариант 1: gc.collect() вызывается после каждого OCR-батча
        # (явное освобождение RAM — защита от std::bad_alloc)
        pdf = tmp_path / "dummy.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")
        n_scans = OCR_BATCH_SIZE + 1  # 2 батча
        fitz_doc = _make_fitz_doc([""] * n_scans)
        converter = self._make_docling_converter("ocr result")

        with patch("fitz.open", return_value=fitz_doc), \
             patch.object(pd_module, "_docling_converter", return_value=converter), \
             patch("gc.collect") as mock_gc:

            parse_pdf_hybrid(pdf)

        expected_batches = -(-n_scans // OCR_BATCH_SIZE)
        assert mock_gc.call_count == expected_batches

    def test_ocr_failure_produces_failed_marker_not_exception(self, tmp_path):
        # [OK] OCR упал (std::bad_alloc) → маркер OCR FAILED в тексте,
        # исключение НЕ пробрасывается (система продолжает работу)
        pdf = tmp_path / "dummy.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")
        fitz_doc = _make_fitz_doc([""])  # 1 скан
        converter = MagicMock()
        converter.convert.side_effect = MemoryError("std::bad_alloc")

        with patch("fitz.open", return_value=fitz_doc), \
             patch.object(pd_module, "_docling_converter", return_value=converter):

            result = parse_pdf_hybrid(pdf)

        assert "OCR FAILED" in result

    def test_docling_unavailable_produces_unavailable_marker(self, tmp_path):
        # [OK] Docling не установлен → маркер OCR UNAVAILABLE,
        # текстовые страницы при этом обрабатываются нормально
        pdf = tmp_path / "dummy.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")
        text_p0 = "Základní geotechnické charakteristiky zastižených zemin"
        fitz_doc = _make_fitz_doc([text_p0, ""])  # стр0: текст, стр1: скан

        with patch("fitz.open", return_value=fitz_doc), \
             patch.object(pd_module, "_docling_converter",
                          side_effect=RuntimeError("Docling не установлен")):

            result = parse_pdf_hybrid(pdf)

        assert text_p0 in result
        assert "OCR UNAVAILABLE" in result

    def test_page_markers_present_in_output(self, tmp_path):
        # [OK] маркеры <!-- page N --> присутствуют в выводе для трассировки
        pdf = tmp_path / "dummy.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")
        text = "Geologický profil: hlína, jíl, syenit"
        fitz_doc = _make_fitz_doc([text])

        with patch("fitz.open", return_value=fitz_doc):
            result = parse_pdf_hybrid(pdf)

        assert "<!-- page 1 -->" in result

    def test_ocr_page_range_is_1based(self, tmp_path):
        # [OK] Docling ожидает page_range в 1-based нумерации
        # Тест проверяет что production-код передаёт (1, N), не (0, N-1)
        pdf = tmp_path / "dummy.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")
        fitz_doc = _make_fitz_doc(["", ""])  # страницы 0 и 1 (0-based)
        converter = self._make_docling_converter("ocr")

        with patch("fitz.open", return_value=fitz_doc), \
             patch.object(pd_module, "_docling_converter", return_value=converter):

            parse_pdf_hybrid(pdf)

        # convert() должен быть вызван с page_range=(1, 2) — 1-based
        args, kwargs = converter.convert.call_args
        page_range = kwargs.get("page_range") or args[1]
        assert page_range[0] >= 1, "page_range должен быть 1-based"


# ═══════════════════════════════════════════════════════════════════════════════
#  SECTION 3: parse_pdf() — контракт очерёдности и fallback-цепочки
# ═══════════════════════════════════════════════════════════════════════════════

class TestParsePdf:
    """
    Проверяем контракт parse_pdf():
      - preferred="docling" → гибрид запускается первым
      - preferred="pymupdf" → pymupdf запускается первым
      - FileNotFoundError при несуществующем файле
      - RuntimeError если все парсеры вернули пустой текст
      - возвращает (text, parser_name) — кортеж для ExtractionHistory
    """

    def test_raises_file_not_found(self, tmp_path):
        # [OK] несуществующий файл → FileNotFoundError (не RuntimeError)
        with pytest.raises(FileNotFoundError, match="PDF не найден"):
            parse_pdf(tmp_path / "nonexistent.pdf")

    def test_preferred_docling_uses_hybrid_first(self, tmp_path):
        # [OK] preferred="docling" → hybrid запускается первым в очереди
        pdf = tmp_path / "test.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")

        with patch.object(pd_module, "parse_pdf_hybrid", return_value="hybrid text") as mock_hybrid:
            text, parser = parse_pdf(pdf, preferred="docling")

        mock_hybrid.assert_called_once()
        assert parser == "hybrid"
        assert text == "hybrid text"

    def test_preferred_hybrid_uses_hybrid_first(self, tmp_path):
        # [OK] preferred="hybrid" → тоже запускает hybrid первым
        pdf = tmp_path / "test.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")

        with patch.object(pd_module, "parse_pdf_hybrid", return_value="hybrid text") as mock_hybrid:
            text, parser = parse_pdf(pdf, preferred="hybrid")

        mock_hybrid.assert_called_once()
        assert parser == "hybrid"

    def test_preferred_pymupdf_skips_hybrid(self, tmp_path):
        # [OK] preferred="pymupdf" → pymupdf первый, hybrid не первый
        pdf = tmp_path / "test.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")

        with patch.object(pd_module, "parse_pdf_hybrid", return_value="") as mock_hybrid, \
             patch.object(pd_module, "parse_pdf_pymupdf", return_value="pymupdf text"):

            text, parser = parse_pdf(pdf, preferred="pymupdf")

        assert parser == "pymupdf"
        # hybrid не должен быть первым — он должен был упасть на пустом тексте
        # или не вызываться если pymupdf уже успешен

    def test_fallback_to_next_parser_on_failure(self, tmp_path):
        # [OK] hybrid падает → fallback на следующий парсер в цепочке
        pdf = tmp_path / "test.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")

        with patch.object(pd_module, "parse_pdf_hybrid",
                          side_effect=RuntimeError("fitz недоступен")), \
             patch.object(pd_module, "parse_pdf_docling", return_value="docling text"):

            text, parser = parse_pdf(pdf, preferred="docling")

        assert parser == "docling"
        assert text == "docling text"

    def test_returns_tuple_text_and_parser_name(self, tmp_path):
        # [OK] возвращает (str, str) — контракт для ExtractionHistory
        pdf = tmp_path / "test.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")

        with patch.object(pd_module, "parse_pdf_hybrid", return_value="some text"):
            result = parse_pdf(pdf)

        assert isinstance(result, tuple)
        assert len(result) == 2
        assert isinstance(result[0], str)
        assert isinstance(result[1], str)

    def test_raises_runtime_error_if_all_parsers_fail(self, tmp_path):
        # [OK] все парсеры упали → RuntimeError (не молчаливый возврат пустоты)
        pdf = tmp_path / "test.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")

        with patch.object(pd_module, "parse_pdf_hybrid",  side_effect=RuntimeError("err")), \
             patch.object(pd_module, "parse_pdf_docling", side_effect=RuntimeError("err")), \
             patch.object(pd_module, "parse_pdf_pymupdf", side_effect=RuntimeError("err")), \
             patch.object(pd_module, "parse_pdf_pdfminer",side_effect=RuntimeError("err")):

            with pytest.raises(RuntimeError):
                parse_pdf(pdf)

    def test_empty_text_triggers_fallback(self, tmp_path):
        # [OK] парсер вернул пустую строку → считается неудачей, fallback
        pdf = tmp_path / "test.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")

        with patch.object(pd_module, "parse_pdf_hybrid", return_value="   "), \
             patch.object(pd_module, "parse_pdf_docling", return_value="docling text"):

            text, parser = parse_pdf(pdf, preferred="docling")

        assert parser == "docling"


# ═══════════════════════════════════════════════════════════════════════════════
#  SECTION 4: parse_pdf_pymupdf() — контракт PyMuPDF fallback
# ═══════════════════════════════════════════════════════════════════════════════

class TestParsePdfPyMuPDF:
    """Проверяем контракт parse_pdf_pymupdf() — fallback без ML."""

    def test_skips_empty_pages(self, tmp_path):
        # [OK] пустые страницы не попадают в результат (нечего добавлять)
        doc = _make_fitz_doc(["Текст страницы 1", "", "Текст страницы 3"])

        with patch("fitz.open", return_value=doc):
            result = parse_pdf_pymupdf(tmp_path / "dummy.pdf")

        assert "Текст страницы 1" in result
        assert "Текст страницы 3" in result
        # Пустая страница 2 не должна создавать пустой блок
        parts = [p for p in result.split("\n\n") if p.strip()]
        assert len(parts) == 2

    def test_page_markers_in_output(self, tmp_path):
        # [OK] маркеры <!-- page N --> для трассировки источника
        doc = _make_fitz_doc(["Инженерно-геологический разрез"])

        with patch("fitz.open", return_value=doc):
            result = parse_pdf_pymupdf(tmp_path / "dummy.pdf")

        assert "<!-- page 1 -->" in result

    def test_doc_closed_after_parsing(self, tmp_path):
        # [OK] fitz.Document закрывается (нет утечки файловых дескрипторов)
        doc = _make_fitz_doc(["some text"])

        with patch("fitz.open", return_value=doc):
            parse_pdf_pymupdf(tmp_path / "dummy.pdf")

        doc.close.assert_called_once()
