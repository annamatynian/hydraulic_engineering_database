# Dockerfile — лёгкий app-слой поверх base
#
# Пересобирается при КАЖДОМ деплое (~2-3 мин, ~100 MB).
# Содержит только: лёгкие pip-пакеты + код проекта.
# Образ: hydrodb-app:latest → ECR → AWS Batch job definition
#
# WHY ARG ECR_BASE_URI:
#   URI репозитория ECR задаётся при сборке через --build-arg.
#   Не хардкодим в Dockerfile — разные аккаунты/регионы используют разные URI.
#   buildspec.yml передаёт значение автоматически.

ARG ECR_BASE_URI
FROM ${ECR_BASE_URI}/hydrodb-base:latest

WORKDIR /app

# Лёгкие зависимости — всё что не вошло в base
# google-genai: Gemini API клиент
# anthropic: Claude API клиент (fallback провайдер)
# boto3: AWS SDK — S3, SES, Secrets Manager
RUN pip install --no-cache-dir \
    google-genai>=1.0 \
    anthropic>=0.40 \
    boto3>=1.34

# Копируем код проекта
# WHY порядок важен: редко меняющееся — раньше, часто меняющееся — позже.
# Docker кеширует слои до первого изменения.
COPY config/ config/
COPY prompts/ prompts/
COPY src/ src/

# Точка входа — водный пайплайн.
# В AWS Batch переопределяется через jobDefinition.containerOverrides.command
# для передачи --s3-key и других параметров.
ENTRYPOINT ["python", "-m", "src.w_ingest"]
