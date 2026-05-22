#!/bin/bash
# deploy.sh — деплой hydrodb pipeline в AWS
#
# Использование:
#   bash deploy.sh                    # первый деплой (собирает base + app образы)
#   bash deploy.sh --skip-base-build  # обычный деплой (только app образ + SAM)
#
# Требования:
#   - AWS CLI настроен: aws configure
#   - SAM CLI установлен: pip install aws-sam-cli
#   - Переменные в .env заполнены (см. template.env)
#
# Порядок первого деплоя:
#   1. Создать AWS аккаунт (инженер)
#   2. Создать ECR репозитории (этот скрипт делает это автоматически)
#   3. Добавить GEMINI_API_KEY в Secrets Manager (этот скрипт делает это автоматически)
#   4. bash deploy.sh
#   5. После деплоя: скопировать EcrAppImageUri из вывода → вставить в samconfig.toml

set -e  # остановить при любой ошибке

# ── Загружаем переменные из .env ──────────────────────────────────────────────
if [ ! -f .env ]; then
    echo "ОШИБКА: файл .env не найден."
    echo "Создайте его из template.env и заполните значения."
    exit 1
fi

export $(grep -v '^#' .env | grep -v '^$' | xargs)

# ── Проверка обязательных переменных ─────────────────────────────────────────
check_var() {
    if [ -z "${!1}" ]; then
        echo "ОШИБКА: переменная $1 не задана в .env"
        exit 1
    fi
}

check_var GEMINI_API_KEY
check_var NOTIFY_TOMAS_EMAIL
check_var NOTIFY_ENGINEER_EMAIL
check_var AWS_REGION

echo "=== HydroLab Deploy ==="
echo "Регион:   $AWS_REGION"
echo "Инженер:  $NOTIFY_ENGINEER_EMAIL"
echo "Томаш:    $NOTIFY_TOMAS_EMAIL"
echo ""

# ── Получаем Account ID ───────────────────────────────────────────────────────
AWS_ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
echo "Account ID: $AWS_ACCOUNT_ID"

ECR_REGISTRY="${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"
ECR_BASE_REPO="hydrodb-base"
ECR_APP_REPO="hydrodb-app"
BASE_IMAGE="${ECR_REGISTRY}/${ECR_BASE_REPO}:latest"
APP_IMAGE="${ECR_REGISTRY}/${ECR_APP_REPO}:latest"

# ── Шаг 1: Создаём ECR репозитории если не существуют ────────────────────────
echo ""
echo "=== Шаг 1: ECR репозитории ==="

for repo in $ECR_BASE_REPO $ECR_APP_REPO; do
    if aws ecr describe-repositories --repository-names $repo --region $AWS_REGION &>/dev/null; then
        echo "ECR $repo: уже существует"
    else
        echo "ECR $repo: создаём..."
        aws ecr create-repository \
            --repository-name $repo \
            --region $AWS_REGION \
            --image-scanning-configuration scanOnPush=true \
            --query 'repository.repositoryUri' \
            --output text
        echo "ECR $repo: создан"
    fi
done

# ── Шаг 2: Добавляем GEMINI_API_KEY в Secrets Manager ────────────────────────
echo ""
echo "=== Шаг 2: Secrets Manager ==="

SECRET_NAME="hydrodb/gemini-api-key"
if aws secretsmanager describe-secret --secret-id $SECRET_NAME --region $AWS_REGION &>/dev/null; then
    echo "Секрет $SECRET_NAME: уже существует — обновляем значение"
    aws secretsmanager put-secret-value \
        --secret-id $SECRET_NAME \
        --secret-string "{\"GEMINI_API_KEY\":\"${GEMINI_API_KEY}\"}" \
        --region $AWS_REGION \
        --output text --query 'ARN'
else
    echo "Секрет $SECRET_NAME: создаём..."
    GEMINI_SECRET_ARN=$(aws secretsmanager create-secret \
        --name $SECRET_NAME \
        --description "Gemini API Key для hydrodb pipeline" \
        --secret-string "{\"GEMINI_API_KEY\":\"${GEMINI_API_KEY}\"}" \
        --region $AWS_REGION \
        --query 'ARN' \
        --output text)
    echo "Секрет создан: $GEMINI_SECRET_ARN"
