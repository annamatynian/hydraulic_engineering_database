"""
field_rules.py — правила верификации числовых полей HGP-агента (скважины).

Структура идентична water/field_rules.py.
Classifier и ocr_resolver переиспользуются без изменений.

Покрываемые поля (9 числовых):
  borehole:   hloubka_vrtu_m, ustaljena_hladina_m, doporucena_hloubka_cerpadla_m
  yields:     vydatnost_prumerna_ls, vydatnost_max_ls,
              vydatnost_max_m3_den, vydatnost_max_m3_mes, vydatnost_max_m3_rok
  pump_tests: cerpadlo_hloubka_m

Источники синонимов:
  prompts/v2_passport.txt  — pasportní поля скважин
  prompts/v2_details.txt   — vydatnosti, čerpací zkoušky

Почему отдельный файл (не встраивать в classifier.py):
  По той же причине что water/field_rules.py — classifier универсален,
  конкретные поля описываются в доменных field_rules.
  При добавлении нового домена (газ, тепло) — только новый field_rules.py,
  classifier не трогается.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class FieldRule:
    """
    Правила верификации одного числового поля скважины.

    Атрибуты — те же что в water/field_rules.py:
      quote_field        — поле цитаты в JSON (e.g. "hloubka_vrtu_m_quote")
      unit               — ожидаемая единица в документе ("m", "l/s", "m3/den", ...)
      synonyms           — синонимы параметра в чешских/словацких документах
      lod_rule           — True: <LOQ кодируется 0.0 (для HGP почти не нужен)
      lol_rule           — True: >X кодируется как X float (для vydatnost_max возможно)
      anomaly_threshold  — если значение > порога → data_error (None = нет порога)
    """
    quote_field:        str
    unit:               str
    synonyms:           list[str]
    lod_rule:           bool            = False  # WHY False по умолчанию: глубины и расходы не имеют LOQ
    lol_rule:           bool            = False
    anomaly_threshold:  Optional[float] = None
    alternative_units:  list[str]       = field(default_factory=list)
    pipeline_calculated: bool           = False
    # WHY pipeline_calculated: поля vydatnost_max_m3_mes и vydatnost_max_m3_rok
    # вычисляются pipeline (sanitize.py [YIELD-CALC]), а не извлекаются моделью.
    # Цитата у них архитектурно всегда None — это не нарушение PRAVIDLO 2.
    # Верификатор должен делать skip для таких полей, а не generated_quote → prompt_error.


# ── Поля скважины (borehole) ──────────────────────────────────────────────────

HGP_FIELD_RULES: dict[str, FieldRule] = {

    # ── Pasportní pole ────────────────────────────────────────────────────────

    "hloubka_vrtu_m": FieldRule(
        quote_field="hloubka_vrtu_m_quote",
        unit="m",
        synonyms=[
            "hloubka vrtu",
            "celková hloubka vrtu",
            "hloubka vrtání",
            "celková hloubka vrtání",
            "hloubka objektu",
            "hloubka",          # fallback — nejobecnější, používá se v tabulkách
        ],
        lod_rule=False,
        lol_rule=False,
        anomaly_threshold=500.0,  # > 500 m — anomalous (HGP vrty typicky 10–150 m)
        # WHY 500: nejhlubší hydrogeologické vrty v ČR jsou kolem 300–400 m.
        # 500 m jako práh pro data_error eliminuje zřejmé chyby OCR (např. "5000 m").
    ),

    "narazena_hladina_m": FieldRule(
        quote_field="narazena_hladina_m_quote",
        unit="m",
        synonyms=[
            "naražená hladina",
            "narazena hladina",
            "naražení hladiny",
            "hladina při vrtání",
            "naražená",
            "naraž. hl.",
        ],
        lod_rule=False,
        lol_rule=False,
        anomaly_threshold=None,  # WHY: narazena ≤ hloubka_vrtu — kontroluje physical_checks
    ),

    "ustaljena_hladina_m": FieldRule(
        quote_field="ustaljena_hladina_m_quote",
        unit="m",
        synonyms=[
            "ustálená hladina",
            "ustálená hladina vody",
            "ustálená",
            "klidová hladina",
            "statická hladina",
            "SWL",              # static water level (v mezinárodních reportech)
            "hladina po ustálení",
            "ustál. hl.",
        ],
        lod_rule=False,
        lol_rule=False,
        anomaly_threshold=None,  # WHY: ustaljena ≤ hloubka_vrtu — kontroluje physical_checks
    ),

    "doporucena_hloubka_cerpadla_m": FieldRule(
        quote_field="doporucena_hloubka_cerpadla_m_quote",
        unit="m",
        synonyms=[
            "doporučená hloubka čerpadla",
            "doporučená hloubka osazení čerpadla",
            "hloubka osazení čerpadla",
            "hloubka čerpadla",
            "sací koš čerpadla",
            "osazení čerpadla",
            "doporuč. hloubka",
        ],
        lod_rule=False,
        lol_rule=False,
        anomaly_threshold=None,  # WHY: doporucena ≤ hloubka_vrtu — physical_checks
    ),

    # ── Vydatnosti ────────────────────────────────────────────────────────────

    "vydatnost_prumerna_ls": FieldRule(
        quote_field="vydatnost_prumerna_ls_quote",
        unit="l/s",
        synonyms=[
            "průměrná vydatnost",
            "prům. vydatnost",
            "vydatnost průměrná",
            "průměr",
            "Qprům",
            "Qp",
        ],
        lod_rule=False,
        lol_rule=False,
        anomaly_threshold=100.0,  # > 100 l/s — anomalie (reálné HGP max ~50 l/s)
        alternative_units=["m3/hod", "m3/h"],
        # WHY alternative_units: některé dokumenty udávají průměrnou vydatnost v m3/hod.
        # Parserу nelze konvertovat (PRAVIDLO 3) → null. Verifikátor signalizuje W-ENG-3.
    ),

    "vydatnost_max_ls": FieldRule(
        quote_field="vydatnost_max_ls_quote",
        unit="l/s",
        synonyms=[
            "maximální vydatnost",
            "max. vydatnost",
            "vydatnost maximální",
            "Qmax",
            "Q max",
            "maximální čerpané množství",
            "max. čerpané množství",
        ],
        lod_rule=False,
        lol_rule=True,   # WHY: ">X l/s" v dokumentech je typický případ — PRAVIDLO W2b
        anomaly_threshold=100.0,
        alternative_units=["m3/hod", "m3/h"],
    ),

    "vydatnost_max_m3_den": FieldRule(
        quote_field="vydatnost_max_m3_den_quote",
        unit="m3/den",
        synonyms=[
            "maximální vydatnost",
            "max. vydatnost",
            "vydatnost maximální",
            "maximální čerpání",
            "Qmax",
            "maximální povolené čerpání",
        ],
        lod_rule=False,
        lol_rule=True,
        anomaly_threshold=8640.0,  # > 8640 m3/den = 100 l/s — anomalie
    ),

    "vydatnost_max_m3_mes": FieldRule(
        quote_field="vydatnost_max_m3_mes_quote",
        unit="m3/měsíc",
        synonyms=[
            "měsíční odběr",
            "max. měsíční odběr",
            "maximální měsíční odběr",
            "m3/měsíc",
            "m3/mes",
            "měsíční množství",
        ],
        lod_rule=False,
        lol_rule=True,
        anomaly_threshold=270000.0,  # > 270 000 m3/měs = 100 l/s kontinuálně
        pipeline_calculated=True,
        # WHY pipeline_calculated: hodnota počítána v sanitize.py [YIELD-CALC]
        # jako vydatnost_prumerna_m3_den × 30.44. Citát bude vždy None.
    ),

    "vydatnost_max_m3_rok": FieldRule(
        quote_field="vydatnost_max_m3_rok_quote",
        unit="m3/rok",
        synonyms=[
            "roční odběr",
            "max. roční odběr",
            "maximální roční odběr",
            "povolené roční množství",
            "m3/rok",
            "roční množství",
        ],
        lod_rule=False,
        lol_rule=True,
        anomaly_threshold=3000000.0,  # > 3 000 000 m3/rok = 100 l/s kontinuálně
        pipeline_calculated=True,
        # WHY pipeline_calculated: hodnota počítána v sanitize.py [YIELD-CALC]
        # jako vydatnost_prumerna_m3_den × 365. Citát bude vždy None.
    ),

    # ── Čerpací zkoušky ───────────────────────────────────────────────────────

    "cerpadlo_hloubka_m": FieldRule(
        quote_field="cerpadlo_hloubka_m_quote",
        unit="m",
        synonyms=[
            "hloubka čerpadla",
            "hloubka osazení čerpadla",
            "sací koš",
            "sací koš čerpadla",
            "hloubka sání",
            "čerpadlo osazeno v hloubce",
            "osazení čerpadla v hloubce",
        ],
        lod_rule=False,
        lol_rule=False,
        anomaly_threshold=None,  # WHY: cerpadlo_hloubka ≤ hloubka_vrtu — physical_checks
    ),
}


# ── Строковые поля скважины ───────────────────────────────────────────────────

@dataclass
class StringFieldRule:
    """
    Правила верификации строкового поля скважины.

    Отличие от FieldRule (числовые поля):
      - нет quote_field (строковые поля не имеют _quote в JSON-схеме)
      - нет unit, lod_rule, lol_rule, anomaly_threshold
      - keywords — ключевые слова которые ДОЛЖНЫ присутствовать в OCR
        если значение поля не null (нечёткий поиск по словам)
      - min_keyword_ratio — минимальная доля найденных ключевых слов
        для вердикта ocr_match (0.0–1.0, по умолчанию 0.5)
      - is_enum — True: поле имеет фиксированный набор значений (zhlavi_typ),
        False: свободный текст (vystroj_material, zhlavi_material)

    Стратегия верификации (аналог _fuzzy_find_popis в geo_verifier):
      1. Если json_value is None → skip
      2. Разбить json_value на ключевые слова (слова > 2 символов)
      3. Проверить каждое слово в нормализованном OCR
      4. Если найдено >= min_keyword_ratio слов → ocr_match
      5. Иначе → not_found

    WHY не цитата: строковые поля в JSON-схеме не имеют _quote-поля.
    Верификатор работает с самим значением поля.
    """
    keywords:          list[str]   # Ключевые слова для поиска в OCR
    min_keyword_ratio: float = 0.5  # Минимальная доля совпадений
    is_enum:           bool  = False # True: zhlavi_typ (запуštěná/polozapuštěná)


HGP_STRING_FIELD_RULES: dict[str, StringFieldRule] = {

    "vystroj_material": StringFieldRule(
        keywords=["PVC", "PE", "ocel", "beton", "sklolaminát",
                  "zárubnice", "pažnice", "výpažnice", "skruže"],
        min_keyword_ratio=0.4,
        # WHY 0.4: hodnota může být jen "PVC" (1 slovo) — stačí najít ho v OCR.
        # Nebo "betonové skruže" — stačí jedno ze dvou slov.
    ),

    "vystroj_dimenze_mm": StringFieldRule(
        keywords=[],  # WHY prázdné: dimenze se hledá přímo jako číslo (viz verifier)
        min_keyword_ratio=0.5,
        # Speciální logika: extrahujeme číslo z json_value ("160 mm" → "160")
        # a hledáme ho v OCR ve spojení s mm/D/DN/Ø.
        # keywords necháváme prázdné — verifier má vlastní regex logiku.
    ),

    "perforace_vypaznice": StringFieldRule(
        keywords=["perfor", "perforovan", "m"],
        min_keyword_ratio=0.4,
        # WHY 0.4 a "perfor": hodnota "37,0–45,0 m" neobsahuje slovo "perforace",
        # ale v OCR musí být zmínka o perforaci + čísla s m.
        # Čísla z hodnoty se hledají samostatně (viz verifier).
    ),

    "zhlavi_typ": StringFieldRule(
        keywords=["zapuštěná", "polozapuštěná", "zapustena", "polozapustena",
                  "zhlaví", "zhlavi"],
        min_keyword_ratio=0.4,
        is_enum=True,
        # WHY is_enum: pouze dvě povolené hodnoty — hledáme přímo enum-hodnotu v OCR.
    ),

    "zhlavi_material": StringFieldRule(
        keywords=[],  # WHY prázdné: generuje se dynamicky ze slov json_value
        min_keyword_ratio=0.5,
        # Příklady: "cementované zhlaví s ocelovou přírubou", "ocelový převlečný poklop"
        # Klíčová slova extrahujeme přímo z hodnoty JSON (slova > 3 znaky).
    ),
}
