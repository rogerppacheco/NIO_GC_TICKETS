from __future__ import annotations

from datetime import date, timedelta

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.contrib import messages
from django.db.models import Count, Max, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from tickets.acesso import (
    GERENCIA_SESSAO,
    GERENCIA_TODAS,
    eh_gerencia,
    eh_gestor,
    escopo_gestao,
    equipe_required,
    gerencia_de,
    gestor_required,
    listar_gerencias,
    parceiros_gestao,
    parceiros_gestao_ambos,
    parceiros_para_destinatarios,
    pode_importar_bases,
    tem_acesso_interno,
    ve_relatorios_sem_pdv,
)
from tickets.models import Parceiro

from .forms import (
    DestinatarioForm,
    GdpImportForm,
    GrossForm,
    ParcialResultadoForm,
    PeriodoForm,
    PracaBTUForm,
    UploadBaseForm,
)
from .messaging.envio import (
    enviar_capilaridade_pdv,
    enviar_capilaridade_todos,
    enviar_churn_pdv,
    enviar_comissionamento_lote,
    enviar_comissionamento_lote_email,
    enviar_comissionamento_pdv,
    enviar_comissionamento_email_especialista,
    enviar_fpd_pdv,
    enviar_osab_pdv,
    enviar_resumo_capilaridade,
    enviar_tarefa,
    enviar_tarefas_lote,
    enviar_tarefas_todos,
    enviar_teste,
    enviar_recompra,
    enviar_recompra_lote,
    enviar_venda_indevida,
    enviar_venda_indevida_lote,
    enviar_parcial_especialista,
    enviar_parcial_carteira,
    enviar_parcial_consolidado,
    enviar_parcial_gerencia,
    enviar_parcial_grupos,
    enviar_parcial_pdv,
    enviar_acumulado_pdv,
    enviar_acumulado_todos,
    enviar_ranking,
    enviar_clima_operacional_grupo,
    enviar_clima_operacional_destinatarios,
    enviar_mensagem_livre,
    preparar_mensagem_livre,
)
from .messaging.syncwa import (
    SyncWAError,
    alternar_modo_teste_sessao,
    healthcheck,
    listar_grupos,
    modo_teste_ativo,
    modo_teste_sessao,
    syncwa_configurado,
)
from .messaging.instancia import instancia_para_envio, modo_envio_whatsapp
from .models import (
    CadastroTerceiro,
    ConfiguracaoOSAB,
    Destinatario,
    EnvioWhatsApp,
    GrossMensal,
    HistoricoChurn,
    HistoricoOSAB,
    LoteImportacao,
    MetaCapilaridade,
    PoliticaComissao,
    PracaBTU,
    RelatorioComissionamento,
    RelatorioFPD,
    RelatorioFPDCidade,
    RelatorioRecompra,
    RelatorioTarefa,
    RelatorioVendaIndevida,
    VendaOSAB,
)
from .destinatarios_especialista import (
    owner_da_lista,
    qs_destinatarios_da_lista,
    sincronizar_destinatarios_especialistas,
)
from .parceiros import (
    classificar_parceiros_osab,
    nomes_osab_distintos,
    sincronizar_parceiros_osab,
)
from .periodo import periodo_ativo, salvar_periodo
from .pipelines.churn import processar_churn
from .pipelines.comissionamento import mapa_pdv_razoes, processar_comissionamento
from .fpd_format import (
    mes_para_yyyymm,
    mes_tratar_yyyymm,
    meses_janela_yyyymm,
    rotulo_mes_venc,
    visao_fpd,
)
from .pipelines.fpd import (
    INDICADORES,
    ROTULO_INDICADOR,
    ROTULO_SEGMENTO,
    SEGMENTOS,
)
from .pipelines.gdp import processar_gdp
from .pipelines.metas import processar_metas
from .pipelines.carteira import processar_carteira
from .pipelines.du_consolidado import aplicar_du_consolidado
from .pipelines.comissao import aplicar_politica_nos_pdvs
from .pipelines.calendario import (
    aplicar_nos_pdvs as aplicar_du_pdvs,
    defaults_osab,
    desmarcar_feriado,
    estrutura_calendario,
    feriados_do_mes,
    marcar_feriado,
    navegacao,
    salvar_lote as salvar_calendario_lote,
    totais_mes,
)
from .pipelines.osab import calcular_osab, persistir_capilaridade, processar_osab, relatorios_osab_atuais
from .pipelines.recompra import processar_recompra
from .pipelines.parcial_vendas import (
    HORARIOS_PARCIAL,
    agrupar_por_especialista,
    aplicar_escopo_parcial,
    linha_pdv,
    processar_parcial_excel,
    sincronizar_planos_dia_metas,
    sub_parcial,
    turno_parcial,
)
from .pipelines.resultados import (
    cadastrar_praca_btu,
    gaps_ranking,
    linhas_acumulado,
    mensagem_acumulado_consolidada,
    montar_ranking,
)
from .pipelines.tarefas import processar_tarefas
from .pipelines.venda_indevida import processar_venda_indevida
from .motivacional import obter_frase_do_dia
from .relatorios import montar_mascara_pdv, resumo_geral
from .terceiros import importar_sysmap


def _gerencia_lote(request) -> str:
    """Gerência da sessão/perfil — vazia só no seletor 'Todas'."""
    return (gerencia_de(getattr(request, "user", None)) or "").strip()


def _parceiros_recorte(request):
    """Todos os PDVs da gerência ativa (não só o escopo Meus/Outros)."""
    return parceiros_gestao(request.user, "todos")


def _lote(
    request,
    tipo: str,
    arquivo_nome: str,
    ok: bool,
    resumo: dict,
    erro: str = "",
    *,
    arquivo=None,
) -> LoteImportacao:
    lote = LoteImportacao.objects.create(
        tipo=tipo,
        arquivo_nome=arquivo_nome,
        ok=ok,
        erro=erro,
        resumo=resumo or {},
        criado_por=request.user if request.user.is_authenticated else None,
        gerencia=_gerencia_lote(request)[:120],
    )
    if arquivo is not None and ok:
        try:
            if hasattr(arquivo, "seek"):
                arquivo.seek(0)
            lote.arquivo.save(arquivo_nome, arquivo, save=True)
        except Exception:
            # Importação já ok; arquivo é complemento (base detalhada / auditoria).
            pass
    return lote


def _lotes_gerencia(request, tipo: str | None = None, *, ok: bool | None = True):
    qs = LoteImportacao.da_gerencia(_gerencia_lote(request))
    if tipo:
        qs = qs.filter(tipo=tipo)
    if ok is not None:
        qs = qs.filter(ok=ok)
    return qs


def _ultimo_lote_ok(tipo: str, request: HttpRequest) -> LoteImportacao | None:
    """Última importação ok do tipo na gerência ativa."""
    if tipo == LoteImportacao.Tipo.COMISSIONAMENTO:
        return _ultimo_lote_comissionamento_ok()
    return _lotes_gerencia(request, tipo).order_by("-criado_em").first()


# Ciclo de comissionamento é global (todas as gerências) e tem trava única.
COMISSIONAMENTO_LOCK_TIMEOUT_MIN = 30


def _lotes_comissionamento(*, ok: bool | None = True):
    qs = LoteImportacao.objects.filter(tipo=LoteImportacao.Tipo.COMISSIONAMENTO)
    if ok is not None:
        qs = qs.filter(ok=ok)
    return qs.select_related("criado_por")


def _ultimo_lote_comissionamento_ok() -> LoteImportacao | None:
    return _lotes_comissionamento(ok=True).order_by("-criado_em", "-id").first()


def _expirar_lotes_comissionamento_travados() -> int:
    """Marca como erro lotes processando além do timeout (evita trava eterna)."""
    limite = timezone.now() - timedelta(minutes=COMISSIONAMENTO_LOCK_TIMEOUT_MIN)
    qs = (
        LoteImportacao.objects.filter(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            ok=False,
            resumo__status__in=["enfileirado", "processando"],
            criado_em__lt=limite,
        )
        .order_by("criado_em")
    )
    n = 0
    for lote in qs:
        resumo = dict(lote.resumo or {})
        resumo["status"] = "erro"
        resumo["etapa"] = "Travado por timeout"
        lote.ok = False
        lote.erro = (
            f"Importação expirada após {COMISSIONAMENTO_LOCK_TIMEOUT_MIN} min "
            "(trava liberada)."
        )
        lote.resumo = resumo
        lote.save(update_fields=["ok", "erro", "resumo"])
        n += 1
    return n


def _lote_comissionamento_pendente() -> LoteImportacao | None:
    _expirar_lotes_comissionamento_travados()
    return (
        LoteImportacao.objects.filter(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            ok=False,
            resumo__status__in=["enfileirado", "processando"],
        )
        .select_related("criado_por")
        .order_by("-criado_em", "-id")
        .first()
    )


def _reservar_lote_comissionamento(request, arquivo_nome: str) -> tuple[LoteImportacao | None, LoteImportacao | None]:
    """Cria lote global em processando, ou devolve o pendente que bloqueia.

    Returns:
        (novo_lote, None) se reservou; (None, pendente) se já há importação em andamento.
    """
    with transaction.atomic():
        _expirar_lotes_comissionamento_travados()
        # Sem select_related: Postgres rejeita FOR UPDATE no lado nullable
        # de OUTER JOIN (criado_por é FK null=True).
        pendente = (
            LoteImportacao.objects.select_for_update()
            .filter(
                tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
                ok=False,
                resumo__status__in=["enfileirado", "processando"],
            )
            .order_by("-criado_em", "-id")
            .first()
        )
        if pendente is not None:
            return None, pendente
        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            arquivo_nome=arquivo_nome,
            ok=False,
            gerencia="",
            criado_por=request.user if request.user.is_authenticated else None,
            resumo={
                "status": "processando",
                "progresso": 0,
                "etapa": "Iniciando…",
            },
        )
        return lote, None


def _ultimos_lotes_por_tipo(request: HttpRequest) -> list[dict]:
    """Uma entrada por tipo de base com a última importação ok da gerência."""
    return [
        {"tipo": tipo, "rotulo": rotulo, "lote": _ultimo_lote_ok(tipo, request)}
        for tipo, rotulo in LoteImportacao.Tipo.choices
    ]


def _cadastro_osab_view(request) -> dict | None:
    if not _pode_importar(request):
        return None
    recorte = _parceiros_recorte(request)
    return classificar_parceiros_osab(
        nomes_osab_distintos(parceiros=recorte, gerencia=_gerencia_lote(request)),
        cadastro=recorte,
    )


def _pode_enviar(request) -> bool:
    return tem_acesso_interno(request.user) and syncwa_configurado()


def _pode_importar(request) -> bool:
    return pode_importar_bases(request.user)


def _float_form(valor) -> float:
    """Aceita decimal com ponto ou vírgula (ex.: 2,778468896999999)."""
    if valor is None:
        return 0.0
    txt = str(valor).strip().replace(" ", "")
    if not txt:
        return 0.0
    if "," in txt and "." in txt:
        # 1.234,56 → remove milhar
        txt = txt.replace(".", "").replace(",", ".")
    elif "," in txt:
        txt = txt.replace(",", ".")
    try:
        return float(txt)
    except (TypeError, ValueError):
        return 0.0


def _filtros_capilaridade(request) -> dict:
    src = request.POST if request.method == "POST" else request.GET
    return {
        "tt": (src.get("tt") or "").strip(),
        "nome": (src.get("nome") or "").strip(),
        "pdv": (src.get("pdv") or "").strip(),
        "cargo": (src.get("cargo") or "").strip(),
        "situacao": (src.get("situacao") or "").strip(),
    }


def _opcoes_filtro_terceiros(parceiros):
    qs = CadastroTerceiro.objects.filter(parceiro__in=parceiros)
    cargos = sorted(
        {c.strip() for c in qs.exclude(cargo_funcao="").values_list("cargo_funcao", flat=True) if c}
    )
    situacoes = set()
    for emp, fun, con in qs.values_list("situacao_empresa", "situacao_funcional", "situacao_contrato"):
        for valor in (emp, fun, con):
            txt = (valor or "").strip()
            if txt:
                situacoes.add(txt)
    return cargos, sorted(situacoes)


def _parceiros(request):
    return parceiros_gestao(request.user, escopo_gestao(request))


def _filtro_relatorios(request):
    visiveis = _parceiros(request)
    filtro = Q(parceiro__in=visiveis)
    if ve_relatorios_sem_pdv(request.user):
        filtro |= Q(parceiro__isnull=True)
    return visiveis, filtro


def _filtro_cadastro_sysmap(request):
    """Lista o cadastro Sysmap no recorte de PDVs; admin/gerência também veem TTs sem vínculo."""
    visiveis_ids = set(_parceiros(request).values_list("id", flat=True))
    filtro = Q(parceiro_id__in=visiveis_ids)
    if eh_gestor(request.user) or eh_gerencia(request.user):
        filtro |= Q(parceiro__isnull=True)
    return visiveis_ids, filtro


def _voltar_sysmap(request) -> HttpResponse:
    """Importação é global: se 'Meus' está vazio, abre Todos/Outros para não parecer que falhou."""
    escopo = escopo_gestao(request)
    if escopo == "meus" and not parceiros_gestao(request.user, "meus").exists():
        escopo = "todos" if eh_gestor(request.user) else "outros"
    return redirect(f"{reverse('gestao_sysmap')}?escopo={escopo}")


def _relatorio_escopo(request, model, pk):
    _, filtro = _filtro_relatorios(request)
    return get_object_or_404(model.objects.filter(filtro), pk=pk)


def _voltar(request, nome: str, extra: str = "") -> HttpResponse:
    qs = f"escopo={escopo_gestao(request)}"
    if extra:
        qs = f"{qs}&{extra}"
    return redirect(f"{reverse(nome)}?{qs}")


def _msg_cadastro_osab(cad: dict) -> str:
    partes = [
        f"{len(cad.get('ja_ok') or [])} já cadastrado(s) com o nome certo",
        f"{len(cad.get('criados') or [])} novo(s)",
    ]
    if cad.get("grafia"):
        partes.append(
            f"{len(cad['grafia'])} com grafia diferente (mantido o cadastro atual)"
        )
    if cad.get("nio_sem_osab"):
        partes.append(
            f"{len(cad['nio_sem_osab'])} do NIO sem nome igual na OSAB (mantidos)"
        )
    novos = cad.get("criados") or []
    extra = ""
    if novos:
        amostra = ", ".join(novos[:8])
        if len(novos) > 8:
            amostra += f"… (+{len(novos) - 8})"
        extra = f" Novos: {amostra}."
    sap_ok = cad.get("codigos_sap") or []
    if sap_ok:
        amostra = ", ".join(sap_ok[:8])
        if len(sap_ok) > 8:
            amostra += f"… (+{len(sap_ok) - 8})"
        extra += f" Códigos PDV_SAP atualizados: {amostra}."
    colisoes = cad.get("sap_colisoes") or []
    if colisoes:
        extra += f" PDV_SAP já usado (código OSAB- mantido): {', '.join(colisoes[:5])}."
    specs = cad.get("especialistas_novos") or []
    if specs:
        extra += f" Especialistas criados: {', '.join(specs)} (defina a senha em Equipe)."
    gerencias = cad.get("gerencias") or []
    if gerencias:
        extra += f" Gerência OSAB preenchida em {len(gerencias)} especialista(s)."
    return "Parceiros da OSAB: " + "; ".join(partes) + "." + extra


