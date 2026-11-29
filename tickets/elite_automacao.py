"""Fase 6 — Zero-Touch Elite (Portal Sir / Telegram via n8n)."""
from __future__ import annotations

import logging
import secrets
from typing import Any

from django.conf import settings
from django.utils import timezone

from .models import Mensagem, StatusTicket, TipoDemanda, Ticket

logger = logging.getLogger(__name__)

UFS_ELITE_ZERO_TOUCH = frozenset({"DF", "GO", "MT", "MS"})

MARCA_AUTO = "AUTOMAÇÃO TELEGRAM / PORTAL SIR"

# Mapeamento flexível de status vindos do n8n (rótulo ou value).
_STATUS_ALIASES: dict[str, str] = {
    "novo": StatusTicket.NOVO,
    "em_analise": StatusTicket.EM_ANALISE,
    "em análise": StatusTicket.EM_ANALISE,
    "aguardando": StatusTicket.AGUARDANDO_PARCEIRO,
    "aguardando_parceiro": StatusTicket.AGUARDANDO_PARCEIRO,
    "aguardando parceiro": StatusTicket.AGUARDANDO_PARCEIRO,
    "encaminhado": StatusTicket.ENCAMINHADO,
    "processando bot": StatusTicket.ENCAMINHADO,
    "processando_bot": StatusTicket.ENCAMINHADO,
    "resolvido": StatusTicket.RESOLVIDO,
    "concluido": StatusTicket.RESOLVIDO,
    "concluído": StatusTicket.RESOLVIDO,
    "sem disponibilidade": StatusTicket.RESOLVIDO,
    "sem_disponibilidade": StatusTicket.RESOLVIDO,
    "fechado": StatusTicket.FECHADO,
    "cancelado": StatusTicket.CANCELADO,
}


def elegivel_zero_touch_elite(ticket: Ticket) -> bool:
    """Prioridade Elite + UF do Centro-Oeste (DF/GO/MT/MS)."""
    if (ticket.tipo or "") != TipoDemanda.PRIORIDADE_ELITE:
        return False
    uf = (ticket.uf or "").strip().upper()
    return uf in UFS_ELITE_ZERO_TOUCH


def elite_zero_touch_ativo() -> bool:
    """Flag de feature + webhook/token. Off = fluxo manual (ticket nasce Novo)."""
    if not getattr(settings, "ELITE_ZERO_TOUCH_ENABLED", False):
        return False
    return bool(
        (getattr(settings, "N8N_ELITE_WEBHOOK_URL", "") or "").strip()
        and (getattr(settings, "NIO_INTERNAL_TOKEN", "") or "").strip()
    )


def elite_configurado() -> bool:
    """Compat: mesmo critério de elite_zero_touch_ativo()."""
    return elite_zero_touch_ativo()


def token_nio_valido(recebido: str | None) -> bool:
    esperado = (getattr(settings, "NIO_INTERNAL_TOKEN", "") or "").strip()
    if not esperado:
        return False
    texto = (recebido or "").strip()
    if not texto or len(texto) != len(esperado):
        return False
    return secrets.compare_digest(texto, esperado)


def montar_payload_elite(ticket: Ticket) -> dict[str, Any]:
    turno = ""
    try:
        turno = ticket.get_turno_display() or ticket.turno or ""
    except Exception:  # noqa: BLE001
        turno = ticket.turno or ""
    return {
        "ticket_id": ticket.pk,
        "protocolo": ticket.protocolo,
        "tipo": ticket.tipo,
        "tipo_label": ticket.get_tipo_display(),
        "status": ticket.status,
        "parceiro": {
            "id": ticket.parceiro_id,
            "codigo_pdv": getattr(ticket.parceiro, "codigo_pdv", "") if ticket.parceiro_id else "",
            "nome": getattr(ticket.parceiro, "nome", "") if ticket.parceiro_id else "",
        },
        "os": ticket.pedido or "",
        "pedido": ticket.pedido or "",
        "nome_cliente": ticket.nome_cliente or "",
        "documento_cliente": ticket.documento_cliente or "",
        "telefone": ticket.solicitante_contato or "",
        "solicitante_nome": ticket.solicitante_nome or "",
        "solicitante_contato": ticket.solicitante_contato or "",
        "turno": ticket.turno or "",
        "turno_label": turno,
        "data_desejada": ticket.data_desejada.isoformat() if ticket.data_desejada else None,
        "observacao": ticket.descricao or "",
        "descricao": ticket.descricao or "",
        "endereco": {
            "cep": ticket.cep or "",
            "logradouro": ticket.logradouro or "",
            "numero": ticket.numero_fachada or "",
            "complemento": ticket.complemento or "",
            "bairro": ticket.bairro or "",
            "cidade": ticket.cidade or "",
            "uf": (ticket.uf or "").upper(),
            "completo": ticket.endereco_completo or "",
        },
        "uf": (ticket.uf or "").upper(),
    }


def resolver_status_n8n(novo_status: str | None) -> str | None:
    texto = (novo_status or "").strip()
    if not texto:
        return None
    if texto in StatusTicket.values:
        return texto
    return _STATUS_ALIASES.get(texto.casefold())


def marcar_ticket_em_automacao(ticket: Ticket) -> None:
    """Tira o ticket da fila Novo sem reentrar no signal (QuerySet.update)."""
    nota = (ticket.nota_interna or "").strip()
    bloco = f"[{timezone.localtime():%d/%m/%Y %H:%M}] {MARCA_AUTO} — acionamento Zero-Touch."
    nova_nota = f"{nota}\n{bloco}".strip() if nota else bloco
    Ticket.objects.filter(pk=ticket.pk).update(
        status=StatusTicket.ENCAMINHADO,
        resultado_status=MARCA_AUTO,
        nota_interna=nova_nota,
        atualizado_em=timezone.now(),
    )


def aplicar_atualizacao_webhook(
    ticket: Ticket,
    *,
    novo_status: str | None,
    mensagem_bot: str | None,
) -> dict[str, Any]:
    """Aplica status + mensagem do bot (n8n → NIO)."""
    campos: list[str] = ["atualizado_em"]
    status_resolvido = resolver_status_n8n(novo_status)
    mensagem = (mensagem_bot or "").strip()

    if status_resolvido:
        ticket.status = status_resolvido
        campos.append("status")
        if status_resolvido in {StatusTicket.RESOLVIDO, StatusTicket.FECHADO}:
            if mensagem and not (ticket.resposta_publica or "").strip():
                ticket.resposta_publica = mensagem
                campos.append("resposta_publica")
            if not (ticket.resultado_status or "").strip() or ticket.resultado_status == MARCA_AUTO:
                ticket.resultado_status = (mensagem[:240] if mensagem else MARCA_AUTO)
                campos.append("resultado_status")

    if mensagem:
        nota = (ticket.nota_interna or "").strip()
        bloco = f"[{timezone.localtime():%d/%m/%Y %H:%M}] Bot/Portal Sir: {mensagem}"
        ticket.nota_interna = f"{nota}\n{bloco}".strip() if nota else bloco
        campos.append("nota_interna")
        Mensagem.objects.create(
            ticket=ticket,
            autor=None,
            autor_nome="Bot Telegram / Portal Sir",
            interno=True,
            corpo=mensagem,
        )

    ticket.atualizado_em = timezone.now()
    ticket.save(update_fields=list(dict.fromkeys(campos)))
    return {
        "ok": True,
        "protocolo": ticket.protocolo,
        "status": ticket.status,
        "status_aplicado": status_resolvido,
    }
