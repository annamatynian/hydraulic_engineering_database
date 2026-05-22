"""
parse_docling.py — PDF → Markdown/text.

Иерархия парсеров (PIPELINE_PLAN.md, Раздел 1.2 + Раздел 10):
  1. Docling (IBM TableFormer) — primary, лучшая точность таблиц (97.9%)
  2. PyMuPDF (fitz)           — fallback 1, быстрый, только текст
  3. pdfminer.six             — fallback 2, чистый Python

Reducto исключён из MVP (облачный платный API, нет pip-пакета).

Архитектура парсинга — два уровня оптимизации:

  Вариант 2 (ГИБРИДНЫЙ, основной путь):
    classify_pages() определяет для каждой страницы наличие текстового
    слоя через PyMuPDF.get_text(). Это детерминированная операция:
    PDF-формат хранит текст и растр раздельно.
      • Текстовые страницы → PyMuPDF (мгновенно, без ML)
      • Страницы-сканы    → Docling с OCR (только они)
    Результат: RAM тратится только на реальные сканы.

  Вариант 1 (БАТЧИНГ Docling, дополнительная защита):
    Когда OCR нужен — обрабатываем не весь документ сразу, а по BATCH_SIZE
    страниц. После каждого батча явный gc.collect(). Решает std::bad_alloc
    на CPU с ограниченным RAM.

  Оба варианта активны одновременно и не исключают друг друга.

Выход: строка Markdown (Docling) или plain text (PyMuPDF/fallback).
Используется в ingest.py перед sanitize_for_prompt() и вызовом Gemini.

Самостоятельный запуск (отладка — посмотреть что видит модель):
    python src/parse_docling.py "Docs/závěrečná zpráva včetně rozboru a vydatnosti.pdf"
    python src/parse_docling.py "Docs/závěrečná zpráva.pdf" --mode hybrid
    python src/parse_docling.py "Docs/závěrečná zpráva.pdf" --classify-only
"""

from __future__ import annotations

import gc
import hashlib
import sys
from pathlib import Path

# ── Кеш OCR-результатов ───────────────────────────────────────────────────────
# WHY: OCR 33 страниц занимает ~40 минут. Кеш позволяет повторно запускать
# ingest.py без повторного OCR при отладке extract/validate/db_write.
# Ключ кеша = SHA-256 первых 64KB файла (быстро, уникально для каждого PDF).
_ROOT_DIR = Path(__file__).parent.parent
_CACHE_DIR = _ROOT_DIR / "data" / "ocr_cache"

# ── Перенаправление HuggingFace / Torch / Docling кешей на диск D ────────────
# WHY: По умолчанию все ML-библиотеки пишут модели в %USERPROFILE%\.cache\
# (диск C). На машинах с маленьким системным диском это вызывает его переполнение.
# Переменные окружения читаются самими библиотеками до любых других операций.
import os as _os
_CACHE_BASE = _ROOT_DIR / ".cache"
# IMPORTANT: принудительное присваивание (не setdefault) — гарантирует
# перенаправление на D: независимо от того, запущен ли activate_env.bat.
# setdefault не перезаписывает уже существующие системные переменные,
# что приводило к записи кешей в C:\Users\...\AppData и %USERPROFILE%\.cache
_os.environ["HF_HOME"]                = str(_CACHE_BASE / "huggingface")
_os.environ["HUGGINGFACE_HUB_CACHE"]  = str(_CACHE_BASE / "huggingface" / "hub")
_os.environ["TRANSFORMERS_CACHE"]     = str(_CACHE_BASE / "huggingface" / "hub")
_os.environ["TORCH_HOME"]             = str(_CACHE_BASE / "torch")
_os.environ["XDG_CACHE_HOME"]         = str(_CACHE_BASE)
_os.environ["DOCLING_ARTIFACTS_PATH"] = str(_CACHE_BASE / "docling")
# TEMP/TMP: системные временные файлы (ранее не перенаправлялись в Python-коде)
_os.environ["TEMP"] = str(_CACHE_BASE / "tmp")
_os.environ["TMP"]  = str(_CACHE_BASE / "tmp")
# Создаём папки заранее чтобы библиотеки не падали
for _d in (
    _CACHE_BASE / "huggingface" / "hub",
    _CACHE_BASE / "torch",
    _CACHE_BASE / "docling",
    _CACHE_BASE / "tmp",
):
    _d.mkdir(parents=True, exist_ok=True)


