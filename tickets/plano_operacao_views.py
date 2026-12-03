# -*- coding: utf-8 -*-
"""Portal parceiro + painel equipe do Plano de Operação."""
from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from tickets.acesso import tem_acesso_interno
from tickets.models import CampanhaFormulario, PlanoOperacaoResposta
from tickets.plano_operacao_service import (
    aplicar_campos_parceiro,
    campanha_ativa,
    chave_data,
    contagens_status,
    exportar_excel,
    pode_gerir_campanha,
    qs_respostas_visiveis,
    status_apos_envio,
    validar_envio,
)
from tickets.views import _exigir_contato_portal


def _linhas_grade(campanha: CampanhaFormulario, plano: PlanoOperacaoResposta | None) -> list[dict]:
    escala = (plano.escala_diaria if plano else None) or {}
    metas = (plano.metas_vb_du if plano else None) or {}
    linhas = []
    for dia in campanha.datas_operacao():
        k = chave_data(dia)
        linhas.append(
            {
                "chave": k,
                "label": dia.strftime("%d/%m/%Y (%a)"),
                "escala": escala.get(k, ""),
                "meta": metas.get(k, ""),
            }
        )
    return linhas


@login_required
def plano_operacao_parceiro(request: HttpRequest) -> HttpResponse:
    parceiro, contato, redirecionar = _exigir_contato_portal(request, next_destino="plano")
    if redirecionar:
        return redirecionar

    campanha = campanha_ativa()
    if not campanha:
        messages.warning(request, "Nenhuma campanha de plano de operação está ativa no momento.")
        return redirect("portal_parceiro")

    plano, _ = PlanoOperacaoResposta.objects.get_or_create(
        campanha=campanha,
        parceiro=parceiro,
        defaults={
            "contato": contato,
            "preenchido_por": request.user,
            "status": PlanoOperacaoResposta.Status.RASCUNHO,
        },
    )

    if request.method == "POST":
        if not plano.pode_editar_parceiro:
            messages.error(request, "Este plano já foi aprovado e não pode ser alterado.")
            return redirect("plano_operacao_parceiro")

        acao = (request.POST.get("acao") or "rascunho").strip()
        aplicar_campos_parceiro(plano, request.POST, campanha)
        plano.contato = contato
        plano.preenchido_por = request.user

        if acao == "enviar":
            erros = validar_envio(plano, campanha)
            if erros:
                for e in erros:
                    messages.error(request, e)
            else:
                plano.status = status_apos_envio(plano)
                plano.enviado_em = timezone.now()
                plano.save()
                messages.success(request, "Plano enviado para análise do especialista.")
                return redirect("plano_operacao_parceiro")
        else:
            if plano.status == PlanoOperacaoResposta.Status.APROVADO:
                messages.error(request, "Plano aprovado.")
                return redirect("plano_operacao_parceiro")
            if plano.status not in {
                PlanoOperacaoResposta.Status.ENVIADO,
                PlanoOperacaoResposta.Status.AJUSTAR,
                PlanoOperacaoResposta.Status.REENVIADO,
            }:
                plano.status = PlanoOperacaoResposta.Status.RASCUNHO
            plano.save()
            messages.success(request, "Rascunho salvo.")
            return redirect("plano_operacao_parceiro")

        plano.save()

    return render(
        request,
        "tickets/plano_operacao/parceiro_form.html",
        {
            "campanha": campanha,
            "plano": plano,
            "parceiro": parceiro,
            "contato": contato,
            "linhas": _linhas_grade(campanha, plano),
            "somente_leitura": not plano.pode_editar_parceiro,
        },
    )


@login_required
def plano_operacao_preview(request: HttpRequest) -> HttpResponse:
    """Prévia do formulário que o parceiro preenche (somente leitura)."""
    if not tem_acesso_interno(request.user):
        raise Http404()
    campanha = campanha_ativa() or CampanhaFormulario.objects.order_by("-data_inicio").first()
    if not campanha:
        messages.warning(request, "Nenhuma campanha cadastrada.")
        return redirect("plano_operacao_equipe")
    plano = PlanoOperacaoResposta(
        campanha=campanha,
        status=PlanoOperacaoResposta.Status.RASCUNHO,
    )
    return render(
        request,
        "tickets/plano_operacao/parceiro_form.html",
        {
            "campanha": campanha,
            "plano": plano,
            "parceiro": None,
            "contato": None,
            "linhas": _linhas_grade(campanha, None),
            "somente_leitura": True,
            "modo_preview": True,
        },
    )


