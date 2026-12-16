"""Relatório de evolução mensal de tickets (visão especialista / gerência / geral)."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date
from typing import Any

from django.core.serializers.json import DjangoJSONEncoder
from django.db.models import Count
from django.db.models.functions import TruncMonth
from django.utils import timezone

from .acesso import gerencia_de, ids_parceiros_da_gerencia, q_carteira, tem_acesso_interno
from .models import StatusTicket, Ticket, TipoDemanda


def _qs_sem_duplicados():
    return Ticket.objects.exclude(
        status=StatusTicket.CANCELADO,
        resultado_status__iexact="DUPLICADO",
    )


def _qs_especialista(user):
    return _qs_sem_duplicados().filter(q_carteira(user, "parceiro__especialista"))


def _qs_gerencia(user):
    gerencia = gerencia_de(user)
    if not gerencia:
        return _qs_especialista(user)
    return _qs_sem_duplicados().filter(parceiro__in=ids_parceiros_da_gerencia(gerencia))


def _qs_geral():
    return _qs_sem_duplicados()


def _rotulo_mes(dt: date | None) -> str:
    if not dt:
        return ""
    return f"{dt.month:02d}/{dt.year}"


def _tipo_label(codigo: str) -> str:
    try:
        return TipoDemanda(codigo).label
    except ValueError:
        return codigo or "—"


def _variacao_pct(atual: int, anterior: int) -> float | None:
    if not anterior:
        return None
    return round(100.0 * (atual - anterior) / anterior, 1)


def _tendencia(serie: list[int]) -> str:
    """Classifica tendência simples nos últimos pontos."""
    vals = [n for n in serie if n is not None]
    if len(vals) < 2:
        return "estavel"
    # média da 1ª metade vs 2ª metade
    mid = len(vals) // 2
    a = sum(vals[:mid]) / max(mid, 1)
    b = sum(vals[mid:]) / max(len(vals) - mid, 1)
    if a == 0 and b == 0:
        return "estavel"
    if b > a * 1.08:
        return "alta"
    if b < a * 0.92:
        return "queda"
    return "estavel"


def _agregar(qs, max_meses: int = 6) -> dict[str, Any]:
    """Matriz tipo × mês + detalhe por tipo para gráfico/análise."""
    qs = qs.exclude(criado_em=None)
    max_meses = max(1, min(int(max_meses or 6), 24))
    rows = (
        qs.annotate(mes=TruncMonth("criado_em"))
        .values("mes", "tipo")
        .annotate(n=Count("id"))
        .order_by("mes", "tipo")
    )

    por_mes_tipo: dict[date, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    totais_mes: dict[date, int] = defaultdict(int)
    totais_tipo: dict[str, int] = defaultdict(int)

    for row in rows:
        mes = row["mes"]
        if timezone.is_aware(mes):
            mes = timezone.localtime(mes).date().replace(day=1)
        else:
            mes = mes.date().replace(day=1) if hasattr(mes, "date") else mes
        tipo = row["tipo"] or ""
        n = int(row["n"] or 0)
        por_mes_tipo[mes][tipo] += n
        totais_mes[mes] += n
        totais_tipo[tipo] += n

    meses = sorted(totais_mes.keys())
    if len(meses) > max_meses:
        meses = meses[-max_meses:]

    tipos_periodo: dict[str, int] = defaultdict(int)
    for mes in meses:
        for t, n in por_mes_tipo[mes].items():
            tipos_periodo[t] += n

    tipos_ordenados = [
        t for t, _ in sorted(tipos_periodo.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    ultimo = meses[-1] if meses else None
    anterior = meses[-2] if len(meses) >= 2 else None
    tickets_ultimo = totais_mes.get(ultimo, 0) if ultimo else 0
    tickets_anterior = totais_mes.get(anterior, 0) if anterior else 0
    total_periodo = sum(totais_mes.get(m, 0) for m in meses)

    # Linhas: tipo × meses
    matriz = []
    tipos_detalhe = []
    for tipo in tipos_ordenados:
        serie_nums = [por_mes_tipo[m].get(tipo, 0) for m in meses]
        total_tipo = sum(serie_nums)
        n_ultimo = serie_nums[-1] if serie_nums else 0
        n_ant = serie_nums[-2] if len(serie_nums) >= 2 else 0
        pico_idx = max(range(len(serie_nums)), key=lambda i: serie_nums[i]) if serie_nums else 0
        share_ultimo = (
            round(100.0 * n_ultimo / tickets_ultimo, 1) if tickets_ultimo else None
        )
        share_periodo = (
            round(100.0 * total_tipo / total_periodo, 1) if total_periodo else None
        )
        media = round(total_tipo / len(meses), 1) if meses else 0
        tendencia = _tendencia(serie_nums)
        var = _variacao_pct(n_ultimo, n_ant)

        celulas = [
            {"mes_label": _rotulo_mes(m), "n": por_mes_tipo[m].get(tipo, 0)}
            for m in meses
        ]
        matriz.append(
            {
                "tipo": tipo,
                "label": _tipo_label(tipo),
                "celulas": celulas,
                "total": total_tipo,
                "variacao_pct": var,
                "tendencia": tendencia,
            }
        )
        tipos_detalhe.append(
            {
                "tipo": tipo,
                "label": _tipo_label(tipo),
                "serie": [
                    {"mes_label": _rotulo_mes(m), "n": por_mes_tipo[m].get(tipo, 0)}
                    for m in meses
                ],
                "total": total_tipo,
                "media_mensal": media,
                "ultimo": n_ultimo,
                "anterior": n_ant,
                "variacao_pct": var,
                "share_ultimo_pct": share_ultimo,
                "share_periodo_pct": share_periodo,
                "pico_mes": _rotulo_mes(meses[pico_idx]) if meses else "—",
                "pico_n": serie_nums[pico_idx] if serie_nums else 0,
                "tendencia": tendencia,
                "insights": _insights_tipo(
                    label=_tipo_label(tipo),
                    serie_nums=serie_nums,
                    meses=[_rotulo_mes(m) for m in meses],
                    var=var,
                    share_ultimo=share_ultimo,
                    tickets_ultimo=tickets_ultimo,
                    tendencia=tendencia,
                    pico_mes=_rotulo_mes(meses[pico_idx]) if meses else "—",
                    pico_n=serie_nums[pico_idx] if serie_nums else 0,
                    media=media,
                ),
            }
        )

    ranking_ultimo = []
    if ultimo:
        ranking_ultimo = sorted(
            (
                {"tipo": t, "label": _tipo_label(t), "n": n}
                for t, n in por_mes_tipo[ultimo].items()
                if n
            ),
            key=lambda x: (-x["n"], x["label"]),
        )[:8]

    serie_total = [
        {"mes_label": _rotulo_mes(m), "total": totais_mes.get(m, 0)} for m in meses
    ]

    return {
        "meses": [_rotulo_mes(m) for m in meses],
        "matriz": matriz,
        "tipos_detalhe": tipos_detalhe,
        "tipos_detalhe_json": json.dumps(
            tipos_detalhe, cls=DjangoJSONEncoder
        ).replace("<", "\\u003c"),
        "serie_total": serie_total,
        "ranking_ultimo": ranking_ultimo,
        "kpis": {
            "periodo": (
                f"{_rotulo_mes(meses[0])} a {_rotulo_mes(meses[-1])}" if meses else "—"
            ),
            "tickets_ultimo_mes": tickets_ultimo,
            "mes_ultimo_label": _rotulo_mes(ultimo) if ultimo else "—",
            "variacao_pct": _variacao_pct(tickets_ultimo, tickets_anterior),
            "tipos_distintos": len(tipos_periodo),
            "total_periodo": total_periodo,
        },
    }


def _insights_tipo(
    *,
    label: str,
    serie_nums: list[int],
    meses: list[str],
    var: float | None,
    share_ultimo: float | None,
    tickets_ultimo: int,
    tendencia: str,
    pico_mes: str,
    pico_n: int,
    media: float,
) -> list[str]:
    textos: list[str] = []
    if not serie_nums:
        return ["Sem histórico neste escopo."]

    if tendencia == "alta":
        textos.append(f"Tendência de alta em “{label}” no período analisado.")
    elif tendencia == "queda":
        textos.append(f"Tendência de queda em “{label}” no período analisado.")
    else:
        textos.append(f"Volume de “{label}” está estável no período.")

    if var is not None:
        sinal = "acima" if var >= 0 else "abaixo"
        textos.append(
            f"No último mês ficou {abs(var)}% {sinal} do mês anterior "
            f"({serie_nums[-2]} → {serie_nums[-1]})."
        )
    if share_ultimo is not None and tickets_ultimo:
        textos.append(
            f"Representa {share_ultimo}% dos tickets do último mês "
            f"({serie_nums[-1]} de {tickets_ultimo})."
        )
    textos.append(f"Pico em {pico_mes} com {pico_n} tickets (média mensal {media}).")

    # alerta se último mês muito acima da média
    if media and serie_nums[-1] >= media * 1.4 and serie_nums[-1] >= 5:
        textos.append(
            "Atenção: o mês atual está bem acima da média — vale revisar causa raiz "
            "(parceiro, processo ou sazonalidade)."
        )
    if media and serie_nums[-1] <= media * 0.6 and media >= 5:
        textos.append(
            "O mês atual está abaixo da média histórica deste tipo — pode indicar "
            "melhora operacional ou subnotificação."
        )
    return textos


def montar_relatorio_evolucao(user) -> dict[str, Any] | None:
    """Três visões: meu, gerência e geral. Só para equipe interna."""
    if not tem_acesso_interno(user):
        return None

    gerencia = gerencia_de(user) or ""
    meu = _agregar(_qs_especialista(user))
    ger = _agregar(_qs_gerencia(user))
    geral = _agregar(_qs_geral())

    nome = (user.get_full_name() or user.get_username() or "").strip()
    return {
        "usuario_id": user.pk,
        "usuario_nome": nome,
        "gerencia": gerencia,
        "visoes": {
            "meu": {
                "id": "meu",
                "titulo": "Meu",
                "subtitulo": f"Carteira de {nome}" if nome else "Minha carteira",
                "dados": meu,
            },
            "gerencia": {
                "id": "gerencia",
                "titulo": "Gerência",
                "subtitulo": gerencia or "Sem gerência no perfil (usa sua carteira)",
                "dados": ger,
            },
            "geral": {
                "id": "geral",
                "titulo": "Geral",
                "subtitulo": "Todos os tickets da plataforma",
                "dados": geral,
            },
        },
        "gerado_em": timezone.localtime(),
        "exclui_duplicados": True,
    }