def _cache_key(pdf_path: Path) -> str:
    """SHA-256 первых 64KB PDF — быстрый уникальный ключ."""
    with open(pdf_path, "rb") as f:
        return hashlib.sha256(f.read(65536)).hexdigest()[:16]


def _cache_path(pdf_path: Path) -> Path:
    return _CACHE_DIR / f"{pdf_path.stem}_{_cache_key(pdf_path)}.txt"


def _is_cache_valid(text: str) -> bool:
    """
    Проверяет является ли содержимое кэша валидным OCR-текстом.

    WHY: Docling при сбое OCR записывает в кэш строку вида:
      <!-- page 1: OCR FAILED - FileNotFoundError: ... -->
    Такой файл существует на диске, но содержит только ~129 байт мусора.
    Без этой проверки parse_pdf_hybrid() возвращает сломанный кэш
    вместо того чтобы перезапустить OCR.

    Критерий валидности:
    1. После удаления HTML-комментариев и спецсимволов остаётся >= 5 значимых символов.
    2. Кэш НЕ состоит исключительно из строк "OCR FAILED" / "OCR UNAVAILABLE".
       Такой кэш означает что Docling упал при OCR — нужен повторный запуск.
    """
    import re as _re
    # Условие 2: явные маркеры сбоя OCR — всегда невалидный кэш
    # WHY: без этой проверки _load_cache() возвращает сломанный кэш
    # и parse_pdf_hybrid() никогда не перезапускает OCR.
    non_comment = _re.sub(r"<!--.*?-->", "", text, flags=_re.DOTALL).strip()
    if not non_comment:
        # Весь текст — HTML-комментарии (OCR FAILED / OCR UNAVAILABLE)
        return False
    cleaned = _re.sub(r"[^\w\s]", " ", non_comment)
    meaningful = _re.sub(r"\s+", "", cleaned)
    return len(meaningful) >= 5


def _load_cache(pdf_path: Path) -> str | None:
    cp = _cache_path(pdf_path)
    if cp.exists():
        text = cp.read_text(encoding="utf-8")
        if not _is_cache_valid(text):
            print(f"[parse_docling] Кеш сломан ({cp.name}, {len(text)} байт) — игнорирую, запускаю OCR заново", flush=True)
            return None
        print(f"[parse_docling] Кеш найден: {cp.name} — OCR пропущен", flush=True)
        return text
    return None


def _save_cache(pdf_path: Path, text: str) -> None:
    _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    _cache_path(pdf_path).write_text(text, encoding="utf-8")
    print(f"[parse_docling] Кеш сохранён: {_cache_path(pdf_path).name}", flush=True)


# ── Константы ─────────────────────────────────────────────────────────────────

# Вариант 2: страница считается сканом если текстовый слой содержит
# менее TEXT_LAYER_MIN_CHARS символов после strip().
# Краевой случай: «невидимый текстовый слой» (text behind image) —
# встречается крайне редко в гидрогеологических PDF.
TEXT_LAYER_MIN_CHARS: int = 30

# Страница считается «графической таблицей» если текстовый слой есть,
# но текста мало (< GRAPHIC_TABLE_MAX_CHARS) И на странице есть растровые
# изображения (rects/images). Такие страницы (рисованные геологические
# профили, таблицы-приложения 1980-х гг.) нужно отправлять Gemini как PNG.
# WHY: Docling OCR читает такие страницы частично — VLM справляется лучше.
GRAPHIC_TABLE_MAX_CHARS: int = 150

# DPI для рендеринга графических страниц в PNG.
# 200 DPI: ~1653×2345 px — оптимальный баланс качества и размера для Gemini Vision.
# WHY: 150 DPI недостаточно для плотных сканированных таблиц (ZÚ Ostrava, 7 колонок,
# 15+ строк) — Gemini путал строки и читал значения из соседних строк.
# 300 DPI даёт лучшее качество, но увеличивает payload в 4 раза.
RENDER_DPI: int = 200

# Вариант 1: размер батча для Docling OCR.
# 5 страниц ≈ 500–800 MB RAM пиковой нагрузки на CPU.
# Уменьшить до 3 если std::bad_alloc продолжается.
OCR_BATCH_SIZE: int = 5


# ── Вспомогательные функции ───────────────────────────────────────────────────