fi

GEMINI_SECRET_ARN=$(aws secretsmanager describe-secret \
    --secret-id $SECRET_NAME \
    --region $AWS_REGION \
    --query 'ARN' \
    --output text)
echo "Secrets Manager ARN: $GEMINI_SECRET_ARN"

# ── Шаг 3: Сборка Docker образов через CodeBuild ─────────────────────────────
echo ""
echo "=== Шаг 3: Docker образы ==="

SKIP_BASE_BUILD=false
if [ "$1" = "--skip-base-build" ]; then
    SKIP_BASE_BUILD=true
    echo "Флаг --skip-base-build: пересборка base пропускается"
fi

if [ "$SKIP_BASE_BUILD" = false ]; then
    # Проверяем существует ли base образ в ECR
    if aws ecr describe-images \
        --repository-name $ECR_BASE_REPO \
        --image-ids imageTag=latest \
        --region $AWS_REGION &>/dev/null; then
        echo "Base образ: уже существует в ECR"
        echo "Для принудительной пересборки base: удалите образ в ECR и запустите снова"
        echo "Или дождитесь автоматической пересборки через buildspec.yml (при изменении Dockerfile.base)"
    else
        echo "Base образ: не найден — запускаем сборку через CodeBuild..."
        echo "ВАЖНО: первая сборка занимает 20-30 минут (PyTorch + Docling)"

        # Запускаем CodeBuild (buildspec.yml сам решит нужен ли base)
        BUILD_ID=$(aws codebuild start-build \
            --project-name hydrodb-build \
            --region $AWS_REGION \
            --query 'build.id' \
            --output text 2>/dev/null || echo "")

        if [ -z "$BUILD_ID" ]; then
            echo "ПРЕДУПРЕЖДЕНИЕ: CodeBuild проект ещё не создан (SAM деплой не запускался)."
            echo "Продолжаем SAM деплой — CodeBuild создастся автоматически."
            echo "После деплоя запустите: aws codebuild start-build --project-name hydrodb-build"
        else
            echo "CodeBuild job запущен: $BUILD_ID"
            echo "Следить за прогрессом: https://console.aws.amazon.com/codesuite/codebuild/projects/hydrodb-build"
            echo ""
            echo "Ожидаем завершения сборки (может занять 30+ минут)..."
            aws codebuild wait build-complete --region $AWS_REGION --ids $BUILD_ID || true
            echo "Сборка завершена."
        fi
    fi
else
    echo "Пересборка base пропущена — используем существующий образ из ECR"
    echo "Запускаем сборку app образа через CodeBuild..."
    BUILD_ID=$(aws codebuild start-build \
        --project-name hydrodb-build \
        --region $AWS_REGION \
        --query 'build.id' \
        --output text 2>/dev/null || echo "")
    if [ -n "$BUILD_ID" ]; then
        echo "CodeBuild job: $BUILD_ID"
        aws codebuild wait build-complete --region $AWS_REGION --ids $BUILD_ID || true
    fi
fi

# Получаем URI app образа
APP_IMAGE_URI=$(aws ecr describe-repositories \
    --repository-names $ECR_APP_REPO \
    --region $AWS_REGION \
    --query 'repositories[0].repositoryUri' \
    --output text 2>/dev/null || echo "$APP_IMAGE")
APP_IMAGE_URI="${APP_IMAGE_URI}:latest"
echo "App image URI: $APP_IMAGE_URI"

# ── Шаг 4: Верификация SES email адресов ─────────────────────────────────────
echo ""
echo "=== Шаг 4: SES email верификация ==="

for email in "$NOTIFY_ENGINEER_EMAIL" "$NOTIFY_TOMAS_EMAIL"; do
    STATUS=$(aws ses get-identity-verification-attributes \
        --identities $email \
        --region $AWS_REGION \
        --query "VerificationAttributes.\"${email}\".VerificationStatus" \
        --output text 2>/dev/null || echo "NotFound")

    if [ "$STATUS" = "Success" ]; then
        echo "SES $email: верифицирован ✓"
    else
        echo "SES $email: отправляем письмо верификации..."
        aws ses verify-email-identity --email-address $email --region $AWS_REGION
        echo "  → Проверьте входящие и кликните ссылку верификации"
        echo "  → Текущий статус: $STATUS"
    fi
