"""
lambda_trigger.py — Lambda-функция: S3 Event → AWS Batch job.

Роль: единственная задача — получить уведомление от S3 о новом PDF
и запустить AWS Batch job. Никакой бизнес-логики здесь нет.

Триггер: S3 PutObject на prefix input/
Время работы: < 1 секунды (Always Free tier Lambda)
Память: 128 MB

Переменные окружения (задаются в template.yaml):
  BATCH_JOB_QUEUE      — ARN очереди AWS Batch
  BATCH_JOB_DEFINITION — ARN job definition
  S3_BUCKET            — имя бакета
"""

from __future__ import annotations

import json
import os
import boto3
from pathlib import Path


def handler(event, context):
    """
    Обработчик S3-события.

    Для каждого нового PDF в input/ запускает один AWS Batch job
    с параметром --s3-key = ключ объекта.

    WHY один job на один PDF: изоляция ошибок.
    Падение обработки одного документа не влияет на остальные.
    """
    batch = boto3.client("batch")

    job_queue      = os.environ["BATCH_JOB_QUEUE"]
    job_definition = os.environ["BATCH_JOB_DEFINITION"]
    s3_bucket      = os.environ["S3_BUCKET"]

    submitted = []
    errors = []

    for record in event.get("Records", []):
        s3_key = record["s3"]["object"]["key"]

        # Пропускаем не-PDF и файлы уже в input/done/
        if not s3_key.lower().endswith(".pdf"):
            print(f"[trigger] Пропускаем не-PDF: {s3_key}")
            continue
        if s3_key.startswith("input/done/"):
            print(f"[trigger] Пропускаем input/done/: {s3_key}")
            continue

        pdf_name = Path(s3_key).name
        job_name = f"hydrodb-{pdf_name.replace('.', '-').replace('_', '-')[:80]}"

        print(f"[trigger] Запускаю Batch job: {job_name} | s3_key={s3_key}")

        try:
            response = batch.submit_job(
                jobName=job_name,
                jobQueue=job_queue,
                jobDefinition=job_definition,
                containerOverrides={
                    "command": [
                        "python", "-m", "src.w_ingest",
                        "--s3-key", s3_key,
                        "--agent-write",  # в облаке агент пишет в БД
                    ]
                },
            )
            job_id = response["jobId"]
            print(f"[trigger] Job запущен: {job_id}")
            submitted.append({"s3_key": s3_key, "job_id": job_id})
        except Exception as e:
            print(f"[trigger] ОШИБКА запуска job для {s3_key}: {e}")
            errors.append({"s3_key": s3_key, "error": str(e)})

    return {
        "statusCode": 200 if not errors else 500,
        "body": json.dumps({
            "submitted": submitted,
            "errors": errors,
        }),
    }
