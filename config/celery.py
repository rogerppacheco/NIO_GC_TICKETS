"""Celery app — broker Redis (mesmo REDIS_URL do cache)."""
from __future__ import annotations

import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("nio_gc_tickets")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()


@app.task(bind=True)
def debug_task(self):
    """Sanidade do worker (railway run / celery call)."""
    print(f"Request: {self.request!r}")