done

echo ""
echo "ВАЖНО: SES находится в sandbox режиме."
echo "Для отправки на любой email: запросите production access в AWS Console:"
echo "  SES → Account dashboard → Request production access"

# ── Шаг 5: SAM build + deploy ────────────────────────────────────────────────
echo ""
echo "=== Шаг 5: SAM build ==="
sam build

echo ""
echo "=== Шаг 6: SAM deploy ==="

# Создаём samconfig.toml если не существует
if [ ! -f samconfig.toml ]; then
    cat > samconfig.toml << EOF
version = 0.1
[default]
[default.deploy]
[default.deploy.parameters]
stack_name = "hydrodb-stack"
s3_bucket = "aws-sam-cli-managed-default-samclisourcebucket-$(echo $AWS_ACCOUNT_ID | head -c 8)"
s3_prefix = "hydrodb"
region = "${AWS_REGION}"
confirm_changeset = false
capabilities = "CAPABILITY_IAM CAPABILITY_NAMED_IAM"
parameter_overrides = "EngineerEmail=${NOTIFY_ENGINEER_EMAIL} TomasEmail=${NOTIFY_TOMAS_EMAIL} GeminiApiKeyArn=${GEMINI_SECRET_ARN} EcrAppImageUri=${APP_IMAGE_URI} BucketName=${S3_BUCKET:-hydrodb-bucket}"
EOF
    echo "samconfig.toml создан"
fi

sam deploy \
    --no-confirm-changeset \
    --capabilities CAPABILITY_IAM CAPABILITY_NAMED_IAM \
    --parameter-overrides \
        "EngineerEmail=${NOTIFY_ENGINEER_EMAIL}" \
        "TomasEmail=${NOTIFY_TOMAS_EMAIL}" \
        "GeminiApiKeyArn=${GEMINI_SECRET_ARN}" \
        "EcrAppImageUri=${APP_IMAGE_URI}" \
        "BucketName=${S3_BUCKET:-hydrodb-bucket}"

# ── Финал: выводим инструкцию ─────────────────────────────────────────────────
echo ""
echo "======================================================"
echo "  HydroLab успешно развёрнут!"
echo "======================================================"
echo ""

BUCKET=$(aws cloudformation describe-stacks \
    --stack-name hydrodb-stack \
    --region $AWS_REGION \
    --query "Stacks[0].Outputs[?OutputKey=='BucketName'].OutputValue" \
    --output text 2>/dev/null || echo "${S3_BUCKET:-hydrodb-bucket}")

echo "S3 бакет:  s3://$BUCKET"
echo "Инженер:   $NOTIFY_ENGINEER_EMAIL"
echo "Томаш:     $NOTIFY_TOMAS_EMAIL"
echo ""
echo "Инструкция для инженера:"
echo "  1. Откройте AWS Console → S3 → $BUCKET"
echo "  2. Загрузите PDF в папку input/"
echo "  3. Результаты придут на email через 10-15 минут"
echo ""
echo "CloudWatch Logs: https://console.aws.amazon.com/cloudwatch/home?region=${AWS_REGION}#logsV2:log-groups"
echo "AWS Batch:       https://console.aws.amazon.com/batch/home?region=${AWS_REGION}#jobs"
echo ""

# ── Деплой Web UI ─────────────────────────────────────────────────────────────
echo "==> Деплой Web UI..."
aws s3 cp web/index.html s3://$BUCKET/web/index.html \
  --content-type text/html \
  --cache-control "no-cache"

WEB_URL="http://$BUCKET.s3-website.${AWS_REGION}.amazonaws.com/web/index.html"
echo "Web UI:    $WEB_URL"
echo ""
echo "ВАЖНО: вставьте URL API Gateway в web/index.html (CONFIG.presignEndpoint / statusEndpoint)"
echo "       и повторно запустите: aws s3 cp web/index.html s3://$BUCKET/web/index.html --content-type text/html"
echo ""