def _enviar_todos_pdv(request, enviar_fn, parceiros, titulo: str) -> None:
    from gestao.messaging.envio import ResumoEnvio

    acc = ResumoEnvio()
    for p in parceiros:
        parte = enviar_fn(p, request.user)
        acc.enviados += parte.enviados
        acc.erros += parte.erros
        acc.ignorados += parte.ignorados
        acc.detalhes.extend(parte.detalhes[:1])
    _flash_resumo(request, titulo, acc)


@gestor_required
@require_POST
def gerencia_ativa_view(request: HttpRequest) -> HttpResponse:
    """Troca a gerência das bases da Gestão só nesta sessão (não altera o cadastro)."""
    valor = (request.POST.get("gerencia") or "").strip()
    if valor == GERENCIA_TODAS:
        request.session[GERENCIA_SESSAO] = GERENCIA_TODAS
    else:
        nomes = {g.casefold(): g for g in listar_gerencias()}
        if valor.casefold() in nomes:
            request.session[GERENCIA_SESSAO] = nomes[valor.casefold()]
        else:
            request.session.pop(GERENCIA_SESSAO, None)
    nxt = request.POST.get("next") or reverse("gestao_hub")
    if not url_has_allowed_host_and_scheme(
        nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        nxt = reverse("gestao_hub")
    return redirect(nxt)


@login_required
def hub(request: HttpRequest) -> HttpResponse:
    ano, mes = periodo_ativo()
    if request.method == "POST" and _pode_importar(request) and request.POST.get("action") == "periodo":
        form = PeriodoForm(request.POST)
        if form.is_valid():
            salvar_periodo(form.cleaned_data["ano"], form.cleaned_data["mes"])
            messages.success(request, "Período ativo atualizado.")
            return _voltar(request, "gestao_hub")
    else:
        form = PeriodoForm(initial={"ano": ano, "mes": mes})

    visiveis = _parceiros(request)
    ultima_osab = VendaOSAB.objects.filter(parceiro__in=visiveis).aggregate(
        n=Count("id"), dt=Max("data_importacao")
    )
    ultima_sysmap = CadastroTerceiro.objects.filter(parceiro__in=visiveis).aggregate(
        n=Count("id"), dt=Max("data_atualizacao")
    )
    ultima_fpd = RelatorioFPD.objects.filter(parceiro__in=visiveis).aggregate(
        n=Count("id"), dt=Max("criado_em")
    )
    ultima_churn = HistoricoChurn.objects.filter(parceiro__in=visiveis).aggregate(
        n=Count("id"), dt=Max("data_analise")
    )
    lotes = _lotes_gerencia(request, ok=None)[:8]
    return render(
        request,
        "gestao/hub.html",
        {
            "ano": ano,
            "mes": mes,
            "periodo_form": form,
            "pode_importar": _pode_importar(request),
            "osab": ultima_osab,
            "sysmap": ultima_sysmap,
            "fpd": ultima_fpd,
            "churn": ultima_churn,
            "lotes": lotes,
            "ultimos_por_tipo": _ultimos_lotes_por_tipo(request),
        },
    )


@login_required
def importar_sysmap_view(request: HttpRequest) -> HttpResponse:
    form = None
    if _pode_importar(request):
        form = UploadBaseForm(request.POST or None, request.FILES or None, extensoes=[".xlsx", ".xls", ".xlsb"])
        form.fields["arquivo"].help_text = (
            "Prefira o .xls nativo do Sysmap: no envio, o CPF é esvaziado no navegador (DLP). "
            "Offline: python manage.py sysmap_sem_cpf <arquivo.xls>. "
            "Se editar no Excel: Salvar como → Excel 97-2003 (*.xls); não use só Salvar."
        )
        if request.method == "POST" and form.is_valid():
            arquivo = form.cleaned_data["arquivo"]
            try:
                resumo = importar_sysmap(arquivo, arquivo.name)
                _lote(request, LoteImportacao.Tipo.SYSMAP, arquivo.name, True, resumo)
                messages.success(
                    request,
                    f"Sysmap importado: {resumo['inseridos']} novos, {resumo['atualizados']} atualizados, "
                    f"{resumo['total_ativos']} ativos, {resumo['total_vinculados_pdv']} vinculados a PDV.",
                )
                if not resumo["total_vinculados_pdv"]:
                    messages.warning(
                        request,
                        "Nenhuma TT vinculou a um PDV. Preencha a Razão Social em Parceiros "
                        "igual à coluna Razão Social desta planilha.",
                    )
                return _voltar_sysmap(request)
            except Exception as exc:
                tamanho = getattr(arquivo, "size", None)
                rotulo = f"{arquivo.name}" + (f" ({tamanho} bytes)" if tamanho is not None else "")
                _lote(request, LoteImportacao.Tipo.SYSMAP, arquivo.name, False, {}, str(exc))
                messages.error(request, f"Falha ao importar Sysmap ({rotulo}): {exc}")
    _, filtro = _filtro_cadastro_sysmap(request)
    terceiros = (
        CadastroTerceiro.objects.select_related("parceiro", "parceiro__especialista")
        .filter(filtro)
        .order_by("nome_terceiro")[:400]
    )
    return render(
        request,
        "gestao/sysmap.html",
        {
            "form": form,
            "terceiros": terceiros,
            "total": CadastroTerceiro.objects.filter(filtro).count(),
            "ativos": CadastroTerceiro.objects.filter(filtro, ativo=True).count(),
            "vinculados": CadastroTerceiro.objects.filter(
                filtro, parceiro__isnull=False
            ).count(),
            "sem_pdv": CadastroTerceiro.objects.filter(
                filtro, parceiro__isnull=True
            ).count(),
            "ultima_importacao": _ultimo_lote_ok(LoteImportacao.Tipo.SYSMAP, request),
        },
    )


def _com_saudacao(request: HttpRequest) -> bool:
    return request.POST.get("saudacao", "1") != "0"


@login_required
def capilaridade_view(request: HttpRequest) -> HttpResponse:
    ano, mes = periodo_ativo()
    filtros = _filtros_capilaridade(request)
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "recalcular" and _pode_importar(request):
            resumo = persistir_capilaridade(ano, mes, parceiros=_parceiros_recorte(request))
            messages.success(
                request,
                f"Capilaridade recalculada: {resumo['linhas']} TTs, {resumo['ativos']} ativos.",
            )
            return _voltar(request, "gestao_capilaridade")
        if action in {"enviar_pdv", "enviar_todos"} and _pode_enviar(request):
            parceiros = list(_parceiros(request))
            if filtros.get("pdv"):
                parceiros = [p for p in parceiros if str(p.id) == filtros["pdv"]]
            if action == "enviar_pdv":
                parceiro = get_object_or_404(_parceiros(request), pk=request.POST.get("parceiro"))
                try:
                    _flash_resumo(
                        request,
                        "Capilaridade",
                        enviar_capilaridade_pdv(
                            parceiro,
                            request.user,
                            filtros,
                            enviar_motivacional=_com_saudacao(request),
                        ),
                    )
                except Exception as exc:
                    messages.error(request, f"Falha ao enviar capilaridade: {exc}")
            else:
                try:
                    _flash_resumo(
                        request,
                        "Capilaridade (todos)",
                        enviar_capilaridade_todos(
                            parceiros,
                            request.user,
                            filtros=filtros,
                            enviar_motivacional=_com_saudacao(request),
                        ),
                    )
                except Exception as exc:
                    messages.error(request, f"Falha ao enviar capilaridade: {exc}")
            extra = "&".join(
                f"{k}={v}" for k, v in filtros.items() if v
            )
            return _voltar(request, "gestao_capilaridade", extra)

    parceiros = list(_parceiros(request))
    if filtros.get("pdv"):
        parceiros = [p for p in parceiros if str(p.id) == filtros["pdv"]]

    if request.GET.get("export") == "word":
        from .word_export import documento_capilaridade_word

        dados, nome = documento_capilaridade_word(parceiros, ano, mes, filtros)
        resp = HttpResponse(
            dados,
            content_type=(
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            ),
        )
        resp["Content-Disposition"] = f'attachment; filename="{nome}"'
        return resp

    cards = []
    for p in parceiros:
        mascara = montar_mascara_pdv(p, ano, mes, filtros)
        meta = (
            MetaCapilaridade.objects.filter(parceiro=p, ano=ano, mes=mes)
            .values_list("meta_vendedores", flat=True)
            .first()
            or 0
        )
        cards.append({"parceiro": p, "mascara": mascara, "meta": meta})
    cargos, situacoes = _opcoes_filtro_terceiros(_parceiros(request))
    return render(
        request,
        "gestao/capilaridade.html",
        {
            "ano": ano,
            "mes": mes,
            "resumo": resumo_geral(parceiros, ano, mes, filtros),
            "cards": cards,
            "filtros": filtros,
            "cargos": cargos,
            "situacoes": situacoes,
            "parceiros_filtro": _parceiros(request),
            "pode_recalcular": _pode_importar(request),
            "pode_enviar": _pode_enviar(request),
            "modo_teste": modo_teste_ativo(),
            "frase_do_dia": obter_frase_do_dia(),
            "whatsapp_usuario": ""
            if eh_gestor(request.user)
            else (getattr(getattr(request.user, "perfil_staff", None), "whatsapp", "") or "").strip(),
        },
    )


@login_required
def osab_view(request: HttpRequest) -> HttpResponse:
    ano, mes = periodo_ativo()
    visiveis = _parceiros(request)
    historico = relatorios_osab_atuais(
        visiveis, incluir_sem_pdv=ve_relatorios_sem_pdv(request.user)
    )
    if request.method == "POST":
        action = request.POST.get("action") or ""
        if action == "recalcular" and _pode_importar(request):
            from tickets.services import sincronizar_status_tickets_osab

            resumo = calcular_osab(ano, mes, parceiros=_parceiros_recorte(request))
            sync_res = sincronizar_status_tickets_osab()
            msg = f"OSAB recalculada: {resumo['pdvs']} PDV(s)."
            if sync_res["total"]:
                msg = (
                    f"{msg} Tickets atualizados ({sync_res['resolvidos']} Resolvido, "
                    f"{sync_res['fechados']} Fechado)."
                )
            messages.success(request, msg)
            return _voltar(request, "gestao_osab")
        if action == "cadastrar_parceiros" and _pode_importar(request):
            recorte = _parceiros_recorte(request)
            cad = sincronizar_parceiros_osab(
                nomes_osab_distintos(parceiros=recorte, gerencia=_gerencia_lote(request))
            )
            novos = cad["criados"]
            if novos:
                calcular_osab(ano, mes, parceiros=_parceiros_recorte(request))
            messages.success(
                request,
                _msg_cadastro_osab(cad),
            )
            return _voltar(request, "gestao_osab")
        if action == "enviar_pdv" and _pode_enviar(request):
            parceiro = get_object_or_404(_parceiros(request), pk=request.POST.get("parceiro"))
            _flash_resumo(request, "OSAB", enviar_osab_pdv(parceiro, request.user))
            return _voltar(request, "gestao_osab")
        if action == "enviar_todos" and _pode_enviar(request):
            _enviar_todos_pdv(request, enviar_osab_pdv, visiveis, "OSAB (todos)")
            return _voltar(request, "gestao_osab")
        if _pode_importar(request) and request.FILES:
            form = UploadBaseForm(request.POST, request.FILES)
            if form.is_valid():
                arquivo = form.cleaned_data["arquivo"]
                try:
                    from gestao.tasks import enfileirar_importacao_osab

                    lote = enfileirar_importacao_osab(
                        arquivo=arquivo,
                        nome_arquivo=arquivo.name,
                        user=request.user,
                        gerencia=_gerencia_lote(request),
                        ano=ano,
                        mes=mes,
                    )
                    messages.success(
                        request,
                        f"OSAB enfileirada ({mes:02d}/{ano}): {lote.arquivo_nome}. "
                        "Acompanhe o progresso no botão.",
                    )
                    return _voltar(request, "gestao_osab")
                except Exception as exc:
                    _lote(request, LoteImportacao.Tipo.OSAB, arquivo.name, False, {}, str(exc))
                    messages.error(
                        request,
                        f"Falha ao enfileirar OSAB: {exc}. "
                        "Se a base já tinha sido gravada antes do erro, "
                        "a próxima importação pode mostrar 0 inseridos — use Recalcular OSAB.",
                    )
            else:
                messages.error(request, "Selecione um arquivo OSAB válido (.xlsb ou .xlsx).")
    lote_pendente = (
        _lotes_gerencia(request, LoteImportacao.Tipo.OSAB, ok=None)
        .filter(ok=False, resumo__status__in=["enfileirado", "processando"])
        .order_by("-criado_em")
        .first()
    )
    ultimo_lote = _ultimo_lote_ok(LoteImportacao.Tipo.OSAB, request)
    ultimo_qualquer = (
        _lotes_gerencia(request, LoteImportacao.Tipo.OSAB, ok=None)
        .order_by("-criado_em")
        .first()
    )
    return render(
        request,
        "gestao/osab.html",
        {
            "form": UploadBaseForm() if _pode_importar(request) else None,
            "ano": ano,
            "mes": mes,
            "total_vendas": VendaOSAB.objects.filter(parceiro__in=visiveis).count(),
            "historico": historico,
            "cadastro_osab": _cadastro_osab_view(request),
            "pode_importar": _pode_importar(request),
            "pode_enviar": _pode_enviar(request),
            "ultima_importacao": ultimo_lote,
            "lote_pendente": lote_pendente,
            "ultimo_lote_osab": ultimo_qualquer,
        },
    )


def _parcial_sub(request) -> str:
    sub = (request.GET.get("parcial_sub") or request.POST.get("parcial_sub") or "").strip().lower()
    if sub not in {"gerencia", "consolidado", "especialistas", "parceiros"}:
        sub = "consolidado"
    return sub


def _parcial_extra(request) -> str:
    return f"aba=parcial&parcial_sub={_parcial_sub(request)}"


def _grupos_parcial(parceiros: list[Parceiro], user):
    return _grupos_ranking(parceiros, user)


def _parceiros_parcial(request, *, visao: str | None = None) -> list[Parceiro]:
    """Gerência/consolidado e escopo todos usam todos os PDVs da gerência."""
    sub = _parcial_sub(request)
    vis = (visao or "").strip().lower()
    if vis in {"gerencia", "consolidado", "especialista"} or sub in {
        "gerencia",
        "consolidado",
        "especialistas",
    }:
        return list(parceiros_gestao(request.user, "todos"))
    esc = escopo_gestao(request)
    if esc == "todos":
        return list(parceiros_gestao(request.user, "todos"))
    return list(parceiros_gestao(request.user, esc))


def _escopo_parcial(request, *, visao: str | None = None) -> str:
    sub = _parcial_sub(request)
    vis = (visao or "").strip().lower()
    if vis in {"gerencia", "consolidado", "especialista"} or sub in {
        "gerencia",
        "consolidado",
        "especialistas",
    }:
        return "todos"
    return escopo_gestao(request)


def _parcial_dados(request, *, visao: str | None = None) -> dict | None:
    lote = _ultimo_lote_ok(LoteImportacao.Tipo.PARCIAL, request)
    if not lote or not lote.resumo:
        return None
    parceiros = _parceiros_parcial(request, visao=visao)
    return aplicar_escopo_parcial(lote.resumo, parceiros)


def _grupos_ranking(parceiros: list[Parceiro], user):
    ids = [p.pk for p in parceiros]
    from .destinatarios_especialista import owner_da_lista
    owner = owner_da_lista(user)
    
    qs = Destinatario.objects.filter(
        ativo=True,
        tipo=Destinatario.TipoDestino.GRUPO,
        envio_resultados=True,
    )
    if owner is None:
        qs = qs.filter(owner__isnull=True)
    else:
        qs = qs.filter(
            Q(owner=owner) | (Q(owner__isnull=True) & (Q(ranking_consolidado=True) | Q(parceiro_id__in=ids)))
        )
        
    return (
        qs.select_related("parceiro")
        .order_by("-ranking_consolidado", "parceiro__nome", "prioridade", "nome")
    )


def _grupo_ranking_padrao(grupos, gerencia_ativa: str = "PP") -> Destinatario | None:
    ger = (gerencia_ativa or "PP").casefold()
    slug = f"parceiros_{ger}"
    for g in grupos:
        if g.ranking_consolidado and slug in (g.nome or "").casefold():
            return g
    for g in grupos:
        if g.ranking_consolidado:
            return g
    return grupos[0] if grupos else None


def _buscar_grupo_pp_wa(gerencia_ativa: str = "PP", user=None) -> dict | None:
    """Localiza Parceiros_<GER>_Nio na sessão Evolution (WhatsApp pareado)."""
    if not syncwa_configurado():
        return None
    try:
        from .messaging.instancia import instancia_para_envio
        inst = instancia_para_envio(user) if user else None
    except Exception:
        inst = None
    res = listar_grupos(instance=inst)
    if not res.get("ok"):
        return None
    ger = (gerencia_ativa or "PP").casefold()
    prefix = f"parceiros_{ger}"
    candidatos: list[dict] = []
    for g in res.get("groups") or []:
        nome = (g.get("name") or "").strip()
        chave = nome.casefold().replace(" ", "_")
        if prefix in chave:
            candidatos.append(
                {
                    "jid": g.get("jid") or "",
                    "name": nome,
                    "size": g.get("size") or "",
                }
            )
    if not candidatos:
        return None
    target = f"parceiros_{ger}_nio"
    for c in candidatos:
        if c["name"].casefold().replace(" ", "_") == target:
            return c
    return candidatos[0]


def _ativar_destinatario_ranking(jid: str, nome: str) -> Destinatario:
    existente = Destinatario.objects.filter(jid=jid).first()
    if existente:
        existente.parceiro = None
        existente.nome = nome[:150]
        existente.tipo = Destinatario.TipoDestino.GRUPO
        existente.ativo = True
        existente.ranking_consolidado = True
        existente.envio_resultados = True
        existente.save(
            update_fields=[
                "parceiro",
                "nome",
                "tipo",
                "ativo",
                "ranking_consolidado",
                "envio_resultados",
                "atualizado_em",
            ]
        )
        return existente
    return Destinatario.objects.create(
        parceiro=None,
        nome=nome[:150],
        jid=jid,
        tipo=Destinatario.TipoDestino.GRUPO,
        ativo=True,
        ranking_consolidado=True,
        envio_resultados=True,
        envio_osab=False,
        envio_capilaridade=False,
        envio_fpd=False,
        envio_churn=False,
    )


@login_required
def exportar_vb_sem_municipio(request: HttpRequest) -> HttpResponse:
    from .planilhas import planilha_vb_sem_municipio

    visiveis = list(_parceiros(request))
    conteudo, nome = planilha_vb_sem_municipio(visiveis)
    resp = HttpResponse(
        conteudo,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resp["Content-Disposition"] = f'attachment; filename="{nome}"'
    return resp


@gestor_required
def toggle_modo_teste_view(request: HttpRequest) -> HttpResponse:
    if request.method != "POST":
        return redirect(request.META.get("HTTP_REFERER") or reverse("gestao_hub"))
    ativo, msg = alternar_modo_teste_sessao(request)
    if ativo or "desligado" in msg.lower():
        messages.success(request, msg)
    else:
        messages.error(request, msg)
    ref = request.META.get("HTTP_REFERER") or ""
    if ref and url_has_allowed_host_and_scheme(ref, allowed_hosts={request.get_host()}):
        return redirect(ref)
    return redirect("gestao_hub")


@login_required
def ranking_preview(request: HttpRequest) -> HttpResponse:
    from .ranking_imagem import imagem_ranking

    visiveis = list(_parceiros(request))
    ranking = montar_ranking(visiveis)
    png, _ = imagem_ranking(ranking)
    return HttpResponse(png, content_type="image/png")


@login_required
def parcial_preview(request: HttpRequest) -> HttpResponse:
    from .parcial_imagem import (
        imagem_parcial_especialista,
        imagem_parcial_especialistas,
        imagem_parcial_gerencia,
        imagem_parcial_pdv,
    )

    visao = (request.GET.get("visao") or "gerencia").strip().lower()
    dados = _parcial_dados(request, visao=visao)
    if not dados:
        return HttpResponse("Importe a base Excel primeiro.", status=404)
    cache = request.GET.get("_") or ""

    if visao == "consolidado":
        gerencia_atual = _gerencia_lote(request) or "PP"
        if gerencia_atual == "***":
            gerencia_atual = "PP"
        titulo = f"Carteira {gerencia_atual.upper()}"
        sub = sub_parcial(dados["linhas"], dados, titulo=titulo)
        png, _ = imagem_parcial_especialistas(sub, titulo=titulo)
    elif visao == "especialista":
        esp_raw = (request.GET.get("esp") or "").strip()
        if not esp_raw.isdigit():
            return HttpResponse("Especialista inválido.", status=400)
        grupo = next(
            (
                g
                for g in agrupar_por_especialista(dados["linhas"])
                if g.get("especialista_id") == int(esp_raw)
            ),
            None,
        )
        if not grupo:
            return HttpResponse("Especialista sem PDVs na base.", status=404)
        png, _ = imagem_parcial_especialista(grupo, dados)
    elif visao == "pdv":
        pdv_raw = (request.GET.get("pdv") or "").strip()
        if not pdv_raw.isdigit():
            return HttpResponse("PDV inválido.", status=400)
        linha = linha_pdv(dados, int(pdv_raw))
        if not linha:
            return HttpResponse("PDV fora da base.", status=404)
        png, _ = imagem_parcial_pdv(linha, dados)
    elif visao == "carteira":
        from .pipelines.parcial_vendas import linhas_especialista

        linhas = linhas_especialista(dados, request.user.id)
        sub = sub_parcial(linhas or dados["linhas"], dados, titulo="Minha carteira")
        png, _ = imagem_parcial_especialistas(sub, titulo="Minha carteira")
    else:
        gerencia = _gerencia_lote(request) or "PP"
        png, _ = imagem_parcial_gerencia(dados, titulo=f"Parceiros {gerencia}")
    del cache
    return HttpResponse(png, content_type="image/png")


@login_required
def resultados_view(request: HttpRequest) -> HttpResponse:
    ano, mes = periodo_ativo()
    visiveis = list(_parceiros(request))
    _, rotulo_turno = turno_parcial()
    parcial_dados = _parcial_dados(request)
    grupos_parcial = list(_grupos_parcial(visiveis, request.user))
    form = ParcialResultadoForm(
        request.POST or None,
        request.FILES or None,
        parceiros=Parceiro.objects.filter(pk__in=[p.pk for p in visiveis], ativo=True),
        grupos=Destinatario.objects.filter(pk__in=[g.pk for g in grupos_parcial]),
        initial={"turno": str(turno_parcial()[0])},
    )
    form_btu = PracaBTUForm(request.POST or None)
    form_gdp = GdpImportForm()

    if request.method == "POST":
        action = request.POST.get("action") or ""
        if action == "importar_gdp" and _pode_importar(request):
            form_gdp = GdpImportForm(request.POST, request.FILES)
            if form_gdp.is_valid():
                arquivos = []
                for chave in ("arquivo_b2c", "arquivo_b2b"):
                    arq = form_gdp.cleaned_data.get(chave)
                    if arq:
                        arquivos.append((arq, arq.name))
                try:
                    nomes = " + ".join(n for _, n in arquivos)
                    resumo = processar_gdp(arquivos)
                    _lote(request, LoteImportacao.Tipo.GDP, nomes, True, resumo)
                    mg = resumo.get("mg") or 0
                    messages.success(
                        request,
                        f"GDP importado: {resumo['especial_uniao']} praça(s) ESPECIAL "
                        f"({mg} em MG). {resumo['inseridos']} novas, "
                        f"{resumo['atualizados']} atualizadas, "
                        f"{resumo['desativados']} saíram da oferta.",
                    )
                except Exception as exc:
                    _lote(
                        request,
                        LoteImportacao.Tipo.GDP,
                        " + ".join(n for _, n in arquivos) or "gdp.xlsx",
                        False,
                        {},
                        str(exc),
                    )
                    messages.error(request, f"Falha ao importar GDP: {exc}")
            else:
                messages.error(request, "Envie o GDP B2C e/ou B2B em .xlsx.")
            return _voltar(request, "gestao_resultados", extra="aba=ranking")
        if action == "add_praca_btu" and _pode_importar(request):
            form_btu = PracaBTUForm(request.POST)
            if form_btu.is_valid():
                try:
                    praca = cadastrar_praca_btu(form_btu.cleaned_data["nome"])
                    messages.success(request, f"Praça BTU cadastrada: {praca.nome}.")
                except ValueError as exc:
                    messages.error(request, str(exc))
            else:
                messages.error(request, "Informe o município BTU.")
            return _voltar(request, "gestao_resultados", extra="aba=ranking")
        if action == "del_praca_btu" and _pode_importar(request):
            pk = request.POST.get("praca")
            apagada, _ = PracaBTU.objects.filter(pk=pk).delete()
            if apagada:
                messages.success(request, "Praça BTU removida.")
            return _voltar(request, "gestao_resultados", extra="aba=ranking")
        if action == "importar_parcial" and _pode_importar(request):
            form = ParcialResultadoForm(
                request.POST,
                request.FILES,
                parceiros=Parceiro.objects.filter(pk__in=[p.pk for p in visiveis], ativo=True),
                grupos=Destinatario.objects.filter(pk__in=[g.pk for g in grupos_parcial]),
            )
            if form.is_valid():
                arquivo = form.cleaned_data.get("arquivo")
                if not arquivo:
                    messages.error(request, "Envie a base Excel com PDV, Vendas Total e Plano Dia.")
                    return _voltar(request, "gestao_resultados", extra="aba=parcial&parcial_sub=consolidado")
                try:
                    parceiros_todos = list(parceiros_gestao(request.user, "todos"))
                    parceiros_import = parceiros_todos or visiveis
                    ids_gerencia = {p.pk for p in parceiros_import} or None
                    resumo = processar_parcial_excel(
                        arquivo,
                        arquivo.name,
                        parceiros_import,
                        turno=form.turno_int(),
                        ano=ano,
                        mes=mes,
                        ids_gerencia=ids_gerencia,
                    )
                    n_planos = sincronizar_planos_dia_metas(resumo)
                    _lote(request, LoteImportacao.Tipo.PARCIAL, arquivo.name, True, resumo)
                    aviso = ""
                    if resumo.get("sem_cadastro"):
                        exemplos = ", ".join(resumo["sem_cadastro"][:5])
                        aviso = f" {len(resumo['sem_cadastro'])} PDV(s) da planilha sem cadastro ({exemplos})."
                    if n_planos:
                        aviso += f" Plano dia atualizado em Metas para {n_planos} PDV(s)."
                    pct_txt = (
                        f"{resumo['pct_pct']}%"
                        if resumo.get("pct_pct") is not None
                        else "—"
                    )
                    fora = int(resumo.get("qtd_sem_plano") or 0)
                    fora_txt = f" · {fora} fora do ranking" if fora else ""
                    messages.success(
                        request,
                        f"Base importada: {resumo['qtd_pdvs']} PDV(s) · total {resumo['total_pp']} VB · "
                        f"{pct_txt} do plano · turno {resumo['rotulo_turno']}{fora_txt}.{aviso}",
                    )
                except Exception as exc:
                    _lote(request, LoteImportacao.Tipo.PARCIAL, arquivo.name, False, {}, str(exc))
                    messages.error(request, f"Falha ao importar parcial: {exc}")
            else:
                messages.error(request, "Envie a base Excel com PDV, Vendas Total e Plano Dia.")
            return _voltar(request, "gestao_resultados", extra="aba=parcial&parcial_sub=consolidado")
        if action in {
            "enviar_parcial_gerencia",
            "enviar_parcial_carteira",
            "enviar_parcial_consolidado",
            "enviar_parcial_especialista",
            "enviar_parcial_grupos",
            "enviar_parcial_pdv",
        } and _pode_enviar(request):
            dados = _parcial_dados(request)
            if not dados:
                messages.error(request, "Importe a base Excel antes de enviar.")
                return _voltar(request, "gestao_resultados", extra=_parcial_extra(request))
            nota_envio = (request.POST.get("nota_envio") or "").strip()
            if action == "enviar_parcial_gerencia":
                dest_raw = (request.POST.get("destinatario") or "").strip()
                dest_id = int(dest_raw) if dest_raw.isdigit() else None
                _flash_resumo(
                    request,
                    "Parcial gerência",
                    enviar_parcial_gerencia(
                        dados,
                        request.user,
                        destinatario_id=dest_id,
                        parceiros=visiveis,
                        nota=nota_envio,
                    ),
                )
            elif action == "enviar_parcial_consolidado":
                dest_raw = (request.POST.get("destinatario") or "").strip()
                dest_id = int(dest_raw) if dest_raw.isdigit() else None
                gerencia_atual = _gerencia_lote(request) or "PP"
                if gerencia_atual == "***":
                    gerencia_atual = "PP"
                titulo = f"Carteira {gerencia_atual.upper()}"
                if dest_id is None:
                    padrao = _grupo_ranking_padrao(_grupos_parcial(visiveis, request.user), gerencia_atual)
                    dest_id = padrao.pk if padrao else None
                _flash_resumo(
                    request,
                    f"{titulo} (grupo)",
                    enviar_parcial_consolidado(
                        dados,
                        request.user,
                        destinatario_id=dest_id,
                        parceiros=visiveis,
                        nota=nota_envio,
                        titulo=titulo,
                    ),
                )
            elif action == "enviar_parcial_carteira":
                _flash_resumo(
                    request,
                    "Parcial carteira",
                    enviar_parcial_carteira(visiveis, request.user, dados, nota=nota_envio),
                )
            elif action == "enviar_parcial_especialista":
                esp_raw = (request.POST.get("especialista") or "").strip()
                if not esp_raw.isdigit():
                    messages.error(request, "Especialista inválido.")
                else:
                    _flash_resumo(
                        request,
                        "Parcial especialista",
                        enviar_parcial_especialista(
                            dados,
                            request.user,
                            especialista_id=int(esp_raw),
                            nota=nota_envio,
                        ),
                    )
            elif action == "enviar_parcial_grupos":
                _flash_resumo(
                    request,
                    "Parcial grupos",
                    enviar_parcial_grupos(visiveis, request.user, dados, nota=nota_envio),
                )
            else:
                parceiro = get_object_or_404(
                    Parceiro.objects.filter(pk__in=[p.pk for p in visiveis], ativo=True),
                    pk=request.POST.get("parceiro"),
                )
                _flash_resumo(
                    request,
                    "Parcial PDV",
                    enviar_parcial_pdv(parceiro, request.user, dados, nota=nota_envio),
                )
            return _voltar(request, "gestao_resultados", extra=_parcial_extra(request))
        if action == "enviar_acumulado_pdv" and _pode_enviar(request):
            parceiro = get_object_or_404(_parceiros(request), pk=request.POST.get("parceiro"))
            _flash_resumo(
                request,
                "Acumulado",
                enviar_acumulado_pdv(parceiro, request.user, ano=ano, mes=mes),
            )
            return _voltar(request, "gestao_resultados")
        if action == "enviar_acumulado_todos" and _pode_enviar(request):
            _flash_resumo(
                request,
                "Acumulado (todos)",
                enviar_acumulado_todos(visiveis, request.user, ano=ano, mes=mes),
            )
            return _voltar(request, "gestao_resultados")
        if action == "ativar_grupo_ranking_pp" and tem_acesso_interno(request.user):
            gerencia_atual = _gerencia_lote(request) or "PP"
            if gerencia_atual == "***":
                gerencia_atual = "PP"
            grupo_wa = _buscar_grupo_pp_wa(gerencia_atual, request.user)
            jid = (request.POST.get("jid") or "").strip() or (grupo_wa or {}).get("jid", "")
            nome = (request.POST.get("nome") or "").strip() or (grupo_wa or {}).get("name") or f"Parceiros_{gerencia_atual.upper()}_Nio"
            if not jid or "@g.us" not in jid:
                messages.error(
                    request,
                    "Não foi possível obter o JID do grupo. Abra Destinatários → Listar grupos WhatsApp.",
                )
            else:
                dest = _ativar_destinatario_ranking(jid, nome)
                messages.success(
                    request,
                    f"Grupo «{dest.nome}» ativado para o Ranking VB. Agora é só clicar em Enviar imagem no grupo.",
                )
            return _voltar(request, "gestao_resultados", extra="aba=ranking")
        if action == "enviar_ranking" and _pode_enviar(request):
            dest_raw = (request.POST.get("destinatario") or "").strip()
            dest_id = int(dest_raw) if dest_raw.isdigit() else None
            _flash_resumo(
                request,
                "Ranking VB",
                enviar_ranking(visiveis, request.user, destinatario_id=dest_id),
            )
            return _voltar(request, "gestao_resultados", extra="aba=ranking")

    acumulado = linhas_acumulado(visiveis, ano, mes)
    ranking = montar_ranking(visiveis)
    pracas_ativas = PracaBTU.objects.filter(ativo=True)
    aba = (request.GET.get("aba") or "parcial").strip().lower()
    if aba not in {"parcial", "acumulado", "ranking"}:
        aba = "parcial"
    gerencia_atual = _gerencia_lote(request) or "PP"
    if gerencia_atual == "***":
        gerencia_atual = "PP"
    grupos_ranking = list(_grupos_ranking(visiveis, request.user))
    grupo_pp_wa = _buscar_grupo_pp_wa(gerencia_atual, request.user) if not grupos_ranking else None
    parcial_sub = _parcial_sub(request)
    parcial_especialistas = []
    parcial_pdvs = []
    parcial_gerencia_linhas = []
    if parcial_dados:
        todos_grupos = agrupar_por_especialista(parcial_dados.get("linhas") or [])
        parcial_especialistas = todos_grupos
        ids_visiveis = {p.pk for p in visiveis}
        for linha in parcial_dados.get("linhas") or []:
            pid = linha.get("parceiro_id")
            if pid in ids_visiveis:
                parcial_pdvs.append(linha)
        parcial_pdvs.sort(key=lambda l: l.get("pdv", "").upper())
        if parcial_sub == "gerencia":
            parcial_gerencia_linhas = sorted(
                parcial_dados.get("linhas") or [],
                key=lambda l: (
                    -int(l.get("vendas") or 0),
                    -(l.get("pct_plano") if l.get("pct_plano") is not None else float("-inf")),
                    l.get("pdv", "").upper(),
                ),
            )
    ultimo_parcial = _ultimo_lote_ok(LoteImportacao.Tipo.PARCIAL, request)
    agora = timezone.localtime()
    legenda_envio = f"Vendas que entraram até {agora:%H}h{agora:%M}"
    return render(
        request,
        "gestao/resultados.html",
        {
            "aba": aba,
            "ano": ano,
            "mes": mes,
            "form": form,
            "form_btu": form_btu if _pode_importar(request) else None,
            "form_gdp": form_gdp if _pode_importar(request) else None,
            "acumulado": acumulado,
            "msg_acumulado": mensagem_acumulado_consolidada(acumulado),
            "ranking": ranking,
            "gaps_ranking": gaps_ranking(ranking),
            "grupos_ranking": grupos_ranking,
            "grupos_parcial": grupos_parcial,
            "parcial_dados": parcial_dados,
            "parcial_sub": parcial_sub,
            "parcial_especialistas": parcial_especialistas,
            "parcial_pdvs": parcial_pdvs,
            "parcial_gerencia_linhas": parcial_gerencia_linhas,
            "parcial_turno": rotulo_turno,
            "legenda_envio": legenda_envio,
            "parcial_horarios": HORARIOS_PARCIAL,
            "ultimo_parcial": ultimo_parcial,
            "ranking_grupo_padrao": _grupo_ranking_padrao(grupos_ranking, gerencia_atual),
            "grupo_pp_wa": grupo_pp_wa,
            "gerencia_atual": gerencia_atual,
            "pracas_btu": pracas_ativas,
            "pracas_btu_mg": pracas_ativas.filter(uf="MG").count(),
            "ultimo_gdp": _ultimo_lote_ok(LoteImportacao.Tipo.GDP, request),
            "ultima_importacao": ultimo_parcial,
            "pode_enviar": _pode_enviar(request),
            "pode_editar": _pode_importar(request),
            "eh_gestor": eh_gestor(request.user),
        },
    )


def _fpd_filtro(request) -> tuple[str, str]:
    ind = (request.GET.get("indicador") or request.POST.get("indicador") or "FPD").strip().upper()
    if ind not in INDICADORES:
        ind = "FPD"
    seg = (request.GET.get("segmento") or request.POST.get("segmento") or "todos").strip().lower()
    if seg not in SEGMENTOS:
        seg = "todos"
    return ind, seg


def _fpd_pdv_id(request) -> str:
    return (request.GET.get("pdv") or request.POST.get("pdv") or "").strip()


def _fpd_mes(request) -> str:
    raw = (request.GET.get("mes") or request.POST.get("mes") or "").strip()
    if raw.lower() == "todos" or not raw:
        return ""
    chave = mes_para_yyyymm(raw)
    if len(chave) == 6 and chave.isdigit():
        return chave
    return ""


def _fpd_meses_opcoes(relatorios) -> list[tuple[str, str]]:
    vistos = set(meses_janela_yyyymm())
    for rel in relatorios:
        for mes in (rel.detalhes or {}).get("meses") or []:
            chave = mes_para_yyyymm(mes.get("mes_yyyymm") or mes.get("mes"))
            if len(chave) == 6 and chave.isdigit():
                vistos.add(chave)
    return [(chave, rotulo_mes_venc(chave)) for chave in sorted(vistos)]


def _fpd_com_visao(relatorios, mes_venc: str):
    linhas = []
    for rel in relatorios:
        visao = visao_fpd(rel, mes_venc)
        if visao is None:
            continue
        rel.visao_percentual = visao["percentual"]
        rel.visao_abertas = visao["abertas"]
        rel.visao_total = visao["total"]
        rel.visao_mensagem = visao["mensagem"]
        linhas.append(rel)
    linhas.sort(key=lambda r: (-float(r.visao_percentual or 0), r.pdv_nome or ""))
    return linhas


def _fpd_extra(request) -> str:
    ind, seg = _fpd_filtro(request)
    extra = f"indicador={ind}&segmento={seg}&mes={_fpd_mes(request)}"
    pdv = _fpd_pdv_id(request)
    if pdv.isdigit():
        extra += f"&pdv={pdv}"
    return extra


def _fpd_parceiros_envio(request, visiveis, ind: str, seg: str):
    mes = _fpd_mes(request)
    ultimos_ids = (
        RelatorioFPD.objects.filter(
            parceiro__in=visiveis,
            indicador=ind,
            segmento=seg,
        )
        .values("parceiro_id")
        .annotate(ultimo_id=Max("id"))
        .values_list("ultimo_id", flat=True)
    )
    ids = [
        rel.parceiro_id
        for rel in RelatorioFPD.objects.filter(id__in=ultimos_ids)
        if visao_fpd(rel, mes)
    ]
    qs = visiveis.filter(id__in=ids)
    pdv = _fpd_pdv_id(request)
    if pdv.isdigit():
        qs = qs.filter(id=int(pdv))
    return qs


def _pode_email_fpd(request) -> bool:
    from gestao.messaging.email_smtp import smtp_configurado

    return tem_acesso_interno(request.user) and smtp_configurado()


def _lote_import_status_payload(lote: LoteImportacao | None) -> dict:
    if lote is None:
        return {
            "pending": False,
            "lote_id": None,
            "arquivo": "",
            "status": "idle",
            "progresso": 0,
            "etapa": "",
            "ok": None,
            "aviso": "",
            "erro": "",
            "pdvs": None,
            "relatorios": None,
            "vendas": None,
        }
    resumo = lote.resumo or {}
    status = (resumo.get("status") or ("ok" if lote.ok else "erro")).strip()
    pending = (not lote.ok) and status in {"enfileirado", "processando"}
    progresso = resumo.get("progresso")
    try:
        progresso = int(progresso) if progresso is not None else (100 if lote.ok else 0)
    except (TypeError, ValueError):
        progresso = 100 if lote.ok else 0
    vendas = resumo.get("vendas") if isinstance(resumo.get("vendas"), dict) else None
    osab = resumo.get("osab") if isinstance(resumo.get("osab"), dict) else {}
    pdvs = resumo.get("pdvs")
    if pdvs is None:
        pdvs = osab.get("pdvs")
    return {
        "pending": pending,
        "lote_id": lote.id,
        "arquivo": lote.arquivo_nome or "",
        "status": status,
        "progresso": max(0, min(100, progresso)),
        "etapa": (resumo.get("etapa") or "")[:160],
        "ok": lote.ok if status in {"ok", "erro"} or lote.ok else None,
        "aviso": (resumo.get("aviso") or lote.erro or "")[:500],
        "erro": (lote.erro or "")[:500] if status == "erro" or (not lote.ok and not pending) else "",
        "pdvs": pdvs,
        "relatorios": resumo.get("relatorios"),
        "vendas": vendas,
        "criado_em": lote.criado_em.isoformat() if lote.criado_em else "",
    }


def _import_status_json(tipo: str):
    from django.http import JsonResponse

    pendente = (
        LoteImportacao.objects.filter(
            tipo=tipo,
            ok=False,
            resumo__status__in=["enfileirado", "processando"],
        )
        .order_by("-criado_em")
        .first()
    )
    if pendente is not None:
        return JsonResponse(_lote_import_status_payload(pendente))
    ultimo = (
        LoteImportacao.objects.filter(tipo=tipo)
        .order_by("-criado_em")
        .first()
    )
    return JsonResponse(_lote_import_status_payload(ultimo))


@login_required
def fpd_import_status(request: HttpRequest) -> HttpResponse:
    return _import_status_json(LoteImportacao.Tipo.FPD)


@login_required
def osab_import_status(request: HttpRequest) -> HttpResponse:
    return _import_status_json(LoteImportacao.Tipo.OSAB)


@login_required
def importar_fpd_view(request: HttpRequest) -> HttpResponse:
    form = UploadBaseForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        arquivo = form.cleaned_data["arquivo"]
        try:
            from gestao.tasks import enfileirar_importacao_fpd

            lote = enfileirar_importacao_fpd(
                arquivo=arquivo,
                nome_arquivo=arquivo.name,
                user=request.user,
                gerencia=_gerencia_lote(request),
            )
            messages.success(
                request,
                f"FPD enfileirado: {lote.arquivo_nome}. Acompanhe o progresso no botão.",
            )
            return _voltar(request, "gestao_fpd", extra=_fpd_extra(request))
        except Exception as exc:
            _lote(request, LoteImportacao.Tipo.FPD, arquivo.name, False, {}, str(exc))
            messages.error(request, f"Falha ao enfileirar FPD: {exc}")
    return _render_fpd(request, form)


@login_required
def fpd_view(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        action = request.POST.get("action") or ""
        ind, seg = _fpd_filtro(request)
        mes = _fpd_mes(request)
        visiveis = _parceiros_fpd(request)
        rotulo_seg = ROTULO_SEGMENTO.get(seg, seg)
        if action == "enviar_pdv" and _pode_enviar(request):
            parceiro = get_object_or_404(visiveis, pk=request.POST.get("parceiro"))
            _flash_resumo(
                request,
                f"{ind} WhatsApp",
                enviar_fpd_pdv(
                    parceiro,
                    request.user,
                    indicador=ind,
                    segmento=seg,
                    canal="whatsapp",
                    mes_venc=mes,
                ),
            )
            return _voltar(request, "gestao_fpd", extra=_fpd_extra(request))
            
        if action == "reprocessar_cidades" and _pode_importar(request):
            from .pipelines.fpd import reprocessar_cidades_lote
            lotes = LoteImportacao.objects.filter(tipo=LoteImportacao.Tipo.FPD, ok=True)
            if lotes.exists():
                try:
                    qtd = 0
                    for lote in lotes:
                        qtd += reprocessar_cidades_lote(lote)
                    messages.success(request, f"Ranking de cidades reprocessado: {qtd} registros consolidados em {lotes.count()} arquivos.")
                except Exception as exc:
                    messages.error(request, f"Falha ao reprocessar cidades: {exc}")
            else:
                messages.warning(request, "Nenhum lote FPD encontrado para reprocessar.")
            return _voltar(request, "gestao_fpd", extra=_fpd_extra(request) + "&agrupamento=cidade")
            
        if action == "enviar_email_pdv" and _pode_email_fpd(request):
            parceiro = get_object_or_404(visiveis, pk=request.POST.get("parceiro"))
            _flash_resumo(
                request,
                f"{ind} e-mail",
                enviar_fpd_pdv(
                    parceiro,
                    request.user,
                    indicador=ind,
                    segmento=seg,
                    canal="email",
                    mes_venc=mes,
                ),
            )
            return _voltar(request, "gestao_fpd", extra=_fpd_extra(request))
        if action == "enviar_todos" and _pode_enviar(request):
            _enviar_todos_pdv(
                request,
                lambda p, user: enviar_fpd_pdv(
                    p, user, indicador=ind, segmento=seg, canal="whatsapp", mes_venc=mes
                ),
                _fpd_parceiros_envio(request, visiveis, ind, seg),
                f"{ind} · {rotulo_seg} (WhatsApp)",
            )
            return _voltar(request, "gestao_fpd", extra=_fpd_extra(request))
        if action == "enviar_email_todos" and _pode_email_fpd(request):
            _enviar_todos_pdv(
                request,
                lambda p, user: enviar_fpd_pdv(
                    p, user, indicador=ind, segmento=seg, canal="email", mes_venc=mes
                ),
                _fpd_parceiros_envio(request, visiveis, ind, seg),
                f"{ind} · {rotulo_seg} (e-mail)",
            )
            return _voltar(request, "gestao_fpd", extra=_fpd_extra(request))
        if _pode_importar(request) and request.FILES:
            return importar_fpd_view(request)
    return _render_fpd(request, UploadBaseForm() if _pode_importar(request) else None)


def _parceiros_fpd(request):
    """FPD usa o mesmo recorte Meus/Outros/Todos da Gestão (filtrado por gerência).

    Antes carregava todos os PDVs do sistema em ``escopo=outros``, o que com a
    base nacional estourava memória/timeout (500) ao montar os RelatorioFPD.
    """
    return parceiros_gestao(request.user, escopo_gestao(request))


def _render_fpd(request, form=None) -> HttpResponse:
    from django.conf import settings
    from tickets.models import Parceiro

    visiveis = _parceiros_fpd(request)
    indicador, segmento = _fpd_filtro(request)
    ultimos_ids = (
        RelatorioFPD.objects.filter(
            parceiro__in=visiveis,
            indicador=indicador,
            segmento=segmento,
        )
        .values("parceiro_id")
        .annotate(ultimo_id=Max("id"))
        .values_list("ultimo_id", flat=True)
    )
    relatorios = list(
        RelatorioFPD.objects.select_related("parceiro__especialista__perfil_staff", "lote")
        .filter(id__in=ultimos_ids)
        .order_by("-percentual", "pdv_nome")
    )
    pdv_raw = _fpd_pdv_id(request)
    pdv_filtro = int(pdv_raw) if pdv_raw.isdigit() else None
    mes_venc = _fpd_mes(request)
    mes_tratar = mes_tratar_yyyymm()
    com_visao = _fpd_com_visao(relatorios, mes_venc)
    if pdv_filtro is not None:
        if any(r.parceiro_id == pdv_filtro for r in relatorios):
            visiveis_rel = [r for r in com_visao if r.parceiro_id == pdv_filtro]
        else:
            pdv_filtro = None
            visiveis_rel = com_visao
    else:
        visiveis_rel = com_visao
        
    agrupamento = request.GET.get("agrupamento", "pdv")
    relatorios_cidade = []
    relatorios_agrupados = []
    
    visiveis_parceiros_ids = [r.parceiro_id for r in visiveis_rel if r.parceiro_id]
    
    if agrupamento == "cidade":
        from collections import defaultdict
        from django.db.models import Q, Sum
        
        lote_parceiros = defaultdict(list)
        for r in visiveis_rel:
            if r.parceiro_id:
                lote_parceiros[r.lote_id].append(r.parceiro_id)
                
        q_objects = Q()
        for lote_id, parceiros_ids in lote_parceiros.items():
            q_objects |= Q(lote_id=lote_id, parceiro_id__in=parceiros_ids)
            
        if q_objects:
            cidades_qs = (
                RelatorioFPDCidade.objects
                .filter(q_objects)
                .filter(
                    indicador=indicador,
                    segmento=segmento,
                    mes=mes_venc,
                )
                .values("cidade")
                .annotate(
                    total_f=Sum("total_faturas"),
                    total_a=Sum("total_abertas"),
                )
            )
            relatorios_cidade = []
            for item in cidades_qs:
                total_f = item["total_f"] or 0
                total_a = item["total_a"] or 0
                perc = (total_a / total_f * 100) if total_f else 0
                relatorios_cidade.append({
                    "cidade": item["cidade"],
                    "total_faturas": total_f,
                    "total_abertas": total_a,
                    "percentual": perc,
                })
            relatorios_cidade.sort(key=lambda x: (-x["percentual"], x["cidade"]))
        else:
            relatorios_cidade = []
    elif agrupamento in ("especialista", "gerencia"):
        from collections import defaultdict
        
        grupos = defaultdict(lambda: {"total_abertas": 0, "total_faturas": 0})
        col_gerencia = None
        
        for r in visiveis_rel:
            esp = r.parceiro.especialista if r.parceiro_id else None
            if agrupamento == "especialista":
                chave = ((esp.get_full_name() or esp.username) if esp else "") or "Sem Especialista"
            else:
                detalhes = r.detalhes or {}
                if col_gerencia is None:
                    cols = detalhes.get("base_colunas", []) or []
                    for c in cols:
                        if c.upper() in ("GERENCIA", "GERÊNCIA", "NM_GC", "NOME_GC"):
                            col_gerencia = c
                            break
                    if col_gerencia is None:
                        col_gerencia = "_not_found"

                if col_gerencia != "_not_found" and detalhes.get("base"):
                    chave = str(detalhes["base"][0].get(col_gerencia, "Sem Gerência")).strip()
                    if not chave or chave.lower() == "nan":
                        chave = "Sem Gerência"
                else:
                    chave = "Sem Gerência"
            
            grupos[chave]["nome"] = chave
            grupos[chave]["total_abertas"] += r.visao_abertas
            grupos[chave]["total_faturas"] += r.visao_total
            
        for data in grupos.values():
            data["percentual"] = (data["total_abertas"] / data["total_faturas"] * 100) if data["total_faturas"] else 0
            relatorios_agrupados.append(data)
            
        relatorios_agrupados.sort(key=lambda x: (-x["percentual"], x["nome"]))

    if form is not None:
        form.fields["arquivo"].label = ""
        form.fields["arquivo"].widget.attrs.update(
            {"accept": ".xlsx,.xls,.xlsb", "title": "Planilha FPD/SPD/TPD"}
        )
    return render(
        request,
        "gestao/fpd.html",
        {
            "form": form,
            "agrupamento": agrupamento,
            "relatorios": visiveis_rel,
            "relatorios_cidade": relatorios_cidade,
            "relatorios_agrupados": relatorios_agrupados,
            "relatorios_opcoes": relatorios,
            "pdv_filtro": pdv_filtro,
            "indicador": indicador,
            "segmento": segmento,
            "mes_venc": mes_venc,
            "mes_tratar": mes_tratar,
            "meses_opcoes": _fpd_meses_opcoes(relatorios),
            "rotulo_mes": rotulo_mes_venc(mes_venc),
            "indicadores": INDICADORES,
            "segmentos": [(s, ROTULO_SEGMENTO[s]) for s in SEGMENTOS],
            "rotulo_indicador": ROTULO_INDICADOR[indicador],
            "rotulo_segmento": ROTULO_SEGMENTO[segmento],
            "fpd_limite": float(getattr(settings, "FPD_PERCENTUAL_CRITICO", 30)),
            "pode_importar": _pode_importar(request),
            "pode_enviar": _pode_enviar(request),
            "pode_email": _pode_email_fpd(request),
            "ultima_importacao": _ultimo_lote_ok(LoteImportacao.Tipo.FPD, request),
            "lote_pendente_fpd": (
                LoteImportacao.objects.filter(
                    tipo=LoteImportacao.Tipo.FPD,
                    ok=False,
                    resumo__status__in=["enfileirado", "processando"],
                )
                .order_by("-criado_em")
                .first()
            ),
            "ultimo_lote_fpd": (
                LoteImportacao.objects.filter(tipo=LoteImportacao.Tipo.FPD)
                .order_by("-criado_em")
                .first()
            ),
        },
    )


@login_required
def importar_churn_view(request: HttpRequest) -> HttpResponse:
    form = UploadBaseForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        arquivo = form.cleaned_data["arquivo"]
        try:
            resumo = processar_churn(arquivo, arquivo.name)
            _lote(
                request,
                LoteImportacao.Tipo.CHURN,
                arquivo.name,
                True,
                resumo,
                arquivo=arquivo,
            )
            messages.success(
                request,
                f"Churn processado: {resumo['pdvs']} PDV(s), {resumo['linhas']} safras. "
                "Reenvie o WhatsApp para anexar a base detalhada (VOL/NÃO VOL e M3/M6).",
            )
            return _voltar(request, "gestao_churn")
        except Exception as exc:
            _lote(request, LoteImportacao.Tipo.CHURN, arquivo.name, False, {}, str(exc))
            messages.error(request, f"Falha ao importar Churn: {exc}")
    return _render_churn(request, form)


@login_required
def churn_view(request: HttpRequest) -> HttpResponse:
    if request.method == "POST" and request.POST.get("action") == "gross":
        return gross_salvar(request)
    if request.method == "POST" and request.POST.get("action") == "enviar_pdv" and _pode_enviar(request):
        parceiro = get_object_or_404(_parceiros(request), pk=request.POST.get("parceiro"))
        _flash_resumo(request, "Churn", enviar_churn_pdv(parceiro, request.user))
        return _voltar(request, "gestao_churn")
    if request.method == "POST" and request.POST.get("action") == "enviar_todos" and _pode_enviar(request):
        ids = (
            HistoricoChurn.objects.filter(parceiro__in=_parceiros(request))
            .exclude(mensagem="")
            .values_list("parceiro_id", flat=True)
            .distinct()
        )
        _enviar_todos_pdv(
            request,
            enviar_churn_pdv,
            _parceiros(request).filter(id__in=ids),
            "Churn (todos)",
        )
        return _voltar(request, "gestao_churn")
    if request.method == "POST" and _pode_importar(request) and request.FILES:
        return importar_churn_view(request)
    return _render_churn(request, UploadBaseForm() if _pode_importar(request) else None)


@login_required
def gross_salvar(request: HttpRequest) -> HttpResponse:
    form = GrossForm(request.POST)
    if form.is_valid():
        GrossMensal.objects.update_or_create(
            parceiro=form.cleaned_data["parceiro"],
            anomes=form.cleaned_data["anomes"],
            defaults={"gross": form.cleaned_data["gross"]},
        )
        messages.success(request, "Gross mensal salvo.")
    else:
        messages.error(request, "Não foi possível salvar o gross. Verifique AAAAMM e o valor.")
    return _voltar(request, "gestao_churn")


def _render_churn(request, form):
    from .periodo import rotulo_mx

    visiveis = _parceiros(request)
    ultima = (
        HistoricoChurn.objects.filter(parceiro__in=visiveis)
        .order_by("-data_analise")
        .values_list("data_analise", flat=True)
        .first()
    )
    historico = HistoricoChurn.objects.select_related("parceiro__especialista").none()
    if ultima:
        historico = HistoricoChurn.objects.select_related("parceiro__especialista").filter(
            data_analise=ultima, parceiro__in=visiveis
        )
    historico = list(historico)
    for row in historico:
        row.marcacao_mx = rotulo_mx(row.anomes_gross, row.data_analise)
        row.churn_nao_vol = max(0, int(row.churn or 0) - int(row.churn_vol or 0))
    mensagens = []
    vistos = set()
    for row in historico:
        if row.parceiro_id in vistos:
            continue
        if row.mensagem:
            mensagens.append(row)
            vistos.add(row.parceiro_id)
    base_detalhada_ok = any(bool(m.detalhes) for m in mensagens)
    return render(
        request,
        "gestao/churn.html",
        {
            "form": form,
            "gross_form": GrossForm() if _pode_importar(request) else None,
            "historico": historico,
            "mensagens": mensagens,
            "base_detalhada_ok": base_detalhada_ok,
            "gross": GrossMensal.objects.select_related("parceiro").filter(parceiro__in=visiveis).order_by("-anomes")[:40],
            "pode_importar": _pode_importar(request),
            "pode_enviar": _pode_enviar(request),
            "ultima_importacao": _ultimo_lote_ok(LoteImportacao.Tipo.CHURN, request),
        },
    )


@login_required
def importar_comissionamento_view(request: HttpRequest) -> HttpResponse:
    form = UploadBaseForm(request.POST or None, request.FILES or None)
    enviar = bool(request.POST.get("enviar_whatsapp"))
    if request.method == "POST" and form.is_valid():
        arquivo = form.cleaned_data["arquivo"]
        lote, pendente = _reservar_lote_comissionamento(request, arquivo.name)
        if lote is None and pendente is not None:
            quem = ""
            if pendente.criado_por_id:
                quem = (
                    pendente.criado_por.get_full_name()
                    or pendente.criado_por.username
                    or ""
                ).strip()
            quando = (
                timezone.localtime(pendente.criado_em).strftime("%d/%m/%Y %H:%M")
                if pendente.criado_em
                else ""
            )
            detalhe = f" ({quem}" + (f", {quando}" if quando else "") + ")" if quem or quando else ""
            messages.error(
                request,
                f"Já há uma importação de comissionamento em andamento"
                f"{detalhe}: {pendente.arquivo_nome}. "
                "Aguarde concluir — o ciclo vale para todas as gerências.",
            )
            return _voltar(request, "gestao_comissionamento")
        assert lote is not None
        try:
            resumo = processar_comissionamento(arquivo, arquivo.name, lote)
            resumo = dict(resumo or {})
            resumo["status"] = "ok"
            resumo["progresso"] = 100
            resumo["etapa"] = "Concluído"
            lote.ok = True
            lote.erro = ""
            lote.resumo = resumo
            lote.save(update_fields=["ok", "erro", "resumo"])
            messages.success(
                request,
                f"Comissionamento: {resumo['pdvs']} PDV(s) gerado(s)"
                f" ({resumo['sem_linhas']} sem linhas / {resumo['pdvs_configurados']} configurados). "
                "Ciclo disponível para todas as gerências.",
            )
            sem_cad = resumo.get("razoes_sem_cadastro") or []
            if sem_cad:
                n = int(resumo.get("razoes_sem_cadastro_n") or len(sem_cad))
                amostra = ", ".join(sem_cad[:8])
                extra = f" (+{n - 8} outras)" if n > 8 else ""
                messages.warning(
                    request,
                    f"{n} razão(ões) na planilha sem PDV cadastrado/casado: {amostra}{extra}. "
                    "Confira razão social / nome do parceiro ou aliases.",
                )
            if enviar and resumo["pdvs"]:
                _flash_resumo(
                    request,
                    "Envio comissionamento",
                    enviar_comissionamento_lote(
                        lote.id, request.user, parceiros=_parceiros(request)
                    ),
                )
            return _voltar(request, "gestao_comissionamento")
        except Exception as exc:
            resumo = dict(lote.resumo or {})
            resumo["status"] = "erro"
            resumo["etapa"] = "Falha"
            lote.ok = False
            lote.erro = str(exc)
            lote.resumo = resumo
            lote.save(update_fields=["ok", "erro", "resumo"])
            messages.error(request, f"Falha no comissionamento: {exc}")
    return _render_comissionamento(request, form)


@login_required
def _voltar_comissionamento(request: HttpRequest) -> HttpResponse:
    """Mantém escopo e o lote exibido/enviado para permitir reenvio de ciclos anteriores."""
    extra = ""
    lote = (request.POST.get("lote") or request.GET.get("lote") or "").strip()
    if lote.isdigit():
        extra = f"lote={lote}"
    return _voltar(request, "gestao_comissionamento", extra)


def comissionamento_view(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        action = request.POST.get("action") or ""
        if action == "enviar_email_especialista":
            rel_id = request.POST.get("relatorio_id")
            visiveis = _parceiros(request)
            rel = get_object_or_404(
                RelatorioComissionamento.objects.select_related("parceiro__especialista")
                .filter(parceiro__in=visiveis),
                pk=rel_id,
            )
            ok, msg_retorno = enviar_comissionamento_email_especialista(rel, request.user)
            if ok:
                messages.success(request, msg_retorno)
            else:
                messages.error(request, msg_retorno)
            return _voltar_comissionamento(request)
        if action == "enviar_pdv" and _pode_enviar(request):
            visiveis = _parceiros(request)
            parceiro = get_object_or_404(visiveis, pk=request.POST.get("parceiro"))
            relatorio = None
            rel_id = (request.POST.get("relatorio_id") or "").strip()
            if rel_id.isdigit():
                relatorio = get_object_or_404(
                    RelatorioComissionamento.objects.select_related(
                        "parceiro__especialista", "lote"
                    ).filter(parceiro__in=visiveis, parceiro=parceiro),
                    pk=int(rel_id),
                )
            _flash_resumo(
                request,
                "Comissionamento",
                enviar_comissionamento_pdv(
                    parceiro, request.user, relatorio=relatorio
                ),
            )
            return _voltar_comissionamento(request)
        if action in {"enviar_lote", "enviar_lote_whatsapp"} and _pode_enviar(request):
            lote_id = request.POST.get("lote")
            if not lote_id:
                messages.error(request, "Informe o lote.")
            else:
                _flash_resumo(
                    request,
                    "Comissionamento (lote WhatsApp)",
                    enviar_comissionamento_lote(
                        int(lote_id), request.user, parceiros=_parceiros(request)
                    ),
                )
            return _voltar_comissionamento(request)
        if action == "enviar_lote_email":
            lote_id = request.POST.get("lote")
            if not lote_id:
                messages.error(request, "Informe o lote.")
            else:
                _flash_resumo(
                    request,
                    "Comissionamento (lote E-mail)",
                    enviar_comissionamento_lote_email(
                        int(lote_id), request.user, parceiros=_parceiros(request)
                    ),
                )
            return _voltar_comissionamento(request)
        if _pode_importar(request) and request.FILES:
            return importar_comissionamento_view(request)
    return _render_comissionamento(
        request, UploadBaseForm() if _pode_importar(request) else None
    )


@login_required
def comissionamento_download_view(request: HttpRequest, pk: int) -> HttpResponse:
    visiveis = _parceiros(request)
    rel = get_object_or_404(
        RelatorioComissionamento.objects.filter(parceiro__in=visiveis),
        pk=pk,
    )
    if not rel.arquivo:
        raise Http404("Planilha não encontrada.")
    try:
        with rel.arquivo.open("rb") as f:
            conteudo = f.read()
    except Exception as exc:
        raise Http404(f"Erro ao ler planilha: {exc}")

    from pathlib import Path
    import re

    raw_name = Path(rel.arquivo.name).name or f"comissionamento_{rel.pdv_nome}.xlsx"
    stem = Path(raw_name).stem
    stem_limpo = re.sub(r"(_[a-zA-Z0-9]{7})+$", "", stem)
    nome = f"{stem_limpo}.xlsx" if stem_limpo else f"comissionamento_{rel.pdv_nome}.xlsx"

    resp = HttpResponse(
        conteudo,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resp["Content-Disposition"] = f'attachment; filename="{nome}"'
    return resp


def _render_comissionamento(request, form):
    from .messaging.envio import formatar_mensagem_comissionamento

    visiveis = _parceiros(request)
    visiveis_ids = set(visiveis.values_list("id", flat=True))
    lote_pendente = _lote_comissionamento_pendente()
    lotes = list(_lotes_comissionamento(ok=True).order_by("-criado_em", "-id")[:15])

    lote_req = request.GET.get("lote")
    lote_ativo_id = None
    ids_ok = {l.id for l in lotes}
    if lote_req and lote_req.isdigit() and int(lote_req) in ids_ok:
        lote_ativo_id = int(lote_req)
    elif lotes:
        lote_ativo_id = lotes[0].id

    qs_rel = RelatorioComissionamento.objects.select_related(
        "parceiro__especialista", "lote"
    ).filter(parceiro__in=visiveis)

    if lote_ativo_id:
        qs_rel = qs_rel.filter(lote_id=lote_ativo_id)

    relatorios = list(qs_rel[:80])
    for r in relatorios:
        msg_formatada = formatar_mensagem_comissionamento(r)
        if msg_formatada and msg_formatada != r.mensagem:
            r.mensagem = msg_formatada
            r.save(update_fields=["mensagem"])

    # PDVs gerados no lote mas fora do escopo atual (ex.: Meus vs carteira do Maxwell).
    ocultos_escopo: list[str] = []
    if lote_ativo_id and escopo_gestao(request) != "todos":
        fora = (
            RelatorioComissionamento.objects.filter(lote_id=lote_ativo_id)
            .exclude(parceiro_id__in=visiveis_ids)
            .select_related("parceiro__especialista")
            .order_by("pdv_nome")
        )
        for r in fora[:20]:
            esp = ""
            if r.parceiro and r.parceiro.especialista:
                esp = (
                    r.parceiro.especialista.get_full_name()
                    or r.parceiro.especialista.username
                ).strip()
            ocultos_escopo.append(f"{r.pdv_nome}" + (f" ({esp})" if esp else ""))

    mapa_completo = mapa_pdv_razoes()
    mapa_razoes = {
        pid: info for pid, info in mapa_completo.items() if pid in visiveis_ids
    }

    # Com trava ativa, não oferecer novo upload (form some / banner explica).
    form_upload = None if lote_pendente else form

    return render(
        request,
        "gestao/comissionamento.html",
        {
            "form": form_upload,
            "relatorios": relatorios,
            "lotes": lotes,
            "lote_ativo": lote_ativo_id,
            "lote_pendente": lote_pendente,
            "mapa_razoes": mapa_razoes,
            "ocultos_escopo": ocultos_escopo,
            "pode_importar": _pode_importar(request),
            "pode_enviar": _pode_enviar(request),
            "syncwa_ok": syncwa_configurado(),
            "ultima_importacao": _ultimo_lote_comissionamento_ok(),
        },
    )


@login_required
def importar_tarefas_view(request: HttpRequest) -> HttpResponse:
    form = UploadBaseForm(request.POST or None, request.FILES or None)
    enviar = bool(request.POST.get("enviar_whatsapp"))
    if request.method == "POST" and form.is_valid():
        arquivo = form.cleaned_data["arquivo"]
        lote = _lote(request, LoteImportacao.Tipo.TAREFAS, arquivo.name, True, {})
        try:
            resumo = processar_tarefas(arquivo, arquivo.name, lote)
            lote.resumo = resumo
            lote.save(update_fields=["resumo"])
            messages.success(
                request,
                f"Tarefas ({resumo.get('indicador')}): {resumo.get('relatorios', 0)} relatório(s).",
            )
            if enviar and resumo.get("relatorios"):
                _flash_resumo(
                    request,
                    "Envio tarefas",
                    enviar_tarefas_lote(
                        lote.id, request.user, parceiros=_parceiros(request)
                    ),
                )
            return _voltar(request, "gestao_tarefas")
        except Exception as exc:
            lote.ok = False
            lote.erro = str(exc)
            lote.save(update_fields=["ok", "erro"])
            messages.error(request, f"Falha em Tarefas: {exc}")
    return _render_tarefas(request, form)


@login_required
def tarefas_view(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        action = request.POST.get("action") or ""
        if action == "enviar" and request.POST.get("relatorio") and _pode_enviar(request):
            rel = _relatorio_escopo(request, RelatorioTarefa, request.POST.get("relatorio"))
            _flash_resumo(request, "Tarefas", enviar_tarefa(rel, request.user))
            return _voltar(request, "gestao_tarefas")
        if action == "enviar_lote" and request.POST.get("lote") and _pode_enviar(request):
            _flash_resumo(
                request,
                "Tarefas (lote)",
                enviar_tarefas_lote(
                    int(request.POST.get("lote")),
                    request.user,
                    parceiros=_parceiros(request),
                ),
            )
            return _voltar(request, "gestao_tarefas")
        if action == "enviar_todos" and _pode_enviar(request):
            _flash_resumo(
                request,
                "Tarefas (todos)",
                enviar_tarefas_todos(_parceiros(request), request.user),
            )
            return _voltar(request, "gestao_tarefas")
        if _pode_importar(request) and request.FILES:
            return importar_tarefas_view(request)
    return _render_tarefas(request, UploadBaseForm() if _pode_importar(request) else None)


def _render_tarefas(request, form):
    visiveis, filtro = _filtro_relatorios(request)
    relatorios = RelatorioTarefa.objects.select_related("parceiro__especialista", "lote").filter(
        filtro
    )[:80]
    lotes = _lotes_gerencia(request, LoteImportacao.Tipo.TAREFAS)[:15]
    return render(
        request,
        "gestao/tarefas.html",
        {
            "form": form,
            "relatorios": relatorios,
            "lotes": lotes,
            "pode_importar": _pode_importar(request),
            "pode_enviar": _pode_enviar(request),
            "syncwa_ok": syncwa_configurado(),
            "ultima_importacao": _ultimo_lote_ok(LoteImportacao.Tipo.TAREFAS, request),
        },
    )


@login_required
def importar_venda_indevida_view(request: HttpRequest) -> HttpResponse:
    form = UploadBaseForm(request.POST or None, request.FILES or None)
    enviar = bool(request.POST.get("enviar_whatsapp"))
    if request.method == "POST" and form.is_valid():
        arquivo = form.cleaned_data["arquivo"]
        lote = _lote(request, LoteImportacao.Tipo.VENDA_INDEVIDA, arquivo.name, True, {})
        try:
            resumo = processar_venda_indevida(arquivo, arquivo.name, lote)
            lote.resumo = resumo
            lote.save(update_fields=["resumo"])
            messages.success(
                request,
                f"Venda indevida: {resumo['pdvs']} PDV(s), {resumo['total_linhas']} linha(s).",
            )
            if enviar:
                _flash_resumo(
                    request,
                    "Envio VI",
                    enviar_venda_indevida_lote(lote.id, request.user, parceiros=_parceiros(request)),
                )
            return _voltar(request, "gestao_venda_indevida")
        except Exception as exc:
            lote.ok = False
            lote.erro = str(exc)
            lote.save(update_fields=["ok", "erro"])
            messages.error(request, f"Falha em Venda indevida: {exc}")
    return _render_venda_indevida(request, form)


@login_required
def venda_indevida_view(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        action = request.POST.get("action") or ""
        if action == "enviar" and request.POST.get("relatorio") and _pode_enviar(request):
            rel = _relatorio_escopo(
                request, RelatorioVendaIndevida, request.POST.get("relatorio")
            )
            _flash_resumo(request, "Venda indevida", enviar_venda_indevida(rel, request.user))
            return _voltar(request, "gestao_venda_indevida")
        if action == "enviar_lote" and request.POST.get("lote") and _pode_enviar(request):
            _flash_resumo(
                request,
                "VI (lote)",
                enviar_venda_indevida_lote(
                    int(request.POST.get("lote")),
                    request.user,
                    parceiros=_parceiros(request),
                ),
            )
            return _voltar(request, "gestao_venda_indevida")
        if _pode_importar(request) and request.FILES:
            return importar_venda_indevida_view(request)
    return _render_venda_indevida(
        request, UploadBaseForm() if _pode_importar(request) else None
    )


def _render_venda_indevida(request, form):
    visiveis, filtro = _filtro_relatorios(request)
    relatorios = RelatorioVendaIndevida.objects.select_related("parceiro__especialista", "lote").filter(
        filtro
    )[:80]
    lotes = _lotes_gerencia(request, LoteImportacao.Tipo.VENDA_INDEVIDA)[:15]
    return render(
        request,
        "gestao/venda_indevida.html",
        {
            "form": form,
            "relatorios": relatorios,
            "lotes": lotes,
            "pode_importar": _pode_importar(request),
            "pode_enviar": _pode_enviar(request),
            "syncwa_ok": syncwa_configurado(),
            "ultima_importacao": _ultimo_lote_ok(LoteImportacao.Tipo.VENDA_INDEVIDA, request),
        },
    )


@login_required
def importar_recompra_view(request: HttpRequest) -> HttpResponse:
    form = UploadBaseForm(request.POST or None, request.FILES or None)
    enviar = bool(request.POST.get("enviar_whatsapp"))
    if request.method == "POST" and form.is_valid():
        arquivo = form.cleaned_data["arquivo"]
        lote = _lote(request, LoteImportacao.Tipo.RECOMPRA, arquivo.name, True, {})
        try:
            resumo = processar_recompra(arquivo, arquivo.name, lote)
            lote.resumo = resumo
            lote.save(update_fields=["resumo"])
            messages.success(
                request,
                f"Recompra: {resumo['pdvs']} PDV(s), {resumo['total_linhas']} linha(s).",
            )
            if enviar:
                _flash_resumo(
                    request,
                    "Envio recompra",
                    enviar_recompra_lote(
                        lote.id, request.user, parceiros=_parceiros(request)
                    ),
                )
            return _voltar(request, "gestao_recompra")
        except Exception as exc:
            lote.ok = False
            lote.erro = str(exc)
            lote.save(update_fields=["ok", "erro"])
            messages.error(request, f"Falha em Recompra: {exc}")
    return _render_recompra(request, form)


@login_required
def recompra_view(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        action = request.POST.get("action") or ""
        if action == "enviar" and request.POST.get("relatorio") and _pode_enviar(request):
            rel = _relatorio_escopo(request, RelatorioRecompra, request.POST.get("relatorio"))
            _flash_resumo(request, "Recompra", enviar_recompra(rel, request.user))
            return _voltar(request, "gestao_recompra")
        if action == "enviar_lote" and request.POST.get("lote") and _pode_enviar(request):
            _flash_resumo(
                request,
                "Recompra (lote)",
                enviar_recompra_lote(
                    int(request.POST.get("lote")),
                    request.user,
                    parceiros=_parceiros(request),
                ),
            )
            return _voltar(request, "gestao_recompra")
        if _pode_importar(request) and request.FILES:
            return importar_recompra_view(request)
    return _render_recompra(request, UploadBaseForm() if _pode_importar(request) else None)


def _render_recompra(request, form):
    visiveis, filtro = _filtro_relatorios(request)
    relatorios = RelatorioRecompra.objects.select_related("parceiro__especialista", "lote").filter(
        filtro
    )[:80]
    lotes = _lotes_gerencia(request, LoteImportacao.Tipo.RECOMPRA)[:15]
    return render(
        request,
        "gestao/recompra.html",
        {
            "form": form,
            "relatorios": relatorios,
            "lotes": lotes,
            "pode_importar": _pode_importar(request),
            "pode_enviar": _pode_enviar(request),
            "syncwa_ok": syncwa_configurado(),
            "ultima_importacao": _ultimo_lote_ok(LoteImportacao.Tipo.RECOMPRA, request),
        },
    )


@login_required
def configs_view(request: HttpRequest) -> HttpResponse:
    ano, mes = periodo_ativo()
    parceiros = list(_parceiros(request))
    form_import = UploadBaseForm() if _pode_importar(request) else None
    aba = (request.GET.get("aba") or "metas").strip().lower()
    if aba not in ("importar", "calendario", "comissao", "metas"):
        aba = "metas"
    if aba == "importar" and not form_import:
        aba = "metas"
    aba_qs = f"aba={aba}"
    if request.method == "POST":
        action = request.POST.get("action") or "salvar"
        post_aba = (request.POST.get("aba") or aba).strip().lower()
        if post_aba in ("importar", "calendario", "comissao", "metas"):
            aba_qs = f"aba={post_aba}"
        if action == "importar_metas":
            if not _pode_importar(request):
                messages.error(request, "Sem permissão para importar metas.")
                return _voltar(request, "gestao_configs", aba_qs)
            form_import = UploadBaseForm(
                request.POST, request.FILES, extensoes=[".xlsx", ".xlsb", ".xls"]
            )
            if form_import.is_valid():
                arquivo = form_import.cleaned_data["arquivo"]
                try:
                    resumo = processar_metas(arquivo, arquivo.name, ano, mes)
                    _lote(request, LoteImportacao.Tipo.METAS, arquivo.name, True, resumo)
                    du = ""
                    if resumo.get("du_vl") is not None:
                        du = f" DU VL {resumo['du_vl']:.2f} · DU Gross {resumo['du_gross']:.2f}."
                    extra = ""
                    if resumo.get("sem_cadastro_n"):
                        extra = (
                            f" {resumo['sem_cadastro_n']} PDV(s) da base sem cadastro"
                            f" (ex.: {', '.join(resumo['sem_cadastro'][:5])})."
                        )
                    messages.success(
                        request,
                        f"Metas {mes:02d}/{ano}: {resumo['atualizados']} PDV(s) atualizados."
                        f"{du}{extra}",
                    )
                    return _voltar(request, "gestao_configs", aba_qs)
                except Exception as exc:
                    _lote(request, LoteImportacao.Tipo.METAS, arquivo.name, False, {}, str(exc))
                    messages.error(request, f"Falha ao importar metas: {exc}")
            else:
                messages.error(request, "Selecione o acompanhamento semanal (.xlsb ou .xlsx).")
            return _voltar(request, "gestao_configs", aba_qs)
        if action == "importar_du_consolidado":
            if not _pode_importar(request):
                messages.error(request, "Sem permissão para importar DU.")
                return _voltar(request, "gestao_configs", aba_qs)
            form_du = UploadBaseForm(
                request.POST, request.FILES, extensoes=[".xlsx", ".xlsb", ".xls"]
            )
            if form_du.is_valid():
                arquivo = form_du.cleaned_data["arquivo"]
                try:
                    resumo = aplicar_du_consolidado(arquivo, arquivo.name, ano, mes)
                    messages.success(
                        request,
                        f"DU consolidado {mes:02d}/{ano}: VL {resumo['du_vl']:.2f} · "
                        f"Gross {resumo['du_gross']:.2f}. Aplicado em {resumo['pdvs_atualizados']} PDV(s).",
                    )
                    return _voltar(request, "gestao_configs", "aba=calendario")
                except Exception as exc:
                    messages.error(request, f"Falha ao importar DU consolidado: {exc}")
            else:
                messages.error(request, "Selecione o Consolidado_DU (.xlsx).")
            return _voltar(request, "gestao_configs", "aba=calendario")

        salvando_metas = (request.POST.get("aba") or aba) == "metas" and action in {
            "salvar",
            "",
        }
        if action in {
            "salvar_politica",
            "salvar_calendario",
            "add_feriado",
            "del_feriado",
        }:
            if not eh_gestor(request.user):
                messages.error(request, "Só o admin altera política e calendário.")
                return _voltar(request, "gestao_configs", aba_qs)
        elif salvando_metas:
            if not tem_acesso_interno(request.user):
                messages.error(request, "Sem permissão para alterar metas.")
                return _voltar(request, "gestao_configs", "aba=metas")
        elif not eh_gestor(request.user):
            messages.error(request, "Só o admin altera metas, política e calendário.")
            return _voltar(request, "gestao_configs", aba_qs)

        if action == "salvar_politica":
            politica = PoliticaComissao.vigente()
            campos = [
                "comissao_400",
                "comissao_400_btu",
                "comissao_500",
                "comissao_500_btu",
                "comissao_600",
                "comissao_600_btu",
                "comissao_800",
                "comissao_800_btu",
                "comissao_1000",
                "comissao_1000_btu",
                "comissao_1000_mesh",
                "comissao_1000_mesh_btu",
                "comissao_fixo",
                "comissao_globoplay_anuncios",
                "comissao_globoplay_premium",
                "comissao_max",
                "comissao_paramount",
                "bonus_m10",
            ]
            for campo in campos:
                if campo in request.POST:
                    setattr(politica, campo, int(request.POST.get(campo) or 0))
            politica.save()
            n = aplicar_politica_nos_pdvs(politica, ano, mes)
            messages.success(
                request,
                f"Política PAP salva. Comissões 500/800/1Gb copiadas para {n} PDV(s) do período.",
            )
            return _voltar(request, "gestao_configs", "aba=comissao")
        if action == "salvar_calendario":
            salvar_calendario_lote(
                request.POST.getlist("dia_id"),
                request.POST.getlist("peso_vl"),
                request.POST.getlist("peso_gross"),
                request.POST.getlist("observacao_dia"),
            )
            n = aplicar_du_pdvs(ano, mes)
            tot = totais_mes(ano, mes)
            messages.success(
                request,
                f"Calendário DU {mes:02d}/{ano}: VL {tot['du_vl']:.2f} · Gross {tot['du_gross']:.2f}. "
                f"Aplicado em {n} PDV(s).",
            )
            return _voltar(request, "gestao_configs", "aba=calendario")
        if action == "add_feriado":
            raw = (request.POST.get("feriado_data") or "").strip()
            desc = (request.POST.get("feriado_desc") or "Feriado").strip()
            try:
                partes = raw.replace("/", "-").split("-")
                if len(partes) == 3 and len(partes[0]) == 4:
                    dia = date(int(partes[0]), int(partes[1]), int(partes[2]))
                else:
                    dia = date(int(partes[2]), int(partes[1]), int(partes[0]))
                marcar_feriado(dia, desc)
                aplicar_du_pdvs(ano, mes)
                messages.success(request, f"Feriado {dia.strftime('%d/%m/%Y')} com peso 0.")
            except (TypeError, ValueError, IndexError):
                messages.error(request, "Informe a data do feriado (dd/mm/aaaa).")
            return _voltar(request, "gestao_configs", "aba=calendario")
        if action == "del_feriado":
            try:
                desmarcar_feriado(int(request.POST.get("feriado_id") or 0))
                aplicar_du_pdvs(ano, mes)
                messages.success(request, "Feriado removido e o dia voltou ao peso padrão.")
            except (TypeError, ValueError):
                messages.error(request, "Não foi possível remover o feriado.")
            return _voltar(request, "gestao_configs", "aba=calendario")
        du_padrao = defaults_osab(ano, mes)
        for p in parceiros:
            prefix = f"p{p.id}_"
            meta_v = int(request.POST.get(prefix + "meta_vendedores") or 0)
            MetaCapilaridade.objects.update_or_create(
                parceiro=p, ano=ano, mes=mes, defaults={"meta_vendedores": meta_v}
            )
            du_vl = _float_form(request.POST.get(prefix + "du_vl"))
            du_gross = _float_form(request.POST.get(prefix + "du_gross"))
            osab_defaults = {
                "meta_vl": int(request.POST.get(prefix + "meta_vl") or 0),
                "du_vl": du_vl,
                "meta_gross": int(request.POST.get(prefix + "meta_gross") or 0),
                "du_gross": du_gross,
                "plano_dia": _float_form(request.POST.get(prefix + "plano_dia")),
                "plano_dia_fixo": prefix + "plano_dia_fixo" in request.POST,
                "tem_bonus": prefix + "tem_bonus" in request.POST,
                "comissao_bonus": int(request.POST.get(prefix + "comissao_bonus") or 0),
                "tem_bonus_m10": prefix + "tem_bonus_m10" in request.POST,
            }
            if du_padrao:
                if du_vl <= 0:
                    osab_defaults["du_vl"] = du_padrao["du_vl"]
                    osab_defaults["pesos_diarios_vl"] = du_padrao["pesos_diarios_vl"]
                if du_gross <= 0:
                    osab_defaults["du_gross"] = du_padrao["du_gross"]
                    osab_defaults["pesos_diarios_gross"] = du_padrao["pesos_diarios_gross"]
                if du_vl <= 0 or du_gross <= 0:
                    osab_defaults.setdefault("pesos_diarios_vl", du_padrao["pesos_diarios_vl"])
                    osab_defaults.setdefault("pesos_diarios_gross", du_padrao["pesos_diarios_gross"])
            ConfiguracaoOSAB.objects.update_or_create(
                parceiro=p,
                ano=ano,
                mes=mes,
                defaults=osab_defaults,
            )
        messages.success(request, f"Metas salvas para {mes:02d}/{ano}.")
        return _voltar(request, "gestao_configs", "aba=metas")

    metas = {(m.parceiro_id): m for m in MetaCapilaridade.objects.filter(ano=ano, mes=mes)}
    configs = {(c.parceiro_id): c for c in ConfiguracaoOSAB.objects.filter(ano=ano, mes=mes)}
    linhas = []
    for p in parceiros:
        linhas.append({"parceiro": p, "meta": metas.get(p.id), "osab": configs.get(p.id)})
    nav = navegacao(ano, mes)
    tot_cal = totais_mes(ano, mes)
    return render(
        request,
        "gestao/configs.html",
        {
            "ano": ano,
            "mes": mes,
            "linhas": linhas,
            "pode_editar": eh_gestor(request.user),
            "pode_editar_metas": tem_acesso_interno(request.user),
            "form_import": form_import,
            "politica": PoliticaComissao.vigente(),
            "calendario": estrutura_calendario(ano, mes),
            "calendario_totais": tot_cal,
            "feriados": feriados_do_mes(ano, mes),
            "cal_nav": nav,
            "aba": aba,
            "ultima_importacao": _ultimo_lote_ok(LoteImportacao.Tipo.METAS, request),
        },
    )


def _flash_resumo(request, titulo: str, resumo) -> None:
    texto = (
        f"{titulo}: {resumo.enviados} enviado(s), {resumo.erros} erro(s), "
        f"{resumo.ignorados} ignorado(s)."
    )
    if resumo.erros:
        messages.error(request, texto)
    elif resumo.enviados:
        messages.success(request, texto)
    else:
        messages.warning(request, texto)
    for linha in (resumo.detalhes or [])[:8]:
        messages.info(request, linha)


def _destinatario_ou_404(request: HttpRequest, pk: int) -> Destinatario:
    dest = get_object_or_404(Destinatario, pk=pk)
    if eh_gestor(request.user):
        return dest
    if dest.owner_id != request.user.pk:
        raise Http404("Página não encontrada.")
    if dest.ranking_consolidado:
        return dest
    visiveis = parceiros_para_destinatarios(request.user)
    if not dest.parceiro_id or not visiveis.filter(pk=dest.parceiro_id).exists():
        raise Http404("Página não encontrada.")
    return dest


@equipe_required
def destinatarios_view(request: HttpRequest) -> HttpResponse:
    visiveis = parceiros_para_destinatarios(request.user)
    if request.method == "POST" and request.POST.get("action") == "sincronizar_especialistas":
        if not eh_gestor(request.user):
            raise Http404("Página não encontrada.")
        cad = sincronizar_destinatarios_especialistas(visiveis)
        partes = [
            f"{len(cad['criados'])} criado(s)",
            f"{len(cad['atualizados'])} atualizado(s)",
        ]
        if cad.get("removidos"):
            partes.append(
                f"{len(cad['removidos'])} removido(s) dos PDVs do admin (número próprio)"
            )
        extra = ""
        if cad["sem_whatsapp"]:
            extra += (
                f" Sem WhatsApp no cadastro: {', '.join(cad['sem_whatsapp'][:8])}"
                f"{'…' if len(cad['sem_whatsapp']) > 8 else ''}."
            )
        if cad["sem_especialista"]:
            extra += f" Sem especialista: {len(cad['sem_especialista'])} PDV(s)."
        messages.success(
            request,
            "Destinatários com o WhatsApp do especialista: "
            + "; ".join(partes)
            + "."
            + extra,
        )
        return _voltar(request, "gestao_destinatarios")
    form = DestinatarioForm(request.POST or None, user=request.user)
    form.fields["parceiro"].queryset = visiveis
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Destinatário salvo.")
        return _voltar(request, "gestao_destinatarios")
    lista = qs_destinatarios_da_lista(request.user)
    grupos = None
    if request.GET.get("grupos") == "1":
        if not syncwa_configurado():
            messages.error(request, "Evolution não configurada — não dá para listar grupos.")
        else:
            try:
                inst = instancia_para_envio(request.user)
            except SyncWAError as exc:
                messages.error(request, str(exc))
            else:
                grupos = listar_grupos(instance=inst)
                if not grupos.get("ok"):
                    messages.error(
                        request, f"Não foi possível listar grupos: {grupos.get('error')}"
                    )
    return render(
        request,
        "gestao/destinatarios.html",
        {
            "form": form,
            "destinatarios": lista,
            "syncwa_ok": syncwa_configurado(),
            "modo_teste": modo_teste_ativo(),
            "grupos": grupos,
            "parceiros": visiveis,
        },
    )


@equipe_required
def destinatario_do_grupo(request: HttpRequest) -> HttpResponse:
    """Cadastra rápido um grupo WhatsApp como destinatário de um PDV ou ranking consolidado."""
    if request.method != "POST":
        return _voltar(request, "gestao_destinatarios")
    visiveis = parceiros_para_destinatarios(request.user)
    owner = owner_da_lista(request.user)
    parceiro_id = (request.POST.get("parceiro") or "").strip()
    ranking_consolidado = request.POST.get("ranking_consolidado") == "1"
    jid = (request.POST.get("jid") or "").strip()
    nome = (request.POST.get("nome") or "").strip() or jid
    if not jid or "@g.us" not in jid:
        messages.error(request, "Informe um JID de grupo válido (@g.us).")
        return redirect(f"{reverse('gestao_destinatarios')}?grupos=1")
    if ranking_consolidado:
        # Se for gestor cria global (owner=None), se for especialista cria na sua lista (owner=user)
        owner = None if eh_gestor(request.user) else request.user
        existente = Destinatario.objects.filter(
            jid=jid, ranking_consolidado=True, owner=owner
        ).first()
        if existente:
            existente.nome = nome[:150]
            existente.envio_resultados = True
            existente.ativo = True
            existente.save(update_fields=["nome", "envio_resultados", "ativo", "atualizado_em"])
            messages.success(request, f"Grupo «{nome}» atualizado para grupo consolidado.")
            return _voltar(request, "gestao_destinatarios")
        Destinatario.objects.create(
            parceiro=None,
            owner=owner,
            nome=nome[:150],
            jid=jid,
            tipo=Destinatario.TipoDestino.GRUPO,
            ativo=True,
            ranking_consolidado=True,
            envio_resultados=True,
            envio_osab=False,
            envio_capilaridade=False,
            envio_fpd=False,
            envio_churn=False,
        )
        messages.success(
            request,
            f"Grupo «{nome}» vinculado ao Ranking VB consolidado. "
            f"Aparece em Resultados → Ranking de VB.",
        )
        return _voltar(request, "gestao_destinatarios")
    if not parceiro_id:
        messages.error(request, "Informe o PDV.")
        return redirect(f"{reverse('gestao_destinatarios')}?grupos=1")
    parceiro = get_object_or_404(visiveis, pk=parceiro_id)
    existente = Destinatario.objects.filter(parceiro=parceiro, jid=jid, owner=owner).first()
    if existente:
        messages.warning(request, f"Já existe destinatário {existente.nome} com este JID neste PDV.")
        return _voltar(request, "gestao_destinatarios")
    Destinatario.objects.create(
        parceiro=parceiro,
        owner=owner,
        nome=nome[:150],
        jid=jid,
        tipo=Destinatario.TipoDestino.GRUPO,
        ativo=True,
        envio_capilaridade=True,
        envio_osab=True,
        envio_fpd=True,
        envio_churn=True,
    )
    messages.success(request, f"Grupo «{nome}» vinculado a {parceiro.nome}.")
    return _voltar(request, "gestao_destinatarios")


@equipe_required
def destinatario_editar(request: HttpRequest, pk: int) -> HttpResponse:
    dest = _destinatario_ou_404(request, pk)
    form = DestinatarioForm(request.POST or None, instance=dest, user=request.user)
    form.fields["parceiro"].queryset = parceiros_para_destinatarios(request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Destinatário atualizado.")
        return _voltar(request, "gestao_destinatarios")
    return render(
        request,
        "gestao/destinatario_form.html",
        {"form": form, "destinatario": dest},
    )


@equipe_required
def destinatario_excluir(request: HttpRequest, pk: int) -> HttpResponse:
    dest = _destinatario_ou_404(request, pk)
    if request.method == "POST":
        dest.delete()
        messages.success(request, "Destinatário excluído.")
    return _voltar(request, "gestao_destinatarios")


@equipe_required
def destinatario_toggle(request: HttpRequest, pk: int) -> HttpResponse:
    dest = _destinatario_ou_404(request, pk)
    if request.method == "POST":
        dest.ativo = not dest.ativo
        dest.save(update_fields=["ativo", "atualizado_em"])
        messages.success(request, f"{dest.nome}: {'ativo' if dest.ativo else 'inativo'}.")
    return _voltar(request, "gestao_destinatarios")


@login_required
def envios_view(request: HttpRequest) -> HttpResponse:
    if request.method == "POST" and _pode_enviar(request):
        action = request.POST.get("action") or ""
        parceiro_id = request.POST.get("parceiro") or ""
        parceiro = None
        if parceiro_id:
            parceiro = get_object_or_404(_parceiros(request), pk=parceiro_id)

        if action == "teste":
            _flash_resumo(request, "Teste WhatsApp", enviar_teste(request.user))
            return _voltar(request, "gestao_envios")
        if action == "capilaridade":
            saudacao = _com_saudacao(request)
            if parceiro:
                _flash_resumo(
                    request,
                    "Capilaridade",
                    enviar_capilaridade_pdv(
                        parceiro, request.user, enviar_motivacional=saudacao
                    ),
                )
            else:
                _flash_resumo(
                    request,
                    "Capilaridade (todos)",
                    enviar_capilaridade_todos(
                        list(_parceiros(request)),
                        request.user,
                        enviar_motivacional=saudacao,
                    ),
                )
            return _voltar(request, "gestao_envios")
        if action == "resumo_capilaridade":
            _flash_resumo(
                request,
                "Resumo capilaridade",
                enviar_resumo_capilaridade(list(_parceiros(request)), request.user),
            )
            return _voltar(request, "gestao_envios")
        if action == "osab":
            if not parceiro:
                messages.error(request, "Escolha o PDV para enviar OSAB.")
            else:
                _flash_resumo(request, "OSAB", enviar_osab_pdv(parceiro, request.user))
            return _voltar(request, "gestao_envios")
        if action == "fpd":
            if not parceiro:
                messages.error(request, "Escolha o PDV para enviar FPD.")
            else:
                _flash_resumo(request, "FPD", enviar_fpd_pdv(parceiro, request.user))
            return _voltar(request, "gestao_envios")
        if action == "churn":
            if not parceiro:
                messages.error(request, "Escolha o PDV para enviar Churn.")
            else:
                _flash_resumo(request, "Churn", enviar_churn_pdv(parceiro, request.user))
            return _voltar(request, "gestao_envios")
        if action == "comissionamento":
            if not parceiro:
                messages.error(request, "Escolha o PDV para enviar Comissionamento.")
            else:
                _flash_resumo(
                    request,
                    "Comissionamento",
                    enviar_comissionamento_pdv(parceiro, request.user),
                )
            return _voltar(request, "gestao_envios")
        if action == "tarefas":
            if parceiro:
                rel = (
                    RelatorioTarefa.objects.filter(parceiro=parceiro)
                    .order_by("-criado_em")
                    .first()
                )
            elif ve_relatorios_sem_pdv(request.user):
                rel = (
                    RelatorioTarefa.objects.filter(parceiro__isnull=True)
                    .order_by("-criado_em")
                    .first()
                )
            else:
                messages.error(
                    request,
                    "Escolha o PDV. O consolidado de tarefas mistura gerências.",
                )
                return _voltar(request, "gestao_envios")
            if not rel:
                messages.error(request, "Nenhum relatório de tarefas para enviar.")
            else:
                _flash_resumo(request, "Tarefas", enviar_tarefa(rel, request.user))
            return _voltar(request, "gestao_envios")
        if action == "venda_indevida":
            if parceiro:
                rel = (
                    RelatorioVendaIndevida.objects.filter(parceiro=parceiro, consolidado=False)
                    .order_by("-criado_em")
                    .first()
                )
            elif ve_relatorios_sem_pdv(request.user):
                rel = (
                    RelatorioVendaIndevida.objects.filter(consolidado=True)
                    .order_by("-criado_em")
                    .first()
                )
            else:
                messages.error(
                    request,
                    "Escolha o PDV. O consolidado de venda indevida mistura gerências.",
                )
                return _voltar(request, "gestao_envios")
            if not rel:
                messages.error(request, "Nenhum relatório de venda indevida para enviar.")
            else:
                _flash_resumo(request, "Venda indevida", enviar_venda_indevida(rel, request.user))
            return _voltar(request, "gestao_envios")
        if action == "recompra":
            if parceiro:
                rel = (
                    RelatorioRecompra.objects.filter(parceiro=parceiro, consolidado=False)
                    .order_by("-criado_em")
                    .first()
                )
            elif ve_relatorios_sem_pdv(request.user):
                rel = (
                    RelatorioRecompra.objects.filter(consolidado=True)
                    .order_by("-criado_em")
                    .first()
                )
            else:
                messages.error(
                    request,
                    "Escolha o PDV. O consolidado de recompra mistura gerências.",
                )
                return _voltar(request, "gestao_envios")
            if not rel:
                messages.error(request, "Nenhum relatório de recompra para enviar.")
            else:
                _flash_resumo(request, "Recompra", enviar_recompra(rel, request.user))
            return _voltar(request, "gestao_envios")

    if syncwa_configurado():
        try:
            health = healthcheck(instance=instancia_para_envio(request.user))
        except SyncWAError as exc:
            health = {"ok": False, "error": str(exc)}
    else:
        health = {"ok": False, "error": "não configurado"}
    _, filtro_logs = _filtro_relatorios(request)
    if not eh_gestor(request.user):
        filtro_logs = filtro_logs & Q(criado_por=request.user)
    # Mensagem livre não tem PDV; mesmo assim entra no histórico de quem enviou.
    filtro_logs = filtro_logs | Q(
        tipo=EnvioWhatsApp.Tipo.LIVRE,
        criado_por=request.user,
    )
    logs = (
        EnvioWhatsApp.objects.select_related("parceiro__especialista", "destinatario")
        .filter(filtro_logs)
        .order_by("-criado_em")[:60]
    )
    return render(
        request,
        "gestao/envios.html",
        {
            "parceiros": _parceiros(request),
            "pode_enviar": _pode_enviar(request),
            "syncwa_ok": syncwa_configurado(),
            "modo_teste": modo_teste_ativo(),
            "health": health,
            "logs": logs,
            "qtd_destinatarios": qs_destinatarios_da_lista(request.user).filter(ativo=True).count(),
            "modo_envio": modo_envio_whatsapp(),
        },
    )


@equipe_required
def clima_operacional_view(request: HttpRequest) -> HttpResponse:
    visiveis = list(_parceiros(request))
    grupos = list(_grupos_parcial(visiveis, request.user))
    gerencia_atual = _gerencia_lote(request) or "PP"
    if gerencia_atual == "***":
        gerencia_atual = "PP"
    grupo_padrao = _grupo_ranking_padrao(grupos, gerencia_atual)
    meus_destinos = list(
        Destinatario.objects.filter(owner=request.user, ativo=True)
        .select_related("parceiro")
        .order_by("tipo", "nome")
    )
    pode_enviar = _pode_enviar(request)
    pode_painel_grupo = pode_enviar and bool(grupos)
    pode_painel_meus = bool(meus_destinos) and syncwa_configurado()

    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        if action == "enviar_clima_grupo":
            if not pode_enviar:
                messages.error(request, "Sem permissão ou WhatsApp não configurado.")
                return _voltar(request, "gestao_clima")
            dest_raw = (request.POST.get("destinatario") or "").strip()
            dest_id = int(dest_raw) if dest_raw.isdigit() else None
            _flash_resumo(
                request,
                "Clima operacional (grupo)",
                enviar_clima_operacional_grupo(
                    request.user,
                    mensagem=request.POST.get("mensagem") or "",
                    destinatario_id=dest_id,
                    parceiros=visiveis,
                ),
            )
            return _voltar(request, "gestao_clima")
        if action == "enviar_clima_destinatarios":
            if not syncwa_configurado():
                messages.error(request, "WhatsApp não configurado.")
                return _voltar(request, "gestao_clima")
            ids = [int(x) for x in request.POST.getlist("destinatarios") if str(x).isdigit()]
            _flash_resumo(
                request,
                "Clima operacional (meus destinatários)",
                enviar_clima_operacional_destinatarios(
                    request.user,
                    mensagem=request.POST.get("mensagem") or "",
                    destinatario_ids=ids,
                ),
            )
            return _voltar(request, "gestao_clima")

    historico = (
        EnvioWhatsApp.objects.filter(
            tipo=EnvioWhatsApp.Tipo.CLIMA,
            criado_por=request.user,
        )
        .select_related("destinatario", "parceiro")
        .order_by("-criado_em")[:20]
    )
    return render(
        request,
        "gestao/clima_operacional.html",
        {
            "grupos": grupos,
            "grupo_padrao": grupo_padrao,
            "meus_destinos": meus_destinos,
            "historico": historico,
            "pode_enviar": pode_enviar,
            "pode_painel_grupo": pode_painel_grupo,
            "pode_painel_meus": pode_painel_meus,
            "syncwa_ok": syncwa_configurado(),
            "gerencia_atual": gerencia_atual,
        },
    )


@equipe_required
def mensagem_livre_view(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        _flash_resumo(
            request,
            "Mensagem livre",
            enviar_mensagem_livre(
                request.user,
                jid=request.POST.get("conversa") or "",
                mensagem=request.POST.get("mensagem") or "",
                imagem=request.FILES.get("imagem"),
            ),
        )
        return _voltar(request, "gestao_mensagem_livre")

    painel = preparar_mensagem_livre(request.user)
    return render(
        request,
        "gestao/mensagem_livre.html",
        {
            "sessao": painel["sessao"],
            "grupos": painel["grupos"],
            "individuais": painel["individuais"],
            "syncwa_ok": syncwa_configurado(),
        },
    )
