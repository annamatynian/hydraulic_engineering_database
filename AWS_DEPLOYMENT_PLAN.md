# AWS Deployment Plan — hydrodb pipeline
> Ветка: `aws-deploy`
> Цель: инженер в Чехии загружает PDF → pipeline отрабатывает в облаке → Томаш получает tech-ошибки, инженер получает инженерные вопросы

---

## Что НЕ входит в этот план
- База данных (SQLite/PostgreSQL) — исключена намеренно, добавим позже
- Web UI для инженера — отдельная ветка после этого плана
- HGP-pipeline (скважины) — только water analysis

---

## Хранилище вместо БД

Все результаты хранятся как файлы в S3:

```
s3://hydrodb-bucket/
  input/          ← инженер кладёт PDF сюда (через UI или AWS Console)
  input/done/     ← PDF перемещается сюда после обработки
  processed/      ← *.water.processed.json
  reports/water/  ← *.water.processed.html
  reports/agent/  ← *.report.md  (инженеру)
                  ← *.prompt_changes.md  (Томашу)
```

---

## Архитектура (финальная, принята в сессии планирования)

```
Инженер кладёт PDF → s3://hydrodb-bucket/input/
  → S3 Event Notification
    → Lambda (только триггер, <1с, Always Free)
      → AWS Batch job (Spot EC2 t3.medium, ~$0.01/час)
        → скачивает PDF из S3
        → pipeline: parse → verify → export
        → загружает JSON + HTML в S3
        → notify.py → email инженеру + Томашу (если нужно)
        → PDF → input/done/
```

**Почему AWS Batch, не Lambda:** Docling (IBM TableFormer) требует 5-15+ мин на документ.
Lambda имеет жёсткий лимит 15 мин — не подходит для больших PDF.

**Почему не Google Cloud Run:** cold start с PyTorch-моделью 3-5 мин — слишком долго.

---

## Шаг 1 — Секреты и конфиг
**Файлы:** `template.env`, `.env` (локально), `config/settings.py` (новый)
**Статус:** не начато
**Блокирует:** всё остальное

### Задачи
- [ ] Создать `template.env` (коммитится в git, без значений):
  ```
  GEMINI_API_KEY=
  NOTIFY_TOMAS_EMAIL=
  NOTIFY_ENGINEER_EMAIL=
  AWS_REGION=eu-central-1
  S3_BUCKET=hydrodb-bucket
  ```
- [ ] Создать `.env` локально (не коммитится) — перенести значение из `GEMINI API KEY.txt`
- [ ] Добавить в `.gitignore`: `.env`, `GEMINI API KEY.txt`, `samconfig.toml`, `data/`, `db/`, `Docs/`, `.venv/`
- [ ] Создать `config/settings.py` — читает все переменные из `os.environ`
- [ ] Убедиться что `w_ingest.py` читает ключ только из `os.environ["GEMINI_API_KEY"]`
  (проверено: блок уже есть, но надо убедиться что нет fallback на чтение из .txt файла)
- [ ] После получения Account ID от инженера: добавить `GEMINI_API_KEY` в AWS Secrets Manager

### Проверка
```bash
python -c "from config.settings import get_settings; print(get_settings())"
```

---

## Шаг 2 — Уведомления по email
**Файлы:** `src/notify.py` (новый), хук в `src/w_ingest.py`
**Статус:** не начато
**Блокирует:** шаг 5 (end-to-end тест)
**Заблокирован:** шагом 1

### Маршрутизация (reporter.py уже разделяет потоки — нужно только подключить отправку)

| Файл | Содержимое | Получатель |
|---|---|---|
| `*.report.md` | Инженерные вопросы (чешский) | Инженер (Чехия) |
| `*.prompt_changes.md` | Tech-ошибки промпта (русский) | Томаш (Колумбия) |
| Exception traceback | Падение pipeline + имя PDF | Томаш (Колумбия) |

### Задачи
- [ ] Создать `src/notify.py`:
  - `send_engineer_report(report_md_path, html_path)` → инженеру: `.report.md` + `.html` вложением
  - `send_tomas_alert(prompt_changes_path)` → Томашу: `.prompt_changes.md`
  - `send_tomas_crash(traceback_str, pdf_name)` → Томашу: exception при падении pipeline
  - Транспорт: `boto3.client("ses")`, регион `eu-central-1`
  - Fallback если SES не настроен: писать в лог, не падать
