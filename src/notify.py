"""
notify.py — Email-уведомления через AWS SES.

Pipeline-agnostic: работает одинаково для водного (w_ingest.py)
и скважинного (ingest.py) пайплайнов. Различие только в теме письма
и контексте трейсбэка — передаётся через параметр pipeline_type.

═══════════════════════════════════════════════════════════════
ТРИ ПОТОКА УВЕДОМЛЕНИЙ
═══════════════════════════════════════════════════════════════

  send_engineer_report(report_md, xlsx_s3_key, cislo_doc, pipeline_type)
    → Инженеру (Чехия): вопросы к данным на чешском
    → Только если report_md содержит данные (data_error / engineer_question)
    → HTML-письмо: таблица вопросов + кнопка скачать XLSX из S3

  send_tomas_alert(prompt_changes_md, source_pdf, pipeline_type)
    → Томашу (Колумбия): нарушения PRAVIDLO 2 / value_quote_mismatch
    → Только если prompt_changes_md содержит ошибки
    → HTML-письмо: таблица нарушений + имя PDF

  send_tomas_crash(traceback_str, pdf_name, stage, pipeline_type)
    → Томашу (Колумбия): необработанное исключение в пайплайне
    → Всегда при падении — независимо от pipeline_type
    → HTML-письмо: этап падения + трейсбэк + имя файла

═══════════════════════════════════════════════════════════════
АРХИТЕКТУРА
═══════════════════════════════════════════════════════════════

  Транспорт: boto3.client("ses"), регион из AWS_REGION.
  Адреса: NOTIFY_ENGINEER_EMAIL, NOTIFY_TOMAS_EMAIL (из os.environ).
  Отправитель: тот же адрес что получатель (SES sandbox ограничение).

  Fallback-политика:
    - boto3 не установлен → лог в stderr, не исключение
    - SES не настроен / email не верифицирован → лог в stderr, не исключение
    - Пустые адреса → лог в stderr, не исключение
    WHY: notify — вторичный процесс. Падение уведомления не должно
    маскировать результат основного пайплайна.

  Локальный режим (LOCAL_NOTIFY_DIR задан):
    Вместо отправки сохраняет HTML-файлы в указанную папку.
    Используется для разработки и тестирования без AWS.

Переменные окружения:
  NOTIFY_ENGINEER_EMAIL   — email инженера (Чехия)
  NOTIFY_TOMAS_EMAIL      — email Томаша (Колумбия)
  AWS_REGION              — регион SES (по умолчанию eu-central-1)
  S3_BUCKET               — имя бакета для ссылок на XLSX
  LOCAL_NOTIFY_DIR        — если задан, письма сохраняются как .html файлы
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

PipelineType = Literal["water", "hgp"]

# ── Конфигурация ──────────────────────────────────────────────────────────────

def _engineer_email() -> str:
    return os.environ.get("NOTIFY_ENGINEER_EMAIL", "")

def _tomas_email() -> str:
    return os.environ.get("NOTIFY_TOMAS_EMAIL", "")

def _aws_region() -> str:
    return os.environ.get("AWS_REGION", "eu-central-1")

def _s3_bucket() -> str:
    return os.environ.get("S3_BUCKET", "hydrodb-bucket")

def _local_dir() -> Path | None:
    d = os.environ.get("LOCAL_NOTIFY_DIR", "")
    return Path(d) if d else None


# ── Транспорт ─────────────────────────────────────────────────────────────────

def _ses_client():
    """boto3 SES-клиент или None если недоступен."""
    try:
        import boto3
        return boto3.client("ses", region_name=_aws_region())
    except ImportError:
        print("[notify] boto3 не установлен — письма не будут отправлены", file=sys.stderr)
        return None
    except Exception as e:
        print(f"[notify] SES-клиент недоступен: {e}", file=sys.stderr)
        return None


def _send_email(*, to: str, subject: str, html_body: str) -> bool:
    """
    Отправляет HTML-письмо через SES или сохраняет локально.
    Возвращает True при успехе, False при любой ошибке.
    """
    if not to:
        print(f"[notify] Адрес получателя не задан, письмо пропущено: {subject!r}", file=sys.stderr)
        return False

    # Локальный режим — сохраняем как HTML-файл
    local_dir = _local_dir()
    if local_dir is not None:
        try:
            local_dir.mkdir(parents=True, exist_ok=True)
            ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            safe_subject = subject[:60].replace("/", "_").replace("\\", "_").replace(" ", "_")
            out = local_dir / f"{ts}_{safe_subject}.html"
            out.write_text(html_body, encoding="utf-8")
            print(f"[notify] [LOCAL] Письмо сохранено: {out}")
            return True
        except OSError as e:
            print(f"[notify] Не удалось сохранить письмо локально: {e}", file=sys.stderr)
            return False

    # SES-отправка
    ses = _ses_client()
    if ses is None:
        return False

    # WHY from == to: SES sandbox требует верифицированный отправитель.
    # В production request добавим отдельный FROM адрес (noreply@hydrodb.cz).
    # Сейчас используем адрес получателя как отправителя — работает в sandbox.
    from_addr = to

    try:
        ses.send_email(
            Source=from_addr,
            Destination={"ToAddresses": [to]},
            Message={
                "Subject": {"Data": subject, "Charset": "UTF-8"},
                "Body": {"Html": {"Data": html_body, "Charset": "UTF-8"}},
            },
        )
        print(f"[notify] Письмо отправлено → {to}: {subject!r}")
        return True
    except Exception as e:
        print(f"[notify] Ошибка отправки письма → {to}: {e}", file=sys.stderr)
        return False


# ── HTML-шаблоны ──────────────────────────────────────────────────────────────

_BASE_STYLE = """
  body { font-family: Arial, sans-serif; font-size: 14px; color: #222; margin: 0; padding: 0; background: #f5f5f5; }
  .wrap { max-width: 640px; margin: 32px auto; background: #fff; border-radius: 8px; border: 1px solid #e0e0e0; overflow: hidden; }
  .header { background: #1D9E75; padding: 20px 28px; }
  .header h1 { color: #fff; font-size: 18px; margin: 0; font-weight: normal; }
  .header p { color: #c8f0e4; font-size: 13px; margin: 4px 0 0; }
  .body { padding: 24px 28px; }
  .meta { font-size: 13px; color: #666; margin-bottom: 20px; line-height: 1.6; }
  .meta strong { color: #333; }
  h2 { font-size: 15px; font-weight: bold; color: #1D9E75; margin: 20px 0 10px; border-bottom: 1px solid #e8f5f0; padding-bottom: 6px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; margin-bottom: 16px; }
  th { text-align: left; padding: 8px 10px; background: #f0faf6; color: #555; font-weight: bold; border-bottom: 2px solid #c8e6d8; }
  td { padding: 8px 10px; border-bottom: 1px solid #f0f0f0; vertical-align: top; }
  tr:last-child td { border-bottom: none; }
  code { background: #f4f4f4; padding: 1px 5px; border-radius: 3px; font-family: monospace; font-size: 12px; color: #c0392b; }
  .btn { display: inline-block; margin-top: 20px; padding: 10px 22px; background: #1D9E75; color: #fff; border-radius: 5px; text-decoration: none; font-size: 14px; font-weight: bold; }
  .ok-box { background: #f0faf6; border-left: 4px solid #1D9E75; padding: 12px 16px; border-radius: 4px; color: #0F6E56; font-size: 14px; margin: 12px 0; }
  .warn-box { background: #fff8ec; border-left: 4px solid #e0a800; padding: 12px 16px; border-radius: 4px; color: #7a5800; font-size: 14px; margin: 12px 0; }
  .err-box { background: #fef2f2; border-left: 4px solid #dc2626; padding: 12px 16px; border-radius: 4px; color: #991b1b; font-size: 14px; margin: 12px 0; }
  .footer { padding: 14px 28px; background: #f9f9f9; border-top: 1px solid #eee; font-size: 12px; color: #999; }
  pre { background: #1e1e1e; color: #d4d4d4; padding: 16px; border-radius: 6px; font-size: 12px; overflow-x: auto; white-space: pre-wrap; word-break: break-all; line-height: 1.5; }
"""

def _wrap(header_title: str, header_sub: str, body_html: str) -> str:
    ts = datetime.now(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")
    return f"""<!DOCTYPE html>
<html lang="cs"><head><meta charset="UTF-8">
<style>{_BASE_STYLE}</style></head><body>
<div class="wrap">
  <div class="header">
    <h1>{header_title}</h1>
    <p>{header_sub}</p>
  </div>
  <div class="body">{body_html}</div>
  <div class="footer">HydroLab pipeline · {ts}</div>
</div>
</body></html>"""


def _pipeline_label(pipeline_type: PipelineType) -> str:
    return {"water": "Laboratorní protokol (voda)", "hgp": "Hydrogeologický průzkum (vrty)"}[pipeline_type]


def _pipeline_label_ru(pipeline_type: PipelineType) -> str:
    return {"water": "водный анализ", "hgp": "скважины (HGP)"}[pipeline_type]


# ── Парсинг Markdown-отчётов ──────────────────────────────────────────────────

def _has_content(report_md: str) -> bool:
    """
    True если Markdown-отчёт содержит реальные данные для инженера.
    Отчёт без вопросов содержит строку '✅ Všechna pole byla úspěšně ověřena'.
    """
    return "✅" not in report_md or (
        "Nalezené nesrovnalosti" in report_md
        or "Otázky k rozhodnutí" in report_md
    )


def _has_prompt_errors(prompt_md: str) -> bool:
    """True если prompt_changes.md содержит реальные нарушения PRAVIDLO 2."""
    return "✅" not in prompt_md


def _md_table_to_html(md: str) -> str:
    """
    Конвертирует Markdown-таблицу вида:
      | Pole | Popis |
      |------|-------|
      | `x`  | text  |
    в HTML <table>.

    WHY не использовать markdown-библиотеку: лишняя зависимость,
    наши таблицы имеют фиксированный простой формат.
    """
    lines = [l.strip() for l in md.splitlines()]
    rows = [l for l in lines if l.startswith("|") and "---" not in l]
    if not rows:
        return ""

    html = ["<table>"]
    for i, row in enumerate(rows):
        cells = [c.strip() for c in row.strip("|").split("|")]
        tag = "th" if i == 0 else "td"
        # Заменяем `code` → <code>code</code>
        formatted = []
        for c in cells:
            import re
            c = re.sub(r"`([^`]+)`", r"<code>\1</code>", c)
            formatted.append(f"<{tag}>{c}</{tag}>")
        html.append("<tr>" + "".join(formatted) + "</tr>")
    html.append("</table>")
    return "\n".join(html)


def _extract_section(md: str, heading: str) -> str:
    """Извлекает секцию Markdown между heading и следующим ### заголовком."""
    import re
    pattern = rf"### {re.escape(heading)}\n(.*?)(?=\n###|\Z)"
    m = re.search(pattern, md, re.DOTALL)
    return m.group(1).strip() if m else ""


# ── Публичные функции ─────────────────────────────────────────────────────────

def send_engineer_report(
    report_md: str,
    xlsx_s3_key: str | None,
    cislo_doc: str,
    pipeline_type: PipelineType = "water",
) -> bool:
    """
    Отправляет инженеру HTML-письмо с вопросами к данным.

    Параметры:
      report_md      — содержимое *.report.md из generate_tomas_report()
      xlsx_s3_key    — S3-ключ XLSX-файла (напр. "reports/water/doc1.xlsx")
                       None → кнопка скачать не показывается
      cislo_doc      — номер протокола или ID документа (для темы письма)
      pipeline_type  — "water" | "hgp"

    Отправляет только если отчёт содержит реальные вопросы.
    Возвращает True при успехе (или если вопросов нет — нет смысла слать).
    """
    to = _engineer_email()
    if not _has_content(report_md):
        print(f"[notify] Нет вопросов для инженера по {cislo_doc!r} — письмо не отправляется")
        return True

    label = _pipeline_label(pipeline_type)

    # Извлекаем секции из Markdown
    nesrovnalosti = _extract_section(report_md, "Nalezené nesrovnalosti")
    otazky = _extract_section(report_md, "Otázky k rozhodnutí")

    body = f"""
    <div class="meta">
      <strong>Dokument:</strong> {cislo_doc}<br>
      <strong>Typ:</strong> {label}
    </div>
    """

    if nesrovnalosti:
        body += "<h2>Nalezené nesrovnalosti</h2>"
        body += f'<div class="warn-box">Níže uvedená pole vyžadují kontrolu v původním dokumentu.</div>'
        body += _md_table_to_html(nesrovnalosti)

    if otazky:
        body += "<h2>Otázky k rozhodnutí</h2>"
        body += f'<div class="warn-box">Pole jsou správně přečtena, ale vyžadují Vaše rozhodnutí.</div>'
        body += _md_table_to_html(otazky)

    if xlsx_s3_key:
        xlsx_url = f"https://{_s3_bucket()}.s3.{_aws_region()}.amazonaws.com/{xlsx_s3_key}"
        body += f'<a class="btn" href="{xlsx_url}">Stáhnout výsledky (.xlsx)</a>'

    body += """
    <p style="margin-top:24px;font-size:13px;color:#888;">
      Pokud máte dotazy, kontaktujte prosím správce systému.
    </p>
    """

    html = _wrap(
        f"Výsledky zpracování: {cislo_doc}",
        f"{label} · HydroLab",
        body,
    )

    subject = f"[HydroLab] Výsledky: {cislo_doc}"
    return _send_email(to=to, subject=subject, html_body=html)


def send_tomas_alert(
    prompt_changes_md: str,
    source_pdf: str,
    pipeline_type: PipelineType = "water",
) -> bool:
    """
    Отправляет Томашу уведомление о нарушениях PRAVIDLO 2 / prompt_error.

    Параметры:
      prompt_changes_md — содержимое *.prompt_changes.md из generate_prompt_report()
      source_pdf        — имя PDF-файла (для контекста)
      pipeline_type     — "water" | "hgp"

    Отправляет только если в отчёте есть реальные ошибки промпта.
    """
    to = _tomas_email()
    if not _has_prompt_errors(prompt_changes_md):
        print(f"[notify] Нет prompt_error по {source_pdf!r} — письмо не отправляется")
        return True

    label_ru = _pipeline_label_ru(pipeline_type)

    # Извлекаем секции
    pravidlo2 = _extract_section(prompt_changes_md, "Обнаруженные нарушения PRAVIDLO 2 (quote-first)")
    halluc = _extract_section(prompt_changes_md, "Подозрение на скоординированную галлюцинацию (W-TECH-4)")

    body = f"""
    <div class="meta">
      <strong>Файл:</strong> <code>{source_pdf}</code><br>
      <strong>Пайплайн:</strong> {label_ru}
    </div>
    """

    if pravidlo2:
        body += "<h2>Нарушения PRAVIDLO 2 (quote-first)</h2>"
        body += '<div class="err-box">Значение присутствует, цитата отсутствует. Требуется правка промпта.</div>'
        body += _md_table_to_html(pravidlo2)

    if halluc:
        body += "<h2>Подозрение на галлюцинацию (W-TECH-4)</h2>"
        body += '<div class="err-box">OCR пустой, json_value и число в цитате расходятся.</div>'
        body += _md_table_to_html(halluc)

    body += f"""
    <p style="margin-top:16px;font-size:13px;color:#555;">
      Проверьте <code>prompts/v2_water_analysis.txt</code> — правило PRAVIDLO 2 / W2.
    </p>
    """

    html = _wrap(
        "⚠ Проблема промпта требует правки",
        f"Пайплайн: {label_ru} · {source_pdf}",
        body,
    )

    subject = f"[HydroLab] prompt_error: {source_pdf}"
    return _send_email(to=to, subject=subject, html_body=html)


def send_tomas_crash(
    traceback_str: str,
    pdf_name: str,
    stage: str,
    pipeline_type: PipelineType = "water",
) -> bool:
    """
    Отправляет Томашу уведомление о падении пайплайна.

    Параметры:
      traceback_str — полный трейсбэк (traceback.format_exc())
      pdf_name      — имя PDF-файла который обрабатывался
      stage         — этап падения: "parse" | "extract" | "validate" | "db" | "agent" | "export"
      pipeline_type — "water" | "hgp"

    Отправляется всегда — независимо от содержимого трейсбэка.
    """
    to = _tomas_email()
    label_ru = _pipeline_label_ru(pipeline_type)

    # Первая строка трейсбэка — краткое описание ошибки
    first_line = traceback_str.strip().splitlines()[-1] if traceback_str.strip() else "(нет деталей)"

    body = f"""
    <div class="meta">
      <strong>Файл:</strong> <code>{pdf_name}</code><br>
      <strong>Пайплайн:</strong> {label_ru}<br>
      <strong>Этап падения:</strong> <code>{stage}</code>
    </div>
    <div class="err-box">{first_line}</div>
    <h2>Traceback</h2>
    <pre>{traceback_str}</pre>
    <p style="margin-top:16px;font-size:13px;color:#555;">
      PDF файл остался в <code>input/</code> — не перемещён в <code>input/done/</code>.
    </p>
    """

    html = _wrap(
        "❌ Пайплайн упал",
        f"Этап: {stage} · {pdf_name}",
        body,
    )

    subject = f"[HydroLab] CRASH [{stage}]: {pdf_name}"
    return _send_email(to=to, subject=subject, html_body=html)
