"""Tarefas Celery — I/O pesado fora do request/response (WhatsApp, e-mail, anexos)."""
from __future__ import annotations

import logging

from celery import shared_task
from django.contrib.auth import get_user_model

logger = logging.getLogger(__name__)


@shared_task(
    bind=True,
    name="tickets.notificar_ticket_criado",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_jitter=True,
    max_retries=3,
    soft_time_limit=90,
    time_limit=120,
)
def notificar_ticket_criado(self, ticket_id: int, ator_id: int | None = None) -> dict:
    """Dispara e-mail/WhatsApp/anexos após criar demanda (não bloqueia a view)."""
    from .models import Ticket
    from .services import (
        notificar_demanda_com_anexo,
        notificar_mascaras_por_email,
        notificar_mascaras_por_whatsapp,
    )

    ticket = (
        Ticket.objects.select_related(
            "parceiro",
            "parceiro__especialista",
            "parceiro__especialista__perfil_staff",
            "contato",
        )
        .filter(pk=ticket_id)
        .first()
    )
    if ticket is None:
        logger.warning("notificar_ticket_criado: ticket_id=%s não encontrado", ticket_id)
        return {"ok": False, "motivo": "ticket_ausente"}

    email_n = notificar_mascaras_por_email(ticket)
    wpp_n = notificar_mascaras_por_whatsapp(ticket)

    ator = None
    if ator_id:
        ator = get_user_model().objects.filter(pk=ator_id).first()
    anexo_n = notificar_demanda_com_anexo(ticket, ator=ator)

    resultado = {
        "ok": True,
        "protocolo": ticket.protocolo,
        "email": email_n,
        "whatsapp": wpp_n,
        "anexo": anexo_n,
    }
    logger.info("notificar_ticket_criado %s", resultado)
    return resultado


def enfileirar_notificacoes_ticket_criado(ticket_id: int, ator_id: int | None = None):
    """API estável para as views: .delay() quando há worker; eager em teste/local."""
    return notificar_ticket_criado.delay(ticket_id, ator_id)
