"""
physical_checks.py — физические инварианты скважины.

Проверяет нарушения физической реальности которые парсер не может
обнаружить — только верификатор, знающий все поля одновременно.

Инварианты:
  1. cerpadlo_hloubka_m    ≤ hloubka_vrtu_m
  2. narazena_hladina_m    ≤ hloubka_vrtu_m
  3. ustaljena_hladina_m   ≤ hloubka_vrtu_m
  4. geo-слои: hloubka_do_m ≤ hloubka_vrtu_m  (для каждого слоя)
  5. geo-слои: hloubka_od_m < hloubka_do_m    (корректность диапазона)

Возвращает list[FieldMismatch] — тот же тип что верификаторы.
Classifier обрабатывает без изменений (field_rule=None допустим).

WHY отдельный файл (не встраивать в verifier.py):
  - Физические проверки не зависят от OCR/LLM — чистая арифметика.
  - Могут выполняться ДО верификации OCR (оркестратор вызывает их первыми).
  - Легко тестировать изолированно.
  - При расширении (новые инварианты) не трогаем verifier.py.

WHY возвращать FieldMismatch а не отдельный тип:
  Classifier.classify() принимает FieldMismatch и возвращает ClassifiedError.
  Физические нарушения → data_error (не prompt_error) — classifier это решит
  по status="not_found" + field_rule=None.
  Единый тип → оркестратор без изменений.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from src.agent.core.classifier import FieldMismatch
from src.agent.core.ocr_resolver import ResolveResult


def _make_physical_mismatch(
    field_name:   str,
    json_value:   object,
    note_text:    str,
) -> FieldMismatch:
    """
    Создаёт FieldMismatch для нарушения физического инварианта.

    status="not_found" → classifier → data_error.
    found_text содержит текстовое описание нарушения для отчёта Томаша.
    field_rule=None — допустимо, classifier проверяет это.

    WHY source="physical": отличает физические нарушения от OCR-нарушений
    в отчётах и AgentLog. Classifier не использует source — только для логов.
    """
    return FieldMismatch(
        field_name=field_name,
        json_value=json_value,
        quote_text=None,
        resolve_result=ResolveResult(
            status="not_found",
            found_text=note_text,
            source="physical",
        ),
        field_rule=None,
    )


def check_physical_invariants(well: dict) -> list[FieldMismatch]:
    """
    Проверяет физические инварианты для одной скважины.

    Принимает well dict из processed.json.
    Возвращает список FieldMismatch для каждого нарушения.
    Если нарушений нет → возвращает пустой список.

    Проверки выполняются только если оба значения не None
    (null в JSON = поле отсутствует — не физическое нарушение).
    """
    violations: list[FieldMismatch] = []

    hloubka   = _safe_float(well.get("hloubka_vrtu_m"))
    narazena  = _safe_float(well.get("narazena_hladina_m"))
    ustaljena = _safe_float(well.get("ustaljena_hladina_m"))
    doporucena = _safe_float(well.get("doporucena_hloubka_cerpadla_m"))

    # ── 1. narazena_hladina_m ≤ hloubka_vrtu_m ───────────────────────────────
    if hloubka is not None and narazena is not None:
        if narazena > hloubka:
            violations.append(_make_physical_mismatch(
                field_name="narazena_hladina_m",
                json_value=narazena,
                note_text=(
                    f"FYZICKÁ CHYBA: naražená hladina ({narazena} m) > "
                    f"hloubka vrtu ({hloubka} m)"
                ),
            ))
            print(f"[physical] WARN: narazena {narazena} > hloubka {hloubka}", flush=True)

    # ── 2. ustaljena_hladina_m ≤ hloubka_vrtu_m ──────────────────────────────
    if hloubka is not None and ustaljena is not None:
        if ustaljena > hloubka:
            violations.append(_make_physical_mismatch(
                field_name="ustaljena_hladina_m",
                json_value=ustaljena,
                note_text=(
                    f"FYZICKÁ CHYBA: ustálená hladina ({ustaljena} m) > "
                    f"hloubka vrtu ({hloubka} m)"
                ),
            ))
            print(f"[physical] WARN: ustaljena {ustaljena} > hloubka {hloubka}", flush=True)

    # ── 3. doporucena_hloubka_cerpadla_m ≤ hloubka_vrtu_m ───────────────────
    if hloubka is not None and doporucena is not None:
        if doporucena > hloubka:
            violations.append(_make_physical_mismatch(
                field_name="doporucena_hloubka_cerpadla_m",
                json_value=doporucena,
                note_text=(
                    f"FYZICKÁ CHYBA: doporučená hloubka čerpadla ({doporucena} m) > "
                    f"hloubka vrtu ({hloubka} m)"
                ),
            ))
            print(f"[physical] WARN: doporucena {doporucena} > hloubka {hloubka}",
                  flush=True)

    # ── 4. pump_tests: cerpadlo_hloubka_m ≤ hloubka_vrtu_m ──────────────────
    for i, test in enumerate(well.get("pump_tests", []) or []):
        cerpadlo = _safe_float(test.get("cerpadlo_hloubka_m"))
        if hloubka is not None and cerpadlo is not None:
            if cerpadlo > hloubka:
                violations.append(_make_physical_mismatch(
                    field_name=f"cerpadlo_hloubka_m[{i}]",
                    json_value=cerpadlo,
                    note_text=(
                        f"FYZICKÁ CHYBA: hloubka čerpadla v zkoušce {i} "
                        f"({cerpadlo} m) > hloubka vrtu ({hloubka} m)"
                    ),
                ))
                print(f"[physical] WARN: pump_test[{i}] cerpadlo {cerpadlo}"
                      f" > hloubka {hloubka}", flush=True)

    # ── 5. Geologický profil: vrstvy ≤ hloubka_vrtu_m ────────────────────────
    for i, layer in enumerate(well.get("geological_profile", []) or []):
        hloubka_od = _safe_float(layer.get("hloubka_od_m"))
        hloubka_do = _safe_float(layer.get("hloubka_do_m"))

        # 5a. hloubka_do ≤ hloubka_vrtu
        if hloubka is not None and hloubka_do is not None:
            if hloubka_do > hloubka:
                violations.append(_make_physical_mismatch(
                    field_name=f"geological_profile[{i}].hloubka_do_m",
                    json_value=hloubka_do,
                    note_text=(
                        f"FYZICKÁ CHYBA: geologická vrstva {i} hloubka_do "
                        f"({hloubka_do} m) > hloubka vrtu ({hloubka} m)"
                    ),
                ))
                print(f"[physical] WARN: geo[{i}] hloubka_do {hloubka_do}"
                      f" > hloubka {hloubka}", flush=True)

        # 5b. hloubka_od < hloubka_do (non-degenerate range)
        if hloubka_od is not None and hloubka_do is not None:
            if hloubka_od >= hloubka_do:
                violations.append(_make_physical_mismatch(
                    field_name=f"geological_profile[{i}].hloubka_od_m",
                    json_value=hloubka_od,
                    note_text=(
                        f"FYZICKÁ CHYBA: geologická vrstva {i}: "
                        f"hloubka_od ({hloubka_od}) >= hloubka_do ({hloubka_do})"
                    ),
                ))
                print(f"[physical] WARN: geo[{i}] hloubka_od {hloubka_od}"
                      f" >= hloubka_do {hloubka_do}", flush=True)

    if violations:
        print(f"[physical] Обнаружено {len(violations)} физических нарушений "
              f"для скважины {well.get('well_id', '?')}", flush=True)
    else:
        print(f"[physical] Физические инварианты OK: {well.get('well_id', '?')}",
              flush=True)

    return violations


def _safe_float(value: object) -> Optional[float]:
    """
    Безопасно конвертирует значение в float.

    WHY: поля могут содержать строку (narazena_hladina_m хранится как
    строка "3,1 m" в некоторых документах — парсер ещё не унифицировал тип).
    Если конвертация невозможна → None (не ошибка, не инвариант).
    """
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        # "3,1 m" → 3.1; "3.1" → 3.1
        cleaned = value.replace(",", ".").split()[0]
        try:
            return float(cleaned)
        except ValueError:
            return None
    return None
