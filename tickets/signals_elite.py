"""Gatilho Zero-Touch: Elite + UF CO → Encaminhado + Celery → n8n/Telegram."""
from __future__ import annotations

import logging

from django.db.models.signals import post_save
from django.dispatch import receiver

from .elite_automacao import (
    elegivel_zero_touch_elite,
    elite_zero_touch_ativo,
    marcar_ticket_em_automacao,
)
from .models import Ticket

logger = logging.getLogger(__name__)


@receiver(post_save, sender=Ticket)
def ticket_zero_touch_elite(sender, instance: Ticket, created: bool, **kwargs):
    if not created:
        return
    if not elite_zero_touch_ativo():
        return
    if not elegivel_zero_touch_elite(instance):
        return

    marcar_ticket_em_automacao(instance)
    logger.info(
        "zero-touch elite: protocolo=%s uf=%s → Encaminhado",
        instance.protocolo,
        (instance.uf or "").upper(),
    )
    from .tasks import iniciar_automacao_telegram_elite

    iniciar_automacao_telegram_elite.delay(instance.pk)