def classify_pages(pdf_path: Path) -> dict[int, str]:
    """
    Вариант 2 — Шаг 1: определяет тип каждой страницы PDF.

    Использует PyMuPDF для чтения встроенного текстового слоя
    (потоки BT…ET в COS-синтаксисе PDF). Это детерминированная операция,
    не вероятностная: если текста нет — страница является растровым сканом.

    Параметры
    ---------
    pdf_path : путь к PDF-файлу

    Возвращает
    ----------
    dict {page_index_0based: "text" | "scan"}

    Исключения
    ----------
    RuntimeError — если PyMuPDF не установлен
    """
    try:
        import fitz  # type: ignore
    except ImportError:
        raise RuntimeError(
            "PyMuPDF не установлен. Установите: pip install pymupdf"
        )

    doc = fitz.open(str(pdf_path))
    result: dict[int, str] = {}
    for i, page in enumerate(doc):
        chars = len(page.get_text("text").strip())
        result[i] = "text" if chars >= TEXT_LAYER_MIN_CHARS else "scan"
    doc.close()
    return result


def _docling_converter(do_ocr: bool):
    """
    Создаёт и возвращает DocumentConverter с нужными параметрами.
    Вынесено отдельно чтобы не дублировать импорты в батчинге.
    """
    try:
        from docling.document_converter import DocumentConverter, PdfFormatOption  # type: ignore
        from docling.datamodel.pipeline_options import PdfPipelineOptions          # type: ignore
    except ImportError:
        raise RuntimeError(
            "Docling не установлен. Установите: pip install docling"
        )

    pipeline_options = PdfPipelineOptions(do_ocr=do_ocr)
    return DocumentConverter(
        format_options={
            "pdf": PdfFormatOption(pipeline_options=pipeline_options)
        }
    )


# ── Парсер 1: Docling (plain, без гибрида) ────────────────────────────────────

def parse_pdf_docling(pdf_path: Path) -> str:
    """
    Парсит весь PDF через Docling без OCR (только текстовый слой).
    Используется как основной путь когда гибрид недоступен.

    OCR отключён (do_ocr=False):
    - Наши документы — машинопечатные PDF с текстовым слоем
    - RapidOCR на сканах вызывает std::bad_alloc на CPU
    - Для сканов используется parse_pdf_hybrid()
    """
    converter = _docling_converter(do_ocr=False)
    result = converter.convert(str(pdf_path))
    return result.document.export_to_markdown()


# ── Парсер: гибридный (Вариант 2 + Вариант 1) ────────────────────────────────

def render_page_as_png_lowres(pdf_path: Path, page_index: int, dpi: int = 75) -> bytes:
    """
    Рендерит одну страницу PDF в PNG низкого разрешения (по умолчанию 75 DPI).
    Используется роутером для быстрой классификации документа:
    75 DPI достаточно чтобы читать заголовки и структуру таблиц,
    но payload в 4–8 раз меньше чем при 200 DPI.
    """
    try:
        import fitz  # type: ignore
    except ImportError:
        raise RuntimeError("PyMuPDF не установлен")

    doc = fitz.open(str(pdf_path))
    page = doc[page_index]
    mat = fitz.Matrix(dpi / 72, dpi / 72)
    pix = page.get_pixmap(matrix=mat)
    png_bytes = pix.tobytes("png")
    doc.close()
    return png_bytes


def render_page_as_png(pdf_path: Path, page_index: int) -> bytes:
    """
    Рендерит одну страницу PDF в PNG (bytes).
    Используется как fallback когда OCR дал мало текста.
    """
    try:
        import fitz  # type: ignore
    except ImportError:
        raise RuntimeError("PyMuPDF не установлен")

    doc = fitz.open(str(pdf_path))
    page = doc[page_index]
    mat = fitz.Matrix(RENDER_DPI / 72, RENDER_DPI / 72)
    pix = page.get_pixmap(matrix=mat)
    png_bytes = pix.tobytes("png")
    doc.close()
    return png_bytes


