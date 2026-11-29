"""Celery app — broker Redis (mesmo REDIS_URL do cache)."""
from __future__ import annotations

import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("nio_gc_tickets")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()

# Fase 4: monitoramento de SLA a cada 5 minutos.
app.conf.beat_schedule = {
    "monitorar-slas-tickets-a-cada-5-min": {
        "task": "tickets.monitorar_slas_tickets",
        "schedule": 300.0,
        "options": {"expires": 240},
    },
}
# Garante timezone consistente com settings (CELERY_TIMEZONE).
app.conf.timezone = os.environ.get("TZ", "America/Sao_Paulo")


@app.task(bind=True)
def debug_task(self):
    """Sanidade do worker (railway run / celery call)."""
    print(f"Request: {self.request!r}")
