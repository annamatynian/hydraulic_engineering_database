"""
verifier.py — water-специфичный верификатор (план Б).

Архитектура (два шага, без круговой логики):

  ШАГ 1 — детерминированный (ocr_resolver):
    Для каждого из 7 полей вызывается ocr_resolver.resolve().
    Он независимо ищет цитату в OCR/PDF-тексте и проверяет число.
    Результат: skip / ocr_match / generated_quote / not_found / ocr_empty.
    LLM на этом шаге НЕ участвует.

  ШАГ 2 — семантический fallback (Gemini), только для not_found полей:
    Если resolver не нашёл цитату (нестандартный синоним, табуляция,
    другой порядок слов) — вызываем Gemini с фокусным вопросом:
    "Найди в этом OCR текст для поля X со значением Y".
    Gemini возвращает найденный фрагмент или null.
    Если нашёл → ocr_match. Если нет → остаётся not_found.

  WHY так правильно:
    Старая архитектура: found_text = quote_text из JSON (тот же экстрактор).
    Это круговая логика — согласованная галлюцинация (значение + цитата оба
    неверные) не обнаруживалась никогда.
    Новая архитектура: found_text берётся ТОЛЬКО из реального OCR/PDF текста.
    Gemini используется как помощник поиска, а не как судья.

  Случай без OCR-кэша:
    orchestrator._find_ocr_cache() уже делает fallback на parse_pdf().
    Верификатор получает текст и не знает откуда он — прозрачно.
    Если оба источника недоступны → ocr_text = "" → ocr_empty → data_error
    → отчёт Томашу. Нельзя верифицировать по воздуху.

Использование:
    from src.agent.water.verifier import verify_sample

    result = verify_sample(sample_dict, ocr_text)
    for mismatch in result.mismatches:
        error = classify(mismatch)
        ...
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from src.agent.core.classifier import FieldMismatch
from src.agent.core.ocr_resolver import ResolveResult, resolve, find_alternative_values
from src.agent.water.field_rules import WATER_FIELD_RULES
from src.agent.water.protocol_rules import WATER_PROTOCOL_RULES, find_protocol_pattern_in_ocr
from src.extract import _call_api, _provider


# ── Константы ─────────────────────────────────────────────────────────────────

_ROOT               = Path(__file__).parent.parent.parent.parent
_FALLBACK_PROMPT    = _ROOT / "prompts" / "v2_water_fallback.txt"
_PROTOCOL_FALLBACK_PROMPT = _ROOT / "prompts" / "v2_water_protocol_fallback.txt"

MAX_EMPTY_RETRIES   = 3
EMPTY_RETRY_DELAY   = 10


# ── Выходная структура ────────────────────────────────────────────────────────

@dataclass
class VerifyResult:
    """
    Результат верификации одного образца.

    mismatches — список FieldMismatch для каждого поля образца
    errors     — технические ошибки (поломанный JSON, API timeout, ...)
    """
    mismatches: list[FieldMismatch] = field(default_factory=list)
    errors:     list[str]           = field(default_factory=list)

    @property
    def has_errors(self) -> bool:
        return len(self.errors) > 0


# ── ШАГ 1: детерминированная верификация через ocr_resolver ──────────────────

def _check_alternative_unit_in_ocr(rule, ocr_text: str) -> Optional[str]:
    """
    W-ENG-3: проверяет наличие синонима параметра рядом с несовместимой единицей в OCR.

    Запускается только при skip (оба null) и наличии alternative_units у поля.
    Возвращает найденную единицу если нашла, None если нет.

    WHY окно из 5 строк: в OCR таблиц ALS Czech Republic параметры
    разбиты по колонкам на отдельные строки. Например:
      'Mn\nW-METMSFX6\nµg/l\n0.50\n----\n29.4'
    Синоним 'Mn' и единица 'µg/l' на разных строках — построчная проверка не работает.
    Поэтому ищем единицу в окне из 5 строк после нахождения синонима.
    """
    if not rule.alternative_units or not ocr_text:
        return None
    lines = ocr_text.splitlines()
    for i, line in enumerate(lines):
        line_lower = line.lower()
        has_synonym = any(s.lower() in line_lower for s in rule.synonyms)
        if not has_synonym:
            continue
        # Проверяем окно из 5 строк вокруг строки с синонимом
        window_start = max(0, i - 2)
        window_end = min(len(lines), i + 5)
        window = " ".join(lines[window_start:window_end]).lower()
        for alt_unit in rule.alternative_units:
            if alt_unit.lower() in window:
                return alt_unit
    return None


def _resolve_all_fields(sample: dict, ocr_text: str) -> list[FieldMismatch]:
    """
    Для каждого из 7 полей вызывает ocr_resolver.resolve().

    Возвращает список FieldMismatch — по одному на поле.
    Никакого LLM — только детерминированный поиск в тексте.
    """
    mismatches = []
    for field_name, rule in WATER_FIELD_RULES.items():
        json_value = sample.get(field_name)
        quote_text = sample.get(rule.quote_field)

        resolve_result = resolve(
            quote=quote_text,
            field_value=json_value,
            ocr_text=ocr_text,
        )

        # W-ENG-2: ищем альтернативные значения только если цитата верифицирована
        # WHY: при skip/not_found/ocr_empty искать альтернативы бессмысленно
        alternative_values: list = []
        if resolve_result.status == "ocr_match" and json_value is not None:
            # Собираем синонимы всех ДРУГИХ полей для использования как boundary
            # WHY (баг P2): предотвращает попадание чисел соседних параметров в окно поиска
            other_synonyms = [
                s
                for fn, r in WATER_FIELD_RULES.items()
                for s in r.synonyms
                if fn != field_name
            ]
            alternative_values = find_alternative_values(
                synonyms=rule.synonyms,
                ocr_text=ocr_text,
                found_value=json_value,
                boundary_synonyms=other_synonyms,
            )

        # W-ENG-3: при skip проверяем несовместимую единицу в OCR
        if resolve_result.status == "skip" and rule.alternative_units:
            found_unit = _check_alternative_unit_in_ocr(rule, ocr_text)
            if found_unit:
                print(f"[verifier] W-ENG-3: '{field_name}' найден в OCR с единицей {found_unit} "
                      f"— несовместимо с полем {rule.unit} → engineer_question", flush=True)
                resolve_result = ResolveResult(
                    status="alternative_unit",
                    found_text=found_unit,
                    source="ocr",
                )

        mismatches.append(FieldMismatch(
            field_name=field_name,
            json_value=json_value,
            quote_text=quote_text,
            resolve_result=resolve_result,
            field_rule=rule,
            alternative_values=alternative_values,
        ))

    return mismatches


# ── ШАГ 2: Gemini-fallback только для not_found полей ────────────────────────

def _build_fallback_prompt(not_found_fields: list[FieldMismatch], ocr_text: str) -> str:
    """
    Строит фокусный промпт для Gemini.

    Передаёт только not_found поля — не весь образец.
    WHY: чем меньше контекст, тем точнее ответ и меньше галлюцинаций.
    """
    if not _FALLBACK_PROMPT.exists():
        raise FileNotFoundError(f"Промпт fallback не найден: {_FALLBACK_PROMPT}")

    template = _FALLBACK_PROMPT.read_text(encoding="utf-8")

    # Строим список полей для поиска
    fields_to_find = []
    for m in not_found_fields:
        fields_to_find.append({
            "field":      m.field_name,
            "value":      m.json_value,
            "quote":      m.quote_text,
            "unit":       m.field_rule.unit,
            "synonyms":   m.field_rule.synonyms,
        })

    fields_json = json.dumps(fields_to_find, ensure_ascii=False, indent=2)
    prompt = template.replace("{FIELDS_TO_FIND_JSON}", fields_json)
    prompt = prompt.replace("{OCR_TEXT}", ocr_text)
    return prompt


@dataclass
class _FallbackItem:
    """Результат одного поля из ответа Gemini-fallback."""
    found_text:  Optional[str]   = None
    read_value:  Optional[float] = None  # только для Vision-режима (Решение C)
    alt_value:   Optional[float] = None  # P3/W-ENG-2: второе значение параметра в документе


def _parse_fallback_response(
    response:    str,
    fields:      list[FieldMismatch],
    vision_mode: bool = False,
) -> "dict[str, _FallbackItem]":
    """
    Парсит ответ Gemini-fallback.

    Текстовый режим:
      {"found": [{"field": "Ca_mg_l", "found_text": "vápník mg/l 160"}, ...]}

    Vision-режим (Решение C — независимое чтение):
      {"found": [{"field": "Ca_mg_l", "read_value": 160.0, "found_text": "vápník 160 mg/l"}, ...]}
      read_value — прочитанное значение, НЕ ожидаемое.

    При поломанном JSON → все поля остаются пустыми (безопасный fallback).
    """
    result: dict[str, _FallbackItem] = {m.field_name: _FallbackItem() for m in fields}

    try:
        clean = response.strip()
        if clean.startswith("```"):
            clean = clean.split("\n", 1)[-1]
            clean = clean.rsplit("```", 1)[0]
        data = json.loads(clean)
    except json.JSONDecodeError as e:
        print(f"[verifier] WARN: fallback JSON-парсинг упал: {e}", flush=True)
        return result

    for item in data.get("found", []):
        field_name = item.get("field", "")
        if field_name not in result:
            continue
        found_text = item.get("found_text") or None
        read_value = None
        alt_value  = None
        if vision_mode:
            rv = item.get("read_value")
            if rv is not None:
                try:
                    read_value = float(rv)
                except (TypeError, ValueError):
                    read_value = None
            av = item.get("alt_value")
            if av is not None:
                try:
                    alt_value = float(av)
                except (TypeError, ValueError):
                    alt_value = None
        result[field_name] = _FallbackItem(found_text=found_text, read_value=read_value, alt_value=alt_value)

    return result


def _vision_values_match(json_value: Optional[float], read_value: Optional[float],
                         tol: float = 0.02) -> bool:
    """
    Сравнивает json_value (из парсера) с read_value (прочитанным Vision независимо).

    Допуск 2% для чисел > 0 (погрешность OCR/округления).
    Для нулей и null — точное совпадение.
    """
    if json_value is None and read_value is None:
        return True
    if json_value is None or read_value is None:
        return False
    if json_value == 0.0 and read_value == 0.0:
        return True
    if json_value == 0.0 or read_value == 0.0:
        return False
    return abs(json_value - read_value) / max(abs(json_value), abs(read_value)) <= tol


def _build_vision_prompt(fields: list[FieldMismatch], sample_context: Optional[dict] = None) -> str:
    """
    Строит промпт для Gemini Vision (Решение C — независимое чтение).

    КЛЮЧЕВОЕ ИЗМЕНЕНИЕ (Решение C): вместо «найди число X в изображении»
    спрашиваем «прочитай строку параметра Y и верни что там написано».

    WHY: старый подход — поиск конкретного числа — приводил к самоподтверждению.
    Gemini искал, например, «0.007» и находил его в какой-то строке, даже если
    это была другая строка таблицы. Верификатор подтверждал неверное значение.

    Новый подход — независимое чтение: Gemini не знает ожидаемого значения.
    Он читает строку параметра и возвращает что там написано.
    Мы сами сравниваем прочитанное с json_value — если расходятся, data_error.

    sample_context (универсальный механизм multi-column):
      При документах с несколькими образцами в отдельных столбцах передаём
      идентификаторы столбца: sample_id, nazev_vzorku, datum_odberu.
      Gemini использует их чтобы найти правильный столбец ПЕРЕД чтением значений.
      WHY универсально: работает для любого документа с несколькими образцами —
      не только doc19-N. Если sample_context=None или документ однообразцовый —
      секция не добавляется, обратная совместимость полная.

    Результат в JSON: ключ "read_value" (float или null) + "found_text" (цитата).
    """
    fields_to_read = []
    for m in fields:
        fields_to_read.append({
            "field":    m.field_name,
            "unit":     m.field_rule.unit,
            "synonyms": m.field_rule.synonyms,
            # НЕ передаём json_value — модель не должна знать ожидаемое значение
        })

    fields_json = json.dumps(fields_to_read, ensure_ascii=False, indent=2)

    # Строим секцию идентификации столбца если есть контекст образца
    column_section = ""
    if sample_context:
        ctx_json = json.dumps(sample_context, ensure_ascii=False, indent=2)
        column_section = (
            "\nSAMPLE IDENTIFICATION (CRITICAL):\n"
            "This document contains MULTIPLE samples in separate columns.\n"
            "You MUST read values ONLY from the column belonging to this specific sample.\n"
            "Identify the correct column by matching its header to these identifiers:\n"
            f"{ctx_json}\n"
            "Match lab number (Lab. číslo), sample name, or date to find the right column.\n"
            "Then read ALL parameter values exclusively from that column. NEVER mix columns.\n"
        )

    return (
        "You are an independent reader of a water analysis laboratory report image.\n"
        "Your task: for each parameter below, find its row in the table and read its value.\n"
        "You do NOT know what value is expected — read what is actually written in the document.\n"
        f"{column_section}\n"
        "CRITICAL RULES:\n"
        "1. Find the parameter by its name (synonyms list). Look at the EXACT row for that parameter.\n"
        "2. Read the numeric value from that row only. NEVER take a value from a different row.\n"
        "3. If the value is '<X' (below detection limit), return read_value: 0.0 and found_text with the '<X' notation.\n"
        "4. If the parameter row is not found in the image, return read_value: null and found_text: null.\n"
        "5. Return found_text as the literal text of that row: parameter_name + value + unit.\n"
        "6. After reading the primary value, check if the SAME parameter appears elsewhere in the document\n"
        "   with a DIFFERENT numeric value (e.g. in a different section or table). If yes, return that\n"
        "   second value as alt_value. If no second value exists, return alt_value: null.\n\n"
        f"Parameters to read:\n{fields_json}\n\n"
        "Return ONLY valid JSON, no markdown, no explanation:\n"
        '{"found": [{"field": "<field_name>", "read_value": <number or null>, "found_text": "<row text or null>", "alt_value": <number or null>}]}'
    )


def _is_vision_ocr_for_verifier(ocr_text: str) -> bool:
    """
    True если OCR непустой, но не содержит ни одного синонима из WATER_FIELD_RULES.

    WHY (баг P1-B): doc19-N OCR содержит "Strana 1/1\nAkce:\n7,7\n86,0\n..."
    Слова "strana" и "akce" проходят _is_ocr_empty(), поэтому поля
    получают статус not_found вместо ocr_empty.
    При этом _gemini_fallback() выбирал use_vision=False и пытался искать
    цитату в числовом шуме → не находил → data_error.
    Фикс: если OCR семантически бесполезен (нет синонимов параметров) —
    использовать Vision-fallback если есть PNG.
    """
    ocr_lower = ocr_text.lower()
    for rule in WATER_FIELD_RULES.values():
        for syn in rule.synonyms:
            if syn.lower() in ocr_lower:
                return False
    return True


def _gemini_fallback(
    not_found_fields: list[FieldMismatch],
    ocr_text:         str,
    page_images:      "dict[int, bytes] | None" = None,
    sample_context:   "dict | None" = None,
) -> list[FieldMismatch]:
    # sample_context передаётся в _build_vision_prompt для multi-column документов.
    # WHY хранить как нелокальную переменную: функция разветвляется (один/несколько
    # PNG вызовов) и в обоих ветках нужен один и тот же контекст.
    _sample_context = sample_context
    """
    Вызывает Gemini для полей которые ocr_resolver не нашёл.

    Режимы работы:
      A) OCR-текст есть (not_found): Gemini ищет цитату в тексте OCR.
         Полезно при нестандартных синонимах, табуляции, другом порядке слов.
      B) OCR пустой + PNG есть (ocr_empty): Gemini Vision читает PNG напрямую.
         Единственный способ верифицировать цитаты когда RapidOCR недоступен.

    WHY Vision-режим не нарушает архитектуру:
      w_ingest.py уже использует точно такой же паттерн:
      parse_pdf() → page_images → _call_api(page_images=...) → Gemini видит PNG.
      Цитаты в w_doc7.water.processed.json уже визуально верифицированы в самом ехт.
      Верификация через Vision — то же по качеству, не ниже.
    """
    provider = _provider()

    # Выбираем режим: Vision если OCR пустой/сломан и PNG есть, иначе текст
    # WHY _is_ocr_empty а не ocr_text.strip(): OCR-кэш после сбоя содержит
    # "<!-- page 1: OCR FAILED -->" — непустая строка, но бесполезный шум.
    from src.agent.core.ocr_resolver import _is_ocr_empty
    use_vision = bool(page_images) and (_is_ocr_empty(ocr_text) or _is_vision_ocr_for_verifier(ocr_text))

    if use_vision:
        prompt = _build_vision_prompt(not_found_fields, sample_context=_sample_context)
        imgs   = page_images
        print(f"[verifier] Vision-режим: OCR сломан, передаю {len(imgs)} PNG в Gemini",  # type: ignore[arg-type]
              flush=True)
    else:
        try:
            prompt = _build_fallback_prompt(not_found_fields, ocr_text)
        except FileNotFoundError as e:
            print(f"[verifier] WARN: {e} — пропускаю fallback", flush=True)
            return not_found_fields
        imgs = None

    # Vision с несколькими страницами: постраничные вызовы + мерж found[]
    # WHY: Gemini при 2+ PNG путает строки между страницами (та же проблема что и в парсере).
    # Решение: каждая страница отдельным вызовом, found[] агрегируются: первое не-null read_value побеждает.
    if use_vision and imgs and len(imgs) > 1:
        page_indices = sorted(imgs.keys())
        print(
            f"[verifier] Vision постранично: {len(page_indices)} PNG — "
            f"вызовы по одной странице",
            flush=True,
        )
        # Собираем ответы всех страниц в общий found_map: первое не-null read_value пользуется
        merged_found: dict[str, _FallbackItem] = {m.field_name: _FallbackItem() for m in not_found_fields}
        for page_idx in page_indices:
            single_page = {page_idx: imgs[page_idx]}
            page_response = ""
            for attempt in range(1, MAX_EMPTY_RETRIES + 1):
                try:
                    page_response = _call_api(
                        prompt, provider=provider,
                        page_images=single_page,
                        label=f"[Verifier-p{page_idx+1}]",
                    )
                    if page_response and page_response.strip():
                        break
                except Exception as e:
                    print(f"[verifier] WARN: Vision стр. {page_idx+1} ошибка (попытка {attempt}): {e}", flush=True)
                if attempt < MAX_EMPTY_RETRIES:
                    time.sleep(EMPTY_RETRY_DELAY)
            if not page_response or not page_response.strip():
                continue
            page_found = _parse_fallback_response(page_response, not_found_fields, vision_mode=True)
            for field_name, item in page_found.items():
                existing = merged_found[field_name]
                # Первое не-null read_value побеждает (null возникает если параметр не нашёлся на этой странице)
                if existing.read_value is None and item.read_value is not None:
                    merged_found[field_name] = item
                elif existing.found_text is None and item.found_text is not None:
                    merged_found[field_name] = _FallbackItem(
                        found_text=item.found_text,
                        read_value=existing.read_value,
                    )
        found_map = merged_found
    else:
        # Один вызов (одна страница или текстовый режим)
        response = ""
        for attempt in range(1, MAX_EMPTY_RETRIES + 1):
            try:
                response = _call_api(prompt, provider=provider,
                                     page_images=imgs, label="[Verifier-fallback]")
                if response and response.strip():
                    break
            except Exception as e:
                print(f"[verifier] WARN: fallback API ошибка (попытка {attempt}): {e}",
                      flush=True)
            if attempt < MAX_EMPTY_RETRIES:
                print(f"[verifier] Повтор fallback через {EMPTY_RETRY_DELAY} с...",
                      flush=True)
                time.sleep(EMPTY_RETRY_DELAY)

        if not response or not response.strip():
            print("[verifier] WARN: fallback вернул пустой ответ — поля остаются not_found",
                  flush=True)
            return not_found_fields

        found_map = _parse_fallback_response(response, not_found_fields, vision_mode=use_vision)

    updated = []
    for m in not_found_fields:
        item = found_map.get(m.field_name, _FallbackItem())

        if use_vision and item.found_text is not None:
            # Решение C: независимое чтение — сравниваем с json_value
            if _vision_values_match(m.json_value, item.read_value):
                print(f"[verifier] Vision прочитал '{m.field_name}': {item.read_value} "
                      f"— совпадает с JSON ({m.json_value}) ✓", flush=True)
                # P3/W-ENG-2: если Vision нашёл второе значение — сигнализируем конфликт
                alt_vals = [item.alt_value] if item.alt_value is not None else []
                if alt_vals:
                    print(f"[verifier] Vision нашёл alt_value={item.alt_value} для '{m.field_name}' — W-ENG-2", flush=True)
                updated.append(FieldMismatch(
                    field_name=m.field_name,
                    json_value=m.json_value,
                    quote_text=m.quote_text,
                    resolve_result=ResolveResult(
                        status="ocr_match",
                        found_text=item.found_text,
                        source="ocr",
                    ),
                    field_rule=m.field_rule,
                    alternative_values=alt_vals,
                ))
            else:
                # Расхождение: Vision прочитал другое значение → data_error
                print(f"[verifier] Vision прочитал '{m.field_name}': {item.read_value} "
                      f"— РАСХОЖДЕНИЕ с JSON ({m.json_value}) → data_error", flush=True)
                updated.append(FieldMismatch(
                    field_name=m.field_name,
                    json_value=m.json_value,
                    quote_text=m.quote_text,
                    resolve_result=ResolveResult(
                        status="not_found",
                        found_text=item.found_text,
                        source="ocr",
                    ),
                    field_rule=m.field_rule,
                ))
        elif not use_vision and item.found_text:
            # Текстовый режим — поведение без изменений
            print(f"[verifier] fallback (ocr) нашёл '{m.field_name}': {item.found_text!r}",
                  flush=True)
            updated.append(FieldMismatch(
                field_name=m.field_name,
                json_value=m.json_value,
                quote_text=m.quote_text,
                resolve_result=ResolveResult(
                    status="ocr_match",
                    found_text=item.found_text,
                    source="ocr",
                ),
                field_rule=m.field_rule,
            ))
        else:
            # Gemini не нашёл строку параметра — остаётся not_found
            updated.append(m)

    return updated


# ── LLM-верификация для строковых полей protokol ──────────────────────────

@dataclass
class _ProtocolLLMItem:
    """Результат одного поля из ответа LLM-верификации протокола."""
    verdict:    str             = "not_found"   # confirmed | mismatch | not_found
    found_text: Optional[str]  = None


def _protocol_llm_fallback(
    fields_to_verify: list[tuple[str, object]],
    ocr_text: str,
    page_images: "dict[int, bytes] | None" = None,
) -> dict[str, _ProtocolLLMItem]:
    """
    Вызывает LLM для семантической верификации строковых полей блока protokol.

    Используется для полей verify_method="llm" или "both" при not_found после regex.

    Логика:
      - Передаём LLM: поля с их json_value + OCR-текст.
      - LLM проверяет что json_value соответствует содержимому документа.
      - Возвращает verdict: confirmed / mismatch / not_found + found_text.

    Политика вердиктов:
      confirmed  → ocr_match (значение подтверждено)
      mismatch   → data_error (LLM нашёл несоответствие — требует проверки)
      not_found  → skip (поле отсутствует в документе)

    WHY отдельная функция от _gemini_fallback:
      Числовые поля: LLM ищет цитату содержащую число.
      Строковые поля протокола: LLM проверяет семантическое соответствие
      (например "VAK Kroměříž" == "Vodovody a kanalizace Kroměříž, a.s.").
      Разные промпты, разные ответные форматы — единый _gemini_fallback
      стал бы слишком сложным.
    """
    result: dict[str, _ProtocolLLMItem] = {}
    for fname, _ in fields_to_verify:
        result[fname] = _ProtocolLLMItem()

    if not _PROTOCOL_FALLBACK_PROMPT.exists():
        print(f"[verifier] WARN: промпт протокола LLM не найден: {_PROTOCOL_FALLBACK_PROMPT}",
              flush=True)
        return result

    template = _PROTOCOL_FALLBACK_PROMPT.read_text(encoding="utf-8")

    fields_payload = [
        {"field": fname, "json_value": str(jval) if jval is not None else None}
        for fname, jval in fields_to_verify
    ]
    fields_json = json.dumps(fields_payload, ensure_ascii=False, indent=2)

    prompt = template.replace("{FIELDS_JSON}", fields_json)
    prompt = prompt.replace("{OCR_TEXT}", ocr_text)

    provider = _provider()
    response = ""
    for attempt in range(1, MAX_EMPTY_RETRIES + 1):
        try:
            response = _call_api(prompt, provider=provider, page_images=page_images, label="[Verifier-protocol-llm]")
            if response and response.strip():
                break
        except Exception as e:
            print(f"[verifier] WARN: protocol LLM ошибка (попытка {attempt}): {e}", flush=True)
        if attempt < MAX_EMPTY_RETRIES:
            time.sleep(EMPTY_RETRY_DELAY)

    if not response or not response.strip():
        print("[verifier] WARN: protocol LLM вернул пустой ответ", flush=True)
        return result

    # Парсим ответ
    try:
        clean = response.strip()
        if clean.startswith("```"):
            clean = clean.split("\n", 1)[-1]
            clean = clean.rsplit("```", 1)[0]
        data = json.loads(clean)
    except json.JSONDecodeError as e:
        print(f"[verifier] WARN: protocol LLM JSON-парсинг упал: {e}", flush=True)
        return result

    for item in data.get("results", []):
        fname   = item.get("field", "")
        verdict = item.get("verdict", "not_found")
        ftext   = item.get("found_text") or None
        if fname in result:
            result[fname] = _ProtocolLLMItem(verdict=verdict, found_text=ftext)

    return result


# ── Верификация блока protokol ───────────────────────────────────────────────

def verify_protocol(protokol: dict, ocr_text: str, page_images: "dict[int, bytes] | None" = None) -> list[FieldMismatch]:
    """
    Верифицирует блок `protokol` из processed.json.

    Логика по verify_method поля:

      "regex" (например cislo_protokolu):
        - Только детерминированный поиск find_protocol_pattern_in_ocr().
        - LLM не вызывается.

      "both" (например datum_vystaveni, datum_odberu):
        - Сначала детерминированный поиск.
        - Если not_found → LLM-fallback.

      "llm" (например laborator, zakaznik, misto_odberu):
        - Сразу LLM-верификация, детерминированный поиск пропускается.
        - LLM проверяет семантическое соответствие json_value и оригинала.

    Политика вердиктов после LLM:
      confirmed  → ocr_match
      mismatch   → not_found (для classifier → data_error)
      not_found  → skip (если не required) или not_found (если required)

    WHY возвращаем list[FieldMismatch]:
      Переиспользуем classify() и AgentLogWriter из оркестратора без изменений.
      FieldMismatch.field_rule=None допустим — classifier проверяет это.
    """
    mismatches: list[FieldMismatch] = []

    # Собираем LLM-поля: единый вызов для всех llm/both-полей с не-null значением
    # WHY пакетный вызов: один LLM-контекст для всех полей — точнее и дешевле по токенам.
    llm_fields_to_call: list[tuple[str, object]] = []

    # Первый проход: regex для regex/both полей
    regex_results: dict[str, str] = {}  # field_name → status (ocr_match | not_found | skip | generated_quote)
    regex_fragments: dict[str, Optional[str]] = {}

    for field_name, rule in WATER_PROTOCOL_RULES.items():
        json_value = protokol.get(field_name)
        vm = rule.verify_method

        if vm in ("regex", "both"):
            found_fragment = find_protocol_pattern_in_ocr(rule, ocr_text)
            regex_fragments[field_name] = found_fragment

            if json_value is None:
                if rule.required and found_fragment:
                    regex_results[field_name] = "generated_quote"
                else:
                    regex_results[field_name] = "skip"
            else:
                regex_results[field_name] = "ocr_match" if found_fragment else "not_found"

        elif vm == "llm":
            regex_results[field_name] = "llm_pending"  # заполнитель
            regex_fragments[field_name] = None

    # Определяем какие поля идут в LLM:
    for field_name, rule in WATER_PROTOCOL_RULES.items():
        json_value = protokol.get(field_name)
        vm = rule.verify_method
        regex_st = regex_results.get(field_name, "")

        if json_value is not None and vm == "llm":
            llm_fields_to_call.append((field_name, json_value))
        elif json_value is not None and vm == "both" and regex_st == "not_found":
            # regex не нашёл — пробуем LLM
            llm_fields_to_call.append((field_name, json_value))
        elif json_value is not None and vm == "regex" and regex_st == "not_found" and page_images:
            # WHY: при Vision-документах OCR содержит только числа — regex не находит
            # текстовые паттерны (например "135934" есть в PDF-заголовке, но не в кэше).
            # Если есть PNG — добавляем в LLM чтобы верифицировать через изображение.
            llm_fields_to_call.append((field_name, json_value))

    # LLM-вызов (единый для всех полей)
    # WHY Vision-fallback для протокола: при Vision-документах (числовой OCR)
    # текстовый LLM получает "Strana 1/1\nAkce:\n7,7..." — бесполезный шум.
    # LLM не может найти "Monitoring, s.r.o." в строке "7,7 86,0" → not_found → data_error.
    # Решение: если OCR бесполезен и есть PNG — передаём изображение в LLM напрямую.
    # Промпт тот же (_PROTOCOL_FALLBACK_PROMPT), но добавляем page_images к запросу.
    llm_results: dict[str, _ProtocolLLMItem] = {}
    _use_vision_for_protocol = (
        bool(page_images)
        and bool(llm_fields_to_call)
        and _is_vision_ocr_for_verifier(ocr_text)
    )
    if llm_fields_to_call and (ocr_text.strip() or _use_vision_for_protocol):
        print(
            f"[verifier] protokol LLM-верификация: {[f for f, _ in llm_fields_to_call]}"
            + (" [Vision]" if _use_vision_for_protocol else ""),
            flush=True,
        )
        llm_results = _protocol_llm_fallback(
            llm_fields_to_call,
            ocr_text,
            page_images=page_images if _use_vision_for_protocol else None,
        )

    # Сборка итоговых FieldMismatch
    for field_name, rule in WATER_PROTOCOL_RULES.items():
        json_value = protokol.get(field_name)
        vm = rule.verify_method
        regex_st = regex_results.get(field_name, "skip")
        found_frag = regex_fragments.get(field_name)
        llm_item = llm_results.get(field_name)

        if json_value is None:
            # null-значение: prompt_error если regex нашёл и required, иначе skip
            final_status = regex_st if regex_st in ("generated_quote", "skip") else "skip"
            if vm == "llm" and rule.required:
                # LLM не запускался (нет json_value) — skip допустим только если поле действительно отсутствует
                # — classifier ответит за это
                final_status = "skip"
            if final_status == "generated_quote":
                print(
                    f"[verifier] protokol.{field_name}: null в JSON, "
                    f"но в OCR найден паттерн '{found_frag}' → prompt_error",
                    flush=True,
                )
            mismatches.append(FieldMismatch(
                field_name=f"protokol.{field_name}",
                json_value=None,
                quote_text=found_frag,
                resolve_result=ResolveResult(
                    status=final_status,
                    found_text=found_frag,
                    source="ocr",
                ),
                field_rule=None,
            ))

        else:
            # Значение есть
            if vm == "regex":
                # В обычном случае: результат regex.
                # При Vision-fallback (regex_st==not_found + llm_item есть): используем LLM.
                if llm_item is not None and regex_st == "not_found":
                    if llm_item.verdict == "confirmed":
                        final_status = "ocr_match"
                        final_frag   = llm_item.found_text
                        print(f"[verifier] protokol.{field_name}: Vision LLM подтвердил '{json_value}' → ocr_match",
                              flush=True)
                    else:
                        final_status = regex_st
                        final_frag   = found_frag
                else:
                    final_status = regex_st
                    final_frag   = found_frag

            elif vm in ("llm", "both"):
                if llm_item is None:
                    # llm_item не пришёл (например пустой OCR) — сохраняем regex_st
                    final_status = regex_st if regex_st != "llm_pending" else "not_found"
                    final_frag   = found_frag
                elif llm_item.verdict == "confirmed":
                    final_status = "ocr_match"
                    final_frag   = llm_item.found_text
                    print(f"[verifier] protokol.{field_name}: LLM подтвердил ‘{json_value}’ → ocr_match",
                          flush=True)
                elif llm_item.verdict == "mismatch":
                    # LLM нашёл несоответствие — data_error (не prompt_error!)
                    final_status = "not_found"  # classifier → data_error
                    final_frag   = llm_item.found_text
                    print(f"[verifier] protokol.{field_name}: LLM mismatch '‘{json_value}’' vs OCR → data_error",
                          flush=True)
                else:  # not_found
                    final_status = "skip" if not rule.required else "not_found"
                    final_frag   = None
                    print(f"[verifier] protokol.{field_name}: LLM not_found → "
                          f"{'skip' if not rule.required else 'not_found'}", flush=True)
            else:
                final_status = regex_st
                final_frag   = found_frag

            mismatches.append(FieldMismatch(
                field_name=f"protokol.{field_name}",
                json_value=json_value,
                quote_text=None,
                resolve_result=ResolveResult(
                    status=final_status,
                    found_text=final_frag,
                    source="ocr",
                ),
                field_rule=None,
            ))

    ok_count    = sum(1 for m in mismatches if m.resolve_result.status == "ocr_match")
    skip_count  = sum(1 for m in mismatches if m.resolve_result.status == "skip")
    pe_count    = sum(1 for m in mismatches if m.resolve_result.status == "generated_quote")
    nf_count    = sum(1 for m in mismatches if m.resolve_result.status == "not_found")
    print(
        f"[verifier] protokol: {ok_count} ok, {skip_count} skip, "
        f"{pe_count} prompt_error, {nf_count} not_found",
        flush=True,
    )
    return mismatches


# ── Основная функция ──────────────────────────────────────────────────────────

def verify_sample(
    sample:         dict,
    ocr_text:       str,
    page_images:    "dict[int, bytes] | None" = None,
    sample_context: "dict | None" = None,
) -> VerifyResult:
    """
    Верифицирует один образец. Два шага:

    1. ocr_resolver.resolve() для всех 7 полей — детерминированно, без LLM.
    2. Gemini-fallback для:
       - not_found полей (OCR есть, resolver не нашёл): текстовый fallback
       - ocr_empty полей (OCR пустой + PNG есть): Vision-fallback через PNG

    page_images: PNG-байты страниц из parse_pdf() — передаются оркестратором
    когда OCR физически недоступен (нет моделей RapidOCR).

    sample_context: идентификаторы образца для Vision multi-column документов.
      Передаётся в _gemini_fallback → _build_vision_prompt.
      Пример: {"sample_id": "187932", "nazev_vzorku": "J 2", "datum_odberu": "2023-10-30"}
      WHY: при нескольких образцах в одной таблице Gemini Vision без контекста
      читает значения из первого столбца для всех образцов → ложные data_error.
      Оркестратор строит этот словарь автоматически из полей каждого образца.
    """
    result = VerifyResult()

    try:
        # ── Шаг 1: детерминированная верификация ─────────────────────────────
        all_mismatches = _resolve_all_fields(sample, ocr_text)

        not_found = [m for m in all_mismatches if m.resolve_result.status == "not_found"]
        ocr_empty = [m for m in all_mismatches if m.resolve_result.status == "ocr_empty"]
        replaced: dict[str, FieldMismatch] = {}

        print(
            f"[verifier] resolver: "
            f"{sum(1 for m in all_mismatches if m.resolve_result.status == 'ocr_match')} ok, "
            f"{sum(1 for m in all_mismatches if m.resolve_result.status == 'skip')} skip, "
            f"{sum(1 for m in all_mismatches if m.resolve_result.status == 'generated_quote')} generated, "
            f"{len(not_found)} not_found, "
            f"{len(ocr_empty)} ocr_empty",
            flush=True,
        )

        # ── Шаг 2: Gemini-fallback только для not_found ───────────────────────
        if not_found and ocr_text.strip():
            print(f"[verifier] fallback для {len(not_found)} полей: "
                  f"{[m.field_name for m in not_found]}", flush=True)
            for m in _gemini_fallback(not_found, ocr_text, page_images=page_images,
                                       sample_context=sample_context):
                replaced[m.field_name] = m

        # ── Шаг 2Б: Vision-fallback для ocr_empty (OCR пустой + PNG есть)
        if ocr_empty and page_images:
            print(f"[verifier] Vision-fallback для {len(ocr_empty)} ocr_empty: "
                  f"{[m.field_name for m in ocr_empty]}", flush=True)
            # WHY: запоминаем поля с null-цитатой до Vision.
            # Если Vision нашёл текст в PDF, но промпт не сгенерировал цитату (quote=null при value!=null),
            # это нарушение правила quote-first — вердикт prompt_error, не ok.
            null_quote_fields = {m.field_name for m in ocr_empty if m.quote_text is None and m.json_value is not None}
            for m in _gemini_fallback(ocr_empty, ocr_text, page_images=page_images,
                                       sample_context=sample_context):
                if m.field_name in null_quote_fields and m.resolve_result.status == "ocr_match":
                    # Vision нашёл цитату, но оригинальный промпт её не сгенерировал — prompt_error
                    print(f"[verifier] Vision нашёл цитату для '{m.field_name}', но quote был null — prompt_error", flush=True)
                    replaced[m.field_name] = FieldMismatch(
                        field_name=m.field_name,
                        json_value=m.json_value,
                        quote_text=m.quote_text,
                        resolve_result=ResolveResult(
                            status="generated_quote",
                            found_text=m.resolve_result.found_text,
                            source="ocr",
                        ),
                        field_rule=m.field_rule,
                    )
                else:
                    replaced[m.field_name] = m

        # ── Сборка финального списка
        if replaced:
            order = list(WATER_FIELD_RULES.keys())
            final_mismatches = [replaced.get(m.field_name, m) for m in all_mismatches]
            final_mismatches.sort(key=lambda m: order.index(m.field_name)
                                  if m.field_name in order else 999)
            result.mismatches = final_mismatches
        else:
            result.mismatches = all_mismatches

    except Exception as e:
        result.errors.append(f"Ошибка верификатора: {e}")

    return result