def parse_pdf_hybrid(pdf_path: Path) -> tuple[str, dict[int, bytes]]:
    """
    Вариант 2 + Вариант 1 — основной рекомендуемый парсер.

    Алгоритм:
      1. classify_pages() через PyMuPDF — делит страницы на текст/скан.
      2. Текстовые страницы → PyMuPDF.get_text() — мгновенно, без ML.
      3. Страницы-сканы → Docling с OCR, батчами по OCR_BATCH_SIZE
         (Вариант 1). После каждого батча gc.collect().
      4. Сборка результата в порядке номеров страниц.

    Страницы где OCR дал мало текста рендерятся в PNG для Vision-fallback.

    Возвращает
    ----------
    (text, page_images) где:
      text        — текст всех страниц
      page_images — dict {page_index: png_bytes} для страниц с плохим OCR

    Исключения
    ----------
    RuntimeError — если PyMuPDF не установлен
    """
    try:
        import fitz  # type: ignore
    except ImportError:
        raise RuntimeError(
            "PyMuPDF не установлен. Установите: pip install pymupdf\n"
            "PyMuPDF обязателен для гибридного парсера."
        )

    # ── Кеш: пропускаем OCR если результат уже есть ───────────────────────────
    # WHY: PNG рендерим всегда заново — classify_pages() быстрый (PyMuPDF, без OCR),
    # кешировать PNG не имеет смысла (большой payload).
    # Кешируем только OCR-текст.
    cached = _load_cache(pdf_path)
    if cached is not None:
        # Даже из кеша — рендерим PNG для страниц с малым количеством текста.
        # WHY: Порог GRAPHIC_TABLE_MAX_CHARS (не == 0!) — чтобы захватить документы
        # вида doc19-N где текстовый слой есть, но содержит только числа без
        # заголовков параметров. PyMuPDF видит символы → classify_pages() даёт
        # "text" → PNG не генерируется → модель получает бессмысленный OCR.
        # Решение: рендерим PNG для любой страницы с < GRAPHIC_TABLE_MAX_CHARS
        # символов в текстовом слое, не только для полностью пустых (== 0).
        page_images_from_cache: dict[int, bytes] = {}
        try:
            import fitz as _fitz
            _doc = _fitz.open(str(pdf_path))
            for _i, _page in enumerate(_doc):
                if len(_page.get_text("text").strip()) < GRAPHIC_TABLE_MAX_CHARS:
                    try:
                        page_images_from_cache[_i] = render_page_as_png(pdf_path, _i)
                    except Exception:
                        pass
            _doc.close()
            if page_images_from_cache:
                print(f"[hybrid] Vision-fallback (кеш): {len(page_images_from_cache)} PNG стр.", flush=True)
        except Exception:
            pass
        return cached, page_images_from_cache

    # ── Шаг 1: классификация страниц ──────────────────────────────────────────
    page_types = classify_pages(pdf_path)
    text_pages = sorted(i for i, t in page_types.items() if t == "text")
    scan_pages = sorted(i for i, t in page_types.items() if t == "scan")
    total = len(page_types)

    print(
        f"[hybrid] Страниц всего: {total} | "
        f"текстовых: {len(text_pages)} | "
        f"сканов: {len(scan_pages)}",
        flush=True,
    )

    parts: dict[int, str] = {}
    page_images: dict[int, bytes] = {}  # WHY: Vision-fallback для плохих сканов

    # ── Шаг 2: текстовые страницы через PyMuPDF ───────────────────────────────
    if text_pages:
        doc = fitz.open(str(pdf_path))
        for i in text_pages:
            text = doc[i].get_text("text")
            parts[i] = f"<!-- page {i + 1} -->\n{text}"
        doc.close()
        print(
            f"[hybrid] PyMuPDF: извлечено {len(text_pages)} текстовых страниц",
            flush=True,
        )

    # ── Шаг 3: страницы-сканы через Docling OCR, батчами (Вариант 1) ──────────
    if scan_pages:
        if scan_pages:
            print(
                f"[hybrid] Запуск Docling OCR для {len(scan_pages)} сканов, "
                f"батч={OCR_BATCH_SIZE}...",
                flush=True,
            )

        # Создаём конвертер один раз для всех батчей
        try:
            converter = _docling_converter(do_ocr=True)
        except RuntimeError as e:
            print(f"[hybrid] Docling недоступен, сканы будут пропущены: {e}", file=sys.stderr)
            for i in scan_pages:
                parts[i] = f"<!-- page {i + 1}: OCR UNAVAILABLE (Docling not installed) -->"
            converter = None  # type: ignore

        if converter is not None:
            # WHY: Обрабатываем каждую скан-страницу ИНДИВИДУАЛЬНО (page_range=(i+1, i+1)).
            # При батч-конвертации Docling сливает весь батч в один текст —
            # невозможно определить качество OCR конкретной страницы.
            # RAM-защита сохраняется: gc.collect() каждые OCR_BATCH_SIZE страниц.
            for page_num, i in enumerate(scan_pages):
                print(
                    f"[hybrid]   OCR стр. {i + 1} ({page_num + 1}/{len(scan_pages)})",
                    flush=True,
                )

                try:
                    result = converter.convert(
                        str(pdf_path),
                        page_range=(i + 1, i + 1),  # только эта страница
                    )
                    ocr_text = result.document.export_to_markdown()
                    ocr_chars = len(ocr_text.strip())

                    parts[i] = f"<!-- page {i + 1} -->\n{ocr_text}"

                    # WHY: теперь ocr_chars точный для одной страницы —
                    # можем надёжно решить: PNG нужен или нет
                    if ocr_chars < GRAPHIC_TABLE_MAX_CHARS:
                        print(
                            f"[hybrid]   Стр. {i + 1}: OCR дал {ocr_chars} симв. — рендерим PNG",
                            flush=True,
                        )
                        try:
                            page_images[i] = render_page_as_png(pdf_path, i)
                        except Exception as png_err:
                            print(f"[hybrid]   PNG стр.{i+1} не удался: {png_err}", file=sys.stderr)

                except Exception as e:
                    print(
                        f"[hybrid]   OCR стр. {i + 1} не удался: {e} — рендерим PNG",
                        file=sys.stderr,
                        flush=True,
                    )
                    parts[i] = (
                        f"<!-- page {i + 1}: OCR FAILED - "
                        f"{type(e).__name__}: {str(e)[:80]} -->"
                    )
                    try:
                        page_images[i] = render_page_as_png(pdf_path, i)
                    except Exception as png_err:
                        print(f"[hybrid]   PNG стр.{i+1} не удался: {png_err}", file=sys.stderr)

                finally:
                    # RAM-защита: gc каждые OCR_BATCH_SIZE страниц
                    if (page_num + 1) % OCR_BATCH_SIZE == 0:
                        gc.collect()

    # ── Шаг 4: сборка в порядке страниц ───────────────────────────────────────
    ordered = [parts[i] for i in sorted(parts) if parts.get(i, "").strip()]
    result = "\n\n".join(ordered)
    _save_cache(pdf_path, result)
    return result, page_images


