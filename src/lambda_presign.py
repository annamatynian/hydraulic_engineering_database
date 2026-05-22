"""
lambda_presign.py — Lambda-функция: генерирует S3 presigned URL для PUT.

Роль: Web UI вызывает эту Lambda перед загрузкой PDF.
Lambda возвращает presigned URL — браузер кладёт файл в S3 напрямую
(без проксирования через Lambda, без лимита 6 MB на API Gateway).

Триггер: API Gateway POST /presign
Время работы: < 1 секунды
Память: 128 MB

Запрос:
  POST /presign
  Content-Type: application/json
  {"filename": "w_doc21.pdf", "email": "engineer@example.cz"}

Ответ:
  {"upload_url": "<presigned PUT URL>", "s3_key": "input/w_doc21.pdf"}

После PUT браузер начинает polling через GET /status?filename=w_doc21.pdf
(см. lambda_status.py).

Email инженера сохраняется в S3 Metadata объекта — pipeline читает его
в s3_storage.py и использует при отправке результата через notify.py.

Переменные окружения (задаются в template.yaml → Globals):
  S3_BUCKET        — имя бакета
  AWS_REGION_NAME  — регион (по умолчанию eu-central-1)
"""

from __future__ import annotations

import json
import os
import boto3
from pathlib import Path


def handler(event, context):
    """
    Обработчик API Gateway события.

    Поддерживает OPTIONS preflight (CORS) и POST.
    """
    # CORS preflight
    if event.get("httpMethod") == "OPTIONS":
        return _cors_ok()

    s3_bucket = os.environ["S3_BUCKET"]
    aws_region = os.environ.get("AWS_REGION_NAME", "eu-central-1")

    # Парсим тело запроса
    try:
        if isinstance(event.get("body"), str):
            body = json.loads(event["body"])
        else:
            body = event.get("body") or {}
    except (json.JSONDecodeError, AttributeError) as e:
        return _error(400, f"Invalid JSON body: {e}")

    filename = body.get("filename", "").strip()
    email = body.get("email", "").strip()

    # Валидация входных данных
    if not filename:
        return _error(400, "filename is required")
    if not filename.lower().endswith(".pdf"):
        return _error(400, "filename must end with .pdf")
    if not email:
        return _error(400, "email is required")
    if "@" not in email:
        return _error(400, "email is invalid")

    # Безопасное имя файла — только basename, никаких path traversal
    safe_name = Path(filename).name
    s3_key = f"input/{safe_name}"

    print(f"[presign] Generating presigned URL: s3://{s3_bucket}/{s3_key} for {email}")

    try:
        s3 = boto3.client("s3", region_name=aws_region)
        upload_url = s3.generate_presigned_url(
            ClientMethod="put_object",
            Params={
                "Bucket": s3_bucket,
                "Key": s3_key,
                "ContentType": "application/pdf",
                # WHY Metadata: pipeline (s3_storage.py) читает email инженера
                # из metadata объекта при обработке — не нужна отдельная БД
                "Metadata": {"engineer-email": email},
            },
            ExpiresIn=900,  # 15 минут — достаточно для загрузки любого PDF
        )
    except Exception as e:
        print(f"[presign] ERROR generating presigned URL: {e}")
        return _error(500, f"Failed to generate upload URL: {e}")

    return {
        "statusCode": 200,
        "headers": _cors_headers(),
        "body": json.dumps({
            "upload_url": upload_url,
            "s3_key": s3_key,
        }),
    }


def _cors_ok() -> dict:
    """Ответ на CORS OPTIONS preflight."""
    return {"statusCode": 200, "headers": _cors_headers(), "body": ""}


def _cors_headers() -> dict:
    return {
        "Content-Type": "application/json",
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Headers": "Content-Type",
        "Access-Control-Allow-Methods": "POST, OPTIONS",
    }


def _error(status: int, message: str) -> dict:
    """Стандартный формат ошибки для API Gateway."""
    print(f"[presign] ERROR {status}: {message}")
    return {
        "statusCode": status,
        "headers": _cors_headers(),
        "body": json.dumps({"error": message}),
    }
