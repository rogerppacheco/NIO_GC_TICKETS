"""Agregações JSON do dashboard gerencial (Parte 1 — API)."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from django.db.models import Avg, Count, Q, QuerySet
from django.db.models.functions import TruncDate, TruncWeek
from django.utils import timezone

from .acesso import (
    eh_admin,
    eh_gerencia,
    parceiros_visiveis,
    qs_equipe,
    tickets_visiveis,
)
from .models import (
    Prioridade,
    StatusTicket,
    TipoDemanda,
    formatar_duracao,
)

STATUS_PENDENTES = [
    StatusTicket.NOVO,
    StatusTicket.EM_ANALISE,
    StatusTicket.AGUARDANDO_PARCEIRO,
    StatusTicket.ENCAMINHADO,
]


def _parse_date(val: str | None) -> date | None:
    texto = (val or "").strip()
    if not texto:
        return None
    try:
        return date.fromisoformat(texto)
    except ValueError:
        return None


def _parse_int(val: str | None) -> int | None:
    texto = (val or "").strip()
    if not texto or not texto.isdigit():
        return None
    return int(texto)


def _periodo_padrao(hoje: date | None = None) -> tuple[date, date]:
    hoje = hoje or timezone.localdate()
    return hoje.replace(day=1), hoje


def _label_user(user) -> str:
    if not user:
        return "—"
    nome = (user.get_full_name() or "").strip()
    if nome:
        return nome.split()[0]
    return user.get_username() or "—"


def _qs_base(user) -> QuerySet:
    return tickets_visiveis(user).exclude(
        status=StatusTicket.CANCELADO,
        resultado_status__iexact="DUPLICADO",
    )


def _qs_filtrado(
    user,
    *,
    de: date | None,
    ate: date | None,
    parceiro_id: int | None,
    especialista_id: int | None,
    status: str | None,
) -> QuerySet:
    qs = _qs_base(user)
    if de:
        qs = qs.filter(criado_em__date__gte=de)
    if ate:
        qs = qs.filter(criado_em__date__lte=ate)
    if parceiro_id:
        qs = qs.filter(parceiro_id=parceiro_id)
    if especialista_id and (eh_admin(user) or eh_gerencia(user)):
        qs = qs.filter(parceiro__especialista_id=especialista_id)
    if status and status in StatusTicket.values:
        qs = qs.filter(status=status)
    return qs


def _opcoes(user) -> dict[str, list[dict[str, Any]]]:
    parceiros = [
        {"id": p.pk, "label": f"{p.codigo_pdv} - {p.nome}"}
        for p in parceiros_visiveis(user).filter(ativo=True).order_by("nome")[:500]
    ]
    especialistas: list[dict[str, Any]] = []
    if eh_admin(user) or eh_gerencia(user):
        especialistas = [
            {"id": u.pk, "label": _label_user(u)}
            for u in qs_equipe().order_by("first_name", "username")
        ]
    status = [{"id": s.value, "label": s.label} for s in StatusTicket]
    return {
        "parceiros": parceiros,
        "especialistas": especialistas,
        "status": status,
    }


def _kpis(qs: QuerySet) -> dict[str, Any]:
    total = qs.count()
    pendentes = qs.filter(status__in=STATUS_PENDENTES).count()
    agg = qs.aggregate(
        tempo_medio=Avg("tempo_retorno_segundos"),
        reincidentes=Count("id", filter=Q(reincidente=True)),
    )
    tempo = agg["tempo_medio"]
    tempo_int = int(round(tempo)) if tempo is not None else None
    reinc = int(agg["reincidentes"] or 0)
    taxa = round(100.0 * reinc / total, 1) if total else 0.0
    return {
        "total": total,
        "pendentes": pendentes,
        "tempo_medio_segundos": tempo_int,
        "tempo_medio_label": formatar_duracao(tempo_int),
        "taxa_reincidencia_pct": taxa,
    }


def _por_status(qs: QuerySet) -> list[dict[str, Any]]:
    contagem = {
        row["status"]: int(row["n"] or 0)
        for row in qs.values("status").annotate(n=Count("id"))
    }
    out = []
    for st in StatusTicket:
        n = contagem.get(st.value, 0)
        if n:
            out.append({"id": st.value, "label": st.label, "n": n})
    # status desconhecidos
    conhecidos = {s.value for s in StatusTicket}
    for codigo, n in sorted(contagem.items(), key=lambda kv: -kv[1]):
        if codigo not in conhecidos and n:
            out.append({"id": codigo, "label": codigo or "—", "n": n})
    return out


def _top_parceiros(qs: QuerySet, limite: int = 10) -> list[dict[str, Any]]:
    rows = (
        qs.values("parceiro_id", "parceiro__codigo_pdv", "parceiro__nome")
        .annotate(n=Count("id"))
        .order_by("-n", "parceiro__nome")[:limite]
    )
    return [
        {
            "id": row["parceiro_id"],
            "label": f"{row['parceiro__codigo_pdv']} - {row['parceiro__nome']}",
            "n": int(row["n"] or 0),
        }
        for row in rows
    ]


def _bucket_para_date(bucket) -> date | None:
    if bucket is None:
        return None
    if isinstance(bucket, date) and not hasattr(bucket, "hour"):
        return bucket
    # datetime (aware ou naive)
    if hasattr(bucket, "utcoffset"):
        if timezone.is_aware(bucket):
            return timezone.localtime(bucket).date()
        return bucket.date()
    return None


def _evolucao(
    qs: QuerySet, *, de: date | None, ate: date | None
) -> tuple[str, list[dict[str, Any]]]:
    hoje = timezone.localdate()
    if de is None and ate is None:
        de, ate = _periodo_padrao(hoje)
    elif de is None:
        de = (ate - timedelta(days=29)) if ate else hoje.replace(day=1)
    elif ate is None:
        ate = hoje

    dias = (ate - de).days
    granularidade = "dia" if dias <= 45 else "semana"
    trunc = TruncDate("criado_em") if granularidade == "dia" else TruncWeek("criado_em")

    raw: dict[date, int] = {}
    for row in (
        qs.annotate(bucket=trunc)
        .values("bucket")
        .annotate(n=Count("id"))
        .order_by("bucket")
    ):
        chave = _bucket_para_date(row["bucket"])
        if chave is None:
            continue
        raw[chave] = int(row["n"] or 0)

    pontos: list[dict[str, Any]] = []
    if granularidade == "dia":
        cursor = de
        while cursor <= ate:
            pontos.append(
                {
                    "periodo": cursor.isoformat(),
                    "label": cursor.strftime("%d/%m"),
                    "n": raw.get(cursor, 0),
                }
            )
            cursor += timedelta(days=1)
    else:
        # TruncWeek: início da semana (segunda)
        cursor = de - timedelta(days=de.weekday())
        while cursor <= ate:
            pontos.append(
                {
                    "periodo": cursor.isoformat(),
                    "label": f"Sem {cursor.strftime('%d/%m')}",
                    "n": raw.get(cursor, 0),
                }
            )
            cursor += timedelta(days=7)
    return granularidade, pontos


def _tipo_prioridade(qs: QuerySet) -> list[dict[str, Any]]:
    tipo_labels = dict(TipoDemanda.choices)
    prio_labels = dict(Prioridade.choices)
    rows = (
        qs.values("tipo", "prioridade")
        .annotate(n=Count("id"))
        .order_by("tipo", "prioridade")
    )
    return [
        {
            "tipo": row["tipo"] or "",
            "tipo_label": tipo_labels.get(row["tipo"], row["tipo"] or "—"),
            "prioridade": row["prioridade"] or "",
            "prioridade_label": prio_labels.get(row["prioridade"], row["prioridade"] or "—"),
            "n": int(row["n"] or 0),
        }
        for row in rows
    ]


def _equipe(qs: QuerySet) -> list[dict[str, Any]]:
    rows = (
        qs.values(
            "parceiro__especialista_id",
            "parceiro__especialista__first_name",
            "parceiro__especialista__username",
        )
        .annotate(
            total=Count("id"),
            pendentes=Count("id", filter=Q(status__in=STATUS_PENDENTES)),
            tempo_medio=Avg("tempo_retorno_segundos"),
        )
        .order_by("-total", "parceiro__especialista__first_name")
    )
    out = []
    for row in rows:
        eid = row["parceiro__especialista_id"]
        first = (row["parceiro__especialista__first_name"] or "").strip()
        username = row["parceiro__especialista__username"] or ""
        label = (first.split()[0] if first else username) or "Sem especialista"
        tempo = row["tempo_medio"]
        tempo_int = int(round(tempo)) if tempo is not None else None
        out.append(
            {
                "especialista_id": eid,
                "especialista": label,
                "total": int(row["total"] or 0),
                "pendentes": int(row["pendentes"] or 0),
                "tempo_medio_segundos": tempo_int,
                "tempo_medio_label": formatar_duracao(tempo_int),
            }
        )
    return out


def montar_dashboard(user, params) -> dict[str, Any]:
    """Monta o payload JSON do dashboard a partir de QueryDict / dict."""
    get = params
    hoje = timezone.localdate()
    de = _parse_date(get.get("de") if hasattr(get, "get") else None)
    ate = _parse_date(get.get("ate") if hasattr(get, "get") else None)
    if de and ate and de > ate:
        de, ate = ate, de
    if not de and not ate:
        de, ate = _periodo_padrao(hoje)

    parceiro_id = _parse_int(get.get("parceiro") if hasattr(get, "get") else None)
    especialista_id = _parse_int(get.get("especialista") if hasattr(get, "get") else None)
    status = (get.get("status") or "").strip() or None
    if status and status not in StatusTicket.values:
        status = None

    # restringe parceiro ao escopo visível
    if parceiro_id and not parceiros_visiveis(user).filter(pk=parceiro_id).exists():
        parceiro_id = None

    qs = _qs_filtrado(
        user,
        de=de,
        ate=ate,
        parceiro_id=parceiro_id,
        especialista_id=especialista_id,
        status=status,
    )

    granularidade, evolucao = _evolucao(qs, de=de, ate=ate)
    gerado = timezone.localtime()

    return {
        "meta": {
            "de": de.isoformat() if de else None,
            "ate": ate.isoformat() if ate else None,
            "granularidade": granularidade,
            "gerado_em": gerado.isoformat(),
            "filtros": {
                "parceiro": parceiro_id,
                "especialista": especialista_id if (eh_admin(user) or eh_gerencia(user)) else None,
                "status": status,
            },
        },
        "opcoes": _opcoes(user),
        "kpis": _kpis(qs),
        "por_status": _por_status(qs),
        "top_parceiros": _top_parceiros(qs),
        "evolucao": evolucao,
        "tipo_prioridade": _tipo_prioridade(qs),
        "equipe": _equipe(qs),
    }
