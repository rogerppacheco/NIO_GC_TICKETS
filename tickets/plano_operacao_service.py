# -*- coding: utf-8 -*-
"""Helpers do formulário Plano de Operação (campanha fixa 21–31/dez)."""
from __future__ import annotations

from datetime import date
from io import BytesIO
from typing import Any

from django.db.models import Count, QuerySet
from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook

from tickets.acesso import eh_gerencia, eh_gestor, parceiros_visiveis, tem_acesso_interno
from tickets.models import CampanhaFormulario, PlanoOperacaoResposta

SLUG_DEZ_2026 = "operacao-21-31-dez-2026"


def campanha_ativa() -> CampanhaFormulario | None:
    return CampanhaFormulario.objects.filter(ativo=True).order_by("-data_inicio").first()


def campanha_por_slug(slug: str = SLUG_DEZ_2026) -> CampanhaFormulario | None:
    return CampanhaFormulario.objects.filter(slug=slug).first()


def pode_gerir_campanha(user) -> bool:
    return eh_gestor(user) or eh_gerencia(user)


def qs_respostas_visiveis(user, campanha: CampanhaFormulario | None = None) -> QuerySet:
    qs = PlanoOperacaoResposta.objects.select_related(
        "parceiro",
        "parceiro__especialista",
        "contato",
        "preenchido_por",
        "revisado_por",
        "campanha",
    )
    if campanha is not None:
        qs = qs.filter(campanha=campanha)
    if not tem_acesso_interno(user):
        return qs.none()
    if eh_gestor(user) or eh_gerencia(user):
        return qs
    ids = list(parceiros_visiveis(user).values_list("pk", flat=True))
    return qs.filter(parceiro_id__in=ids)


def contagens_status(qs: QuerySet) -> dict[str, int]:
    base = {c.value: 0 for c in PlanoOperacaoResposta.Status}
    for row in qs.order_by().values("status").annotate(n=Count("pk")):
        base[row["status"]] = row["n"]
    return base


def chave_data(d: date) -> str:
    return d.isoformat()


def _int_ou_zero(valor: Any) -> int:
    if valor is None or valor == "":
        return 0
    try:
        return max(0, int(valor))
    except (TypeError, ValueError):
        return 0


def extrair_grade_post(post, campanha: CampanhaFormulario) -> tuple[dict, dict]:
    escala: dict[str, int] = {}
    metas: dict[str, int] = {}
    for dia in campanha.datas_operacao():
        k = chave_data(dia)
        escala[k] = _int_ou_zero(post.get(f"escala_{k}"))
        metas[k] = _int_ou_zero(post.get(f"meta_{k}"))
    return escala, metas


def aplicar_campos_parceiro(plano: PlanoOperacaoResposta, post, campanha: CampanhaFormulario) -> None:
    escala, metas = extrair_grade_post(post, campanha)
    plano.escala_diaria = escala
    plano.metas_vb_du = metas
    plano.acoes_presenca = (post.get("acoes_presenca") or "").strip()
    plano.acoes_produtividade = (post.get("acoes_produtividade") or "").strip()
    plano.responsavel_nome = (post.get("responsavel_nome") or "").strip()[:120]
    plano.responsavel_funcao = (post.get("responsavel_funcao") or "").strip()[:120]
    plano.responsavel_contato = (post.get("responsavel_contato") or "").strip()[:40]
    plano.responsavel_substituto = (post.get("responsavel_substituto") or "").strip()[:180]


def validar_envio(plano: PlanoOperacaoResposta, campanha: CampanhaFormulario) -> list[str]:
    erros: list[str] = []
    if not any(int(v or 0) > 0 for v in (plano.escala_diaria or {}).values()):
        erros.append("Informe quantos vendedores estarão ativos em pelo menos um dia.")
    if not any(int(v or 0) > 0 for v in (plano.metas_vb_du or {}).values()):
        erros.append("Informe a meta de VB DU em pelo menos um dia.")
    if not (plano.acoes_presenca or "").strip():
        erros.append("Descreva as ações de presença.")
    if not (plano.acoes_produtividade or "").strip():
        erros.append("Descreva as ações de produtividade.")
    if not (plano.responsavel_nome or "").strip():
        erros.append("Informe o responsável pela execução.")
    if not (plano.responsavel_contato or "").strip():
        erros.append("Informe o contato do responsável.")
    # Garante chaves de todas as datas
    for dia in campanha.datas_operacao():
        k = chave_data(dia)
        plano.escala_diaria.setdefault(k, 0)
        plano.metas_vb_du.setdefault(k, 0)
    return erros


def status_apos_envio(plano: PlanoOperacaoResposta) -> str:
    if plano.status in {
        PlanoOperacaoResposta.Status.AJUSTAR,
        PlanoOperacaoResposta.Status.ENVIADO,
        PlanoOperacaoResposta.Status.REENVIADO,
    }:
        return PlanoOperacaoResposta.Status.REENVIADO
    return PlanoOperacaoResposta.Status.ENVIADO


def exportar_excel(respostas: list[PlanoOperacaoResposta], campanha: CampanhaFormulario) -> HttpResponse:
    wb = Workbook()
    ws = wb.active
    ws.title = "Planos"
    datas = campanha.datas_operacao()
    headers = [
        "PDV",
        "Parceiro",
        "Status",
        "Responsável",
        "Função",
        "Contato",
        "Substituto",
        "Ações presença",
        "Ações produtividade",
        "Parecer especialista",
        "Enviado em",
        "Revisado em",
    ]
    for d in datas:
        headers.append(f"Vend {d.strftime('%d/%m')}")
    for d in datas:
        headers.append(f"Meta VB {d.strftime('%d/%m')}")
    ws.append(headers)

    for r in respostas:
        row = [
            r.parceiro.codigo_pdv,
            r.parceiro.nome,
            r.get_status_display(),
            r.responsavel_nome,
            r.responsavel_funcao,
            r.responsavel_contato,
            r.responsavel_substituto,
            r.acoes_presenca,
            r.acoes_produtividade,
            r.parecer_especialista,
            timezone.localtime(r.enviado_em).strftime("%d/%m/%Y %H:%M") if r.enviado_em else "",
            timezone.localtime(r.revisado_em).strftime("%d/%m/%Y %H:%M") if r.revisado_em else "",
        ]
        for d in datas:
            row.append((r.escala_diaria or {}).get(chave_data(d), 0))
        for d in datas:
            row.append((r.metas_vb_du or {}).get(chave_data(d), 0))
        ws.append(row)

    buf = BytesIO()
    wb.save(buf)
    nome = f"plano_operacao_{campanha.slug}_{timezone.localtime().strftime('%Y%m%d_%H%M')}.xlsx"
    resp = HttpResponse(
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resp["Content-Disposition"] = f'attachment; filename="{nome}"'
    return resp
