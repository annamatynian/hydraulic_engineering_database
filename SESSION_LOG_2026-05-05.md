# SESSION_LOG_2026-05-05.md
# Лог сессии: 5 мая 2026
# Ветка: aws-deploy

---

## Что было сделано сегодня

### Шаг 1 — Секреты и конфигурация ✅

**Файлы созданы:**
- `template.env` — шаблон переменных окружения (коммитится без значений)
- `config/settings.py` — централизованное чтение всех env-переменных через `get_settings()`
- `.gitignore` — закрывает `.env`, `GEMINI API KEY.txt`, `samconfig.toml`, `data/`, `db/`, `Docs/`

**Проверено:**
- `GEMINI_API_KEY` читается только из `os.environ` — fallback на `.txt` файл отсутствует
- `config/settings.py` поднимает `EnvironmentError` если `GEMINI_API_KEY` не задан

**Осталось вручную:**
- Создать `.env` локально (перенести значение из `GEMINI API KEY.txt`)
- После получения Account ID от инженера: добавить `GEMINI_API_KEY` в AWS Secrets Manager

---

### Шаг 2 — Уведомления ✅

**Файлы созданы:**
- `src/notify.py` — pipeline-agnostic модуль уведомлений

**Три потока уведомлений:**

| Функция | Получатель | Когда |
|---|---|---|
| `send_engineer_report()` | Инженер (Чехия) | Есть вопросы к данным (`data_error` / `engineer_question`) |
| `send_tomas_alert()` | Томаш (Колумбия) | Нарушения промпта (`prompt_error`, `W-TECH-4`) |
| `send_tomas_crash()` | Томаш (Колумбия) | Любое падение пайплайна — с трейсбэком и этапом |

**Архитектурное решение:**
- `PipelineType = Literal["water", "hgp"]` — готово к скважинному пайплайну
- Fallback-политика: если SES не настроен → лог в stderr, не исключение
- Локальный режим: `LOCAL_NOTIFY_DIR` → письма сохраняются как `.html` файлы

**`w_ingest.py` — добавлены хуки:**
- Шаг 8: `try/except` вокруг `run_water_agent()` → `send_tomas_crash(stage="agent")`
- Шаг 9: после агента читает `*.report.md` и `*.prompt_changes.md` → отправляет уведомления

**Локальное тестирование без AWS:**
```bash
set LOCAL_NOTIFY_DIR=D:\hydraulic_engineering_database\data\notify_test
python src/w_ingest.py Docs/water/w_doc1.pdf
# → HTML письма появятся в data/notify_test/
```

---

### Шаг 3 — Docker ✅

**Файлы созданы:**
- `Dockerfile.base` — тяжёлый слой: Docling + PyTorch (~6 GB), собирается редко
- `Dockerfile` — лёгкий слой: код + google-genai + boto3 (~100 MB), при каждом деплое
- `.dockerignore` — исключает `data/`, `.venv/`, секреты из build context
- `buildspec.yml` — умная сборка: пересобирает base только если изменился `Dockerfile.base` или `requirements.base.txt`
- `requirements.base.txt` — тяжёлые зависимости для base-образа

**Логика сборки:**
```
git push → CodeBuild
  git diff Dockerfile.base не изменился → docker pull base из ECR (быстро)
  git diff Dockerfile.base изменился    → docker build base (~30 мин, редко)
  всегда → docker build app (~2-3 мин)
  всегда → docker push app
```

**Важно:** Docker Desktop не установлен на Windows — вся сборка только через AWS CodeBuild.

---

### Шаг 4 — S3-интеграция ✅

**Файлы созданы:**
- `src/s3_storage.py` — три функции S3-операций

| Функция | Что делает |
|---|---|
| `download_pdf(s3_key)` | Скачивает PDF из `input/` в `/tmp/` |
| `upload_results(stem, ...)` | Загружает JSON + report.md + XLSX в S3 |
| `mark_processed(s3_key)` | Перемещает PDF из `input/` → `input/done/` |

**`w_ingest.py` — добавлен флаг `--s3-key`:**
```bash
# Локальный режим (без изменений)
python src/w_ingest.py Docs/water/w_doc1.pdf

# Облачный режим (AWS Batch)
python src/w_ingest.py --s3-key input/w_doc21.pdf
```

**Облачный режим делает:**
1. Скачать PDF из S3
2. Запустить `process_water_file()`
3. Загрузить результаты в S3 (`upload_results`)
4. Отправить инженеру email с реальной ссылкой на XLSX в S3
5. Переместить PDF в `input/done/`

---

### Шаг 5 — SAM-шаблон и деплой ✅

**Файлы созданы:**
- `src/lambda_trigger.py` — Lambda функция: S3 PutObject event → AWS Batch job
- `template.yaml` — все AWS ресурсы (S3, Lambda, Batch, IAM, VPC, CodeBuild)
- `deploy.sh` — один скрипт полного деплоя

**Ресурсы в `template.yaml`:**
- S3 bucket с lifecycle (input/done/ удаляется через 30 дней)
- Lambda триггер (128 MB, 30s, Always Free)
- AWS Batch: Spot EC2 t3.medium, MinvCpus=0 (не платим когда нет задач)
- IAM роли для Lambda, Batch job, Batch instance, Spot Fleet, CodeBuild
- VPC + Subnet + Security Group для Batch
- CodeBuild проект для сборки Docker

