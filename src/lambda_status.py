"""
lambda_status.py — Lambda-функция: polling статуса обработки PDF.

Роль: Web UI опрашивает эту Lambda каждые 15 секунд после загрузки PDF.
Lambda проверяет наличие файлов в S3 которые pipeline создаёт по шагам.

WHY Lambda а не прямой HEAD на S3:
  - Бакет остаётся приватным — инженер не видит чужие документы
  - Lambda возвращает структурированный статус + вопросы из report.md
  - presigned GET URL генерируется здесь же (не в браузере)

Триггер: API Gateway GET /status?filename=w_doc21.pdf
Время работы: < 2 секунды
Память: 128 MB

Ответ:
  {
    "step": "upload" | "extract" | "verify" | "xlsx",
    "done": false | true,
    "xlsx_url": null | "<presigned GET URL на 1 час>",
    "questions": null | ["поле: описание", ...]
  }

Шаги и соответствующие файлы в S3:
  upload  → PDF загружен, pipeline ещё не запустился
  extract → processed/{stem}.water.processed.json создан
  verify  → reports/water/{stem}.report.md создан
  xlsx    → reports/water/{stem}.xlsx создан → обработка завершена

Переменные окружения (задаются в template.yaml → Globals):
  S3_BUCKET        — имя бакета
  AWS_REGION_NAME  — регион (по умолчанию eu-central-1)
"""

from __future__ import annotations

import json
import os
import boto3
from botocore.exceptions import ClientError


# Шаги обработки в порядке от первого к последнему.
# (s3_key_template, step_name) — {stem} подставляется при проверке.
_STEPS = [
    ("processed/{stem}.water.processed.json", "extract"),
    ("reports/water/{stem}.report.md",        "verify"),
    ("reports/water/{stem}.xlsx",             "xlsx"),
]


def handler(event, context):
    """
    Обработчик API Gateway события.

    Поддерживает OPTIONS preflight (CORS) и GET.
    """
    # CORS preflight
    if event.get("httpMethod") == "OPTIONS":
        return _cors_ok()

    s3_bucket = os.environ["S3_BUCKET"]
    aws_region = os.environ.get("AWS_REGION_NAME", "eu-central-1")

    # Парсим query string
    qs = event.get("queryStringParameters") or {}
    filename = (qs.get("filename") or "").strip()

    if not filename:
        return _error(400, "filename query parameter is required")
    if not filename.lower().endswith(".pdf"):
        return _error(400, "filename must end with .pdf")

    stem = filename[:-4]  # убираем .pdf суффикс
    s3 = boto3.client("s3", region_name=aws_region)

    # Проверяем шаги от последнего к первому — находим самый продвинутый
    current_step = "upload"
    xlsx_url = None
    questions = None

    for key_template, step_name in reversed(_STEPS):
        s3_key = key_template.format(stem=stem)
        if _object_exists(s3, s3_bucket, s3_key):
            current_step = step_name

            if step_name == "xlsx":
                # Генерируем presigned GET URL — действует 1 час
                try:
                    xlsx_url = s3.generate_presigned_url(
                        ClientMethod="get_object",
                        Params={"Bucket": s3_bucket, "Key": s3_key},
                        ExpiresIn=3600,
                    )
                except Exception as e:
                    print(f"[status] WARNING: presigned GET URL failed: {e}")

            if step_name in ("verify", "xlsx"):
                # Читаем вопросы из report.md для отображения в UI
                report_key = f"reports/water/{stem}.report.md"
                questions = _read_questions(s3, s3_bucket, report_key)

            break  # нашли самый продвинутый шаг — дальше не проверяем

    done = current_step == "xlsx"
    print(f"[status] {filename} → step={current_step}, done={done}")

    return {
        "statusCode": 200,
        "headers": _cors_headers(),
        "body": json.dumps(
            {
                "step": current_step,
                "done": done,
                "xlsx_url": xlsx_url,
                "questions": questions,
            },
            ensure_ascii=False,
        ),
    }


def _object_exists(s3_client, bucket: str, key: str) -> bool:
    """True если объект существует в S3 (HEAD request — дёшево)."""
    try:
        s3_client.head_object(Bucket=bucket, Key=key)
        return True
    except ClientError as e:
        code = e.response["Error"]["Code"]
        if code in ("404", "NoSuchKey"):
            return False
        # Другие ошибки (403, 500) — логируем но не падаем
        print(f"[status] WARNING: head_object {key} → {code}: {e}")
        return False
    except Exception as e:
        print(f"[status] WARNING: head_object unexpected error: {e}")
        return False


def _read_questions(s3_client, bucket: str, key: str) -> list[str] | None:
    """
    Читает report.md и извлекает вопросы/несровнालости для отображения в UI.

    Возвращает список строк вида "поле: описание" или None если файл недоступен
    или вопросов нет (✅ всё ок).
    """
    try:
        obj = s3_client.get_object(Bucket=bucket, Key=key)
        content = obj["Body"].read().decode("utf-8")
    except Exception as e:
        print(f"[status] WARNING: не удалось прочитать {key}: {e}")
        return None

    # Нет вопросов — всё в порядке
    if "✅" in content and "Nalezené nesrovnalosti" not in content and "Otázky k rozhodnutí" not in content:
        return []

    questions: list[str] = []
    in_section = False

    for line in content.splitlines():
        # Начало секции с вопросами
        if "Nalezené nesrovnalosti" in line or "Otázky k rozhodnutí" in line:
            in_section = True
            continue
        # Конец секции — следующий заголовок ###
        if in_section and line.startswith("###"):
            break
        # Строки таблицы Markdown (| поле | описание | ... |)
        if in_section and line.startswith("|") and "---" not in line:
            cells = [c.strip() for c in line.strip("|").split("|")]
            # Пропускаем заголовок таблицы
            if len(cells) >= 2 and cells[0] and cells[0] not in ("Pole", "Поле", ""):
                questions.append(f"{cells[0]}: {cells[1]}")

    return questions if questions else None


def _cors_ok() -> dict:
    return {"statusCode": 200, "headers": _cors_headers(), "body": ""}


def _cors_headers() -> dict:
    return {
        "Content-Type": "application/json",
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Headers": "Content-Type",
        "Access-Control-Allow-Methods": "GET, OPTIONS",
    }


def _error(status: int, message: str) -> dict:
    print(f"[status] ERROR {status}: {message}")
    return {
        "statusCode": status,
        "headers": _cors_headers(),
        "body": json.dumps({"error": message}),
    }
