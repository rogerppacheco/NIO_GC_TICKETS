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


@shared_task(
    bind=True,
    name="tickets.revisar_descricao_ticket",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_jitter=True,
    max_retries=2,
    soft_time_limit=60,
    time_limit=90,
)
def revisar_descricao_ticket(self, ticket_id: int) -> dict:
    """Revisa a descrição livre via IA e grava em descricao_limpa (original intacto)."""
    from .ai_service import corrigir_texto_ticket
    from .models import Ticket

    ticket = Ticket.objects.filter(pk=ticket_id).only("id", "protocolo", "descricao", "descricao_limpa").first()
    if ticket is None:
        logger.warning("revisar_descricao_ticket: ticket_id=%s ausente", ticket_id)
        return {"ok": False, "motivo": "ticket_ausente"}

    original = (ticket.descricao or "").strip()
    if not original:
        return {"ok": False, "motivo": "sem_descricao", "protocolo": ticket.protocolo}

    if (ticket.descricao_limpa or "").strip():
        return {"ok": True, "motivo": "ja_revisado", "protocolo": ticket.protocolo}

    limpa = corrigir_texto_ticket(original)
    if not limpa:
        return {"ok": False, "motivo": "ia_indisponivel", "protocolo": ticket.protocolo}

    Ticket.objects.filter(pk=ticket.pk).update(descricao_limpa=limpa)
    logger.info("revisar_descricao_ticket ok protocolo=%s", ticket.protocolo)
    return {"ok": True, "protocolo": ticket.protocolo, "chars": len(limpa)}


@shared_task(
    bind=True,
    name="tickets.iniciar_automacao_telegram_elite",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_jitter=True,
    max_retries=4,
    soft_time_limit=45,
    time_limit=60,
)
def iniciar_automacao_telegram_elite(self, ticket_id: int) -> dict:
    """POST seguro para o n8n acionar o bot Telegram (Portal Sir) — Elite CO."""
    import requests
    from django.conf import settings

    from .elite_automacao import (
        elegivel_zero_touch_elite,
        elite_configurado,
        montar_payload_elite,
    )
    from .models import Ticket

    ticket = (
        Ticket.objects.select_related("parceiro")
        .filter(pk=ticket_id)
        .first()
    )
    if ticket is None:
        return {"ok": False, "motivo": "ticket_ausente"}
    if not elegivel_zero_touch_elite(ticket):
        return {"ok": False, "motivo": "nao_elegivel", "protocolo": ticket.protocolo}
    if not elite_configurado():
        logger.warning(
            "iniciar_automacao_telegram_elite: N8N_ELITE_WEBHOOK_URL/NIO_INTERNAL_TOKEN ausentes"
        )
        return {"ok": False, "motivo": "nao_configurado", "protocolo": ticket.protocolo}

    url = settings.N8N_ELITE_WEBHOOK_URL.strip()
    token = settings.NIO_INTERNAL_TOKEN.strip()
    timeout = int(getattr(settings, "N8N_ELITE_TIMEOUT", 30) or 30)
    payload = montar_payload_elite(ticket)
    headers = {
        "Content-Type": "application/json",
        "X-Nio-Token": token,
    }
    resp = requests.post(url, json=payload, headers=headers, timeout=timeout)
    resp.raise_for_status()
    logger.info(
        "iniciar_automacao_telegram_elite ok protocolo=%s status_http=%s",
        ticket.protocolo,
        resp.status_code,
    )
    return {
        "ok": True,
        "protocolo": ticket.protocolo,
        "http_status": resp.status_code,
    }


def enfileirar_notificacoes_ticket_criado(ticket_id: int, ator_id: int | None = None):
    """API estável para as views: alerta rápido + pacote completo de notificações."""
    notificar_novo_ticket_whatsapp.delay(ticket_id)
    revisar_descricao_ticket.delay(ticket_id)
    return notificar_ticket_criado.delay(ticket_id, ator_id)


def _queryset_tickets_sem_descricao_limpa(
    *,
    only_open: bool = False,
    only_novo: bool = False,
):
    """Tickets com texto livre ainda sem revisão da IA."""
    from django.db.models import Q

    from .models import StatusTicket, Ticket

    qs = (
        Ticket.objects.exclude(descricao="")
        .filter(Q(descricao_limpa__isnull=True) | Q(descricao_limpa=""))
        .order_by("id")
    )
    if only_novo:
        qs = qs.filter(status=StatusTicket.NOVO)
    elif only_open:
        qs = qs.filter(status__in=[StatusTicket.NOVO, StatusTicket.EM_ANALISE])
    return qs