**`deploy.sh` делает автоматически:**
1. Загружает `.env`
2. Создаёт ECR репозитории если не существуют
3. Добавляет `GEMINI_API_KEY` в Secrets Manager
4. Запускает CodeBuild (сборка Docker)
5. Верифицирует оба email в SES
6. `sam build && sam deploy`
7. Выводит инструкцию для инженера

---

### Web UI для инженера ✅ Завершено (сессия 06.05.2026)

**Что сделано:**
- Макет v1 — форма загрузки PDF с drag & drop
- Макет v2 — добавлен блок "Dotazy ke kontrole" с вопросами агента на странице результатов
- **Реализован рабочий Web UI** (`web/index.html`) — presigned PUT + polling + результат
- **`src/lambda_presign.py`** — POST /presign → presigned PUT URL + email инженера в S3 Metadata
- **`src/lambda_status.py`** — GET /status → HEAD по S3 ключам шагов → presigned GET URL для XLSX + вопросы из report.md
- **`template.yaml`** — добавлены: `PresignFunction`, `StatusFunction`, `HydroApi` (API Gateway), `StatusLambdaRole`, outputs `ApiEndpoint` / `WebsiteUrl`
- **`deploy.sh`** — добавлен деплой `web/index.html` в S3 в конце скрипта

**Архитектурное решение принято:** Lambda GetStatus (бакет остаётся приватным, инженер не имеет доступа к чужим документам).

**Что осталось по UI:**
- [ ] После `sam deploy`: вставить `ApiEndpoint` из Outputs в `CONFIG` в `web/index.html` и повторно залить в S3
- [ ] Включить S3 Static Website Hosting на бакете (добавить в `template.yaml` или вручную)

---

## Что осталось сделать

### Блокирующее (нужен Account ID от инженера)

- [ ] Получить AWS Account ID от инженера
- [ ] Заменить `PLACEHOLDER` в `template.yaml` → `CodeBuildProject.Source.Location` на реальный GitHub URL
- [ ] Запустить `bash deploy.sh` — первый деплой
- [ ] Дождаться первой сборки base-образа (~30 мин)
- [ ] Протестировать end-to-end: загрузить `w_doc1.pdf` через AWS Console → проверить email

### Не блокирующее (можно делать сейчас)

- [ ] Создать `.env` локально (перенести `GEMINI_API_KEY` из `GEMINI API KEY.txt`)
- [ ] Протестировать `notify.py` локально через `LOCAL_NOTIFY_DIR`
- [ ] Доработать Web UI: presigned URL + реальный polling статуса
- [ ] Скважинный пайплайн (`ingest.py`): добавить хуки notify по образцу `w_ingest.py`

### После первого деплоя

- [ ] SES: запросить production access (сейчас sandbox — нельзя слать на любой email)
- [ ] Протестировать Spot interruption: убить EC2 вручную → убедиться что Batch перезапускает job
- [ ] Настроить CloudWatch алерты на Failed Batch jobs
- [ ] Добавить `GEMINI_API_KEY` в entrypoint контейнера (сейчас читается из env, но нужно добавить чтение из Secrets Manager в `config/settings.py`)

### Технический долг

- [ ] `notify.py`: в облачном режиме `send_engineer_report()` вызывается дважды
  (первый раз без `xlsx_s3_key` в `process_water_file`, второй раз с ключом в `main()`).
  Нужно убрать первый вызов при `--s3-key` режиме.
- [ ] `template.yaml`: `TODO` в GitHub URL CodeBuild Source
- [ ] Валидация doc16-N через doc20-N по `Water_validation_prompt.txt` (из прошлой сессии)

---

## Структура новых файлов

```
hydraulic_engineering_database/
├── .gitignore                    ← новый (Шаг 1)
├── template.env                  ← новый (Шаг 1)
├── config/
│   ├── settings.py               ← новый (Шаг 1)
│   └── thresholds.yaml           ← существующий
├── src/
│   ├── notify.py                 ← новый (Шаг 2)
│   ├── s3_storage.py             ← новый (Шаг 4)
│   ├── lambda_trigger.py         ← новый (Шаг 5)
│   └── w_ingest.py               ← изменён (Шаги 2, 4)
├── Dockerfile.base               ← новый (Шаг 3)
├── Dockerfile                    ← новый (Шаг 3)
├── .dockerignore                 ← новый (Шаг 3)
├── buildspec.yml                 ← новый (Шаг 3)
├── requirements.base.txt         ← новый (Шаг 3)
├── template.yaml                 ← новый (Шаг 5)
├── deploy.sh                     ← новый (Шаг 5)
└── AWS_DEPLOYMENT_PLAN.md        ← существующий (план)
```

---

## Порядок первого запуска (когда будет Account ID)

```bash
# 1. Создать .env
copy template.env .env
# Заполнить GEMINI_API_KEY, NOTIFY_TOMAS_EMAIL, NOTIFY_ENGINEER_EMAIL

# 2. Заменить GitHub URL в template.yaml (строка CodeBuildProject.Source.Location)

# 3. Запустить деплой
bash deploy.sh

# 4. Проверить email верификацию в AWS SES Console

# 5. Тест end-to-end
aws s3 cp Docs/water/w_doc1.pdf s3://hydrodb-bucket/input/w_doc1.pdf
# → ждём 10-15 минут → проверяем email инженера и Томаша
```