# ── Парсер 2: PyMuPDF (fallback) ──────────────────────────────────────────────

def parse_pdf_pymupdf(pdf_path: Path) -> str:
    """
    Fallback 1: PyMuPDF (fitz).
    Быстрый, надёжный, только текстовый слой — без ML, без таблиц.
    Требует: pip install pymupdf
    """
    try:
        import fitz  # type: ignore
    except ImportError:
        raise RuntimeError(
            "PyMuPDF не установлен. Установите: pip install pymupdf"
        )

    doc = fitz.open(str(pdf_path))
    pages: list[str] = []
    for i, page in enumerate(doc):
        text = page.get_text("text")
        if text.strip():
            pages.append(f"<!-- page {i + 1} -->\n{text}")
    doc.close()
    return "\n\n".join(pages)


# ── Парсер 3: pdfminer (fallback) ─────────────────────────────────────────────

def parse_pdf_pdfminer(pdf_path: Path) -> str:
    """
    Fallback 2: pdfminer.six.
    Чистый Python, последний резерв.
    Требует: pip install pdfminer.six
    """
    try:
        from pdfminer.high_level import extract_text  # type: ignore
    except ImportError:
        raise RuntimeError(
            "pdfminer.six не установлен. Установите: pip install pdfminer.six"
        )

    return extract_text(str(pdf_path))


# ── Главная функция ───────────────────────────────────────────────────────────

