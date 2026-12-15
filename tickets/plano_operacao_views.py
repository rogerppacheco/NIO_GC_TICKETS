# -*- coding: utf-8 -*-
"""Portal parceiro + painel equipe do Plano de Operação (v1 dezembro)."""
from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from tickets.acesso import (
    escopo_gestao,
    parceiros_gestao_ambos,
    tem_acesso_interno,
)
from tickets.models import CampanhaFormulario, ContatoParceiro, PlanoOperacaoResposta
from tickets.plano_operacao_service import (
    CHECKPOINT_COLS,
    CHECKPOINT_LINHAS,
    REFORCO_ITENS,
    SITUACAO_COMPLETO,
    SITUACAO_PARCIAL,
    SITUACAO_ZERADO,
    agregar_grupo_painel,
    aplicar_campos_equipe,
    aplicar_campos_parceiro,
    avaliar_preenchimento,
    campanha_ativa,
    chave_data,
    contagens_status,
    enviar_whatsapp_empresario_plano,
    exportar_excel,
    mensagem_plano_whatsapp,
    montar_comparativo_diario,
    montar_painel_acompanhamento,
    normalizar_acoes,
    pode_gerir_campanha,
    qs_respostas_visiveis,
    status_apos_envio,
    status_cards_visiveis,
    validar_envio,
)
from tickets.views import _exigir_contato_portal


def _linhas_grade(dias, plano: PlanoOperacaoResposta | None, comparativo: dict | None = None) -> list[dict]:
    escala = (plano.escala_diaria if plano else None) or {}
    metas = (plano.metas_vb_du if plano else None) or {}
    por_dia = (comparativo or {}).get("por_dia") or {}
    linhas = []
    for dia in dias:
        k = chave_data(dia)
        extra = por_dia.get(k) or {}
        linhas.append(
            {
                "chave": k,
                "label": dia.strftime("%d/%m/%Y (%a)"),
                "dia": dia.day,
                "escala": escala.get(k, ""),
                "meta": metas.get(k, ""),
                "compromisso": extra.get("compromisso", metas.get(k, "")),
                "plano_nio": extra.get("plano_nio"),
                "real_osab": extra.get("real_osab"),
                "gap_plano": extra.get("gap_plano"),
                "gap_compromisso": extra.get("gap_compromisso"),
                "gap_promessa": extra.get("gap_promessa"),
            }
        )
    return linhas


