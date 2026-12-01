"""Portal Projeto BKO — equipe (ranking) e PDV (scorecard próprio)."""
from __future__ import annotations

import csv
import io

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from gestao.excel import ler_planilha, resolver_coluna

from .acesso import (
    eh_admin,
    eh_especialista,
    eh_gerencia,
    parceiro_de,
    parceiros_visiveis,
    tem_acesso_interno,
)
from .bko_forms import (
    BkoAbrirCompetenciaForm,
    BkoAvaliacaoManualForm,
    BkoCompetenciaForm,
    BkoMatchImportForm,
)
from .bko_service import (
    PESOS,
    SITUACAO_ENTRAR,
    SITUACAO_LABELS,
    SITUACAO_PARTICIPA,
    SITUACAO_SAIR,
    anomes_atual,
    fechar_competencia,
    garantir_competencia,
    importar_match_serasa,
    label_anomes,
    medias_carteira,
    reabrir_competencia,
    recalcular_todas,
    sincronizar_avaliacoes,
    enviar_whatsapp_bko,
    montar_mensagem_ranking_carteira,
    montar_mensagem_whatsapp_bko,
    situacao_bko,
    situacao_bko_label,
)
from .models import BkoAvaliacaoParceiro, BkoCompetencia, Parceiro

_FILTROS_SITUACAO = {
    SITUACAO_PARTICIPA,
    SITUACAO_ENTRAR,
    SITUACAO_SAIR,
    "todos",
}


def _pode_escopo_ampla_bko(user) -> bool:
    """Só admin/gerência podem abrir visão além da própria carteira."""
    return eh_admin(user) or eh_gerencia(user)


def _escopo_bko(request: HttpRequest, user) -> str:
    """Default sempre 'meus'. 'ampla' só para admin/gerência."""
    bruto = (request.GET.get("escopo") or request.POST.get("escopo") or "meus").strip().lower()
    if bruto == "ampla" and _pode_escopo_ampla_bko(user):
        return "ampla"
    return "meus"


def _parceiros_bko_visiveis(user, *, escopo: str = "meus"):
    """Escopo do ranking BKO. Default: PDVs em que o usuário é o especialista."""
    qs = parceiros_visiveis(user).filter(ativo=True)
    if escopo == "ampla" and _pode_escopo_ampla_bko(user):
        return qs
    return qs.filter(especialista=user)


def _equipe_bko(user) -> bool:
    return tem_acesso_interno(user) and (
        eh_especialista(user) or eh_admin(user) or eh_gerencia(user)
    )


def _parceiro_portal(request: HttpRequest) -> Parceiro | None:
    return parceiro_de(request.user)


@login_required
def bko_portal(request: HttpRequest) -> HttpResponse:
    if _equipe_bko(request.user):
        return bko_equipe(request)
    pdv = _parceiro_portal(request)
    if pdv:
        return bko_pdv(request, pdv)
    raise Http404("Projeto BKO disponível para equipe NIO ou PDV logado.")