@login_required
def plano_operacao_equipe(request: HttpRequest) -> HttpResponse:
    if not tem_acesso_interno(request.user):
        raise Http404()

    campanha = campanha_ativa() or CampanhaFormulario.objects.order_by("-data_inicio").first()
    if not campanha:
        return render(
            request,
            "tickets/plano_operacao/equipe_lista.html",
            {"campanha": None, "respostas": [], "contagens": {}, "status_filtro": ""},
        )

    status_filtro = (request.GET.get("status") or "").strip()
    q = (request.GET.get("q") or "").strip()
    qs = qs_respostas_visiveis(request.user, campanha)
    contagens = contagens_status(qs)
    if status_filtro in PlanoOperacaoResposta.Status.values:
        qs = qs.filter(status=status_filtro)
    if q:
        qs = qs.filter(
            Q(parceiro__nome__icontains=q) | Q(parceiro__codigo_pdv__icontains=q)
        )

    status_cards = [
        {"code": code, "label": label, "n": contagens.get(code, 0)}
        for code, label in PlanoOperacaoResposta.Status.choices
    ]
    return render(
        request,
        "tickets/plano_operacao/equipe_lista.html",
        {
            "campanha": campanha,
            "respostas": qs[:500],
            "contagens": contagens,
            "status_cards": status_cards,
            "status_filtro": status_filtro,
            "q": q,
            "pode_toggle": pode_gerir_campanha(request.user),
        },
    )


@login_required
def plano_operacao_detalhe(request: HttpRequest, pk: int) -> HttpResponse:
    if not tem_acesso_interno(request.user):
        raise Http404()
    plano = get_object_or_404(
        qs_respostas_visiveis(request.user),
        pk=pk,
    )
    return render(
        request,
        "tickets/plano_operacao/equipe_detalhe.html",
        {
            "plano": plano,
            "campanha": plano.campanha,
            "linhas": _linhas_grade(plano.campanha, plano),
            "pode_revisar": plano.status
            in {
                PlanoOperacaoResposta.Status.ENVIADO,
                PlanoOperacaoResposta.Status.REENVIADO,
                PlanoOperacaoResposta.Status.AJUSTAR,
            },
        },
    )


@login_required
@require_POST
def plano_operacao_revisar(request: HttpRequest, pk: int) -> HttpResponse:
    if not tem_acesso_interno(request.user):
        raise Http404()
    plano = get_object_or_404(qs_respostas_visiveis(request.user), pk=pk)
    acao = (request.POST.get("acao") or "").strip()
    parecer = (request.POST.get("parecer_especialista") or "").strip()

    if plano.status == PlanoOperacaoResposta.Status.APROVADO:
        messages.error(request, "Plano já aprovado.")
        return redirect("plano_operacao_detalhe", pk=pk)

    if acao == "aprovar":
        plano.status = PlanoOperacaoResposta.Status.APROVADO
        if parecer:
            plano.parecer_especialista = parecer
        plano.revisado_por = request.user
        plano.revisado_em = timezone.now()
        plano.save(
            update_fields=[
                "status",
                "parecer_especialista",
                "revisado_por",
                "revisado_em",
                "atualizado_em",
            ]
        )
        messages.success(request, f"Plano de {plano.parceiro.nome} aprovado.")
    elif acao == "ajustar":
        if not parecer:
            messages.error(request, "Informe o parecer com os pontos a ajustar.")
            return redirect("plano_operacao_detalhe", pk=pk)
        plano.status = PlanoOperacaoResposta.Status.AJUSTAR
        plano.parecer_especialista = parecer
        plano.revisado_por = request.user
        plano.revisado_em = timezone.now()
        plano.save(
            update_fields=[
                "status",
                "parecer_especialista",
                "revisado_por",
                "revisado_em",
                "atualizado_em",
            ]
        )
        messages.success(request, f"Solicitado ajuste ao plano de {plano.parceiro.nome}.")
    else:
        messages.error(request, "Ação inválida.")
    return redirect("plano_operacao_detalhe", pk=pk)


@login_required
@require_POST
def plano_operacao_toggle_ativo(request: HttpRequest) -> HttpResponse:
    if not pode_gerir_campanha(request.user):
        raise Http404()
    campanha_id = request.POST.get("campanha_id")
    campanha = get_object_or_404(CampanhaFormulario, pk=campanha_id)
    campanha.ativo = not campanha.ativo
    campanha.save(update_fields=["ativo", "atualizado_em"])
    estado = "ativada" if campanha.ativo else "desativada"
    messages.success(request, f"Campanha {estado}.")
    return redirect("plano_operacao_equipe")


@login_required
def plano_operacao_export(request: HttpRequest) -> HttpResponse:
    if not tem_acesso_interno(request.user):
        raise Http404()
    campanha = campanha_ativa() or CampanhaFormulario.objects.order_by("-data_inicio").first()
    if not campanha:
        raise Http404()
    respostas = list(qs_respostas_visiveis(request.user, campanha))
    return exportar_excel(respostas, campanha)
