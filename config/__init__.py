"""Garante que o app Celery carregue com o Django (shared_task / autodiscover)."""
from .celery import app as celery_app

__all__ = ("celery_app",)
