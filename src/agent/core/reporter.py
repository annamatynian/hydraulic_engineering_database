"""
reporter.py — генерация отчётов агента верификации.

Два типа отчётов:

  generate_tomas_report() — для Томаша (чешский Markdown):
    Содержит только data_error: реальные данные документа которые
    требуют экспертной проверки. Всё остальное Томаша не касается.
    Файл: data/reports/agent/{stem}.report.md

  generate_prompt_report() — для разработчика (русский Markdown):
    Содержит только prompt_error: случаи где цитата отсутствует
    при наличии значения. Указывает на проблему в промпте v2_water_analysis.txt.
    Файл: data/reports/agent/{stem}.prompt_changes.md

Почему отдельный модуль (не в orchestrator.py):
  - Форматирование отчётов независимо от логики оркестрации.
  - Reporter легко протестировать изолированно.
  - HGP-агент будет использовать тот же reporter без изменений.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Sequence

from src.agent.core.classifier import ClassifiedError


# ── Отчёт для Томаша ─────────────────────────────────────────────────────────

def generate_tomas_report(
    errors:          Sequence[ClassifiedError],
    cislo_protokolu: str,
    source_file:     str,
) -> str:
    """
    Генерирует Markdown-отчёт на чешском для Томаша.

    Включает только data_error — случаи где данные реальны но требуют
    экспертной оценки (аномалии, невозможность верификации через OCR).

    Параметры:
      errors          — список ClassifiedError из classifier
      cislo_protokolu — номер протокола (для заголовка)
      source_file     — имя processed.json (для идентификации)
    """
    # W-TECH-4: value_quote_mismatch идёт разработчику, не Томашу
    data_errors = [
        e for e in errors
        if e.verdict == "data_error" and e.subtype != "value_quote_mismatch"
    ]
    eng_questions = [e for e in errors if e.verdict == "engineer_question"]
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    lines: list[str] = [
        f"## Protokol: {cislo_protokolu}",
        f"",
        f"**Soubor:** `{source_file}`  ",
        f"**Datum kontroly:** {ts}",
        f"",
    ]

    if not data_errors and not eng_questions:
        lines += [
            "### Výsledek ověření",
            "",
            "✅ Všechna pole byla úspěšně ověřena. Žádné nesrovnalosti nebyly nalezeny.",
            "",
        ]
        return "\n".join(lines)

    if data_errors:
        lines += [
            "### Nalezené nesrovnalosti",
            "",
            "Níže uvedená pole vyžadují Vaši kontrolu v původním dokumentu.",
            "",
            "| Pole | Poznámka |",
            "|------|----------|",
        ]
        for e in data_errors:
            note = e.note or "—"
            # Экранируем | в note чтобы не ломать таблицу
            note_escaped = note.replace("|", "\\|")
            lines.append(f"| `{e.field_name}` | {note_escaped} |")

    if eng_questions:
        lines += [
            "",
            "### Otázky k rozhodnutí",
            "",
            "Níže uvedená pole jsou technicky správně přečtena z dokumentu, "
            "ale vyžadují Vaše rozhodnutí o správné interpretaci.",
            "",
            "| Pole | Popis situace |",
            "|------|---------------|",
        ]
        for e in eng_questions:
            note = e.note or "—"
            note_escaped = note.replace("|", "\\|")
            lines.append(f"| `{e.field_name}` | {note_escaped} |")

    lines += [
        "",
        "### Doporučení",
        "",
        "Zkontrolujte prosím výše uvedená pole v původním laboratorním protokolu "
        "a potvrďte správnost hodnot.",
        "",
    ]

    return "\n".join(lines)


# ── Отчёт о правках промпта ───────────────────────────────────────────────────

def append_engineer_questions_log(
    errors:          Sequence[ClassifiedError],
    cislo_protokolu: str,
    source_file:     str,
    log_path:        "Path",
) -> bool:
    """
    Дописывает новые engineer_question в накопительный лог-файл.

    Файл: data/reports/agent/engineer_questions.md
    Формат: append-only — каждый запуск добавляет секцию в конец файла.
    Существующие записи не изменяются.

    Возвращает True если записал хотя бы один вопрос, False если нечего писать.
    """
    from pathlib import Path as _Path

    eng_questions = [e for e in errors if e.verdict == "engineer_question"]
    if not eng_questions:
        return False

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    lines: list[str] = [
        "",
        "---",
        "",
        f"### {cislo_protokolu} — {ts}",
        "",
        f"**Soubor:** `{source_file}`",
        "",
        "| Pole | Popis situace |",
        "|------|---------------|",
    ]
    for e in eng_questions:
        note = e.note or "—"
        note_escaped = note.replace("|", "\\|")
        lines.append(f"| `{e.field_name}` | {note_escaped} |")
    lines.append("")

    log_path = _Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    # Если файл новый — добавляем заголовок
    if not log_path.exists():
        header = "# Engineer Questions Log\n\nНакопительный журнал вопросов инженеру.\n"
        log_path.write_text(header, encoding="utf-8")

    with log_path.open("a", encoding="utf-8") as f:
        f.write("\n".join(lines))

    return True


def generate_prompt_report(
    errors:      Sequence[ClassifiedError],
    source_file: str,
) -> str:
    """
    Генерирует Markdown-отчёт на русском о проблемах в промпте.

    Включает только prompt_error — случаи где значение присутствует,
    но цитата отсутствует (нарушение PRAVIDLO 2 / quote-first).

    Параметры:
      errors      — список ClassifiedError из classifier
      source_file — имя processed.json (для идентификации)
    """
    prompt_errors = [e for e in errors if e.verdict == "prompt_error"]
    # W-TECH-4: подозрение на скоординированную галлюцинацию — адресат: разработчик
    mismatch_errors = [
        e for e in errors
        if e.verdict == "data_error" and e.subtype == "value_quote_mismatch"
    ]
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    lines: list[str] = [
        f"## Анализ промпта: `{source_file}`",
        f"",
        f"**Дата проверки:** {ts}",
        f"",
    ]

    if not prompt_errors and not mismatch_errors:
        lines += [
            "### Результат",
            "",
            "✅ Нарушений правила PRAVIDLO 2 (quote-first) не обнаружено.",
            "",
        ]
        return "\n".join(lines)

    lines += [
        "### Обнаруженные нарушения PRAVIDLO 2 (quote-first)",
        "",
        "Следующие поля содержат значения без обязательной цитаты (`_quote = null`).",
        "Это указывает на то, что модель нарушила правило W2 или промпт недостаточно",
        "строго его формулирует.",
        "",
        "| Поле | Описание проблемы |",
        "|------|-------------------|",
    ]

    for e in prompt_errors:
        note = e.note or "Значение присутствует, цитата отсутствует."
        note_escaped = note.replace("|", "\\|")
        lines.append(f"| `{e.field_name}` | {note_escaped} |")

    if mismatch_errors:
        lines += [
            "",
            "### Подозрение на скоординированную галлюцинацию (W-TECH-4)",
            "",
            "Следующие поля: OCR пустой, но json_value и число в цитате расходятся.",
            "Возможная причина: экстрактор сгенерировал значение и цитату независимо друг от друга.",
            "",
            "| Поле | Описание |",
            "|------|----------|",
        ]
        for e in mismatch_errors:
            note = e.note or "—"
            note_escaped = note.replace("|", "\\|")
            lines.append(f"| `{e.field_name}` | {note_escaped} |")

    lines += [
        "",
        "### Рекомендация",
        "",
        "Проверьте формулировку **PRAVIDLO 2** и **PRAVIDLO W2** в файле",
        "`prompts/v2_water_analysis.txt`. Убедитесь что:",
        "",
        "- Правило явно требует цитату для каждого числового поля.",
        "- Примеры в промпте показывают корректный формат `_quote`.",
        "- Для значений `<LOQ` и `>LOQ` правило W2/W2b явно прописано.",
        "",
        f"**Затронутые документы:** `{source_file}`",
        "",
    ]

    return "\n".join(lines)