def parse_pdf(pdf_path: Path | str, *, preferred: str = "docling") -> tuple[str, str, dict[int, bytes]]:
    """
    Автоматически выбирает лучший доступный парсер.

    Очерёдность (preferred="docling"):
      1. hybrid        — Вариант 2 + Вариант 1 (classify + batching).
                         Самый надёжный и экономичный по RAM.
      2. docling       — Docling без OCR (fallback если PyMuPDF недоступен).
      3. pymupdf       — только текстовый слой, без ML.
      4. pdfminer      — чистый Python, последний резерв.

    При preferred="pymupdf" или "pdfminer" — гибрид не запускается,
    начинаем сразу с выбранного парсера.

    Параметры
    ---------
    pdf_path  : путь к PDF-файлу
    preferred : "docling" | "hybrid" | "pymupdf" | "pdfminer"

    Возвращает
    ----------
    (text, parser_used, page_images) — текст, имя парсера, PNG-изображения.
    page_images: dict {page_index: png_bytes} для страниц с плохим OCR (Vision-fallback).
    parser_used нужен для метки processed_by_fallback в ExtractionHistory.

    Исключения
    ----------
    FileNotFoundError — если файл не найден
    RuntimeError      — если все парсеры недоступны
    """
    pdf_path = Path(pdf_path)
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF не найден: {pdf_path}")

    # При preferred="docling" пробуем сначала гибрид (он лучше),
    # потом plain Docling без OCR, потом остальные.
    if preferred in ("docling", "hybrid"):
        order = ["hybrid", "docling", "pymupdf", "pdfminer"]
    else:
        # Пользователь явно указал конкретный парсер — ставим его первым
        order = ["hybrid", "docling", "pymupdf", "pdfminer"]
        if preferred in order:
            order.remove(preferred)
            order.insert(0, preferred)

    _parsers = {
        "hybrid":   parse_pdf_hybrid,
        "docling":  parse_pdf_docling,
        "pymupdf":  parse_pdf_pymupdf,
        "pdfminer": parse_pdf_pdfminer,
    }

    last_err: Exception | None = None
    for parser_name in order:
        try:
            raw = _parsers[parser_name](pdf_path)
            # hybrid возвращает (text, page_images), остальные — только str
            if isinstance(raw, tuple):
                text, page_images = raw
            else:
                text, page_images = raw, {}
            if not text.strip():
                raise RuntimeError("Парсер вернул пустой текст")
            print(f"[parse_docling] Использован парсер: {parser_name}", flush=True)
            if page_images:
                print(f"[parse_docling] Vision-fallback: {len(page_images)} стр. будут переданы как PNG", flush=True)
            return text, parser_name, page_images
        except Exception as e:
            print(
                f"[parse_docling] {parser_name} недоступен: {e}",
                file=sys.stderr,
                flush=True,
            )
            last_err = e

    raise RuntimeError(
        f"Все парсеры недоступны для файла: {pdf_path}\n"
        f"Последняя ошибка: {last_err}\n"
        f"Установите: pip install pymupdf  (минимальный fallback)"
    )


# ── Отладочный запуск ─────────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(
        description="Отладка парсера PDF → текст",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Примеры:
  python src/parse_docling.py "Docs/file.pdf"
  python src/parse_docling.py "Docs/file.pdf" --mode hybrid
  python src/parse_docling.py "Docs/file.pdf" --classify-only
        """,
    )
    ap.add_argument("pdf", help="Путь к PDF-файлу")
    ap.add_argument(
        "--mode",
        choices=["docling", "hybrid", "pymupdf", "pdfminer"],
        default="hybrid",
        help="Парсер (по умолчанию: hybrid)",
    )
    ap.add_argument(
        "--classify-only",
        action="store_true",
        help="Только показать классификацию страниц (текст vs скан), не парсить",
    )
    ap.add_argument(
        "--chars",
        type=int,
        default=4000,
        help="Сколько символов вывести (по умолчанию: 4000)",
    )
    args = ap.parse_args()

    path = Path(args.pdf)
    if not path.exists():
        print(f"[ERROR] Файл не найден: {path}")
        sys.exit(1)

    if args.classify_only:
        print(f"[classify] Анализ страниц: {path.name}")
        try:
            page_map = classify_pages(path)
        except RuntimeError as e:
            print(f"[ERROR] {e}")
            sys.exit(1)

        text_pages = [i + 1 for i, t in page_map.items() if t == "text"]
        scan_pages = [i + 1 for i, t in page_map.items() if t == "scan"]
        print(f"  Всего страниц : {len(page_map)}")
        print(f"  Текстовых     : {len(text_pages)}")
        print(f"  Сканов (OCR)  : {len(scan_pages)}")
        if scan_pages:
            print(f"  Сканы (номера): {scan_pages}")
        sys.exit(0)

    text, used = parse_pdf(path, preferred=args.mode)

    print(f"\n── Использован парсер : {used} ────────────────────────────")
    print(f"── Длина текста       : {len(text)} символов ──────────────")
    print(f"\n{text[:args.chars]}")
    if len(text) > args.chars:
        print(f"\n... (показано {args.chars} из {len(text)} символов)")
