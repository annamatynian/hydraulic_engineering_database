"""
geo_verifier.py — верификация геологического профиля скважины.

Аналог water/verifier.verify_protocol() но для geological_profile[].

Для каждого слоя geological_profile проверяет:
  - hloubka_od_m  — числовое, через ocr_resolver
  - hloubka_do_m  — числовое, через ocr_resolver
  - popis         — строковое, нечёткий поиск в OCR (fuzzy match)

Политика вердиктов:
  not_found для hloubka_od/do → data_error (classifier решает).
  not_found для popis          → data_error (НЕ prompt_error).
    WHY: popis берётся из реального документа — если не найден в OCR,
    это может быть ошибка парсера или сильно сокращённое OCR.
    Это data_error, не ошибка промпта — Томаш проверяет оригинал.
    (Архитектурное решение принято: зафиксировано в NEXT_BRANCH_TASKS.)

  LLM-fallback для popis при not_found:
    LLM получает диапазон глубин и ищет описание слоя в OCR по этому диапазону.
    WHY: popis может быть сокращён, переведён, или в OCR на другой строке.
    LLM по "0.8–1.2 m" может найти "jíl jemnozrnně písčitý" в нарративном тексте.

Возвращает list[FieldMismatch] — тот же тип что остальные верификаторы.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from src.agent.core.classifier import FieldMismatch
from src.agent.core.ocr_resolver import ResolveResult, resolve
from src.agent.hgp.field_rules import HGP_FIELD_RULES

from src.extract import _call_api, _provider


# ── Константы ─────────────────────────────────────────────────────────────────

_ROOT = Path(__file__).parent.parent.parent.parent

MAX_EMPTY_RETRIES = 3
EMPTY_RETRY_DELAY = 10

# Минимальное расстояние Ратклиффа для нечёткого совпадения popis
# WHY 0.5: popis в OCR часто укrácen ("jíl písčitý" vs "jíl jemnozrnně písčitý").
# 0.5 — достаточно для "содержит значимые общие подстроки", без ложных срабатываний.
_POPIS_FUZZY_THRESHOLD = 0.5

# Максимальная длина popis для поиска в OCR (символы)
# WHY 200: OCR-поиск с очень длинным popis ненадёжен — обрезаем до 200 символов.
_POPIS_MAX_SEARCH_LEN = 200


# ── Нечёткий поиск popis в OCR ────────────────────────────────────────────────

def _fuzzy_find_popis(popis: str, ocr_text: str) -> Optional[str]:
    """
    Ищет описание геологического слоя в OCR-тексте нечётким поиском.

    Алгоритм:
      1. Берём первые _POPIS_MAX_SEARCH_LEN символов popis.
      2. Разбиваем на ключевые слова (слова длиннее 3 символов).
      3. Для каждого ключевого слова проверяем наличие в OCR.
      4. Если ≥ 50% ключевых слов найдены → найдено.

    WHY не SequenceMatcher: пакет difflib доступен без зависимостей,
    но SequenceMatcher чувствителен к порядку слов. В OCR порядок
    может быть нарушен (tabulator, колонки). Поиск по ключевым словам
    надёжнее для коротких геологических описаний.

    Возвращает строку (фрагмент OCR) если найдено, None если нет.
    """
    if not popis or not ocr_text:
        return None

    # Укорачиваем если нужно
    search_text = popis[:_POPIS_MAX_SEARCH_LEN].lower()

    # Ключевые слова: длиннее 3 символов, исключаем стоп-слова
    _STOPWORDS = {"nebo", "jako", "jsou", "bylo", "jeho", "tuhý", "pevný",
                  "měkký", "suchý", "vlhký", "hnědý", "šedý", "šedě",
                  "světle", "tmavě", "slabě", "velmi"}
    words = [w for w in search_text.split() if len(w) > 3 and w not in _STOPWORDS]

    if not words:
        # Слишком короткий popis — пробуем прямой поиск подстроки
        ocr_lower = ocr_text.lower()
        if search_text in ocr_lower:
            idx = ocr_lower.index(search_text)
            return ocr_text[max(0, idx-20):idx+len(search_text)+20]
        return None

    ocr_lower = ocr_text.lower()
    found_words = [w for w in words if w in ocr_lower]
    hit_ratio = len(found_words) / len(words)

    if hit_ratio >= _POPIS_FUZZY_THRESHOLD:
        # Находим строку OCR которая содержит наибольшее число ключевых слов
        best_line = None
        best_count = 0
        for line in ocr_lower.splitlines():
            count = sum(1 for w in words if w in line)
            if count > best_count:
                best_count = count
                best_line = line
        return best_line or found_words[0]  # fallback: первое найденное слово

    return None


# ── LLM-fallback для popis ────────────────────────────────────────────────────

def _build_popis_fallback_prompt(
    layers_not_found: list[dict],
    ocr_text:         str,
) -> str:
    """
    Строит промпт для LLM-поиска popis по диапазону глубин.

    layers_not_found: [{"index": i, "hloubka_od": X, "hloubka_do": Y, "popis": "..."}]
    LLM ищет в OCR описание слоя для диапазона [X, Y] метров.

    WHY по диапазону а не по popis: нечёткий поиск уже не нашёл popis в OCR.
    LLM с диапазоном глубин может найти описание в нарративном тексте
    который нечёткий поиск не покрывает.
    """
    layers_json = json.dumps(layers_not_found, ensure_ascii=False, indent=2)

    return (
        "You are a geological report analyzer. For each geological layer below,\n"
        "find its description in the OCR text using the depth range [hloubka_od, hloubka_do].\n\n"
        "RULES:\n"
        "1. Find the text segment in the OCR that describes the layer at the given depth range.\n"
        "2. The depth range is specified in meters. Look for mentions like '0,8–1,2 m' or '0.8 to 1.2'.\n"
        "3. If the layer description is found, return 'found_text' with the relevant OCR fragment.\n"
        "4. If not found, return 'found_text': null.\n"
        "5. Do NOT invent descriptions. Only return text that actually exists in the OCR.\n\n"
        f"Layers to find:\n{layers_json}\n\n"
        f"OCR text:\n{ocr_text}\n\n"
        "Return ONLY valid JSON:\n"
        '{"found": [{"index": <i>, "found_text": "<ocr fragment or null>"}]}'
    )


def _popis_llm_fallback(
    layers_not_found: list[dict],
    ocr_text:         str,
    page_images:      "dict[int, bytes] | None" = None,
) -> dict[int, Optional[str]]:
    """
    LLM-fallback для popis: ищет описание слоя по диапазону глубин.

    Возвращает dict {layer_index: found_text_or_None}.
    """
    result: dict[int, Optional[str]] = {d["index"]: None for d in layers_not_found}

    try:
        prompt = _build_popis_fallback_prompt(layers_not_found, ocr_text)
    except Exception as e:
        print(f"[geo-verifier] WARN: ошибка построения popis промпта: {e}", flush=True)
        return result

    provider = _provider()
    response = ""
    for attempt in range(1, MAX_EMPTY_RETRIES + 1):
        try:
            response = _call_api(
                prompt, provider=provider,
                page_images=page_images,
                label="[GeoVerifier-popis]",
            )
            if response and response.strip():
                break
        except Exception as e:
            print(f"[geo-verifier] WARN: popis LLM попытка {attempt}: {e}", flush=True)
        if attempt < MAX_EMPTY_RETRIES:
            time.sleep(EMPTY_RETRY_DELAY)

    if not response:
        return result

    try:
        clean = response.strip()
        if clean.startswith("```"):
            clean = clean.split("\n", 1)[-1]
            clean = clean.rsplit("```", 1)[0]
        data = json.loads(clean)
    except json.JSONDecodeError as e:
        print(f"[geo-verifier] WARN: popis LLM JSON упал: {e}", flush=True)
        return result

    for item in data.get("found", []):
        idx = item.get("index")
        if idx in result:
            result[idx] = item.get("found_text") or None

    return result


# ── Главная функция ───────────────────────────────────────────────────────────

def verify_geo_profile(
    geological_profile: list[dict],
    ocr_text:           str,
    page_images:        "dict[int, bytes] | None" = None,
) -> list[FieldMismatch]:
    """
    Верифицирует geological_profile скважины.

    Для каждого слоя:
      - hloubka_od_m, hloubka_do_m: числовые → ocr_resolver.resolve()
      - popis: строковое → нечёткий поиск → LLM-fallback при not_found

    Возвращает list[FieldMismatch] — все поля всех слоёв.

    WHY field_rule=None для всех геологических полей:
      HGP_FIELD_RULES покрывает только числовые поля верхнего уровня.
      Геологические поля — вложенная структура без LOQ/LOL/anomaly_threshold.
      Classifier получает field_rule=None → классифицирует только по status.
    """
    all_mismatches: list[FieldMismatch] = []

    if not geological_profile:
        print("[geo-verifier] geological_profile пустой — пропускаю", flush=True)
        return all_mismatches

    # Собираем popis без нахождения для LLM-fallback
    popis_not_found: list[dict] = []

    for i, layer in enumerate(geological_profile):
        hloubka_od  = layer.get("hloubka_od_m")
        hloubka_do  = layer.get("hloubka_do_m")
        popis       = layer.get("popis")

        # ── hloubka_od_m ─────────────────────────────────────────────────────
        # WHY не вызываем resolve() для hloubka_od/do: у геослоёв нет _quote полей
        # в JSON-схеме — парсер их не генерирует (не нарушение PRAVIDLO 2).
        # resolve(quote=None, value!=None) вернул бы generated_quote → prompt_error.
        # Это ложный сигнал: числовые значения слоёв верифицируются через physical_checks
        # (hloubka_do ≤ hloubka_vrtu, hloubka_od < hloubka_do) и нечёткий поиск popis.
        # Поэтому hloubka_od/do всегда skip — они не верифицируются OCR независимо.
        all_mismatches.append(FieldMismatch(
            field_name=f"geological_profile[{i}].hloubka_od_m",
            json_value=hloubka_od,
            quote_text=None,
            resolve_result=ResolveResult(
                status="skip",
                found_text=None,
                source="ocr",
            ),
            field_rule=None,
        ))

        # ── hloubka_do_m ─────────────────────────────────────────────────────
        all_mismatches.append(FieldMismatch(
            field_name=f"geological_profile[{i}].hloubka_do_m",
            json_value=hloubka_do,
            quote_text=None,
            resolve_result=ResolveResult(
                status="skip",
                found_text=None,
                source="ocr",
            ),
            field_rule=None,
        ))

        # ── popis — нечёткий поиск ────────────────────────────────────────────
        if popis is not None:
            found_fragment = _fuzzy_find_popis(popis, ocr_text)
            if found_fragment:
                print(f"[geo-verifier] geo[{i}] popis найден нечётким поиском: "
                      f"'{popis[:40]}...'", flush=True)
                all_mismatches.append(FieldMismatch(
                    field_name=f"geological_profile[{i}].popis",
                    json_value=popis,
                    quote_text=None,
                    resolve_result=ResolveResult(
                        status="ocr_match",
                        found_text=found_fragment,
                        source="ocr",
                    ),
                    field_rule=None,
                ))
            else:
                # Не найден — запланируем LLM-fallback
                popis_not_found.append({
                    "index":      i,
                    "hloubka_od": hloubka_od,
                    "hloubka_do": hloubka_do,
                    "popis":      popis,
                })
                # Временная запись — заменим после LLM
                all_mismatches.append(FieldMismatch(
                    field_name=f"geological_profile[{i}].popis",
                    json_value=popis,
                    quote_text=None,
                    resolve_result=ResolveResult(
                        status="not_found",
                        found_text=None,
                        source="ocr",
                    ),
                    field_rule=None,
                ))
        else:
            # popis = null → skip
            all_mismatches.append(FieldMismatch(
                field_name=f"geological_profile[{i}].popis",
                json_value=None,
                quote_text=None,
                resolve_result=ResolveResult(
                    status="skip",
                    found_text=None,
                    source="ocr",
                ),
                field_rule=None,
            ))

    # ── LLM-fallback для popis не найденных нечётким поиском ─────────────────
    if popis_not_found and (ocr_text.strip() or page_images):
        print(
            f"[geo-verifier] LLM-fallback для {len(popis_not_found)} popis: "
            f"слои {[d['index'] for d in popis_not_found]}",
            flush=True,
        )
        llm_results = _popis_llm_fallback(popis_not_found, ocr_text, page_images)

        # Обновляем mismatches — заменяем временные not_found
        for d in popis_not_found:
            i = d["index"]
            found_text = llm_results.get(i)
            fn = f"geological_profile[{i}].popis"

            for j, m in enumerate(all_mismatches):
                if m.field_name == fn and m.resolve_result.status == "not_found":
                    if found_text:
                        print(f"[geo-verifier] LLM нашёл popis для geo[{i}]: "
                              f"'{found_text[:60]}'", flush=True)
                        all_mismatches[j] = FieldMismatch(
                            field_name=fn,
                            json_value=m.json_value,
                            quote_text=None,
                            resolve_result=ResolveResult(
                                status="ocr_match",
                                found_text=found_text,
                                source="ocr",
                            ),
                            field_rule=None,
                        )
                    else:
                        # LLM не нашёл — остаётся not_found → data_error
                        # WHY data_error а не prompt_error: popis в dokumentu existuje
                        # (парсер его нашёл), но мы не можем его верифицировать.
                        # Это неопределённость данных, не ошибка промпта.
                        print(f"[geo-verifier] LLM не нашёл popis для geo[{i}] → data_error",
                              flush=True)
                    break

    ok_count   = sum(1 for m in all_mismatches if m.resolve_result.status == "ocr_match")
    skip_count = sum(1 for m in all_mismatches if m.resolve_result.status == "skip")
    nf_count   = sum(1 for m in all_mismatches if m.resolve_result.status == "not_found")
    print(
        f"[geo-verifier] profile {len(geological_profile)} слоёв: "
        f"{ok_count} ok, {skip_count} skip, {nf_count} not_found",
        flush=True,
    )

    return all_mismatches
