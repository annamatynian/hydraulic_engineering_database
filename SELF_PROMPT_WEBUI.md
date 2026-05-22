# SELF_PROMPT_WEBUI.md
# Промпт для следующей сессии: финализация деплоя Web UI
# Обновлён: 6 мая 2026

---

## Контекст

Проект: D:\hydraulic_engineering_database
Ветка работы: aws-deploy / Web UI

## Что сделано в этой сессии (06.05.2026)

### Новые файлы:
- `src/lambda_presign.py` — Lambda POST /presign → presigned PUT URL + email в S3 Metadata
- `src/lambda_status.py` — Lambda GET /status → HEAD по S3 ключам шагов → presigned GET URL для XLSX + вопросы из report.md
- `web/index.html` — полный рабочий Web UI (drag & drop → presigned PUT → polling 15s → результат + вопросы)

### Изменения в существующих файлах:
- `template.yaml` — добавлены: `PresignFunction`, `StatusFunction`, `HydroApi` (API Gateway REST), `StatusLambdaRole`, outputs `ApiEndpoint` / `WebsiteUrl`
- `deploy.sh` — в конце добавлен деплой `web/index.html` в S3

### Архитектурное решение (зафиксировано):
Polling статуса = **Lambda GetStatus** (не прямые HEAD на S3).
Причина: бакет остаётся приватным — инженер не имеет доступа к документам других пользователей.

### Шаги обработки которые отслеживает polling:
| S3 ключ | Шаг UI |
|---|---|
| `processed/{stem}.water.processed.json` | extract |
| `reports/water/{stem}.report.md` | verify |
| `reports/water/{stem}.xlsx` | xlsx → done |

---

## Что нужно сделать в следующей сессии

### Задача 1 (БЛОКИРУЮЩАЯ): Static Website Hosting

В `template.yaml` добавить `WebsiteConfiguration` в `HydrodbBucket`:

```yaml
WebsiteConfiguration:
  IndexDocument: index.html
  ErrorDocument: index.html
```

И добавить BucketPolicy для публичного чтения prefix `web/`:

```yaml
HydrodbBucketPolicy:
  Type: AWS::S3::BucketPolicy
  Properties:
    Bucket: !Ref HydrodbBucket
    PolicyDocument:
      Statement:
        - Effect: Allow
          Principal: "*"
          Action: s3:GetObject
          Resource: !Sub "arn:aws:s3:::${BucketName}/web/*"
```

### Задача 2: После sam deploy — вставить реальный ApiEndpoint

1. Запустить `sam deploy`
2. Из Outputs взять `ApiEndpoint` (вида `https://xxxx.execute-api.eu-central-1.amazonaws.com/prod`)
3. В `web/index.html` в блоке `CONFIG` заменить:
   ```javascript
   presignEndpoint: "https://API_GATEWAY_URL/prod/presign"
   statusEndpoint:  "https://API_GATEWAY_URL/prod/status"
   ```
4. Повторно залить: `aws s3 cp web/index.html s3://hydrodb-bucket/web/index.html --content-type text/html --cache-control "no-cache"`

### Задача 3: Технический долг — двойной вызов notify

В `src/w_ingest.py` в облачном режиме (`--s3-key`) `send_engineer_report()` вызывается дважды:
- первый раз: в `process_water_file()` без `xlsx_s3_key`
- второй раз: в `main()` с реальным ключом

Нужно: в `process_water_file()` пропускать вызов `send_engineer_report()` если вызов из облачного режима (передать флаг `skip_notify=True`).

### Задача 4: Технический долг — GitHub URL в template.yaml

Заменить `PLACEHOLDER` в `CodeBuildProject.Source.Location` на реальный URL репозитория.

---

## Файлы для чтения в начале сессии

1. `template.yaml` — проверить актуальное состояние
2. `web/index.html` — вставить реальный ApiEndpoint после деплоя
3. `src/w_ingest.py` — исправить двойной вызов notify

## Порядок работы

1. Добавить WebsiteConfiguration + BucketPolicy в template.yaml (edit_file)
2. sam deploy (пользователь запускает вручную)
3. Получить ApiEndpoint из Outputs → вставить в web/index.html (edit_file)
4. Повторный aws s3 cp (пользователь запускает)
5. Исправить двойной notify в w_ingest.py
6. Тест end-to-end через Web UI

## Важные ограничения

- Файлы на машине пользователя редактировать ТОЛЬКО через Filesystem:edit_file
- Никаких write_file с полным содержимым существующих файлов
- Docker Desktop не установлен — сборка только через AWS CodeBuild