def _ctx_formulario(campanha, plano, *, parceiro=None, contato=None, modo_preview=False):
    return {
        "campanha": campanha,
        "plano": plano,
        "parceiro": parceiro,
        "contato": contato,
        "linhas_01_20": _linhas_grade(campanha.datas_01_20(), plano),
        "linhas_21_31": _linhas_grade(campanha.datas_21_31(), plano),
        "acoes_01_20": normalizar_acoes(getattr(plano, "acoes_01_20", None), minimo=2),
        "acoes_21_31": normalizar_acoes(getattr(plano, "acoes_21_31", None), minimo=2),
        "somente_leitura": modo_preview or (plano and not plano.pode_editar_parceiro),
        "modo_preview": modo_preview,
    }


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
            messages.error(request, "Este plano não pode ser alterado no momento.")
            return redirect("plano_operacao_parceiro")

        acao = (request.POST.get("acao") or "rascunho").strip()
        autosave = (
            request.headers.get("X-Plano-Autosave") == "1"
            or (request.POST.get("autosave") or "") == "1"
        )
        aplicar_campos_parceiro(plano, request.POST, campanha)
        plano.contato = contato
        plano.preenchido_por = request.user

        if autosave:
            if plano.status not in {
                PlanoOperacaoResposta.Status.ENVIADO,
                PlanoOperacaoResposta.Status.AJUSTAR,
                PlanoOperacaoResposta.Status.REENVIADO,
            }:
                plano.status = PlanoOperacaoResposta.Status.RASCUNHO
            plano.save()
            return JsonResponse({"ok": True, "status": plano.status})

        if acao == "enviar":
            erros = validar_envio(plano, campanha)
            if erros:
                for e in erros:
                    messages.error(request, e)
            else:
                plano.status = status_apos_envio(plano)
                plano.enviado_em = timezone.now()
                plano.save()
                messages.success(
                    request,
                    "Plano enviado. O especialista fará devolutivas para aprimoramento.",
                )
                return redirect("plano_operacao_parceiro")
        else:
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
        _ctx_formulario(campanha, plano, parceiro=parceiro, contato=contato),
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
        acoes_01_20=[],
        acoes_21_31=[],
    )
    return render(
        request,
        "tickets/plano_operacao/parceiro_form.html",
        _ctx_formulario(campanha, plano, modo_preview=True),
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
        for code, label in status_cards_visiveis()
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
def plano_operacao_painel(request: HttpRequest) -> HttpResponse:
    """Acompanhamento de preenchimento: totais, especialista e gerência."""
    if not tem_acesso_interno(request.user):
        raise Http404()

    campanha = campanha_ativa() or CampanhaFormulario.objects.order_by("-data_inicio").first()
    if not campanha:
        return render(
            request,
            "tickets/plano_operacao/painel.html",
            {"campanha": None, "painel": None},
        )

    situacao = (request.GET.get("situacao") or "").strip().lower()
    if situacao not in {SITUACAO_ZERADO, SITUACAO_PARCIAL, SITUACAO_COMPLETO}:
        situacao = ""
    q = (request.GET.get("q") or "").strip()
    agrupar = (request.GET.get("agrupar") or "especialista").strip().lower()
    if agrupar not in {"especialista", "gerencia"}:
        agrupar = "especialista"
    escopo = escopo_gestao(request)

    painel = montar_painel_acompanhamento(request.user, campanha, escopo=escopo)
    linhas = painel["linhas"]
    if situacao:
        linhas = [r for r in linhas if r["situacao"] == situacao]
    if q:
        ql = q.casefold()
        linhas = [
            r
            for r in linhas
            if ql in r["pdv"].casefold()
            or ql in r["nome"].casefold()
            or ql in r["especialista"].casefold()
            or ql in (r["gerencia"] or "").casefold()
        ]
    if agrupar == "gerencia":
        grupos = agregar_grupo_painel(linhas, "gerencia", "Sem gerência")
    else:
        grupos = agregar_grupo_painel(linhas, "especialista", "Sem especialista")
    painel = {
        **painel,
        "linhas": linhas,
        "grupos": grupos,
    }
    portal_abs = request.build_absolute_uri(
        reverse("plano_operacao_parceiro")
    )
    for row in painel["linhas"]:
        msg = mensagem_plano_whatsapp(row, portal_url=portal_abs)
        row["msg_titulo"] = msg["titulo"]
        row["msg_texto"] = msg["texto"]
    for g in painel["grupos"]:
        for row in g["linhas"]:
            msg = mensagem_plano_whatsapp(row, portal_url=portal_abs)
            row["msg_titulo"] = msg["titulo"]
            row["msg_texto"] = msg["texto"]

    return render(
        request,
        "tickets/plano_operacao/painel.html",
        {
            "campanha": campanha,
            "painel": painel,
            "situacao": situacao,
            "q": q,
            "agrupar": agrupar,
            "escopo": escopo,
        },
    )


@login_required
@require_POST
def plano_operacao_whatsapp(request: HttpRequest) -> HttpResponse:
    """Envia mensagem de agradecimento ou cobrança ao empresário do PDV."""
    if not tem_acesso_interno(request.user):
        raise Http404()

    campanha = campanha_ativa() or CampanhaFormulario.objects.order_by("-data_inicio").first()
    if not campanha:
        messages.error(request, "Nenhuma campanha ativa.")
        return redirect("plano_operacao_painel")

    try:
        parceiro_id = int(request.POST.get("parceiro_id") or 0)
        contato_id = int(request.POST.get("contato_id") or 0)
    except (TypeError, ValueError):
        messages.error(request, "Dados inválidos para envio.")
        return redirect("plano_operacao_painel")

    parceiro = parceiros_gestao_ambos(request.user).filter(pk=parceiro_id).first()
    if not parceiro:
        messages.error(request, "PDV não encontrado na gerência selecionada.")
        return redirect("plano_operacao_painel")

    contato = ContatoParceiro.objects.filter(
        pk=contato_id, parceiro=parceiro, ativo=True
    ).first()
    if not contato:
        messages.error(request, "Empresário não encontrado neste PDV.")
        return redirect("plano_operacao_painel")

    plano = PlanoOperacaoResposta.objects.filter(
        campanha=campanha, parceiro=parceiro
    ).first()
    avaliacao = avaliar_preenchimento(plano, campanha)
    msg = mensagem_plano_whatsapp(
        {
            "pdv": parceiro.codigo_pdv,
            "nome": parceiro.nome,
            "pct": avaliacao["pct"],
            "situacao": avaliacao["situacao"],
        },
        portal_url=request.build_absolute_uri(reverse("plano_operacao_parceiro")),
    )
    texto = (request.POST.get("mensagem") or "").strip() or msg["texto"]
    ok, detalhe = enviar_whatsapp_empresario_plano(
        request.user,
        parceiro=parceiro,
        contato=contato,
        texto=texto,
    )
    if ok:
        messages.success(request, detalhe)
    else:
        messages.error(request, detalhe)

    qs = []
    escopo = (request.POST.get("escopo") or "").strip().lower()
    if escopo in {"meus", "outros", "todos"}:
        qs.append(f"escopo={escopo}")
    if request.POST.get("situacao"):
        qs.append(f"situacao={request.POST.get('situacao')}")
    if request.POST.get("agrupar"):
        qs.append(f"agrupar={request.POST.get('agrupar')}")
    if request.POST.get("q"):
        from urllib.parse import quote

        qs.append(f"q={quote(request.POST.get('q'))}")
    destino = reverse("plano_operacao_painel")
    if qs:
        destino = f"{destino}?{'&'.join(qs)}"
    return redirect(destino)


def _ctx_detalhe(plano: PlanoOperacaoResposta, pode_revisar: bool) -> dict:
    checkpoint = plano.checkpoint or {}
    reforco = plano.reforco_18_12 or {}
    comparativo = montar_comparativo_diario(plano, plano.campanha)
    checkpoint_rows = []
    for chave, label in CHECKPOINT_LINHAS:
        bloco = checkpoint.get(chave) if isinstance(checkpoint.get(chave), dict) else {}
        checkpoint_rows.append(
            {
                "chave": chave,
                "label": label,
                "valores": {col: (bloco or {}).get(col, "") for col in CHECKPOINT_COLS},
            }
        )
    reforco_itens = [
        {"chave": chave, "label": label, "valor": reforco.get(chave, "")}
        for chave, label in REFORCO_ITENS
    ]
    return {
        "plano": plano,
        "campanha": plano.campanha,
        "linhas_01_20": _linhas_grade(plano.campanha.datas_01_20(), plano, comparativo),
        "linhas_21_31": _linhas_grade(plano.campanha.datas_21_31(), plano, comparativo),
        "comparativo": comparativo,
        "acoes_01_20": normalizar_acoes(plano.acoes_01_20, minimo=0),
        "acoes_21_31": normalizar_acoes(plano.acoes_21_31, minimo=0),
        "checkpoint_rows": checkpoint_rows,
        "checkpoint_cols": CHECKPOINT_COLS,
        "reforco_itens": reforco_itens,
        "pode_revisar": pode_revisar,
    }


@login_required
def plano_operacao_detalhe(request: HttpRequest, pk: int) -> HttpResponse:
    if not tem_acesso_interno(request.user):
        raise Http404()
    plano = get_object_or_404(
        qs_respostas_visiveis(request.user),
        pk=pk,
    )
    pode_revisar = plano.status in {
        PlanoOperacaoResposta.Status.ENVIADO,
        PlanoOperacaoResposta.Status.REENVIADO,
        PlanoOperacaoResposta.Status.AJUSTAR,
        PlanoOperacaoResposta.Status.RASCUNHO,
        PlanoOperacaoResposta.Status.APROVADO,
    }
    return render(
        request,
        "tickets/plano_operacao/equipe_detalhe.html",
        _ctx_detalhe(plano, pode_revisar),
    )


@login_required
@require_POST
def plano_operacao_revisar(request: HttpRequest, pk: int) -> HttpResponse:
    if not tem_acesso_interno(request.user):
        raise Http404()
    plano = get_object_or_404(qs_respostas_visiveis(request.user), pk=pk)
    acao = (request.POST.get("acao") or "").strip()

    aplicar_campos_equipe(plano, request.POST)
    plano.revisado_por = request.user
    plano.revisado_em = timezone.now()

    if acao == "devolutiva":
        if not (plano.parecer_especialista or "").strip():
            messages.error(request, "Informe a devolutiva para o parceiro.")
            return redirect("plano_operacao_detalhe", pk=pk)
        # Mantém status atual se já enviado/reenviado; não trava edição.
        if plano.status == PlanoOperacaoResposta.Status.RASCUNHO:
            plano.status = PlanoOperacaoResposta.Status.ENVIADO
        elif plano.status == PlanoOperacaoResposta.Status.APROVADO:
            plano.status = PlanoOperacaoResposta.Status.REENVIADO
        plano.save()
        messages.success(request, f"Devolutiva registrada para {plano.parceiro.nome}.")
    elif acao == "ajustar":
        if not (plano.parecer_especialista or "").strip():
            messages.error(request, "Informe o parecer com os pontos a aprimorar.")
            return redirect("plano_operacao_detalhe", pk=pk)
        plano.status = PlanoOperacaoResposta.Status.AJUSTAR
        plano.save()
        messages.success(
            request, f"Solicitado aprimoramento ao plano de {plano.parceiro.nome}."
        )
    elif acao == "salvar_checkpoint":
        plano.save()
        messages.success(request, "Checkpoint e reforço 18/12 salvos.")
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
