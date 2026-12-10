from __future__ import annotations

import re

from django import template
from django.utils.html import escape
from django.utils.safestring import mark_safe

register = template.Library()

_URL_RE = re.compile(r"(https?://[^\s<]+)", re.IGNORECASE)


def _linkify(escaped: str) -> str:
    def repl(match: re.Match) -> str:
        url = match.group(1).rstrip(").,;]")
        label = url
        if len(label) > 72:
            label = label[:56] + "…" + label[-12:]
        return (
            f'<a href="{url}" target="_blank" rel="noopener noreferrer" '
            f'class="break-link">{label}</a>'
        )

    return _URL_RE.sub(repl, escaped)


@register.filter
def texto_formatado(value) -> str:
    """Quebra linhas, encurta URLs longas e torna links clicáveis."""
    if value in (None, ""):
        return "—"
    text = _linkify(escape(str(value)))
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>")
    return mark_safe(text)


@register.filter
def primeiro_nome(user) -> str:
    if not user:
        return ""
    nome = (getattr(user, "first_name", None) or "").strip()
    if nome:
        return nome.split()[0]
    full = ""
    getter = getattr(user, "get_full_name", None)
    if callable(getter):
        full = (getter() or "").strip()
    if full:
        return full.split()[0]
    getter = getattr(user, "get_username", None)
    if callable(getter):
        return getter()
    return str(user)


@register.filter
def form_field(form, name):
    try:
        return form[name]
    except Exception:
        return None


# Larguras no grid de 12 colunas do formulário de demanda (ultra densidade).
_DEMANDA_COL_SPAN = {
    "parceiro": 6,
    "tipo": 6,
    "cep": 2,
    "numero_fachada": 2,
    "uf": 2,
    "sa": 2,
    "recorrencia": 3,
    "complemento": 3,
    "turno": 3,
    "turno_alternativo": 3,
    "tt": 3,
    "tt_vendedor": 3,
    "tt_backoffice": 3,
    "rg": 3,
    "data_desejada": 3,
    "data_instalacao": 3,
    "data_alternativa": 3,
    "solicitante_contato": 3,
    "pedido": 4,
    "documento_cliente": 4,
    "bairro": 4,
    "cidade": 4,
    "cargo_acesso": 4,
    "logradouro": 6,
    "nome_cliente": 6,
    "solicitante_nome": 6,
    "email_solicitante": 6,
    "tipo_pendencia": 9,
    "descricao": 12,
    "observacoes": 12,
    "endereco_completo": 12,
    "motivo_reparo": 12,
    "problema_ti": 12,
    "problema_mobilidade": 6,
    "protocolo_atendimento": 6,
    "orientado_config_rede": 6,
    "orientado_config_apn": 6,
    "variacao_sem_slot": 12,
    "evidencias": 12,
}


@register.filter
def demanda_col_span(field_name) -> int:
    """Retorna o span (2–12) do campo no grid denso do formulário de demanda."""
    return _DEMANDA_COL_SPAN.get(str(field_name or ""), 4)
