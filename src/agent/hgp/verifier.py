"""
verifier.py — HGP-специфичный верификатор скважин.

Архитектура идентична water/verifier.py (два шага, без круговой логики):

  ШАГ 1 — детерминированный (ocr_resolver):
    Для каждого числового поля из HGP_FIELD_RULES вызывается resolve().
    Результат: skip / ocr_match / generated_quote / not_found / ocr_empty.
    LLM не участвует.

  ШАГ 2 — семантический fallback (Gemini):
    Только для not_found полей — точечный запрос в LLM.
    Если OCR пустой + PNG есть → Vision-режим (независимое чтение).

Структура:
  verify_well(well, ocr_text, page_images) — главная функция
    → _verify_borehole(well, ocr_text, page_images)    → list[FieldMismatch]
    → _verify_yields(yields, ocr_text, page_images)    → list[FieldMismatch]
    → _verify_pump_tests(tests, ocr_text, page_images) → list[FieldMismatch]
  Каждый sub-верификатор независим и возвращает один список FieldMismatch.

WHY три sub-верификатора (не один общий):
  В processed.json скважины yields и pump_tests — вложенные структуры.
  Borehole-поля — на верхнем уровне well.
  Разные пути → разные функции доступа → разные функции верификации.
  Логика ШАГ 1 + ШАГ 2 одинакова везде — вынесена в _resolve_and_fallback().

Использование:
    from src.agent.hgp.verifier import verify_well

    result = verify_well(well_dict, ocr_text, page_images)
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
from src.agent.hgp.field_rules import HGP_FIELD_RULES, FieldRule, HGP_STRING_FIELD_RULES, StringFieldRule

from src.extract import _call_api, _provider


# ── Константы ─────────────────────────────────────────────────────────────────

_ROOT            = Path(__file__).parent.parent.parent.parent
_FALLBACK_PROMPT = _ROOT / "prompts" / "v2_hgp_fallback.txt"

MAX_EMPTY_RETRIES = 3
EMPTY_RETRY_DELAY = 10

# Разбивка HGP_FIELD_RULES по доменам — verifier знает какие поля где искать
_BOREHOLE_FIELDS   = {"hloubka_vrtu_m", "narazena_hladina_m",
                      "ustaljena_hladina_m", "doporucena_hloubka_cerpadla_m"}
_YIELDS_FIELDS     = {"vydatnost_prumerna_ls", "vydatnost_max_ls",
                      "vydatnost_max_m3_den", "vydatnost_max_m3_mes", "vydatnost_max_m3_rok"}
_PUMP_TEST_FIELDS  = {"cerpadlo_hloubka_m"}


# ── Выходная структура ────────────────────────────────────────────────────────

@dataclass
class WellVerifyResult:
    """
    Результат верификации одной скважины.

    mismatches — список FieldMismatch для всех полей скважины
    errors     — технические ошибки (поломанный JSON, API timeout, ...)
    """
    mismatches: list[FieldMismatch] = field(default_factory=list)
    errors:     list[str]           = field(default_factory=list)

    @property
    def has_errors(self) -> bool:
        return len(self.errors) > 0


# ── Вспомогательные функции ───────────────────────────────────────────────────

def _is_vision_ocr(ocr_text: str) -> bool:
    """
    True если OCR непустой, но не содержит ни одного синонима из HGP_FIELD_RULES.

    WHY: аналог water/verifier._is_vision_ocr_for_verifier().
    В HGP документах OCR может содержать колонки глубин без слов "hloubka vrtu" —
    например только числа из таблицы. В этом случае text-fallback бесполезен,
    нужен Vision.
    """
    ocr_lower = ocr_text.lower()
    for rule in HGP_FIELD_RULES.values():
        for syn in rule.synonyms:
            if syn.lower() in ocr_lower:
                return False
    return True


def _resolve_fields(
    data:       dict,
    field_set:  set[str],
    ocr_text:   str,
) -> list[FieldMismatch]:
    """
    Шаг 1: детерминированная верификация полей из field_set через ocr_resolver.

    Принимает dict (well / yields / один pump_test) и набор имён полей.
    Возвращает FieldMismatch для каждого поля из field_set.
    LLM не вызывается.
    """
    mismatches = []
    other_synonyms = [
        s
        for fn, r in HGP_FIELD_RULES.items()
        for s in r.synonyms
        if fn not in field_set
    ]

    for field_name in field_set:
        rule: FieldRule = HGP_FIELD_RULES[field_name]
        json_value  = data.get(field_name)
        # WHY: narazena_hladina_m хранится как строка "3,0 m" в некоторых документах
        # (парсер не унифицировал тип). Classifier ожидает float или None.
        if isinstance(json_value, str):
            from src.agent.hgp.physical_checks import _safe_float
            json_value = _safe_float(json_value)
        quote_text  = data.get(rule.quote_field)

        # Pipeline-вычисляемые поля БЕЗ цитаты: [YIELD-CALC] — skip, не prompt_error.
        # WHY: vydatnost_max_m3_mes/rok обычно считает sanitize.py, цитата = None.
        # Но если документ содержит значение явно ([YIELD-KEEP]), цитата присутствует
        # → верифицируем как обычное поле. Skip только когда quote_text is None.
        if getattr(rule, "pipeline_calculated", False) and quote_text is None:
            mismatches.append(FieldMismatch(
                field_name=field_name,
                json_value=json_value,
                quote_text=None,
                resolve_result=ResolveResult(
                    status="skip",
                    found_text="pipeline_calculated",
                    source="none",
                ),
                field_rule=rule,
            ))
            continue

        resolve_result = resolve(
            quote=quote_text,
            field_value=json_value,
            ocr_text=ocr_text,
        )

        # Ищем альтернативные значения только при подтверждённой цитате
        alternative_values: list = []
        if resolve_result.status == "ocr_match" and json_value is not None:
            alternative_values = find_alternative_values(
                synonyms=rule.synonyms,
                ocr_text=ocr_text,
                found_value=json_value,
                boundary_synonyms=other_synonyms,
            )
            # Фильтруем числа которые выходят за anomaly_threshold поля.
            # WHY: кадастральные номера (тип. 3350, 3351) попадают в окно
            # поиска через общие синонимы ("hloubka") — но заведомо не являются
            # значениями глубины скважины. anomaly_threshold задаёт
            # практический максимум физически разумного значения.
            if rule.anomaly_threshold is not None:
                alternative_values = [
                    v for v in alternative_values
                    if v < rule.anomaly_threshold
                ]

        mismatches.append(FieldMismatch(
            field_name=field_name,
            json_value=json_value,
            quote_text=quote_text,
            resolve_result=resolve_result,
            field_rule=rule,
            alternative_values=alternative_values,
        ))

    return mismatches


def _build_fallback_prompt(not_found_fields: list[FieldMismatch], ocr_text: str) -> str:
    """
    Строит фокусный промпт для LLM-fallback (только not_found поля).
    Читает шаблон из prompts/v2_hgp_fallback.txt.
    WHY шаблон: не дублируем инструкции в коде — промпт можно менять без правки Python.
    """
    if not _FALLBACK_PROMPT.exists():
        raise FileNotFoundError(f"Промпт HGP fallback не найден: {_FALLBACK_PROMPT}")

    template = _FALLBACK_PROMPT.read_text(encoding="utf-8")

    fields_to_find = [
        {
            "field":    m.field_name,
            "value":    m.json_value,
            "quote":    m.quote_text,
            "unit":     m.field_rule.unit,
            "synonyms": m.field_rule.synonyms,
        }
        for m in not_found_fields
    ]
    fields_json = json.dumps(fields_to_find, ensure_ascii=False, indent=2)
    prompt = template.replace("{FIELDS_TO_FIND_JSON}", fields_json)
    prompt = prompt.replace("{OCR_TEXT}", ocr_text)
    return prompt


def _build_vision_prompt(fields: list[FieldMismatch]) -> str:
    """
    Строит промпт для Vision-режима (независимое чтение из PNG).

    Не передаём json_value — Gemini читает что реально написано.
    WHY не передавать ожидаемое значение: аналог water/verifier._build_vision_prompt().
    Самоподтверждение (модель находит то что ищет) устраняется.
    """
    fields_to_read = [
        {
            "field":    m.field_name,
            "unit":     m.field_rule.unit,
            "synonyms": m.field_rule.synonyms,
        }
        for m in fields
    ]
    fields_json = json.dumps(fields_to_read, ensure_ascii=False, indent=2)

    return (
        "You are an independent reader of a hydrogeological borehole report image.\n"
        "Your task: for each parameter below, find its value in the document and read it.\n"
        "You do NOT know what value is expected — read what is actually written.\n\n"
        "CRITICAL RULES:\n"
        "1. Find the parameter by its name or synonyms.\n"
        "2. Read the numeric value and its unit from that row/sentence only.\n"
        "3. If the value is not found, return read_value: null and found_text: null.\n"
        "4. Return found_text as the literal text containing the parameter and value.\n\n"
        f"Parameters to read:\n{fields_json}\n\n"
        "Return ONLY valid JSON, no markdown, no explanation:\n"
        '{"found": [{"field": "<field_name>", "read_value": <number or null>, "found_text": "<text or null>"}]}'
    )


@dataclass
class _FallbackItem:
    found_text: Optional[str]   = None
    read_value: Optional[float] = None


def _parse_fallback_response(
    response:    str,
    fields:      list[FieldMismatch],
    vision_mode: bool = False,
) -> dict[str, _FallbackItem]:
    """Парсит ответ LLM-fallback. При поломанном JSON → все поля пустые (safe default)."""
    result: dict[str, _FallbackItem] = {m.field_name: _FallbackItem() for m in fields}
    try:
        clean = response.strip()
        if clean.startswith("```"):
            clean = clean.split("\n", 1)[-1]
            clean = clean.rsplit("```", 1)[0]
        data = json.loads(clean)
    except json.JSONDecodeError as e:
        print(f"[hgp-verifier] WARN: fallback JSON упал: {e}", flush=True)
        return result

    for item in data.get("found", []):
        field_name = item.get("field", "")
        if field_name not in result:
            continue
        found_text = item.get("found_text") or None
        read_value = None
        if vision_mode:
            rv = item.get("read_value")
            if rv is not None:
                try:
                    read_value = float(rv)
                except (TypeError, ValueError):
                    read_value = None
        result[field_name] = _FallbackItem(found_text=found_text, read_value=read_value)

    return result


def _vision_values_match(json_value: Optional[float], read_value: Optional[float],
                         tol: float = 0.02) -> bool:
    """Сравнивает json_value с независимо прочитанным read_value. Допуск 2%."""
    if json_value is None and read_value is None:
        return True
    if json_value is None or read_value is None:
        return False
    if json_value == 0.0 and read_value == 0.0:
        return True
    if json_value == 0.0 or read_value == 0.0:
        return False
    return abs(json_value - read_value) / max(abs(json_value), abs(read_value)) <= tol


def _gemini_fallback(
    not_found_fields: list[FieldMismatch],
    ocr_text:         str,
    page_images:      "dict[int, bytes] | None" = None,
) -> list[FieldMismatch]:
    """
    Шаг 2: LLM-fallback для not_found и ocr_empty полей.

    Режимы:
      A) OCR есть → текстовый fallback: ищем цитату в OCR.
      B) OCR пустой + PNG → Vision-режим: независимое чтение из PNG.

    1:1 логика из water/verifier._gemini_fallback() но без sample_context
    (HGP-документы однообразцовые — не нужен столбец-идентификатор).
    """
    provider = _provider()

    from src.agent.core.ocr_resolver import _is_ocr_empty
    use_vision = bool(page_images) and (_is_ocr_empty(ocr_text) or _is_vision_ocr(ocr_text))

    if use_vision:
        prompt = _build_vision_prompt(not_found_fields)
        imgs   = page_images
        print(f"[hgp-verifier] Vision-режим: OCR сломан/пустой, "
              f"передаю {len(imgs)} PNG в LLM", flush=True)  # type: ignore[arg-type]
    else:
        try:
            prompt = _build_fallback_prompt(not_found_fields, ocr_text)
        except FileNotFoundError as e:
            print(f"[hgp-verifier] WARN: {e} — пропускаю fallback", flush=True)
            return not_found_fields
        imgs = None

    # Vision с несколькими страницами → постраничные вызовы, мерж found[]
    # WHY: аналог water/verifier._gemini_fallback — Gemini путает строки
    # при нескольких PNG, постраничный режим надёжнее.
    if use_vision and imgs and len(imgs) > 1:
        page_indices = sorted(imgs.keys())
        merged: dict[str, _FallbackItem] = {m.field_name: _FallbackItem() for m in not_found_fields}
        for page_idx in page_indices:
            single = {page_idx: imgs[page_idx]}
            page_resp = ""
            for attempt in range(1, MAX_EMPTY_RETRIES + 1):
                try:
                    page_resp = _call_api(
                        prompt, provider=provider,
                        page_images=single,
                        label=f"[HGP-Verifier-p{page_idx+1}]",
                    )
                    if page_resp and page_resp.strip():
                        break
                except Exception as e:
                    print(f"[hgp-verifier] WARN: Vision стр.{page_idx+1} попытка {attempt}: {e}",
                          flush=True)
                if attempt < MAX_EMPTY_RETRIES:
                    time.sleep(EMPTY_RETRY_DELAY)
            if not page_resp:
                continue
            page_found = _parse_fallback_response(page_resp, not_found_fields, vision_mode=True)
            for fn, item in page_found.items():
                existing = merged[fn]
                if existing.read_value is None and item.read_value is not None:
                    merged[fn] = item
                elif existing.found_text is None and item.found_text is not None:
                    merged[fn] = _FallbackItem(found_text=item.found_text,
                                               read_value=existing.read_value)
        found_map = merged
    else:
        response = ""
        for attempt in range(1, MAX_EMPTY_RETRIES + 1):
            try:
                response = _call_api(prompt, provider=provider,
                                     page_images=imgs, label="[HGP-Verifier-fallback]")
                if response and response.strip():
                    break
            except Exception as e:
                print(f"[hgp-verifier] WARN: fallback попытка {attempt}: {e}", flush=True)
            if attempt < MAX_EMPTY_RETRIES:
                time.sleep(EMPTY_RETRY_DELAY)

        if not response or not response.strip():
            print("[hgp-verifier] WARN: fallback пустой ответ — поля остаются not_found",
                  flush=True)
            return not_found_fields

        found_map = _parse_fallback_response(response, not_found_fields, vision_mode=use_vision)

    updated = []
    for m in not_found_fields:
        item = found_map.get(m.field_name, _FallbackItem())

        if use_vision and item.found_text is not None:
            # Vision: независимое чтение — сравниваем с json_value
            if _vision_values_match(m.json_value, item.read_value):
                print(f"[hgp-verifier] Vision: '{m.field_name}' {item.read_value}"
                      f" == JSON {m.json_value} ✓", flush=True)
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
                print(f"[hgp-verifier] Vision РАСХОЖДЕНИЕ '{m.field_name}': "
                      f"read={item.read_value} vs JSON={m.json_value}", flush=True)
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
            print(f"[hgp-verifier] fallback нашёл '{m.field_name}': {item.found_text!r}",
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
            updated.append(m)

    return updated


def _resolve_and_fallback(
    data:        dict,
    field_set:   set[str],
    ocr_text:    str,
    page_images: "dict[int, bytes] | None",
    label:       str,
) -> list[FieldMismatch]:
    """
    Общий шаблон ШАГ 1 + ШАГ 2 для любого набора полей.

    Используется тремя sub-верификаторами (_verify_borehole / _yields / _pump_tests).
    WHY вынести: логика идентична для всех трёх доменов — DRY.

    label — строка для print-сообщений, например "[borehole]" / "[yields]".
    """
    # Шаг 1: детерминированный
    all_mismatches = _resolve_fields(data, field_set, ocr_text)

    not_found = [m for m in all_mismatches if m.resolve_result.status == "not_found"]
    ocr_empty = [m for m in all_mismatches if m.resolve_result.status == "ocr_empty"]

    print(
        f"[hgp-verifier] {label} resolver: "
        f"{sum(1 for m in all_mismatches if m.resolve_result.status == 'ocr_match')} ok, "
        f"{sum(1 for m in all_mismatches if m.resolve_result.status == 'skip')} skip, "
        f"{len(not_found)} not_found, "
        f"{len(ocr_empty)} ocr_empty",
        flush=True,
    )

    replaced: dict[str, FieldMismatch] = {}

    # Шаг 2a: text-fallback для not_found
    if not_found and ocr_text.strip():
        print(f"[hgp-verifier] {label} fallback для: "
              f"{[m.field_name for m in not_found]}", flush=True)
        for m in _gemini_fallback(not_found, ocr_text, page_images=page_images):
            replaced[m.field_name] = m

    # Шаг 2b: Vision-fallback для ocr_empty (OCR пустой + PNG)
    if ocr_empty and page_images:
        print(f"[hgp-verifier] {label} Vision-fallback для: "
              f"{[m.field_name for m in ocr_empty]}", flush=True)
        for m in _gemini_fallback(ocr_empty, ocr_text, page_images=page_images):
            replaced[m.field_name] = m

    if replaced:
        return [replaced.get(m.field_name, m) for m in all_mismatches]
    return all_mismatches


# ── Sub-верификаторы ──────────────────────────────────────────────────────────

def _verify_borehole(
    well:        dict,
    ocr_text:    str,
    page_images: "dict[int, bytes] | None",
) -> list[FieldMismatch]:
    """
    Верифицирует пасспортные поля скважины (hloubka_vrtu, hladiny, čerpadlo).
    Данные берутся напрямую из well dict (верхний уровень JSON).
    """
    return _resolve_and_fallback(
        data=well,
        field_set=_BOREHOLE_FIELDS,
        ocr_text=ocr_text,
        page_images=page_images,
        label="[borehole]",
    )


def _verify_yields(
    yields:      dict,
    ocr_text:    str,
    page_images: "dict[int, bytes] | None",
) -> list[FieldMismatch]:
    """
    Верифицирует поля vydatnosti из вложенного dict well["yields"].
    WHY отдельная функция: yields — самостоятельный вложенный объект,
    все 5 полей всегда присутствуют (null если нет данных).
    """
    return _resolve_and_fallback(
        data=yields,
        field_set=_YIELDS_FIELDS,
        ocr_text=ocr_text,
        page_images=page_images,
        label="[yields]",
    )


def _verify_pump_tests(
    pump_tests:  list[dict],
    ocr_text:    str,
    page_images: "dict[int, bytes] | None",
) -> list[FieldMismatch]:
    """
    Верифицирует числовые поля из pump_tests[].

    WHY список: документ может содержать несколько čerpacích zkoušek для одного vrtu.
    Верифицируем каждую независимо; FieldMismatch.field_name помечается индексом теста.

    Сейчас: верифицируем только cerpadlo_hloubka_m (единственное числовое поле).
    В будущем можно добавить čerpací vydatnost, снижение hladiny и т.д.
    """
    all_mismatches = []
    for i, test in enumerate(pump_tests):
        test_label = f"[pump_test_{i}]"
        test_mismatches = _resolve_and_fallback(
            data=test,
            field_set=_PUMP_TEST_FIELDS,
            ocr_text=ocr_text,
            page_images=page_images,
            label=test_label,
        )
        # Помечаем field_name индексом теста для отчёта
        # WHY: без индекса два теста с одним полем неразличимы в AgentLog.
        for m in test_mismatches:
            all_mismatches.append(FieldMismatch(
                field_name=f"{m.field_name}[{i}]",
                json_value=m.json_value,
                quote_text=m.quote_text,
                resolve_result=m.resolve_result,
                field_rule=m.field_rule,
                alternative_values=m.alternative_values,
            ))

    return all_mismatches


# ── Верификация строковых полей ───────────────────────────────────────────────

def _fuzzy_match_string(json_value: str, ocr_text: str, rule: StringFieldRule) -> bool:
    """
    Нечёткий поиск строкового значения в OCR.

    Алгоритм:
      A) Для vystroj_dimenze_mm: специальный regex — извлекаем число из json_value
         ("160 mm" → "160") и ищем в OCR паттерн: D160 / DN160 / Ø160 / 160mm / 160 mm.
      B) Для is_enum (zhlavi_typ): ищем enum-значение целиком (без разбивки на слова).
      C) Для остальных (vystroj_material, zhlavi_material, perforace_vypaznice):
         - keywords из правила (если есть) + слова из json_value (длина > 2 символов)
         - если найдено >= min_keyword_ratio → True

    WHY отдельный метод: логика для dimenze (regex с числом) принципиально
    отличается от нечёткого поиска слов — не смешиваем в одну функцию.
    """
    import re
    ocr_lower = ocr_text.lower().replace(",", ".")  # нормализация десятичного разделителя в OCR
    val_lower = json_value.lower().replace(",", ".")  # нормализация десятичного разделителя

    # ── A) vystroj_dimenze_mm: поиск числа в контексте mm/D/DN/Ø ИЛИ формат X m ────────────
    # Извлекаем число из значения типа "160 mm", "1000 mm", "1200 mm"
    num_match = re.search(r"(\d+)", json_value)
    if num_match and not rule.keywords and not rule.is_enum:
        num = num_match.group(1)
        num_int = int(num)
        # Паттерны: D160, DN160, Ø160, 160mm, 160 mm, d160, 160x
        patterns = [
            rf"[dD][nN]?{num}\b",      # D160, DN160
            rf"[ØøØ]{num}\b",          # Ø160
            rf"{num}\s*mm\b",          # 160mm, 160 mm
            rf"{num}\s*x\s*\d",        # 160x9 (dimenze s tloušťkou)
        ]
        # Alternativní formát: hodnota v mm může být v dokumentu uvedena v metrech.
        # Příklad: json_value="1200 mm" → hledat také "1,2 m" nebo "1.2 m" v OCR.
        # WHY: některé zprávy uvádějí průměr studen v metrech ("o průměru 1,2 m"),
        # ale parser normalizuje na mm. Oba formáty jsou správné.
        if num_int >= 100:  # jen pro hodnoty kde konverze dává smysl (>=100 mm = >=0.1 m)
            m_val = num_int / 1000.0  # 1200 mm → 1.2 m
            # Formáty s čárkou i tečkou jako desetinným oddělovaem
            m_str_dot   = f"{m_val:.1f}".rstrip("0").rstrip(".")
            m_str_comma = m_str_dot.replace(".", ",")
            patterns += [
                rf"{re.escape(m_str_dot)}\s*m\b",    # 1.2 m
                rf"{re.escape(m_str_comma)}\s*m\b",  # 1,2 m
            ]
        return any(re.search(p, ocr_lower) for p in patterns)

    # ── B) is_enum: hledáme přímo enum-hodnotu ───────────────────────────────
    if rule.is_enum:
        # Normalizujeme: zapuštěná → zapustena (bez diakritiky pro robustnost)
        def _strip_diacritics(s: str) -> str:
            import unicodedata
            return "".join(
                c for c in unicodedata.normalize("NFD", s)
                if unicodedata.category(c) != "Mn"
            )
        val_stripped = _strip_diacritics(val_lower)
        ocr_stripped = _strip_diacritics(ocr_lower)
        return val_stripped in ocr_stripped

    # ── C) Nečítý poisk slov ─────────────────────────────────────────────────
    # Hledáme slova přímo z json_value (právě ta slova která parser vypsal).
    # WHY ne static_kws jako hlavní pul: static_kws obsahují VŠECHNY možné materiály
    # (PVC, PE, ocel, beton...). Pokud json_value = "PVC", počítáme podíl z 9 slov
    # → "PE", "ocel", "beton" nejsou v OCR → podíl klesá pod prahem. To je chyba.
    # Správně: hledáme jen slova z json_value; static_kws slouží jako synonima
    # pouze pokud json_value je příliš krátké (1 slovo ≤ 2 znaky).
    value_words = [w for w in re.split(r"[\s\-–;,/]+", val_lower) if len(w) > 2]

    if value_words:
        # Primárně: hledáme slova z json_value
        # Pro zhlavi_material používáme stem-porovnání (prvních 6 znaků).
        # WHY: parser normalizuje pád (nominativ), OCR obsahuje jiný pád
        # ("cementované" vs "cementovaným"). Kořen slova (6+ znaků) je shodný.
        # Ochrana: stem aplikujeme jen pro slova delší než STEM_LEN — krátká slova
        # ("ocel", "PVC") hledáme přesně, aby nedošlo k false positive.
        STEM_LEN = 6
        found = 0
        for w in value_words:
            if len(w) >= STEM_LEN:
                # Stem-porovnání: hledáme kořen slova v libovolném slově OCR
                stem = w[:STEM_LEN]
                if any(stem in ocr_word
                       for ocr_word in re.split(r'\s+', ocr_lower)
                       if len(ocr_word) >= STEM_LEN):
                    found += 1
            else:
                # Krátké slovo: přesné hledání
                if w in ocr_lower:
                    found += 1
        return (found / len(value_words)) >= rule.min_keyword_ratio
    else:
        # json_value je příliš krátké (např. "PE" = 2 znaky) → záložní: static_kws
        static_kws = [kw.lower() for kw in rule.keywords]
        if not static_kws:
            return False
        found = sum(1 for kw in static_kws if kw in ocr_lower)
        return (found / len(static_kws)) >= rule.min_keyword_ratio


def _verify_string_fields(
    well:     dict,
    ocr_text: str,
) -> list[FieldMismatch]:
    """
    Верифицирует строковые поля скважины через нечёткий поиск в OCR.

    Покрытые поля (из HGP_STRING_FIELD_RULES):
      vystroj_material, vystroj_dimenze_mm, perforace_vypaznice,
      zhlavi_typ, zhlavi_material

    Возможные статусы:
      skip      — json_value is None (поле не заполнено в документе)
      ocr_match — значение найдено в OCR нечётким поиском
      not_found — значение не найдено (возможная ошибка парсера)
      ocr_empty — OCR пустой, верифицировать невозможно

    WHY нет LLM-fallback: строковые поля менее критичны чем числовые
    (глубины, hladiny). Ложный not_found здесь → engineer_question,
    не data_error блокирующий запись в БД.
    В будущем можно добавить Vision-fallback по аналогии с числовыми.

    WHY нет alternative_values: для строк проверка конфликта источников
    неприменима (нет числового окна поиска).
    """
    from src.agent.core.ocr_resolver import _is_ocr_empty

    mismatches = []
    ocr_empty = _is_ocr_empty(ocr_text)

    ok_count   = 0
    skip_count = 0
    nf_count   = 0
    empty_count = 0

    for field_name, rule in HGP_STRING_FIELD_RULES.items():
        json_value = well.get(field_name)

        # skip: поле не заполнено
        if json_value is None:
            skip_count += 1
            mismatches.append(FieldMismatch(
                field_name=field_name,
                json_value=None,
                quote_text=None,
                resolve_result=ResolveResult(status="skip", found_text=None, source="none"),
                field_rule=rule,
            ))
            continue

        # ocr_empty: нет источника для верификации
        if ocr_empty:
            empty_count += 1
            mismatches.append(FieldMismatch(
                field_name=field_name,
                json_value=json_value,
                quote_text=None,
                resolve_result=ResolveResult(status="ocr_empty", found_text=None, source="none"),
                field_rule=rule,
            ))
            continue

        # Специальная обработка: zhlavi_typ — inferred поле.
        # WHY: парсер выводит значение логически из контекста ("pod terénem" → "zapuštěná"),
        # а не цитирует буквально. Слово "zapuštěná" никогда не присутствует в OCR напрямую.
        # Нечёткий поиск всегда даёт false not_found → помечаем как skip/inferred.
        # Аналогично для всех enum-полей которые парсер выводит по правилу промпта.
        if field_name == "zhlavi_typ":
            mismatches.append(FieldMismatch(
                field_name=field_name,
                json_value=json_value,
                quote_text=None,
                resolve_result=ResolveResult(status="skip", found_text="inferred", source="none"),
                field_rule=rule,
            ))
            skip_count += 1
            continue

        # Нечёткий поиск значения в OCR
        found = _fuzzy_match_string(str(json_value), ocr_text, rule)

        if found:
            ok_count += 1
            mismatches.append(FieldMismatch(
                field_name=field_name,
                json_value=json_value,
                quote_text=None,
                resolve_result=ResolveResult(
                    status="ocr_match",
                    found_text=str(json_value),
                    source="ocr",
                ),
                field_rule=rule,
            ))
        else:
            nf_count += 1
            mismatches.append(FieldMismatch(
                field_name=field_name,
                json_value=json_value,
                quote_text=None,
                resolve_result=ResolveResult(status="not_found", found_text=None, source="none"),
                field_rule=rule,
            ))

    print(
        f"[hgp-verifier] [string_fields] "
        f"{ok_count} ok, {skip_count} skip, {nf_count} not_found, {empty_count} ocr_empty",
        flush=True,
    )
    return mismatches


# ── Главная функция ───────────────────────────────────────────────────────────

def verify_well(
    well:        dict,
    ocr_text:    str,
    page_images: "dict[int, bytes] | None" = None,
) -> WellVerifyResult:
    """
    Верифицирует одну скважину. Три шага:

    1. _verify_borehole() — пасспортные поля (hloubka, hladiny, čerpadlo)
    2. _verify_yields()   — vydatnosti (5 полей)
    3. _verify_pump_tests() — данные čerpacích zkoušek (cerpadlo_hloubka_m)

    page_images: PNG из parse_pdf() — передаёт оркестратор.
    Если OCR физически недоступен → Vision-fallback через PNG.

    WHY три вызова не один: каждый домен работает со своей частью JSON-дерева
    и своим набором полей. _resolve_and_fallback() содержит общую логику.
    """
    result = WellVerifyResult()

    try:
        well_id = well.get("well_id", "?")
        print(f"[hgp-verifier] Верификация скважины: {well_id}", flush=True)

        # 1. Пасспортные поля
        borehole_mismatches = _verify_borehole(well, ocr_text, page_images)
        result.mismatches.extend(borehole_mismatches)

        # 2. Vydatnosti
        yields = well.get("yields", {}) or {}
        yields_mismatches = _verify_yields(yields, ocr_text, page_images)
        result.mismatches.extend(yields_mismatches)

        # 3. Čerpací zkoušky
        pump_tests = well.get("pump_tests", []) or []
        pump_mismatches = _verify_pump_tests(pump_tests, ocr_text, page_images)
        result.mismatches.extend(pump_mismatches)

        # 4. Строковые поля (vystroj_material, dimenze, perforace, zhlavi)
        string_mismatches = _verify_string_fields(well, ocr_text)
        result.mismatches.extend(string_mismatches)

        ok_count   = sum(1 for m in result.mismatches if m.resolve_result.status == "ocr_match")
        skip_count = sum(1 for m in result.mismatches if m.resolve_result.status == "skip")
        nf_count   = sum(1 for m in result.mismatches
                         if m.resolve_result.status == "not_found")
        print(
            f"[hgp-verifier] {well_id}: {ok_count} ok, {skip_count} skip, "
            f"{nf_count} not_found / {len(result.mismatches)} total",
            flush=True,
        )

    except Exception as e:
        result.errors.append(f"Ошибка верификатора [{well.get('well_id', '?')}]: {e}")

    return result
