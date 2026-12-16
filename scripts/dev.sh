#!/bin/sh
set -eu

cd "$(dirname "$0")/.."
if [ ! -f .env ]; then
    printf '%s\n' 'Copie .env.example para .env e configure as credenciais locais.' >&2
    exit 1
fi

# Use o mesmo .env local no Compose e no uv, sem herdar credenciais nem configuração do Sentry.
unset POSTGRES_USER POSTGRES_PASSWORD POSTGRES_DB TODO_DATABASE_URL TODO_JWT_SECRET
unset SENTRY_DSN SENTRY_ENVIRONMENT SENTRY_TRACES_SAMPLE_RATE
unset TODO_S3_BUCKET TODO_S3_REGION TODO_S3_ENDPOINT_URL TODO_S3_ACCESS_KEY_ID TODO_S3_SECRET_ACCESS_KEY
unset MINIO_ROOT_USER MINIO_ROOT_PASSWORD
unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_SECURITY_TOKEN
unset AWS_PROFILE AWS_DEFAULT_PROFILE AWS_ENDPOINT_URL AWS_ENDPOINT_URL_S3
docker compose --env-file .env up -d --wait
uv run --locked --env-file .env python -c 'from src.adapters.storage.s3 import initialize_local_bucket; initialize_local_bucket()'
uv run --locked --env-file .env alembic upgrade head
exec uv run --locked --env-file .env uvicorn src.adapters.http.app:app --reload
