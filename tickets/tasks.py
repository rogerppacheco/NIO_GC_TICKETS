"""Tarefas Celery — I/O pesado fora do request/response (WhatsApp, e-mail, anexos)."""
from __future__ import annotations

import logging

from celery import shared_task
from django.contrib.auth import get_user_model

logger = logging.getLogger(__name__)


@shared_task(
    bind=True,
    name="tickets.notificar_novo_ticket_whatsapp",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_jitter=True,
    max_retries=3,
    soft_time_limit=45,
    time_limit=60,
)
def notificar_novo_ticket_whatsapp(self, ticket_id: int) -> dict:
    """Alerta rápido no WhatsApp do especialista/fila responsável pelo ticket."""
    from gestao.messaging.envio import whatsapp_do_usuario
    from gestao.messaging.instancia import instancia_conectada_do_usuario
    from gestao.messaging.syncwa import enviar_texto, syncwa_configurado

    from .models import Ticket

    ticket = (
        Ticket.objects.select_related(
            "parceiro",
            "parceiro__especialista",
            "parceiro__especialista__perfil_staff",
        )
        .filter(pk=ticket_id)
        .first()
    )
    if ticket is None:
        logger.warning("notificar_novo_ticket_whatsapp: ticket_id=%s ausente", ticket_id)
        return {"ok": False, "motivo": "ticket_ausente"}

    if not syncwa_configurado():
        return {"ok": False, "motivo": "syncwa_off"}

    spec = ticket.parceiro.especialista if ticket.parceiro else None
    if not spec:
        return {"ok": False, "motivo": "sem_especialista"}

    perfil = getattr(spec, "perfil_staff", None)
    info = perfil.obter_destino_mascara() if perfil else {}
    jid = (info.get("jid") or whatsapp_do_usuario(spec) or "").strip()
    if not jid:
        return {"ok": False, "motivo": "sem_whatsapp"}

    parceiro = ticket.parceiro.nome if ticket.parceiro else "—"
    texto = (
        f"🚨 *Novo Ticket:* {ticket.get_tipo_display()} "
        f"para o parceiro {parceiro}. "
        f"Protocolo: {ticket.protocolo}."
    )
    try:
        instancia = instancia_conectada_do_usuario(spec)
    except Exception:
        instancia = None

    resp = enviar_texto(jid, texto, instance=instancia)
    if not resp.ok:
        logger.warning(
            "notificar_novo_ticket_whatsapp falhou protocolo=%s: %s",
            ticket.protocolo,
            getattr(resp, "error", ""),
        )
        return {"ok": False, "motivo": "envio_falhou", "erro": getattr(resp, "error", "")}

    logger.info(
        "notificar_novo_ticket_whatsapp ok protocolo=%s jid=%s",
        ticket.protocolo,
        jid,
    )
    return {"ok": True, "protocolo": ticket.protocolo, "jid": jid}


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
    """API estável para as views: alerta rápido + pacote completo de notificações."""
    notificar_novo_ticket_whatsapp.delay(ticket_id)
    return notificar_ticket_criado.delay(ticket_id, ator_id)