@shared_task(
    bind=True,
    name="tickets.backfill_revisao_descricoes",
    soft_time_limit=600,
    time_limit=720,
)
def backfill_revisao_descricoes(
    self,
    limit: int | None = None,
    delay_seconds: float = 15.0,
    only_open: bool = False,
    only_novo: bool = False,
    dry_run: bool = False,
) -> dict:
    """
    Enfileira revisão Gemini em lote para tickets sem descricao_limpa.

    Usa countdown escalonado para respeitar a cota gratuita (~5 req/min).
    """
    qs = _queryset_tickets_sem_descricao_limpa(only_open=only_open, only_novo=only_novo)
    total_pendente = qs.count()
    if dry_run:
        resultado = {
            "ok": True,
            "dry_run": True,
            "pendentes": total_pendente,
            "limit": limit,
            "only_open": only_open,
            "only_novo": only_novo,
        }
        logger.info("backfill_revisao_descricoes dry_run %s", resultado)
        return resultado

    delay = max(0.0, float(delay_seconds or 0))
    enfileirados = 0
    for tid in qs.values_list("id", flat=True).iterator(chunk_size=500):
        if limit is not None and enfileirados >= int(limit):
            break
        countdown = int(enfileirados * delay) if delay else 0
        revisar_descricao_ticket.apply_async(args=[tid], countdown=countdown)
        enfileirados += 1

    resultado = {
        "ok": True,
        "enfileirados": enfileirados,
        "pendentes_antes": total_pendente,
        "delay_seconds": delay,
        "only_open": only_open,
        "only_novo": only_novo,
        "limit": limit,
    }
    logger.info("backfill_revisao_descricoes %s", resultado)
    return resultado


def _jids_gerencia_do_ticket(ticket) -> list[tuple[str, str]]:
    """WhatsApps da gerência responsável (mesmo recorte do especialista do PDV)."""
    from gestao.messaging.envio import whatsapp_do_usuario

    from .acesso import gerencia_de
    from .models import PerfilStaff

    spec = ticket.parceiro.especialista if ticket.parceiro_id else None
    gerencia = gerencia_de(spec) if spec else ""
    qs = (
        get_user_model()
        .objects.filter(is_active=True, perfil_staff__papel=PerfilStaff.Papel.GERENCIA)
        .select_related("perfil_staff")
    )
    if gerencia:
        qs = qs.filter(perfil_staff__gerencia__iexact=gerencia)

    destinos: list[tuple[str, str]] = []
    vistos: set[str] = set()
    for user in qs:
        perfil = getattr(user, "perfil_staff", None)
        info = perfil.obter_destino_mascara() if perfil else {}
        jid = (info.get("jid") or whatsapp_do_usuario(user) or "").strip()
        if not jid or jid in vistos:
            continue
        vistos.add(jid)
        nome = (user.get_full_name() or user.username).strip()
        destinos.append((jid, nome))
    return destinos


@shared_task(
    bind=True,
    name="tickets.monitorar_slas_tickets",
    soft_time_limit=110,
    time_limit=150,
)
def monitorar_slas_tickets(self) -> dict:
    """Varre tickets Novo/Em análise com SLA estourado e alerta a gerência (1x)."""
    from datetime import timedelta

    from django.utils import timezone
    from gestao.messaging.syncwa import enviar_texto, syncwa_configurado

    from .models import StatusTicket, Ticket

    agora = timezone.now()
    # Candidatos: pelo menos 15 min (menor limiar). is_sla_violado filtra o resto.
    from django.db.models import Q

    limite = agora - timedelta(seconds=Ticket.SLA_CRITICO_SEGUNDOS)
    qs = (
        Ticket.objects.filter(alerta_sla_enviado=False)
        .filter(
            Q(
                status__in=[StatusTicket.NOVO, StatusTicket.EM_ANALISE],
                criado_em__lte=limite,
            )
            | Q(
                status=StatusTicket.RETORNO_PARCEIRO,
                retorno_parceiro_em__lte=limite,
            )
        )
        .select_related(
            "parceiro",
            "parceiro__especialista",
            "parceiro__especialista__perfil_staff",
        )
        .order_by("criado_em")[:200]
    )

    sync_ok = syncwa_configurado()
    enviados = 0
    marcados = 0
    erros = 0

    for ticket in qs:
        if not ticket.is_sla_violado:
            continue

        parceiro = ticket.parceiro.nome if ticket.parceiro else "—"
        inicio = ticket.criado_em
        if ticket.status == StatusTicket.RETORNO_PARCEIRO and ticket.retorno_parceiro_em:
            inicio = ticket.retorno_parceiro_em
        minutos = int((agora - inicio).total_seconds() // 60)
        limite_min = ticket.sla_limite_segundos // 60
        texto = (
            f"⏰ *SLA violado*\n"
            f"Protocolo: *{ticket.protocolo}*\n"
            f"Tipo: {ticket.get_tipo_display()}\n"
            f"Parceiro: {parceiro}\n"
            f"Status: {ticket.get_status_display()}\n"
            f"Prioridade: {ticket.get_prioridade_display()}\n"
            f"Aberto há *{minutos} min* (limite {limite_min} min)."
        )

        if sync_ok:
            for jid, nome in _jids_gerencia_do_ticket(ticket):
                resp = enviar_texto(jid, texto)
                if resp.ok:
                    enviados += 1
                    logger.info(
                        "SLA alerta protocolo=%s gerencia=%s",
                        ticket.protocolo,
                        nome,
                    )
                else:
                    erros += 1
                    logger.warning(
                        "SLA alerta falhou protocolo=%s jid=%s: %s",
                        ticket.protocolo,
                        jid,
                        getattr(resp, "error", ""),
                    )
        else:
            logger.info(
                "SLA violado protocolo=%s (SyncWA off — só marca flag)",
                ticket.protocolo,
            )

        ticket.alerta_sla_enviado = True
        ticket.save(update_fields=["alerta_sla_enviado", "atualizado_em"])
        marcados += 1

    resultado = {"ok": True, "marcados": marcados, "enviados": enviados, "erros": erros}
    logger.info("monitorar_slas_tickets %s", resultado)
    return resultado
