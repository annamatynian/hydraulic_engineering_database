"""
field_rules.py — правила верификации для 7 полей water-агента.

Каждое поле имеет набор правил которые classifier использует для:
  - поиска синонимов в OCR (synonyms)
  - определения правильного поля цитаты (quote_field)
  - понимания специальных кодировок значений (lod_rule, lol_rule)
  - пометки аномальных значений для Томаша (anomaly_threshold)

Источники:
  - Синонимы и единицы: prompts/v2_water_analysis.txt (SYNONYMA PARAMETRŮ)
  - Пороги аномальности: реальные данные w_doc1..w_doc14, Excel Water_analysis_evaluation.xlsx
  - Правила LOQ/LOL: PRAVIDLO W2 и W2b из промпта

Почему отдельный файл (не в classifier.py):
  - При добавлении HGP-агента hgp/field_rules.py будет иметь ту же структуру.
  - Classifier остаётся универсальным — он не знает про конкретные поля.
  - Правила можно менять не трогая логику классификации.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class FieldRule:
    """
    Правила верификации одного поля.

    Атрибуты:
      quote_field        — имя поля цитаты в processed.json (e.g. "Ca_mg_l_quote")
      unit               — ожидаемая единица в документе (e.g. "mg/l", "KTJ/100ml")
      synonyms           — список синонимов параметра в чешских/словацких документах
      lod_rule           — True: <LOQ кодируется как 0.0 (PRAVIDLO W2)
      lol_rule           — True: >X кодируется как X float (PRAVIDLO W2b)
      anomaly_threshold  — если значение > порога → data_error для Томаша (None = нет порога)
    """
    quote_field:        str
    unit:               str
    synonyms:           list[str]
    lod_rule:           bool           = True
    lol_rule:           bool           = False
    anomaly_threshold:  Optional[float] = None
    alternative_units:  list[str]           = field(default_factory=list)
    # WHY: некоторые лаборатории указывают параметр в единице, несовместимой с полем JSON.
    # Пример: Mn в µg/l при поле Mn_mg_l. Парсер не может конвертировать (PRAVIDLO 3)
    # и ставит null. Верификатор при skip проверяет OCR на наличие этих единиц рядом
    # с синонимом параметра → engineer_question (W-ENG-3).


# ── 7 полей water-агента ──────────────────────────────────────────────────────

WATER_FIELD_RULES: dict[str, FieldRule] = {

    "Ca_mg_l": FieldRule(
        quote_field="Ca_mg_l_quote",
        unit="mg/l",
        synonyms=["Ca", "vápník", "calcium"],
        lod_rule=True,
        lol_rule=False,   # Ca не имеет верхнего предела прибора в лабораторных протоколах
        anomaly_threshold=None,  # Ca очень вариативен: w_doc1=171, w_doc11=445 — нет порога
    ),

    "Fe_mg_l": FieldRule(
        quote_field="Fe_mg_l_quote",
        unit="mg/l",
        synonyms=["Fe", "železo", "iron"],
        lod_rule=True,
        lol_rule=True,    # Fe >X встречается в сильно загрязнённых водах
        anomaly_threshold=50.0,  # Fe > 50 mg/l — явная аномалия (ПДК 0.2, геол. до 0.5)
    ),

    "Mn_mg_l": FieldRule(
        quote_field="Mn_mg_l_quote",
        unit="mg/l",
        synonyms=["Mn", "mangan", "manganese"],
        lod_rule=True,
        lol_rule=True,    # Mn >X тоже встречается
        anomaly_threshold=5.0,  # Mn > 5 mg/l — явная аномалия (ПДК 0.05)
        alternative_units=["µg/l", "ug/l", "μg/l"],  # WHY: ALS Czech Republic указывает Mn в µg/l (W-ENG-3)
    ),

    "konduktivita_ms_m": FieldRule(
        quote_field="konduktivita_quote",
        unit="mS/m",
        # WHY: в OCR могут быть варианты с "25 °C" и без, с "elektrická" и без
        synonyms=[
            "elektrická konduktivita",
            "konduktivita",
            "elektrická vodivost",
            "měrná vodivost",
        ],
        lod_rule=True,    # конduктивность может быть <LOQ (очень чистая вода)
        lol_rule=False,
        anomaly_threshold=1000.0,  # > 1000 mS/m — аномалия (типичные значения 50-500)
    ),

    "koliformni_ktj_100ml": FieldRule(
        quote_field="koliformni_quote",
        unit="KTJ/100ml",
        synonyms=[
            "koliformní bakterie",
            "koliformy",
            "Koliformné baktérie",
            "total coliforms",
        ],
        lod_rule=True,    # 0 KTJ/100ml — норма (ниже предела определения)
        lol_rule=True,    # >200 KTJ/100ml — типичный случай загрязнения (w_doc7)
        anomaly_threshold=None,  # любое значение >0 уже нарушение нормы — нет отдельного порога
    ),

    "ecoli_ktj_100ml": FieldRule(
        quote_field="ecoli_quote",
        unit="KTJ/100ml",
        synonyms=[
            "Escherichia coli",
            "E. coli",
            "E.coli",
            "escherichia coli",
        ],
        lod_rule=True,    # 0 KTJ/100ml — норма
        lol_rule=True,    # >X встречается при загрязнении
        anomaly_threshold=None,  # любое значение >0 — нарушение нормы (ПДК = 0)
    ),

    "tvrdost_mmol_l": FieldRule(
        quote_field="tvrdost_mmol_l_quote",
        unit="mmol/l",
        synonyms=[
            "Tvrdost",
            "Celková tvrdost",
            "Tvrdosť",
            "suma Ca a Mg",
            "Suma Ca+Mg",
            "celková tvrdost",
        ],
        lod_rule=True,
        lol_rule=False,
        anomaly_threshold=50.0,  # > 50 mmol/l — аномалия (реальные max: w_doc11=20.9)
    ),
}