@login_required
def bko_equipe(request: HttpRequest) -> HttpResponse:
    if not _equipe_bko(request.user):
        raise Http404("Página não encontrada.")

    anomes_q = request.GET.get("anomes")
    if anomes_q and str(anomes_q).isdigit():
        competencia = garantir_competencia(int(anomes_q))
    else:
        competencia = (
            BkoCompetencia.objects.order_by("-anomes").first()
            or garantir_competencia(anomes_atual())
        )

    if request.method == "POST":
        action = request.POST.get("action") or ""
        if competencia.status == BkoCompetencia.Status.FECHADA and action not in {
            "reabrir",
            "abrir_competencia",
            "enviar_whatsapp",
            "enviar_ranking_grupo",
        }:
            messages.error(request, "Competência fechada. Reabra para editar.")
            return redirect(f"{request.path}?anomes={competencia.anomes}")

        if action == "abrir_competencia":
            form_abrir = BkoAbrirCompetenciaForm(request.POST)
            if form_abrir.is_valid():
                competencia = garantir_competencia(form_abrir.cleaned_data["anomes"])
                sync = sincronizar_avaliacoes(competencia)
                messages.success(
                    request,
                    f"Competência {label_anomes(competencia.anomes)} pronta "
                    f"({sync['criados']} novos, {sync['atualizados']} atualizados).",
                )
                return redirect(f"{request.path}?anomes={competencia.anomes}")
            messages.error(request, "Informe a competência no formato AAAAMM.")
        elif action == "salvar_canal":
            form = BkoCompetenciaForm(request.POST, instance=competencia)
            if form.is_valid():
                form.save()
                recalcular_todas(competencia)
                messages.success(request, "Canal Local salvo e pontos recalculados.")
            else:
                messages.error(request, "Revise os valores do Canal Local.")
        elif action == "sincronizar":
            sync = sincronizar_avaliacoes(competencia, forcar_auto=False)
            canal = sync.get("canal") or {}
            partes = [
                f"{sync['criados']} novos",
                f"{sync['atualizados']} atualizados",
            ]
            for rotulo, key in (("SPD", "spd_detalhe"), ("FPD", "fpd_detalhe")):
                det = canal.get(key) or {}
                if det.get("pct") is not None:
                    partes.append(
                        f"{rotulo} {det['pct']:.2f}% "
                        f"({det['abertas']}/{det['total']} · safra {det['safra']})"
                    )
                elif canal.get(f"canal_{rotulo.lower()}") is not None:
                    partes.append(
                        f"{rotulo} Canal {canal[f'canal_{rotulo.lower()}']:.2f}%"
                    )
            if canal.get("canal_aproveitamento") is not None:
                partes.append(f"Aprov. Canal {canal['canal_aproveitamento']:.2f}%")
            messages.success(request, "Sincronizado: " + ", ".join(partes) + ".")
        elif action == "fechar":
            fechar_competencia(competencia, request.user)
            messages.success(request, "Competência fechada.")
        elif action == "reabrir":
            if not eh_admin(request.user):
                messages.error(request, "Só gestor pode reabrir competência.")
            else:
                reabrir_competencia(competencia)
                messages.success(request, "Competência reaberta.")
        elif action == "alterar_participacao":
            situacao_redir = request.POST.get("situacao") or SITUACAO_PARTICIPA
            if situacao_redir not in _FILTROS_SITUACAO:
                situacao_redir = SITUACAO_PARTICIPA
            escopo_redir = _escopo_bko(request, request.user)
            pdv_id = request.POST.get("parceiro_id")
            incluir = (request.POST.get("incluir") or "").strip() in {"1", "true", "on"}
            visiveis_ids = set(
                _parceiros_bko_visiveis(
                    request.user, escopo=escopo_redir
                ).values_list("pk", flat=True)
            )
            try:
                pdv_pk = int(pdv_id)
            except (TypeError, ValueError):
                pdv_pk = None
            if pdv_pk is None or pdv_pk not in visiveis_ids:
                messages.error(request, "PDV inválido para alterar participação.")
            else:
                atualizados = Parceiro.objects.filter(pk=pdv_pk).update(bko_ativo=incluir)
                if atualizados:
                    nome = Parceiro.objects.filter(pk=pdv_pk).values_list(
                        "nome", flat=True
                    ).first()
                    if incluir:
                        messages.success(
                            request, f"{nome} incluído na lista oficial do Projeto BKO."
                        )
                    else:
                        messages.success(
                            request, f"{nome} removido da lista oficial do Projeto BKO."
                        )
                else:
                    messages.error(request, "PDV não encontrado.")
            return redirect(
                f"{request.path}?anomes={competencia.anomes}"
                f"&situacao={situacao_redir}&escopo={escopo_redir}"
            )
        elif action == "enviar_whatsapp":
            situacao_redir = request.POST.get("situacao") or SITUACAO_PARTICIPA
            if situacao_redir not in _FILTROS_SITUACAO:
                situacao_redir = SITUACAO_PARTICIPA
            escopo_redir = _escopo_bko(request, request.user)
            visiveis_ids = set(
                _parceiros_bko_visiveis(
                    request.user, escopo=escopo_redir
                ).values_list("pk", flat=True)
            )
            try:
                av_pk = int(request.POST.get("avaliacao_id") or "")
            except (TypeError, ValueError):
                av_pk = None
            av = (
                BkoAvaliacaoParceiro.objects.select_related("parceiro", "competencia")
                .filter(pk=av_pk, competencia=competencia)
                .first()
                if av_pk
                else None
            )
            if not av or av.parceiro_id not in visiveis_ids:
                messages.error(request, "Avaliação inválida para envio WhatsApp.")
            else:
                sit = situacao_bko(bool(av.parceiro.bko_ativo), av.faixa)
                resumo = enviar_whatsapp_bko(
                    av, competencia, request.user, situacao=sit
                )
                if resumo.enviados:
                    messages.success(
                        request,
                        f"WhatsApp BKO enviado: {'; '.join(resumo.detalhes[:3])}",
                    )
                elif resumo.erros:
                    messages.error(
                        request,
                        f"Falha no WhatsApp BKO: {'; '.join(resumo.detalhes[:3])}",
                    )
                else:
                    messages.warning(
                        request,
                        f"Nada enviado: {'; '.join(resumo.detalhes[:3]) or 'sem destino.'}",
                    )
            return redirect(
                f"{request.path}?anomes={competencia.anomes}"
                f"&situacao={situacao_redir}&escopo={escopo_redir}"
            )
        elif action == "enviar_ranking_grupo":
            from gestao.messaging.envio import enviar_mensagem_livre

            situacao_redir = request.POST.get("situacao") or SITUACAO_PARTICIPA
            if situacao_redir not in _FILTROS_SITUACAO:
                situacao_redir = SITUACAO_PARTICIPA
            escopo_redir = _escopo_bko(request, request.user)
            jid = (request.POST.get("grupo_jid") or "").strip()
            visiveis_ids = set(
                _parceiros_bko_visiveis(
                    request.user, escopo=escopo_redir
                ).values_list("pk", flat=True)
            )
            ranking_avs = list(
                competencia.avaliacoes.select_related("parceiro")
                .filter(parceiro_id__in=visiveis_ids)
                .order_by("-aderencia_pct", "parceiro__nome")
            )
            titulo = "sua carteira" if escopo_redir == "meus" else "visão ampla"
            msg = montar_mensagem_ranking_carteira(
                ranking_avs, competencia, titulo_carteira=titulo
            )
            resumo = enviar_mensagem_livre(
                request.user, jid=jid, mensagem=msg
            )
            if resumo.enviados:
                messages.success(
                    request,
                    f"Ranking BKO enviado: {'; '.join(resumo.detalhes[:3])}",
                )
            elif resumo.erros:
                messages.error(
                    request,
                    f"Falha ao enviar ranking: {'; '.join(resumo.detalhes[:3])}",
                )
            else:
                messages.warning(
                    request,
                    f"Nada enviado: {'; '.join(resumo.detalhes[:3]) or 'sem destino.'}",
                )
            return redirect(
                f"{request.path}?anomes={competencia.anomes}"
                f"&situacao={situacao_redir}&escopo={escopo_redir}"
            )
        return redirect(f"{request.path}?anomes={competencia.anomes}")

    situacao_filtro = (request.GET.get("situacao") or SITUACAO_PARTICIPA).strip()
    if situacao_filtro not in _FILTROS_SITUACAO:
        situacao_filtro = SITUACAO_PARTICIPA

    escopo = _escopo_bko(request, request.user)
    so_meus = escopo == "meus"
    visiveis = set(
        _parceiros_bko_visiveis(request.user, escopo=escopo).values_list("pk", flat=True)
    )
    todas = list(
        competencia.avaliacoes.select_related("parceiro")
        .prefetch_related("parceiro__contatos")
        .filter(parceiro_id__in=visiveis)
        .order_by("-aderencia_pct", "parceiro__nome")
    )
    for av in todas:
        sit = situacao_bko(bool(av.parceiro.bko_ativo), av.faixa)
        av.situacao = sit
        av.situacao_label = situacao_bko_label(sit)
        av.mensagem_whatsapp = montar_mensagem_whatsapp_bko(
            av, competencia, situacao=sit
        )

    contadores = {
        SITUACAO_PARTICIPA: sum(1 for av in todas if av.parceiro.bko_ativo),
        SITUACAO_ENTRAR: sum(1 for av in todas if av.situacao == SITUACAO_ENTRAR),
        SITUACAO_SAIR: sum(1 for av in todas if av.situacao == SITUACAO_SAIR),
        "todos": len(todas),
    }

    if situacao_filtro == SITUACAO_PARTICIPA:
        avaliacoes = [av for av in todas if av.parceiro.bko_ativo]
    elif situacao_filtro == SITUACAO_ENTRAR:
        avaliacoes = [av for av in todas if av.situacao == SITUACAO_ENTRAR]
    elif situacao_filtro == SITUACAO_SAIR:
        avaliacoes = [av for av in todas if av.situacao == SITUACAO_SAIR]
    else:
        avaliacoes = todas

    titulo_carteira = "sua carteira" if so_meus else "visão ampla"
    mensagem_ranking = montar_mensagem_ranking_carteira(
        todas, competencia, titulo_carteira=titulo_carteira
    )
    from gestao.messaging.envio import preparar_mensagem_livre

    painel_wpp = preparar_mensagem_livre(request.user)

    competencias = BkoCompetencia.objects.order_by("-anomes")[:18]
    return render(
        request,
        "tickets/bko_equipe.html",
        {
            "competencia": competencia,
            "competencias": competencias,
            "avaliacoes": avaliacoes,
            "form_canal": BkoCompetenciaForm(instance=competencia),
            "form_abrir": BkoAbrirCompetenciaForm(initial={"anomes": anomes_atual()}),
            "form_import": BkoMatchImportForm(),
            "pesos": PESOS,
            "medias": medias_carteira(competencia, parceiro_ids=visiveis),
            "label_anomes": label_anomes(competencia.anomes),
            "situacao_filtro": situacao_filtro,
            "contadores": contadores,
            "situacao_labels": SITUACAO_LABELS,
            "so_meus": so_meus,
            "escopo": escopo,
            "pode_escopo_ampla": _pode_escopo_ampla_bko(request.user),
            "mensagem_ranking": mensagem_ranking,
            "grupos_whatsapp": painel_wpp.get("grupos") or [],
            "sessao_whatsapp": painel_wpp.get("sessao") or {},
        },
    )