- [ ] В `w_ingest.py` добавить хук после вызовов `generate_tomas_report()` / `generate_prompt_report()`
- [ ] Обернуть `process_water_file()` в try/except → `send_tomas_crash()`
- [ ] В AWS SES верифицировать оба email-адреса (сначала sandbox, потом production request)

### Проверка
```bash
python src/w_ingest.py Docs/water/w_doc1.pdf --dry-run
# → генерирует report.md, пытается отправить email (или логирует если SES не настроен)
```

---

## Шаг 3 — Docker (двухслойная схема)
**Файлы:** `Dockerfile.base`, `Dockerfile`, `.dockerignore`, `buildspec.yml`
**Статус:** не начато
**Блокирует:** шаги 4, 5
**Заблокирован:** шагом 1

### Проблема с Docling
Docling (IBM TableFormer) устанавливается с PyTorch — итоговый образ **5-8 GB**.
Пересобирать его при каждом `sam deploy` (только код изменился) — долго и дорого.

### Решение: два образа

**Base image** — собирается редко (только если меняется `requirements.txt`):
```dockerfile
# Dockerfile.base
FROM python:3.11-slim
RUN apt-get update && apt-get install -y poppler-utils libgl1 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.base.txt .
RUN pip install --no-cache-dir docling torch pymupdf pdfminer.six \
    pydantic pydantic-settings pyyaml boto3 openpyxl
```

**App image** — собирается при каждом деплое (~50 MB, ~2 мин):
```dockerfile
# Dockerfile
FROM <ECR_URI>/hydrodb-base:latest
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir google-genai anthropic
COPY src/ src/
COPY prompts/ prompts/
COPY config/ config/
ENV PYTHONIOENCODING=utf-8
ENV PYTHONUTF8=1
ENTRYPOINT ["python", "src/w_ingest.py"]
```

### Задачи
- [ ] Создать `Dockerfile.base` (тяжёлые зависимости: Docling + PyTorch)
- [ ] Создать `Dockerfile` (лёгкий: только код + google-genai + anthropic)
- [ ] Создать `.dockerignore`
- [ ] Создать `buildspec.yml` для CodeBuild:
  - Определять изменился ли `Dockerfile.base` (git diff) → пересобирать base только если нужно
  - Всегда пересобирать app image
  - Push оба образа в ECR
- [ ] **Важно:** Docker Desktop НЕ установлен локально — вся сборка только через AWS CodeBuild
- [ ] ECR: создать два репозитория: `hydrodb-base` и `hydrodb-app`
- [ ] Проверить `requirements.txt` — docling там закомментирован, в Dockerfile использовать `pip install docling` напрямую

### .dockerignore
```
.env
GEMINI API KEY.txt
data/
db/
Docs/
.venv/
__pycache__/
*.pyc
*.md
tests/
archive/
check_*.py
fix_*.py
```

---

## Шаг 4 — S3-интеграция
**Файлы:** `src/s3_storage.py` (новый), новый флаг `--s3-key` в `src/w_ingest.py`
**Статус:** не начато
**Блокирует:** шаг 5
**Заблокирован:** шагом 3

### Задачи
- [ ] Создать `src/s3_storage.py`:
  - `download_pdf(s3_key) -> Path` — скачивает в `/tmp/`, возвращает локальный путь
  - `upload_result(local_path, s3_prefix)` — загружает JSON/HTML в нужный prefix S3
  - `mark_processed(s3_key)` — копирует PDF из `input/` в `input/done/`, удаляет оригинал
- [ ] Добавить в `w_ingest.py` флаг `--s3-key`:
  ```bash
  python src/w_ingest.py --s3-key input/w_doc21.pdf
  # скачивает из S3 → обрабатывает → загружает результаты → mark_processed
  ```
- [ ] Локальный режим (без `--s3-key`) должен продолжать работать без изменений

---

## Шаг 5 — SAM-шаблон и деплой
**Файлы:** `template.yaml`, `samconfig.toml`, `deploy.sh`
**Статус:** не начато
**Заблокирован:** шагами 3, 4 + нужен Account ID от инженера

