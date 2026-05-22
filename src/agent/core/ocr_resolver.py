"""
ocr_resolver.py — верификация цитат через OCR-кэш.

Для каждой пары (quote, field_value) определяет: можно ли верифицировать
значение по имеющемуся OCR-тексту?

Статусы (5 значений):
  skip            — оба null (quote и value) → параметр не измерялся
  ocr_match       — цитата верифицирована через OCR-текст
  generated_quote — value есть, quote == None, OCR не пустой → нарушение правила W2
  not_found       — OCR есть и не пустой, верификация не прошла
  ocr_empty       — OCR пустой/шум → верифицировать невозможно

Логика приоритетов:
  1. quote == None AND value == None           → skip
  2. ocr_text пустой/шум                       → ocr_empty (если не skip)
  3. quote == None AND value != None           → generated_quote
  4. верификация цитаты прошла                 → ocr_match
  5. иначе                                     → not_found

Стратегия верификации (двухуровневая):
  Уровень A — прямой поиск: нормализованная цитата ⊂ нормализованный OCR.
    Работает для линейных OCR и случаев когда модель взяла точный фрагмент.

  Уровень B — токен-поиск: все токены цитаты присутствуют в OCR.
    WHY: в OCR таблиц лабораторных протоколов ALS Czech Republic (основной
    формат w_doc*) колонки таблицы разбиты по строкам в ОБРАТНОМ порядке:
      "30\n171\nmg/l\n0.0500\nW-METMSFX5\nCa\nmg/l" — сначала значение, потом параметр.
    После нормализации: "30 171 mg/l 0.0500 w-metmsfx5 ca mg/l".
    Цитата "Ca mg/l 171" → токены {"ca", "mg/l", "171"} — все есть в OCR.

Нормализация:
  - нижний регистр
  - запятые → точки (десятичный разделитель)
  - пробелы/табы/переносы → одиночный пробел

Использование:
    from src.agent.core.ocr_resolver import resolve, ResolveResult, find_alternative_values

    result = resolve(
        quote="Ca mg/l 171",
        field_value=171.0,
        ocr_text=ocr_cache_text,
    )
    # result.status == "ocr_match"

    # W-ENG-2: проверка конфликта источников
    alternatives = find_alternative_values(
        synonyms=["Ca", "vápník", "calcium"],
        ocr_text=ocr_cache_text,
        found_value=171.0,
    )
    # alternatives == [] → конфликта нет
    # alternatives == [185.0] → два значения в документе → engineer_question
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, Optional


# ── Типы ─────────────────────────────────────────────────────────────────────

StatusType = Literal["skip", "ocr_match", "generated_quote", "not_found", "ocr_empty", "alternative_unit"]
SourceType = Literal["ocr", "none"]

# Минимальное кол-во значимых (непробельных) символов в OCR чтобы считать его непустым.
# WHY: даже короткий тестовый OCR "Fe mg/l 0.0443" = 13 символов.
# Страницы с шумом содержат только спецсимволы: "<!-- page 1 -->\x00\x00 #####".
# Порог 5 отсекает реальный шум, не отсекает реальные данные.
_OCR_MIN_MEANINGFUL_CHARS = 5

# Минимальное кол-во буквенных токенов (≥2 букв) в OCR чтобы считать его семантически полезным.
# WHY (баг P1-B): doc19-N содержит только числа без заголовков — например "7,7\n86,0\n2,6\n..."
# Такой OCR проходит порог _OCR_MIN_MEANINGFUL_CHARS (есть цифры), но не содержит
# ни одного буквенного слова — верификатор не может найти в нём синонимы параметров.
# Результат: поля получают статус not_found вместо ocr_empty, Gemini text-fallback
# тоже не находит цитату в числовом шуме → data_error → запись в БД блокируется.
# Фикс: если OCR содержит <2 буквенных токена — считать его семантически пустым (ocr_empty),
# чтобы Vision-fallback получил шанс верифицировать через PNG.
_OCR_MIN_ALPHA_TOKENS = 2


@dataclass
class ResolveResult:
    """
    Результат попытки верифицировать цитату через OCR.

    status:     классификация ситуации (см. модуль-docstring)
    found_text: цитата если верификация прошла (или None)
    source:     'ocr' если нашли в тексте, 'none' если нет
    """
    status:     StatusType
    found_text: Optional[str]
    source:     SourceType


# ── Нормализация ──────────────────────────────────────────────────────────────

def _normalize(text: str) -> str:
    """
    Нормализует текст для нечёткого поиска:
      - нижний регистр
      - запятые → точки (десятичный разделитель)
      - любые пробельные символы → одиночный пробел
      - trim
    """
    text = text.lower()
    text = text.replace(",", ".")
    text = re.sub(r"[ \t\r\n]+", " ", text)
    return text.strip()


def _tokenize(text: str) -> list[str]:
    """
    Разбивает нормализованный текст на токены (слова и числа).
    Фильтрует служебные символы OCR (----, ±, KTJ-коды и т.п.).
    WHY: для токен-поиска нужны только значимые токены цитаты.
    """
    # Токены: последовательности букв, цифр, точек, слэшей, скобок
    tokens = re.findall(r"[a-záčďéěíňóřšťúůýžа-яА-ЯёЁ0-9][a-záčďéěíňóřšťúůýžа-яА-ЯёЁ0-9./°()%]*",
                        text)
    # Фильтруем токены которые являются только числами с NM-шумом (±, %%)
    return [t for t in tokens if t not in ("10.0", "35.0", "30.0", "15.0", "20.0")]


def _is_ocr_empty(ocr_text: str) -> bool:
    """
    Определяет является ли OCR «пустым» — не содержит полезного текста.

    Два условия (оба должны быть False чтобы OCR считался непустым):

    1. Символьный порог: после удаления HTML-комментариев и спецсимволов
       остаётся >= _OCR_MIN_MEANINGFUL_CHARS значимых символов.
       WHY: плохо отсканированные страницы дают: "<!-- page 1 -->\\n\\x00\\x00 #####"

    2. Буквенный порог: в OCR есть >= _OCR_MIN_ALPHA_TOKENS буквенных токенов (слова дл. >= 2).
       WHY (баг P1-B): doc19-N OCR содержит только числа без заголовков —
       например "7,7\n86,0\n2,6\n..." — это проходит символьный порог,
       но верификатор не может найти в нём синонимы вида "Ca", "Fe", "koliformní".
       Без этой проверки: not_found → data_error → блокировка записи в БД.
       С этой проверкой: ocr_empty → Vision-fallback → верная данные пишутся в БД.
    """
    # Условие 1: символьный порог
    cleaned = re.sub(r"<!--.*?-->", "", ocr_text, flags=re.DOTALL)
    cleaned = re.sub(r"[^\w\s]", " ", cleaned)
    meaningful = re.sub(r"\s+", "", cleaned)
    if len(meaningful) < _OCR_MIN_MEANINGFUL_CHARS:
        return True

    # Условие 2: буквенный порог — есть ли хоть какое-то слово (не только цифры)?
    # Буквенный токен: последовательность букв длиной >= 2 (отсекает "a", "%", шумовые буквы)
    alpha_tokens = re.findall(
        r"[a-záčďéěíňóřšťúůýž]{2,}",
        cleaned.lower(),
    )
    return len(alpha_tokens) < _OCR_MIN_ALPHA_TOKENS


# ── Верификация ───────────────────────────────────────────────────────────────

def _verify_quote(quote: str, ocr_text: str) -> bool:
    """
    Двухуровневая верификация цитаты в OCR.

    Уровень A — прямой поиск (быстрый):
      Нормализованная цитата как подстрока нормализованного OCR.
      Работает для линейных документов и точных совпадений.

    Уровень B — токен-поиск (для табличных OCR ALS):
      Все значимые токены цитаты присутствуют в OCR.
      WHY: в таблицах ALS Czech Republic значения и названия параметров
      разбиты по строкам в обратном порядке:
        "171\\nmg/l\\n...\\nCa\\nmg/l" → норм. → "171 mg/l ... ca mg/l"
      Цитата "Ca mg/l 171" не является подстрокой, но все токены
      {ca, mg/l, 171} присутствуют в OCR → верификация проходит.
    """
    norm_quote = _normalize(quote)
    norm_ocr   = _normalize(ocr_text)

    # Уровень A: прямой поиск
    if norm_quote in norm_ocr:
        return True

    # Уровень B: все токены цитаты присутствуют в OCR
    quote_tokens = _tokenize(norm_quote)
    ocr_tokens   = set(_tokenize(norm_ocr))

    if not quote_tokens:
        return False

    return all(t in ocr_tokens for t in quote_tokens)


# ── Основная функция ──────────────────────────────────────────────────────────

# ── Секционный анализ OCR ───────────────────────────────────────────────────

# Приоритет разделов документа (правило Томаша, engineer_decisions.md раздел 3).
# Меньший номер = выше приоритет.
# WHY: ZÁVĚR содержит финальные выводы инженера — всегда приоритетнее таблиц.
# narrative/výsledky — средний приоритет (нарративный текст документа).
# příloha — наименьший приоритет (приложения, схемы, чертежи).
SECTION_PRIORITY: dict[str, int] = {
    "závěr":      1,
    "záver":      1,   # словацкий вариант
    "závěry":     1,
    "doporučení": 2,
    "doporučenia": 2,  # словацкий
    "výsledky":   3,
    "výsledek":   3,
    "výsledky zkoušek": 3,
    "tabulka":    4,
    "příloha":    5,
    "priloha":    5,   # без диакритики
    "príloha":    5,   # словацкий
}


def _find_section(quote: str, ocr_text: str) -> tuple[str, int]:
    """
    Определяет из какого раздела OCR взята цитата.

    Алгоритм:
      1. Найти позицию начала цитаты в OCR-тексте (первые 40 символов).
      2. Найти последний заголовок Markdown (## ...) перед этой позицией.
      3. Сопоставить заголовок с SECTION_PRIORITY → вернуть (название, приоритет).

    Возвращает:
      (section_name, priority) — название раздела и его приоритет.
      ("narrative", 3)         — если заголовка нет (нарративный текст).
      ("unknown", 99)          — если цитата не найдена в OCR.

    WHY первые 40 символов: цитаты бывают длинными, но их начало уникально.
    Поиск всей цитаты может не совпасть из-за переносов строк в OCR.
    WHY нижний регистр при поиске заголовка: OCR может давать "ZÁVĚR" или "Závěr".
    """
    if not quote or not ocr_text:
        return "unknown", 99

    # Ищем позицию начала цитаты в оригинальном OCR (первые 40 символов, нижний регистр)
    # WHY оригинальный текст, не нормализованный: заголовки ## сохраняются в оригинальном тексте.
    # WHY нижний регистр quote[:40]: OCR может давать "завер" или "ЗАВЕР" независимо от регистра.
    search_fragment = quote.lower()[:40]
    ocr_lower = ocr_text.lower()
    pos = ocr_lower.find(search_fragment)
    if pos == -1:
        # Попытка с заменой запятой на точку (десятичный разделитель)
        search_fragment = search_fragment.replace(",", ".")
        pos = ocr_lower.find(search_fragment)
    if pos == -1:
        return "unknown", 99

    # Текст до позиции цитаты — точный срез
    text_before = ocr_text[:pos]

    # Ищем последний заголовок Markdown перед позицией цитаты
    headers = re.findall(r"#{1,3}\s+(.+?)(?:\n|$)", text_before)

    if not headers:
        # Нет заголовка перед цитатой → нарративный текст
        return "narrative", 3

    last_header = headers[-1].lower().strip()

    # Сопоставляем с таблицей приоритетов
    for keyword, priority in SECTION_PRIORITY.items():
        if keyword in last_header:
            return last_header, priority

    # Заголовок есть, но не в таблице → средний приоритет (нарративный)
    return last_header, 3


def find_alternative_values(
    synonyms:          list[str],
    ocr_text:          str,
    found_value:       float,
    window:            int = 5,
    boundary_synonyms: "list[str] | None" = None,
) -> list[float]:
    """
    Ищет конфликты источников: >1 разных числовых значений для параметра в OCR.

    WHY: один параметр может встречаться в двух разделах протокола
    ("Základní" и "Speciální rozbor") с разными числами.
    ocr_resolver.resolve() берёт первое совпадение и не замечает второе.
    Эта функция ищет ВСЕ вхождения и возвращает числа, отличающиеся от found_value.

    Параметры:
      synonyms    — список синонимов параметра (из FieldRule.synonyms)
      ocr_text    — полный OCR-текст документа
      found_value — значение которое уже нашёл resolver (его исключаем из результата)
      window      — кол-во строк вокруг синонима где ищем числа (по умолчанию 5)

    Возвращает:
      Список float-значений которые ОТЛИЧАЮТСЯ от found_value.
      Пустой список — конфликта нет (одно значение или одинаковые).

    Алгоритм:
      1. Разбиваем OCR на строки, нормализуем каждую.
      2. Для каждого синонима ищем строки-совпадения (нормализованные).
      3. В окне ±window строк вокруг совпадения извлекаем числа.
      4. Числа нормализуются (запятая → точка), сравниваются с found_value.
      5. Все уникальные числа ≠ found_value — это альтернативные значения.

    Примечания:
      - LOD-значения (<0.01, >200) не считаются конфликтами — они уже обработаны
        lod_rule/lol_rule до верификации.
      - Служебные числа OCR (15.0, 20.0 — порог прибора) отфильтрованы _tokenize().
      - Функция не вызывает LLM и не читает файлы — только анализирует текст.
    """
    if _is_ocr_empty(ocr_text):
        return []

    # Обрезаем OCR на первом вхождении раздела примечаний.
    # WHY: в протоколах ALS Czech Republic после таблицы результатов идёт раздел
    # "Poznámky k limitům" где синонимы параметров (Ca, Mg, Tvrdost...) встречаются
    # повторно как заголовки пояснений к лимитам. Числа рядом с ними — нормативные
    # пределы (30 mg/l, 40-80 mg/l), а не измеренные значения.
    # Решение: искать только в части OCR до первого маркера раздела примечаний.
    _NOTES_MARKERS = ("poznámky k limitům", "pozn. k limitům", "poznámky:", "poznámky k výsledkům")
    ocr_for_search = ocr_text
    ocr_lower = ocr_text.lower()
    for marker in _NOTES_MARKERS:
        pos = ocr_lower.find(marker)
        if pos != -1:
            ocr_for_search = ocr_text[:pos]
            break

    lines = ocr_for_search.split("\n")
    norm_lines = [_normalize(line) for line in lines]

    # Нормализованные синонимы для поиска
    norm_synonyms = [_normalize(s) for s in synonyms]

    # Нормализованные синонимы ДРУГИХ параметров — граница поиска (баг P2).
    # WHY: в линейных форматах (Benešov, KV) параметры идут строка за строкой.
    # При backward/forward поиске нужно остановиться как только встретили
    # синоним другого параметра — его числа нам не нужны.
    norm_boundary = [_normalize(s) for s in (boundary_synonyms or [])]

    # Множество строк-инексов где встретился синоним.
    # WHY точное совпадение (== или startswith):
    #   подстрочный поиск "mn" матчит "chsk-mn" и "tvrdost" матчит "tvrdost hořečnatá".
    #   В ALS OCR синоним всегда занимает всю строку (перевёрнутый формат) или начинает строку
    #   (линейный: "синоним единица значение").
    # Единицы измерения которые идут сразу после синонима в линейном OCR
    # WHY: "Tvrdost mg/l 4.83" — OK; "Tvrdost hořečnatá" — НЕ матчит
    _UNIT_TOKENS = {
        "mg/l", "ms/m", "mmol/l", "ktj/100ml", "ktj/ml",
        "mg", "ml", "l", "ms", "nm", "µg/l", "zfn",
    }

    def _synonym_matches_line(ns: str, norm_line: str) -> bool:
        """True если синоним точно совпадает со строкой (перевёрнутый ALS)
        или строка начинается с синонима + единица/число (линейный)."""
        if not ns:
            return False
        # Точное совпадение: строка целиком является синонимом (ALS перевёрнутый)
        if norm_line == ns:
            return True
        # Линейный формат: строка начинается с синонима, за ним пробел и единица или число
        # WHY: "Tvrdost mg/l 4.83" → OK; "Tvrdost hořečnatá ..." → следующее слово не единица → НЕ
        if norm_line.startswith(ns + " "):
            rest = norm_line[len(ns):].strip()
            first_token = rest.split()[0] if rest else ""
            if first_token in _UNIT_TOKENS or (first_token and first_token[0].isdigit()):
                return True
        return False

    match_indices: list[int] = []
    for i, norm_line in enumerate(norm_lines):
        for ns in norm_synonyms:
            if _synonym_matches_line(ns, norm_line):
                match_indices.append(i)
                break  # один синоним на строку достаточно

    if not match_indices:
        return []

    # Регулярное выражение для чисел (с точкой или запятой как разделителем)
    # WHY: \b не работает с запятыми, поэтому используем lookahead/behind
    _NUM_RE = re.compile(r"(?<![\d.])([0-9]+[.,][0-9]+|[0-9]+)(?![\d.])")

    # Порог сравнения чисел: два числа считаются одинаковыми если |a - b| < eps
    # WHY: 171.0 и 171,0 нормализуются одинаково, но float-арифметика может дать 170.9999...
    _EPS = 1e-6

    found_set: set[float] = set()

    for idx in match_indices:
        # WHY окно только вниз (idx .. idx+window):
        # В OCR-таблицах ALS Czech Republic структура подданных всегда сверху вниз:
        # параметр → единица → значение → статус.
        # Окно назад (до синонима) дало бы числа из предыдущего параметра.
        end = min(len(norm_lines), idx + window + 1)

        # Останавливаемся на новой странице (разделитель разделов)
        # WHY: "параметр одного раздела" не должно заполучить значение из другого раздела
        context_lines = []
        for j in range(idx, end):
            line = norm_lines[j]
            # Разделители разделов: смена страницы или горизонтальный разделитель
            if j > idx and ("<!-- page" in line or line.strip() == "----"):
                break
            # Новый синоним после текущего обрывает контекст
            # WHY: Fe не должно попасть в окно Ca если Fe стоит рядом
            if j > idx and any(ns and ns in line for ns in norm_synonyms):
                break
            context_lines.append(line)
        context = " ".join(context_lines)

        # Ищем значение параметра в обоих направлениях от синонима.
        # WHY: два формата OCR:
        #   ALS (перевёрнутый): ... → Limit → Výsledek → jednotka → LOQ → metoda → SYNONYM → ...
        #   Линейный:            SYNONYM → jednotka → Výsledek → ...
        # Числовая строка (чистое число): после _normalize() содержит только цифры, '<', '>' и точку.
        _NUMERIC_LINE_RE = re.compile(r"^[<>]?\s*[0-9]+([.,][0-9]+)?\s*$")

        # Коды методов ALS: стоят между LOQ и синонимом, при поиске назад нужно
        # пропустить следующее число (LOQ) и продолжать до Výsledek.
        _METHOD_CODE_RE = re.compile(r"^w-[a-z0-9]+")

        # SOP-коды (Benešov, KV и др.): жёсткая граница параметра.
        # WHY (баг P2): "железо" idx=66, backward встречает j=65 "sop 6" — граница!
        # За SOP-строкой j=62 "3" (лимит предыдущего параметра chem. spotř. kysl.) —
        # неимеет признака параметра и boundary_synonyms его не останавливает.
        # Но SOP-код есть в j=65 — до него не идём.
        _SOP_CODE_RE = re.compile(r"^sop\s+[\d.]+")

        # Единицы измерения: строки содержащие только единицу — не являются лейблом параметра.
        # WHY: при backward-поиске нужно отличить лейбл ('dusitany', 'e.coli') от единицы ('mg/l').
        # Лейбл параметра: строка из ≥2 буквенных токенов, не являющаяся кодом метода/SOP/единицей.
        _UNIT_LINE_RE = re.compile(
            r"^(?:mg/l|ms/m|mmol/l|ktj/100\s*ml|ktj/ml|zf\(n\)|mg\s+pt|µg/l|ug/l|ph|%|mh|nmh|dh)",
            re.IGNORECASE,
        )

        def _is_param_label(line: str) -> bool:
            """True если строка является лейблом параметра (граница чужого параметра при backward).

            Критерии:
              - содержит ≥2 буквенных токена (длиной ≥2 символа)
              - НЕ является единицей измерения (_UNIT_LINE_RE)
              - НЕ является кодом метода (W- или SOP)
              - НЕ является числовой строкой
            WHY (баг W-ALT-2/3): в PEAL-формате backward от 'koliformní bakterie'
            проходит строки '1', 'ktj/100 ml', '0', 'e.coli'.
            '0' — числовая строка, берётся как альтернатива ДО того как backward
            доходит до 'e.coli' (граница boundary). Лейбл-проверка на строке
            ПОСЛЕ числа решить эту задачу не может. Но при движении backward мы
            сначала встречаем '0', потом 'ktj/100 ml', потом 'e.coli' — нужно
            проверить: нет ли лейбла МЕЖДУ числом и синонимом текущего параметра.
            Решение: при нахождении числовой строки (j) проверить все строки
            j+1..start_idx-1 на наличие лейбла → если есть → число чужое, пропустить.
            """
            if not line or _NUMERIC_LINE_RE.match(line):
                return False
            if _METHOD_CODE_RE.match(line) or _SOP_CODE_RE.match(line):
                return False
            if _UNIT_LINE_RE.match(line):
                return False
            alpha_tokens = re.findall(r"[a-záčďéěíňóřšťúůýž]{2,}", line)
            return len(alpha_tokens) >= 1

        def _find_numeric_backward(start_idx: int) -> "re.Match | None":
            """Ищет первую числовую строку НАЗАД от start_idx, пропуская LOQ (после кода метода)."""
            skip_next_number = False
            for j in range(start_idx - 1, max(0, start_idx - window) - 1, -1):
                line = norm_lines[j]
                if "<!-- page" in line:
                    break
                if any(_synonym_matches_line(ns, line) for ns in norm_synonyms):
                    break
                # Граница P2: останавливаемся если строка содержит синоним другого параметра
                if norm_boundary and any(_synonym_matches_line(nb, line) for nb in norm_boundary):
                    break
                # NM-строки (процент неопределённости) — жёсткая граница при поиске назад.
                # WHY (баг P2): в формате KV/Benešov NM% стоит между значением
                # соседнего параметра и синонимом текущего:
                # "0.92" → "10%" → "vápník". Число за NM% чужое — останавливаемся.
                if "%" in line:
                    break
                # SOP-код (Benešov/KV): граница параметра — останавливаемся.
                # WHY (баг P2): backward перешагивает SOP-строку и подбирает лимит
                # предыдущего параметра (число без признака параметра).
                # SOP — жёсткая граница (в отличие от W-кода ALS где нужно продолжать до Výsledek).
                if _SOP_CODE_RE.match(line):
                    break
                # W-код ALS: пропускаем следующее число (LOQ), продолжаем до Výsledek.
                if _METHOD_CODE_RE.match(line):
                    skip_next_number = True
                    continue
                if _NUMERIC_LINE_RE.match(line):
                    if skip_next_number:
                        skip_next_number = False
                        continue
                    # Фикс W-ALT-2/3: проверяем строки между j и start_idx на лейбл чужого параметра.
                    # WHY: число может принадлежать соседнему параметру (e.g. 'e.coli → 0 → ktj → koliformní').
                    # Между j и start_idx всегда есть единица ('ktj/100 ml') и возможен лейбл ('e.coli').
                    # Единицы НЕ являются границей; лейблы — границей.
                    between_lines = norm_lines[j + 1:start_idx]
                    if any(_is_param_label(bl) for bl in between_lines):
                        break  # число принадлежит другому параметру
                    return _NUM_RE.search(line)
                skip_next_number = False
            return None

        def _find_numeric_forward(start_idx: int) -> "re.Match | None":
            """Ищет первую числовую строку ВПЕРЁД от start_idx, пропуская NM-строки (%)"""
            end = min(len(norm_lines), start_idx + window + 1)
            for j in range(start_idx + 1, end):
                line = norm_lines[j]
                if "<!-- page" in line or line.strip() == "----":
                    break
                if any(_synonym_matches_line(ns, line) for ns in norm_synonyms):
                    break
                # Граница P2: останавливаемся если строка содержит синоним другого параметра
                if norm_boundary and any(_synonym_matches_line(nb, line) for nb in norm_boundary):
                    break
                if "%" in line:
                    continue
                if _NUMERIC_LINE_RE.match(line):
                    return _NUM_RE.search(line)
            return None

        # Проверяем inline ПЕРВЫМ — если синоним и значение на одной строке.
        # WHY (баг P2): в линейных форматах (Benešov, KV) синоним, значение и лимит
        # стоят на одной строке: "železo mg/l 0.021 0.2 ± 5 % sop 10".
        # При поиске backward/forward окно ±5 захватывает числа соседних параметров.
        # Решение: если inline_match нашёл число прямо на строке синонима — берём его
        # и НЕ идём в backward/forward (избегаем false positives из соседних строк).
        inline_match = _NUM_RE.search(norm_lines[idx])
        first_match_line = ""
        if inline_match:
            first_match = inline_match
            first_match_line = norm_lines[idx]
        else:
            first_match = _find_numeric_backward(idx) or _find_numeric_forward(idx)
            # Запоминаем строку-источник через обратный поиск в OCR.
            # WHY: _find_numeric_backward/forward возвращают re.Match без строки.
            # Строка нужна для LOD-фильтра (баг W-ALT-1): '<0,050' нужно отличить от '154'.
            # Метод: находим строку в окне [индекс-window .. индекс+window] где first_match.group() есть подстрока.
            if first_match:
                raw_str = first_match.group(1)
                start = max(0, idx - window)
                end = min(len(norm_lines), idx + window + 1)
                for ln in norm_lines[start:end]:
                    if raw_str in ln:
                        first_match_line = ln
                        break
        if first_match:
            raw = first_match.group(1).replace(",", ".")
            try:
                val = float(raw)
                if abs(val - found_value) >= _EPS:
                    # Фикс LOD (баг W-ALT-1): если found_value == 0.0 (LOD уже применён)
                    # и строка-источник содержит '<', то val — это граница LOD, не альтернатива.
                    # WHY: документ PEAL: строка 'žélezo' → forward находит '<0,050' → val=0.05.
                    # found_value=0.0 (LOD сработал) — '<' в строке означает одна запись, не конфликт.
                    if not (abs(found_value) < _EPS and "<" in first_match_line):
                        found_set.add(val)
            except ValueError:
                pass

    if not found_set:
        return []

    # Фильтрация по приоритету раздела (H-AMB-1/2/3).
    # WHY: если found_value уже из ZÁVĚR (p=1), альтернатива из таблицы (p=3)
    # не является конфликтом: правило Томаша уже дало ответ.
    # Если found_value из таблицы, а альтернатива из ZÁVĚR — настоящий конфликт.
    # Равный приоритет — тоже конфликт.
    #
    # Приоритет вычисляется по позиции строки в массиве lines[]
    # (не через _find_section по значению, так как "185" в OCR может не найтись по строке "185.0").

    def _priority_at_line(idx: int) -> int:
        """Priority of section containing lines[idx]."""
        # Собираем текст от начала до этой строки (включительно) и ищем последний ## заголовок
        text_before = "\n".join(lines[:idx + 1])
        headers = re.findall(r"#{1,3}\s+(.+?)(?:\n|$)", text_before)
        if not headers:
            return 3  # нарратив
        last = headers[-1].lower().strip()
        for keyword, priority in SECTION_PRIORITY.items():
            if keyword in last:
                return priority
        return 3

    # Приоритет found_value: ищем тот match_index где inline == found_value.
    # WHY: если брать всегда первый idx, мы получим приоритет строки синонима в тексте,
    # даже если found_value реально взято из ZÁVĚR (второе вхождение синонима).
    main_priority = 99
    _EPS2 = 1e-6
    for _idx in match_indices:
        _inline = _NUM_RE.search(norm_lines[_idx])
        if _inline:
            try:
                _v = float(_inline.group(1).replace(",", "."))
                if abs(_v - found_value) < _EPS2:
                    main_priority = _priority_at_line(_idx)
                    break
            except ValueError:
                pass
    # Если inline не нашёл found_value — берём приоритет первого вхождения (приближение)
    if main_priority == 99 and match_indices:
        main_priority = _priority_at_line(match_indices[0])

    # Для каждой альтернативы находим индекс строки где она была найдена
    # (идём по match_indices и ищем тот idx где было найдено альтернативное число)
    # Берём мнимальный приоритет по всем idx где встречали данное значение
    # (= самый высокоприоритетный раздел где значение встречается).
    _EPS2 = 1e-6

    def _alt_priority(val: float) -> int:
        best = 99
        for idx in match_indices:
            # Проверяем inline: число на строке синонима
            inline = _NUM_RE.search(norm_lines[idx])
            if inline:
                try:
                    v = float(inline.group(1).replace(",", "."))
                    if abs(v - val) < _EPS2:
                        p = _priority_at_line(idx)
                        if p < best:
                            best = p
                except ValueError:
                    pass
                continue  # inline найден — дальше не ищем
            # Ищем в окне вокруг idx
            start = max(0, idx - window)
            end = min(len(lines), idx + window + 1)
            for j in range(start, end):
                if j == idx:
                    continue
                m = _NUM_RE.search(norm_lines[j])
                if m:
                    try:
                        v = float(m.group(1).replace(",", "."))
                        if abs(v - val) < _EPS2:
                            p = _priority_at_line(j)
                            if p < best:
                                best = p
                    except ValueError:
                        pass
        return best

    filtered = [
        val for val in found_set
        if _alt_priority(val) <= main_priority
    ]
    return sorted(filtered)


def resolve(
    quote:       Optional[str],
    field_value: Optional[float],
    ocr_text:    str,
) -> ResolveResult:
    """
    Определяет статус верификации цитаты по OCR-тексту.

    Параметры:
      quote       — цитата из processed.json (поле *_quote), может быть None
      field_value — числовое значение из processed.json, может быть None
      ocr_text    — полный текст OCR-кэша (все страницы)

    Возвращает ResolveResult со статусом, найденным текстом и источником.

    Приоритеты (строго по порядку):
      1. Оба null → skip
      2. OCR пустой/шум → ocr_empty
      3. quote == None, value != None → generated_quote
      4. Верификация прошла (A или B) → ocr_match
      5. Иначе → not_found
    """

    # ── 1: skip ──────────────────────────────────────────────────────────────
    if quote is None and field_value is None:
        return ResolveResult(status="skip", found_text=None, source="none")

    # ── 2: OCR пустой ────────────────────────────────────────────────────────
    if _is_ocr_empty(ocr_text):
        return ResolveResult(status="ocr_empty", found_text=None, source="none")

    # ── 3: значение есть, цитата отсутствует ─────────────────────────────────
    if quote is None and field_value is not None:
        return ResolveResult(status="generated_quote", found_text=None, source="none")

    # ── 4 & 5: верификация цитаты ────────────────────────────────────────────
    assert quote is not None

    if _verify_quote(quote, ocr_text):
        return ResolveResult(status="ocr_match", found_text=quote, source="ocr")

    return ResolveResult(status="not_found", found_text=None, source="none")