@login_required
def bko_avaliacao_editar(request: HttpRequest, pk: int) -> HttpResponse:
    if not _equipe_bko(request.user):
        raise Http404("Página não encontrada.")
    av = get_object_or_404(
        BkoAvaliacaoParceiro.objects.select_related("competencia", "parceiro"),
        pk=pk,
    )
    # Edição: usa o escopo da query (meus/ampla) para não bloquear admin na visão ampla.
    escopo_edit = _escopo_bko(request, request.user)
    if av.parceiro_id not in set(
        _parceiros_bko_visiveis(request.user, escopo=escopo_edit).values_list(
            "pk", flat=True
        )
    ):
        raise Http404("Página não encontrada.")
    if av.competencia.status == BkoCompetencia.Status.FECHADA:
        messages.error(request, "Competência fechada.")
        return redirect("bko_portal")

    if request.method == "POST":
        form = BkoAvaliacaoManualForm(request.POST, instance=av)
        if form.is_valid():
            obj = form.save(commit=False)
            # Marca origem manual nos campos enviados
            for campo, origem in [
                ("match_pct", "origem_match"),
                ("churn_m3_vol_pct", "origem_churn"),
                ("spd_pct", "origem_spd"),
                ("fpd_pct", "origem_fpd"),
                ("aproveitamento_pct", "origem_aproveitamento"),
            ]:
                if campo in form.changed_data and getattr(obj, campo) is not None:
                    setattr(obj, origem, BkoAvaliacaoParceiro.Origem.MANUAL)
            from .bko_service import aplicar_pontos

            aplicar_pontos(obj, av.competencia)
            obj.ajustado_por = request.user
            obj.save()
            messages.success(request, f"Avaliação de {av.parceiro.nome} atualizada.")
            return redirect(f"{reverse('bko_portal')}?anomes={av.competencia.anomes}")
    else:
        form = BkoAvaliacaoManualForm(instance=av)

    return render(
        request,
        "tickets/bko_avaliacao_form.html",
        {
            "form": form,
            "avaliacao": av,
            "competencia": av.competencia,
            "pesos": PESOS,
        },
    )


