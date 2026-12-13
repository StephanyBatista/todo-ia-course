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
docker compose --env-file .env up -d --wait
uv run --locked --env-file .env alembic upgrade head
exec uv run --locked --env-file .env uvicorn src.adapters.http.app:app --reload
