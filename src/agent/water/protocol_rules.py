"""
protocol_rules.py — правила верификации для блока `protokol` water-агента.

Создан по образцу field_rules.py. Каждое поле протокола — отдельный ProtocolFieldRule.

Отличия от FieldRule (числовые поля):
  - Нет lod_rule / lol_rule / anomaly_threshold / alternative_units
  - Верификация нечёткая: достаточно найти ключевое слово/паттерн в OCR
  - Для string-полей: regex-паттерн или наличие синонима в тексте
  - Для date-полей: паттерн d.m.yyyy → проверка конвертации в ISO

Почему отдельный файл:
  - Аналогично field_rules.py — classifier и verifier остаются универсальными
  - При добавлении HGP-агента hgp/protocol_rules.py будет иметь ту же структуру

Контекст создания:
  В ходе валидации w_doc9 обнаружена слепая зона: verify_sample() проверял
  только 7 числовых полей из WATER_FIELD_RULES, блок `protokol` полностью
  игнорировался. Пример: cislo_protokolu=null при наличии "PROTOKOL O ROZBORU
  č. 984/2019" в оригинале.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class ProtocolFieldRule:
    """
    Правила верификации одного поля блока protokol.

    Атрибуты:
      field_type   — "string" или "date" (влияет на логику verify_protocol)
      synonyms     — список ключевых слов/синонимов для поиска в OCR
      patterns     — список regex-паттернов для поиска значения в OCR
                     WHY: для cislo_protokolu паттерн "\\d{3,4}/\\d{4}" надёжнее
                     чем поиск синонима, т.к. синоним может отсутствовать в разных
                     форматах протоколов (ALS vs SGS vs местные лаборатории)
      required     — True: поле обязательное; null + паттерн найден → prompt_error
                     False: null допустим если документ не содержит поле
      block_db_on_error — True: prompt_error для этого поля блокирует запись в БД
                          WHY: cislo_protokolu — первичный идентификатор записи;
                          запись без него создаёт дубликаты и нарушает целостность БД
    """
    field_type:         str             # "string" | "date"
    synonyms:           list[str]
    patterns:           list[str]       = field(default_factory=list)
    required:           bool            = True
    block_db_on_error:  bool            = False
    verify_method:      str             = "regex"  # "regex" | "llm" | "both"


# ── 6 полей блока protokol ────────────────────────────────────────────────────

WATER_PROTOCOL_RULES: dict[str, ProtocolFieldRule] = {

    "cislo_protokolu": ProtocolFieldRule(
        field_type="string",
        synonyms=[
            "PROTOKOL O ROZBORU č.",
            "Protokol o zkoušce č.",
            "PROTOKOL O ZKOUSKACH",     # OCR bez diakritiky (VAK Nymburk a další)
            "číslo protokolu",
            "číslo zakázky",
            "Zakázka",
            "Ev. č. protokolu",         # formát Vodotech
            "č. protokolu",
            "protokol číslo",
            "Číslo objednávky",         # formát ALS (doplňkový identifikátor)
        ],
        patterns=[
            r"PR[\dA-Z]{6,}",           # PR2512139, PR2615952, PR24D8274 (ALS)
            r"\d{3,6}/\d{2,4}",         # 984/2019, 1572/20, 707/25, 66603/2025
            r"\d{4,6}[A-Z]\d{4,}",      # 2025P0117 (Vodohospodářská spol. Benešov)
            r"\d{2,6}\s*[-–]\s*\d{2,6}/\d{4}",  # 3201 - 8218/2024 (GEOtest)
            r"\d{5,}",                   # 135934 (Monitoring s.r.o. — pouze číslice)
            r"č\.\s*\d{3,}",             # č. 984
        ],
        required=True,
        block_db_on_error=True,
        verify_method="regex",
        # WHY block_db_on_error: без номера протокола невозможно идентифицировать
        # запись в БД — возникают дубликаты при повторном запуске агента.
        # WHY расширенные паттерны: исходный \d{3,4}/\d{4} покрывал только ~1/3
        # реальных форматов. Расширение основано на анализе всех 22 документов
        # проекта (w_doc1–w_doc21, doc2, doc5, doc16-N–doc20-N).
        # Покрытые форматы: ALS (PR*), VAK Nymburk/Kroměříž (XXXX/YY, XXXX/YYYY),
        # GEOtest (XXXX - XXXX/YYYY), Monitoring s.r.o. (135934), Benešov (2025P0117).
    ),

    "datum_vystaveni": ProtocolFieldRule(
        field_type="date",
        synonyms=[
            "Datum vystavení",
            "datum vystavení",
            "Dátum vystavenia",
            "vystavení",
            "dne:",
            "V Kroměříži dne",
            "Datum vydání",
        ],
        patterns=[
            r"\d{1,2}\.\d{1,2}\.\d{4}",   # 8.11.2019, 13.2.2025
            r"\d{4}-\d{2}-\d{2}",           # ISO 2025-02-13 (редко в заголовках)
        ],
        required=True,
        block_db_on_error=False,
        verify_method="both",
        # WHY both: regex находит паттерн даты, LLM проверяет контекст
        # (чтобы не перепутать дату выставления с датой отбора).
    ),

    "datum_odberu": ProtocolFieldRule(
        field_type="date",
        synonyms=[
            "datum odběru",
            "datum odberu",
            "Dátum odberu",
            "Datum odběru",
            "odběr vzorku",
            "datum přijetí vzorků",
            "Datum přijetí vzorků",
        ],
        patterns=[
            r"\d{1,2}\.\d{1,2}\.\d{4}",
        ],
        required=True,
        block_db_on_error=False,
        verify_method="both",
        # WHY both: аналогично datum_vystaveni — дат в документе несколько,
        # нужен LLM для семантического различения.
    ),

    "laborator": ProtocolFieldRule(
        field_type="string",
        synonyms=[
            "ALS Czech Republic",
            "ALS Czech Republic, s.r.o.",
            "SGS Czech Republic",
            "Laboratoř",
            "Laboratoř:",
            "zkušební laboratoř",
            "Zkušební laboratoř",
            "laboratoř akreditovaná",
            "akreditovaná laboratoř",
        ],
        patterns=[
            r"ALS\s+Czech\s+Republic",
            r"SGS\s+Czech",
            r"laboratoř\s+č\.\s*\d+",      # zkušební laboratoř č. 1163
        ],
        required=True,
        block_db_on_error=False,
        verify_method="llm",
        # WHY llm: VAK Kroměříž, GEOtest, SGS и другие лаборатории невозможно
        # покрыть синонимами — форматы слишком вариативны. LLM находит по смыслу.
    ),

    "zakaznik": ProtocolFieldRule(
        field_type="string",
        synonyms=[
            "Zákazník",
            "Zákaznik",
            "Objednatel",
            "Zákazník:",
            "Zákaznik:",
        ],
        patterns=[
            r"Zákazn[íi]k\s*:\s*\S+",
        ],
        required=False,   # null допустим если поле не указано в документе
        block_db_on_error=False,
        verify_method="llm",
        # WHY llm: формат заказчика варьируется (название, адрес, IČO) —
        # regex-паттерн не покрывает все варианты.
    ),

    "misto_odberu": ProtocolFieldRule(
        field_type="string",
        synonyms=[
            "místo odběru",
            "místo odberu",
            "Miesto odberu",
            "Místo odběru",
            "označení vzorku",
            "Označení vzorku",
            "místo odběru vzorku",
        ],
        patterns=[
            r"[Mm][íi]sto\s+odb[eě]ru\s*:\s*\S+",
        ],
        required=False,   # null допустим — не все протоколы содержат это поле явно
        block_db_on_error=False,
        verify_method="llm",
        # WHY llm: место отбора — произвольная строка (адрес, топоним, название
        # объекта). Regex-паттерн не покрывает разнообразие форматов.
    ),
}


# ── Вспомогательные функции ────────────────────────────────────────────────────

def find_protocol_pattern_in_ocr(rule: ProtocolFieldRule, ocr_text: str) -> Optional[str]:
    """
    Ищет паттерн или синоним поля протокола в OCR-тексте.

    Возвращает найденный фрагмент текста или None если ничего не найдено.

    Порядок поиска:
    1. Сначала regex-паттерны (более точные)
    2. Затем синонимы (более широкие)

    WHY два этапа: для cislo_protokolu паттерн "\\d{3,4}/\\d{4}" надёжнее
    чем поиск "Zakázka" (синоним есть во многих местах документа).
    Для laborator наоборот — паттерн избыточен, синоним надёжнее.
    """
    if not ocr_text:
        return None

    # 1. Regex-паттерны
    for pattern in rule.patterns:
        match = re.search(pattern, ocr_text)
        if match:
            return match.group(0)

    # 2. Синонимы (без учёта регистра)
    ocr_lower = ocr_text.lower()
    for synonym in rule.synonyms:
        if synonym.lower() in ocr_lower:
            return synonym

    return None
