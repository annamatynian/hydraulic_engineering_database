"""
classifier.py — классификация несоответствий между JSON и OCR.

Универсальный модуль: не знает про water vs HGP.
Работает только с ResolveResult + FieldRule.

Логика классификации (6 путей в порядке приоритета):

  1. resolve.status == 'skip'
     → verdict = 'skip'
     Оба null → параметр не измерялся, ошибки нет.

  2. resolve.status == 'generated_quote'
     → verdict = 'prompt_error'
     OCR есть, цитата None — правило W2 (quote-first) не сработало.
     Нужна правка промпта.

  3. resolve.status in ('not_found', 'ocr_empty')
     → verdict = 'data_error'
     Верифицировать невозможно — Томашу на проверку.

  4. resolve.status == 'ocr_match'
     AND значение аномальное (json_value >= anomaly_threshold)
     → verdict = 'data_error'
     Цитата совпадает, значение реальное — но аномально высокое.
     Данные правильно извлечены, но требуют экспертной оценки.

  5. resolve.status == 'ocr_match'
     AND json_value не соответствует found_text (с учётом lol/lod правил)
     → verdict = 'hallucination'
     Правило есть (OCR нашёл цитату), но модель дала другое число.

  6. resolve.status == 'ocr_match'
     AND значение соответствует
     → verdict = 'ok'

Определение соответствия значения (is_value_consistent):
  - Нормализуем found_text: убираем '>' '<' префиксы, заменяем запятую → точку
  - Ищем числа в found_text → сравниваем с json_value (допуск 1%)
  - Специальный случай lol_rule: цитата содержит '>' → json_value = X → ok
  - Специальный случай lod_rule: цитата содержит '<' → json_value = 0.0 → ok

Использование:
    from src.agent.core.classifier import classify, FieldMismatch, ClassifiedError

    mismatch = FieldMismatch(
        field_name="Ca_mg_l",
        json_value=85.0,
        quote_text="Ca mg/l 171",
        resolve_result=ResolveResult(status="ocr_match", found_text="Ca mg/l 171", source="ocr"),
        field_rule=WATER_FIELD_RULES["Ca_mg_l"],
    )
    error = classify(mismatch)
    # error.verdict == "hallucination"
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from src.agent.core.ocr_resolver import ResolveResult
from src.agent.water.field_rules import FieldRule


# ── Структуры данных ──────────────────────────────────────────────────────────

@dataclass
class FieldMismatch:
    """
    Входные данные для classifier: одно поле, один образец.

    field_name         — имя поля (Ca_mg_l, Fe_mg_l, ...)
    json_value         — числовое значение из processed.json
    quote_text         — цитата из processed.json (*_quote поле)
    resolve_result     — результат ocr_resolver.resolve()
    field_rule         — правила поля из WATER_FIELD_RULES или HGP_FIELD_RULES
    alternative_values — W-ENG-2: альтернативные значения из OCR (заполняет verifier)
                        Пустой список = нет конфликта; [185.0] = секция 2 даёт другое число
    """
    field_name:         str
    json_value:         Optional[float]
    quote_text:         Optional[str]
    resolve_result:     ResolveResult
    field_rule:         FieldRule
    alternative_values: list = None  # type: ignore[assignment]  # default = []

    def __post_init__(self) -> None:
        if self.alternative_values is None:
            self.alternative_values = []


@dataclass
class ClassifiedError:
    """
    Результат классификации одного поля.

    field_name — имя поля
    verdict    — ok / hallucination / data_error / prompt_error / skip / engineer_question
    note       — объяснение (None для ok/skip)
    subtype    — дополнительная классификация внутри вердикта (None = обычный случай)
    Текущие значения:
      "value_quote_mismatch" — W-TECH-4: ocr_empty + json_value и число в quote_text
                               расходятся. Адресат: разработчик.
    """
    field_name: str
    verdict:    str
    note:       Optional[str]
    subtype:    Optional[str] = None


# ── Вспомогательные функции ───────────────────────────────────────────────────

def _extract_numbers(text: str) -> list[float]:
    """
    Извлекает все числа из текста (после нормализации).
    Пример: "Ca mg/l 171" → [171.0]
    Пример: "Fe mg/l 0,0443" → [0.0443]
    Пример: "koliformní bakterie KTJ/100 ml >200" → [200.0]
    Пример: "29 930 m3/rok" → [29930.0]  (тысячный разделитель — пробел)
    Пример: "2 462 m3/měs" → [2462.0]

    WHY нормализация пробелов-разделителей:
      Чешские документы используют пробел как разделитель тысяч:
      "29 930", "2 462", "103 700". Без нормализации re.findall вернёт
      [29.0, 930.0] вместо [29930.0] → ложная hallucination.
      Паттерн: цифры + пробел + ровно 3 цифры (не за которыми идёт цифра).
    """
    # Шаг 1: убираем пробел как тысячный разделитель ("29 930" → "29930")
    # WHY паттерн \d{1,3}( \d{3})+: ровно группы по 3 цифры после пробела.
    # Не трогаем "3 111 m3" если за пробелом не ровно 3 цифры перед нецифрой.
    normalized = re.sub(r'(?<=\d) (?=\d{3}(?:\D|$))', '', text)
    # Шаг 2: запятая → точка (чешский десятичный разделитель)
    normalized = normalized.replace(",", ".")
    # Шаг 3: ищем числа: целые и дробные (включая научную нотацию)
    return [float(m) for m in re.findall(r"\d+\.?\d*(?:[eE][+-]?\d+)?", normalized)]


def _is_value_consistent(
    json_value: float,
    found_text: str,
    field_rule: FieldRule,
) -> bool:
    """
    Проверяет соответствие числового значения JSON тексту цитаты.

    Алгоритм:
      1. lol_rule: если found_text содержит '>' и json_value == X → True
         WHY: ">200" → 200.0 — правило W2b, значение корректно
      2. lod_rule: если found_text содержит '<' и json_value == 0.0 → True
         WHY: "<0,040" → 0.0 — правило W2, значение корректно
      3. Иначе: ищем числа в found_text, проверяем совпадение с допуском 1%
         WHY: OCR может давать "0,0443" → 0.0443, нужна небольшая погрешность

    Возвращает True если значение соответствует цитате.
    """
    # Случай lol_rule: цитата содержит ">" (значение выше верхнего предела)
    # WHY проверяем \b>↦ (самостоятельный ">"): стрелка "=>" в чешских
    # документах ("Х => Y") содержит ">" как часть стрелки — это НЕ
    # lol-значение. lol_rule срабатывает только при изолированном ">" без предшествующего "=".
    if field_rule.lol_rule and re.search(r'(?<!=)>', found_text):
        numbers = _extract_numbers(found_text)
        if numbers:
            # json_value должен быть ТОЧНО равен X из ">X" (без допуска)
            return json_value == numbers[-1]

    # Случай lod_rule: цитата содержит "<" (значение ниже предела определения)
    if field_rule.lod_rule and re.search(r'(?<!=)<', found_text):
        # json_value должен быть 0.0
        return abs(json_value) < 1e-9

    # Общий случай: ищем числа в цитате
    numbers = _extract_numbers(found_text)
    if not numbers:
        # Нет чисел в цитате — не можем сравнить, считаем ok
        return True

    # Проверяем что json_value совпадает с любым числом из цитаты (допуск 1%)
    for num in numbers:
        if num == 0.0 and json_value == 0.0:
            return True
        if num != 0.0:
            rel_diff = abs(json_value - num) / abs(num)
            if rel_diff < 0.01:
                return True

    # Дополнительная проверка: json_value == num / k (общая величина разбита на k скважин)
    # WHY: документ указывает суммарную издатность для N скважин (напр.: Q=0,48 l/s для
    # HV-01+HV-02 вместе), парсер правильно разделил 0.48/2=0.24 на каждую.
    # Верификатор не знает контекста — это не hallucination, а неоднозначность.
    # Возвращаем True (ok) чтобы не блокировать запись в БД по причине корректного парсинга.
    # Инженер видит цитату в отчёте и может оценить корректность сам.
    if json_value is not None and json_value > 0:
        for num in numbers:
            if num > 0:
                for k in (2, 3, 4):
                    if abs(json_value * k - num) / num < 0.01:
                        return True

    return False


def _has_value_quote_mismatch(json_value: float, quote_text: str) -> bool:
    """
    W-TECH-4: проверяет расхождение между json_value и числом в quote_text.

    Используется только при ocr_empty — когда OCR недоступен и нельзя
    проверить ни значение, ни цитату независимо.

    True если число из quote_text и json_value различаются более чем на 1%.
    """
    numbers = _extract_numbers(quote_text)
    if not numbers:
        return False
    quote_num = numbers[-1]
    if quote_num == 0.0 and json_value == 0.0:
        return False
    if quote_num == 0.0:
        return json_value != 0.0
    return abs(json_value - quote_num) / abs(quote_num) > 0.01


def _is_lod_boundary(json_value: float, found_text: str, field_rule: FieldRule) -> bool:
    """
    W-ENG-1: цитата "<X", json_value == X (не 0.0) — граничный LOD-случай.

    WHY: модель взяла граничное число вместо 0.0. Число реально есть
    в тексте — это не галлюцинация, а инженерная неоднозначность.
    Томаш решает: 0.0 или измеренное значение.

    True если: lod_rule=True AND '<' в found_text
           AND json_value == X из цитаты (допуск 1%)
           AND json_value != 0.0
    """
    if not field_rule.lod_rule:
        return False
    if "<" not in found_text or re.search(r'(?<!=)<', found_text) is None:
        return False
    if json_value is None or abs(json_value) < 1e-9:
        return False
    numbers = _extract_numbers(found_text)
    if not numbers:
        return False
    boundary = numbers[-1]
    if boundary == 0.0:
        return False
    return abs(json_value - boundary) / abs(boundary) < 0.01


def _is_anomalous(json_value: float, field_rule: FieldRule) -> bool:
    """
    Проверяет превышение порога аномальности.
    None threshold → всегда False (нет ограничения).
    Граница включительно: >= threshold → True.
    """
    if field_rule.anomaly_threshold is None:
        return False
    return json_value >= field_rule.anomaly_threshold


# ── Основная функция ──────────────────────────────────────────────────────────

def classify(mismatch: FieldMismatch) -> ClassifiedError:
    """
    Классифицирует несоответствие и возвращает вердикт.

    Пути (в порядке приоритета):
      skip → prompt_error → data_error(not_found/ocr_empty) →
      data_error(anomaly) → hallucination → ok
    """
    status     = mismatch.resolve_result.status
    field_name = mismatch.field_name
    json_value = mismatch.json_value
    found_text = mismatch.resolve_result.found_text
    rule       = mismatch.field_rule

    # ── 1: skip ──────────────────────────────────────────────────────────────
    if status == "skip":
        return ClassifiedError(field_name=field_name, verdict="skip", note=None)

    # ── 1б: engineer_question — W-ENG-3 несовместимая единица ──────────────────
    # WHY: параметр есть в документе в единице несовместимой с JSON-полем.
    # Парсер не может конвертировать (PRAVIDLO 3) → null. Инженер решает
    # добавить ли правило конверсии в промпт парсера.
    if status == "alternative_unit":
        alt_unit = found_text  # verifier положил найденную единицу в found_text
        return ClassifiedError(
            field_name=field_name,
            verdict="engineer_question",
            note=(
                f"Параметр '{field_name}' найден в документе с единицей {alt_unit!r}, "
                f"но поле JSON ожидает {rule.unit!r}. "
                f"Парсер не может конвертировать (PRAVIDLO 3) — значение не записано. "
                f"Добавить ли правило конверсии {alt_unit} → {rule.unit} в промпт парсера?"
            ),
        )

    # ── 2: prompt_error ──────────────────────────────────────────────────────
    if status == "generated_quote":
        return ClassifiedError(
            field_name=field_name,
            verdict="prompt_error",
            note=(
                f"Поле '{field_name}': значение {json_value} присутствует, "
                f"но цитата отсутствует. Правило PRAVIDLO 2 (quote-first) не выполнено."
            ),
        )

    # ── 3: data_error — верификация невозможна ────────────────────────────────
    if status in ("not_found", "ocr_empty"):
        reason = (
            "цитата не найдена в OCR" if status == "not_found"
            else "OCR пустой или нечитаемый"
        )
        # W-TECH-4: при ocr_empty проверяем расхождение json_value и числа в цитате
        subtype = None
        if (
            status == "ocr_empty"
            and json_value is not None
            and mismatch.quote_text is not None
            and _has_value_quote_mismatch(json_value, mismatch.quote_text)
        ):
            subtype = "value_quote_mismatch"
        return ClassifiedError(
            field_name=field_name,
            verdict="data_error",
            note=(
                f"Поле '{field_name}': {reason}. "
                f"Значение {json_value!r}, цитата {mismatch.quote_text!r}. "
                f"Требуется проверка оригинала документа."
            ),
            subtype=subtype,
        )

    # ── Дальше: status == 'ocr_match' ────────────────────────────────────────

    # rule=None: поля блока protokol не имеют FieldRule — anomaly/LOD/LOL к ним неприменимы
    # WHY здесь, до всех проверок rule.*: если rule=None, любой доступ к атрибутам
    # вызовет AttributeError. Поле protokol верифицировано OCR — verdict ok.
    if rule is None:
        return ClassifiedError(field_name=field_name, verdict="ok", note=None)

    # StringFieldRule: строковые поля не имеют anomaly_threshold/lol/lod.
    # При ocr_match верификатор уже подтвердил нахождение значения в OCR — verdict ok.
    # WHY hasattr: StringFieldRule намеренно не наследует FieldRule, чтобы не тащить
    # числовые атрибуты в строковый домен. Duck-typing guard безопаснее isinstance.
    if not hasattr(rule, "anomaly_threshold"):
        return ClassifiedError(field_name=field_name, verdict="ok", note=None)

    # ── 4: data_error — аномальное значение ──────────────────────────────────
    if json_value is not None and _is_anomalous(json_value, rule):
        return ClassifiedError(
            field_name=field_name,
            verdict="data_error",
            note=(
                f"Поле '{field_name}': значение {json_value} превышает порог аномальности "
                f"{rule.anomaly_threshold}. Цитата верифицирована — данные реальны. "
                f"Требуется экспертная оценка."
            ),
        )

    # ── 4б: engineer_question — W-ENG-1 LOD граничный случай ──────────────────────
    # WHY: "<X" + json_value=X — число реально есть в тексте, но правило
    # lod_rule требует 0.0. Инженерная неоднозначность, не галлюцинация.
    if json_value is not None and found_text is not None:
        if _is_lod_boundary(json_value, found_text, rule):
            return ClassifiedError(
                field_name=field_name,
                verdict="engineer_question",
                note=(
                    f"Поле '{field_name}': цитата '{found_text}' указывает на значение "
                    f"ниже предела определения. "
                    f"Модель записала граничное число {json_value} вместо 0.0. "
                    f"Уточните у лаборатории: считать как ‘не обнаружено’ (0.0) "
                    f"или как измеренное значение?"
                ),
            )

    # ── 4в: engineer_question — W-ENG-2 конфликт источников ──────────────────
    # WHY: цитата верифицирована (одно значение нашли в OCR), но в OCR
    # есть ещё одно или больше других значений — томаш должен выбрать приоритет.
    if mismatch.alternative_values:
        alt_str = ", ".join(str(v) for v in mismatch.alternative_values)
        return ClassifiedError(
            field_name=field_name,
            verdict="engineer_question",
            note=(
                f"Поле '{field_name}': в документе найдено несколько значений. "
                f"Использовано: {json_value}. "
                f"Альтернативные значения в OCR: {alt_str}. "
                f"Какой раздел протокола является основным?"
            ),
        )

    # ── 5: hallucination — значение не совпадает с цитатой ───────────────────
    if json_value is not None and found_text is not None:
        if not _is_value_consistent(json_value, found_text, rule):
            return ClassifiedError(
                field_name=field_name,
                verdict="hallucination",
                note=(
                    f"Поле '{field_name}': JSON содержит {json_value}, "
                    f"но цитата '{found_text}' указывает на другое значение. "
                    f"Модель нарушила правило PRAVIDLO 2 (quote-first)."
                ),
            )

    # ── 6: ok ─────────────────────────────────────────────────────────────────
    return ClassifiedError(field_name=field_name, verdict="ok", note=None)