@login_required
@require_POST
def bko_import_match(request: HttpRequest) -> HttpResponse:
    if not _equipe_bko(request.user):
        raise Http404("Página não encontrada.")
    anomes = request.POST.get("anomes") or anomes_atual()
    competencia = get_object_or_404(BkoCompetencia, anomes=int(anomes))
    form = BkoMatchImportForm(request.POST, request.FILES)
    if not form.is_valid():
        messages.error(request, "Selecione um arquivo válido.")
        return redirect(f"{reverse('bko_portal')}?anomes={competencia.anomes}")

    arquivo = form.cleaned_data["arquivo"]
    nome = getattr(arquivo, "name", "match.csv") or "match.csv"
    linhas: list[dict] = []
    try:
        if nome.lower().endswith(".csv"):
            raw = arquivo.read()
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("latin-1")
            reader = csv.DictReader(io.StringIO(text))
            for row in reader:
                linhas.append(
                    {
                        "codigo_pdv": row.get("codigo_pdv")
                        or row.get("pdv")
                        or row.get("PDV")
                        or row.get("nome"),
                        "match_pct": row.get("match_pct")
                        or row.get("match")
                        or row.get("Match")
                        or row.get("percentual"),
                    }
                )
        else:
            df = ler_planilha(arquivo, nome)
            col_pdv = resolver_coluna(
                df, ["codigo_pdv", "CODIGO_PDV", "pdv", "PDV", "DESC_APELIDO", "nm_pdv_rel", "nome"]
            )
            col_match = resolver_coluna(
                df, ["match_pct", "match", "Match", "MATCH", "percentual", "%"]
            )
            if not col_pdv or not col_match:
                raise ValueError("Colunas necessárias: codigo_pdv/pdv/nome e match_pct.")
            for _, row in df.iterrows():
                linhas.append(
                    {
                        "codigo_pdv": row.get(col_pdv),
                        "match_pct": row.get(col_match),
                    }
                )
        resultado = importar_match_serasa(competencia, linhas)
        messages.success(
            request,
            f"Match Serasa: {resultado['ok']} PDVs atualizados.",
        )
        for err in resultado["erros"][:8]:
            messages.warning(request, err)
    except Exception as exc:  # noqa: BLE001
        messages.error(request, f"Falha no import: {exc}")
    return redirect(f"/abrir/bko/?anomes={competencia.anomes}")


def bko_pdv(request: HttpRequest, pdv: Parceiro) -> HttpResponse:
    competencia = (
        BkoCompetencia.objects.filter(status=BkoCompetencia.Status.FECHADA)
        .order_by("-anomes")
        .first()
    )
    # PDV também vê competência aberta da própria avaliação (rascunho)
    if not competencia:
        competencia = BkoCompetencia.objects.order_by("-anomes").first()

    avaliacao = None
    if competencia:
        avaliacao = (
            BkoAvaliacaoParceiro.objects.filter(
                competencia=competencia, parceiro=pdv
            )
            .select_related("competencia")
            .first()
        )

    return render(
        request,
        "tickets/bko_pdv.html",
        {
            "parceiro": pdv,
            "competencia": competencia,
            "avaliacao": avaliacao,
            "pesos": PESOS,
            "label_anomes": label_anomes(competencia.anomes) if competencia else "",
            "somente_fechada": True,
        },
    )