### Ресурсы в template.yaml
- S3 bucket `hydrodb-bucket` (с prefix-структурой и lifecycle: удалять `input/done/` через 30 дней)
- Lambda-триггер: Python 3.11, 128 MB, 30s timeout, триггер — S3 PutObject на `input/`
- AWS Batch: compute environment (Spot EC2 t3.medium), job queue, job definition (ECR app image)
- IAM: Lambda → BatchSubmitJob; Batch → S3 read/write + SecretsManager:GetSecretValue
- SES: верификация двух email-адресов

### deploy.sh (логика)
```bash
# 1. Проверить git diff Dockerfile.base → если изменился, пересобрать base через CodeBuild
# 2. sam build
# 3. sam deploy --no-confirm-changeset
# 4. Вывести: URL S3 bucket + инструкция для инженера
```

### Первый тест после деплоя
1. Вручную загрузить `w_doc1.pdf` через AWS Console → S3 `input/`
2. Проверить CloudWatch Logs Lambda → должен запустить Batch job
3. Дождаться завершения Batch job (~10 мин)
4. Проверить S3 `reports/` → должны появиться `.html` и `.report.md`
5. Проверить email инженера и Томаша

---

## Порядок выполнения

```
Шаг 1 (секреты)
       ↓
Шаг 2 (notify)    Шаг 3 (Docker)    ← параллельно
                         ↓
                  Шаг 4 (S3)
                         ↓
                  Шаг 5 (SAM deploy)
                         ↓
               Тест: PDF → email end-to-end
```

---

## Зависимости между шагами

| Шаг | Блокирует | Заблокирован |
|-----|-----------|--------------|
| 1 (секреты) | 2, 3, 4, 5 | ничем |
| 2 (notify) | 5 (тест) | шагом 1 |
| 3 (Docker) | 4, 5 | шагом 1 |
| 4 (S3) | 5 | шагом 3 |
| 5 (SAM deploy) | — | шагами 3, 4 + Account ID |

---

## Известные риски и решения

| Риск | Решение |
|------|---------|
| Docling образ 5-8 GB — долгая сборка | Двухслойный Docker: base (редко) + app (быстро) |
| Docker Desktop не установлен | Вся сборка через AWS CodeBuild |
| SES в sandbox — нельзя слать на любой email | Production access request сразу после создания аккаунта |
| Spot EC2 может быть прерван | AWS Batch автоматически перезапускает job |
| `GEMINI API KEY.txt` в корне проекта | Шаг 1: перенести в `.env` + `.gitignore` до любого коммита |

---

## Промпт для следующей сессии (ветка aws-deploy)

```
Проект: D:\hydraulic_engineering_database
Задача: реализовать AWS deployment по плану AWS_DEPLOYMENT_PLAN.md

КОНТЕКСТ:
- Pipeline парсит чешские/словацкие PDF лабораторных анализов воды
- Gemini 2.5 Flash — основная LLM (GEMINI_API_KEY)
- Docling (IBM TableFormer) — основной PDF парсер, ~5-8 GB с PyTorch
- reporter.py уже разделяет два потока: *.report.md (инженеру, чешский)
  и *.prompt_changes.md (Томашу, русский) — нужно только добавить отправку
- БД исключена из этой ветки — только файлы в S3
- Docker Desktop НЕ установлен на Windows машине Томаша
- Сборка Docker только через AWS CodeBuild
- Deploy: sam build && sam deploy

НАЧАТЬ С ШАГА 1:
1. Прочитать AWS_DEPLOYMENT_PLAN.md
2. Прочитать src/w_ingest.py (tail 30 строк) — проверить как читается API ключ
3. Прочитать config/thresholds.yaml — понять структуру config/
4. Создать template.env
5. Создать config/settings.py
6. Обновить .gitignore

ВАЖНЫЕ ПРАВИЛА:
- Файлы на Windows редактировать ТОЛЬКО через Filesystem:edit_file или Filesystem:write_file
- НЕ использовать bash_tool для записи файлов
- Docling в requirements.txt закомментирован — в Dockerfile устанавливать через pip install docling напрямую
- w_ingest.py: блок if sys.platform == "win32" уже есть — на Linux просто не выполняется, не трогать
- Перед каждым edit проверять файл через read_text_file
```
