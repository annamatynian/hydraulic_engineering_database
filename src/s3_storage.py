"""
s3_storage.py — S3-интеграция для AWS Batch pipeline.

Три операции:

  download_pdf(s3_key) -> Path
    Скачивает PDF из s3://hydrodb-bucket/input/<key> в /tmp/
    Возвращает локальный путь к файлу.

  upload_results(stem, processed_dir, reports_dir) -> dict[str, str]
    Загружает результаты обработки в S3:
      *.water.processed.json → s3://.../processed/<stem>.water.processed.json
      *.report.md            → s3://.../reports/water/<stem>.report.md
      *.xlsx                 → s3://.../reports/water/<stem>.xlsx
    Возвращает dict {тип: s3_key} для всех загруженных файлов.

  mark_processed(s3_key)
    Перемещает PDF из input/ в input/done/ после успешной обработки.
    Копирует → удаляет оригинал (S3 не поддерживает rename).

Локальный режим:
  Если boto3 недоступен или S3_BUCKET не задан — все операции логируют
  предупреждение и возвращают заглушки. Локальный пайплайн продолжает
  работать без изменений.

Переменные окружения:
  S3_BUCKET        — имя бакета (hydrodb-bucket)
  AWS_DEFAULT_REGION — регион (eu-central-1)
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


# ── Конфигурация ──────────────────────────────────────────────────────────────

def _bucket() -> str:
    return os.environ.get("S3_BUCKET", "hydrodb-bucket")


def _region() -> str:
    return os.environ.get("AWS_DEFAULT_REGION",
           os.environ.get("AWS_REGION", "eu-central-1"))


def _s3_client():
    """boto3 S3-клиент или None если недоступен."""
    try:
        import boto3
        return boto3.client("s3", region_name=_region())
    except ImportError:
        print("[s3] boto3 не установлен — S3-операции недоступны", file=sys.stderr)
        return None
    except Exception as e:
        print(f"[s3] S3-клиент недоступен: {e}", file=sys.stderr)
        return None


def _s3_available() -> bool:
    """True если S3_BUCKET задан и boto3 доступен."""
    if not _bucket():
        return False
    return _s3_client() is not None


# ── Основные операции ─────────────────────────────────────────────────────────

def download_pdf(s3_key: str) -> Path:
    """
    Скачивает PDF из S3 в /tmp/.

    Параметры:
      s3_key — ключ объекта в бакете (напр. "input/w_doc21.pdf")

    Возвращает Path к локальному файлу (/tmp/<filename>).
    Поднимает RuntimeError если скачать не удалось.

    WHY /tmp/: AWS Batch контейнер имеет доступ на запись только в /tmp/.
    Остальная файловая система read-only (образ из ECR).
    """
    s3 = _s3_client()
    if s3 is None:
        raise RuntimeError("[s3] boto3 недоступен — невозможно скачать PDF из S3")

    filename = Path(s3_key).name
    local_path = Path("/tmp") / filename

    print(f"[s3] Скачиваю s3://{_bucket()}/{s3_key} → {local_path}")
    try:
        s3.download_file(_bucket(), s3_key, str(local_path))
        size_mb = local_path.stat().st_size / 1024 / 1024
        print(f"[s3] Скачано: {filename} ({size_mb:.1f} MB)")
        return local_path
    except Exception as e:
        raise RuntimeError(f"[s3] Ошибка скачивания {s3_key}: {e}") from e


def upload_results(
    stem: str,
    processed_dir: Path,
    reports_dir: Path,
) -> dict[str, str]:
    """
    Загружает результаты обработки в S3.

    Ищет файлы:
      {processed_dir}/{stem}.water.processed.json
      {reports_dir}/{stem}.report.md
      {reports_dir}/{stem}.xlsx  (если есть)

    Загружает в:
      s3://.../processed/{stem}.water.processed.json
      s3://.../reports/water/{stem}.report.md
      s3://.../reports/water/{stem}.xlsx

    Возвращает dict {тип: s3_key} только для успешно загруженных файлов.
    Не поднимает исключений — логирует ошибки и продолжает.

    WHY не поднимает исключений: частичная загрузка лучше чем полное падение.
    Инженер получит то что удалось загрузить + уведомление об ошибке.
    """
    s3 = _s3_client()
    if s3 is None:
        print("[s3] boto3 недоступен — результаты не загружены в S3", file=sys.stderr)
        return {}

    uploaded: dict[str, str] = {}

    # Файлы для загрузки: (локальный путь, S3 prefix, тип)
    candidates = [
        (
            processed_dir / f"{stem}.water.processed.json",
            f"processed/{stem}.water.processed.json",
            "json",
        ),
        (
            reports_dir / f"{stem}.report.md",
            f"reports/water/{stem}.report.md",
            "report_md",
        ),
        (
            reports_dir / f"{stem}.xlsx",
            f"reports/water/{stem}.xlsx",
            "xlsx",
        ),
    ]

    for local_path, s3_key, file_type in candidates:
        if not local_path.exists():
            print(f"[s3] {file_type}: файл не найден, пропускаем — {local_path}")
            continue
        try:
            s3.upload_file(str(local_path), _bucket(), s3_key)
            print(f"[s3] Загружено: {local_path.name} → s3://{_bucket()}/{s3_key}")
            uploaded[file_type] = s3_key
        except Exception as e:
            print(f"[s3] Ошибка загрузки {file_type}: {e}", file=sys.stderr)

    return uploaded


def mark_processed(s3_key: str) -> bool:
    """
    Перемещает PDF из input/ в input/done/ после успешной обработки.

    S3 не поддерживает rename — операция: copy → delete.
    Если исходный ключ уже в input/done/ — пропускаем (идемпотентно).

    Возвращает True при успехе, False при ошибке.

    WHY input/done/ а не удаление:
      Сохраняем оригинал для аудита и повторной обработки.
      Lifecycle rule в S3 удалит файлы из input/done/ через 30 дней.
    """
    s3 = _s3_client()
    if s3 is None:
        print("[s3] boto3 недоступен — PDF не перемещён в input/done/", file=sys.stderr)
        return False

    # Строим done-ключ
    # input/w_doc21.pdf → input/done/w_doc21.pdf
    if s3_key.startswith("input/done/"):
        print(f"[s3] PDF уже в input/done/ — пропускаем: {s3_key}")
        return True

    filename = Path(s3_key).name
    done_key = f"input/done/{filename}"

    try:
        # Копируем
        s3.copy_object(
            Bucket=_bucket(),
            CopySource={"Bucket": _bucket(), "Key": s3_key},
            Key=done_key,
        )
        print(f"[s3] Скопировано: {s3_key} → {done_key}")

        # Удаляем оригинал
        s3.delete_object(Bucket=_bucket(), Key=s3_key)
        print(f"[s3] Удалён оригинал: {s3_key}")

        return True
    except Exception as e:
        print(f"[s3] Ошибка перемещения {s3_key} → {done_key}: {e}", file=sys.stderr)
        return False
