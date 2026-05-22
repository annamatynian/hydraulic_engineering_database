"""
config/settings.py — централизованное чтение конфигурации из os.environ.

Все переменные окружения читаются ТОЛЬКО отсюда.
Локально: задаются через .env (не коммитится).
AWS:      задаются через Lambda env vars + Secrets Manager.

Использование:
    from config.settings import get_settings
    s = get_settings()
    print(s.gemini_api_key)

Проверка из командной строки:
    python -c "from config.settings import get_settings; print(get_settings())"
"""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass
class Settings:
    gemini_api_key: str
    notify_tomas_email: str
    notify_engineer_email: str
    aws_region: str
    s3_bucket: str

    def __repr__(self) -> str:
        # Маскируем ключ в выводе
        masked = self.gemini_api_key[:8] + "..." if self.gemini_api_key else "(не задан)"
        return (
            f"Settings("
            f"gemini_api_key={masked}, "
            f"notify_tomas_email={self.notify_tomas_email!r}, "
            f"notify_engineer_email={self.notify_engineer_email!r}, "
            f"aws_region={self.aws_region!r}, "
            f"s3_bucket={self.s3_bucket!r}"
            f")"
        )


def get_settings() -> Settings:
    """
    Читает все переменные конфигурации из os.environ.
    Поднимает EnvironmentError если обязательная переменная не задана.
    """
    gemini_api_key = os.environ.get("GEMINI_API_KEY", "")
    if not gemini_api_key:
        raise EnvironmentError(
            "Переменная GEMINI_API_KEY не установлена.\n"
            "Локально: добавьте в .env файл\n"
            "AWS: добавьте в Lambda env vars или Secrets Manager"
        )

    return Settings(
        gemini_api_key=gemini_api_key,
        notify_tomas_email=os.environ.get("NOTIFY_TOMAS_EMAIL", ""),
        notify_engineer_email=os.environ.get("NOTIFY_ENGINEER_EMAIL", ""),
        aws_region=os.environ.get("AWS_REGION", "eu-central-1"),
        s3_bucket=os.environ.get("S3_BUCKET", "hydrodb-bucket"),
    )
