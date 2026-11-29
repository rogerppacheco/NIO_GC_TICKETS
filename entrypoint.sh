#!/bin/sh
set -e

python - <<'PY'
import os
import django
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()
from django.db import connection
schema = os.environ.get("POSTGRES_SCHEMA", "nio_gc_tickets")
engine = connection.settings_dict.get("ENGINE", "")
if engine.endswith("postgresql"):
    with connection.cursor() as cur:
        cur.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
    print(f"schema ok: {schema}")
else:
    print("sqlite/local — skip schema")
PY

ROLE=${SERVICE_ROLE:-web}

python manage.py migrate --noinput
python manage.py createcachetable

if [ "$ROLE" = "beat" ] || [ "$ROLE" = "celery-beat" ]; then
  echo "starting celery beat (SLA monitor a cada 5 min)"
  exec celery -A config beat --loglevel=${CELERY_LOGLEVEL:-info}
fi

if [ "$ROLE" = "worker" ] || [ "$ROLE" = "celery" ]; then
  CONCURRENCY=${CELERY_CONCURRENCY:-2}
  echo "starting celery worker (concurrency=${CONCURRENCY})"
  exec celery -A config worker --loglevel=${CELERY_LOGLEVEL:-info} --concurrency="${CONCURRENCY}"
fi

python manage.py collectstatic --noinput
python manage.py seed_nio || true

PORT=${PORT:-8000}
# Timeout 180s: import OSAB ainda pode ser pesado; a causa principal do 500
# (full-scan Sysmap por PDV) foi corrigida no código — isto é só folga.
exec gunicorn config.wsgi:application --bind 0.0.0.0:${PORT} --workers 2 --timeout 180 --access-logfile - --error-logfile -
