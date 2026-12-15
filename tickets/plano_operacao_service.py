# -*- coding: utf-8 -*-
"""Helpers do formulário Plano de Operação (Dezembro v1 — 01–31)."""
from __future__ import annotations

from datetime import date
from io import BytesIO
from typing import Any

from django.db.models import Count, QuerySet
from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook

from tickets.acesso import eh_gerencia, eh_gestor, parceiros_visiveis, tem_acesso_interno
from tickets.models import CampanhaFormulario, ContatoParceiro, Parceiro, PlanoOperacaoResposta

SLUG_DEZ_2026 = "operacao-dez-2026"
SLUG_DEZ_2026_LEGADO = "operacao-21-31-dez-2026"

CHECKPOINT_LINHAS = (
    ("vb_01_20", "VB DU 01–20"),
    ("vb_21_31", "VB DU 21–31"),
    ("vb_dezembro", "VB DU dezembro"),
    ("vendedores_21_31", "Vendedores 21–31"),
)
CHECKPOINT_COLS = ("compromisso", "realizado", "gap", "reacao")

REFORCO_ITENS = (
    ("lideranca_presente", "Liderança do parceiro presente"),
    ("escala_apresentada", "Escala de 21–31 apresentada"),
    ("campanhas_comunicadas", "Campanhas e valores comunicados"),
    ("criterios_explicados", "Critérios e pagamento explicados"),
    ("blitz_apresentadas", "Blitz, localidades e datas apresentadas"),
    ("reforcos_comunicados", "Reforços decorrentes do checkpoint comunicados"),
    ("evidencia_registrada", "Foto e/ou lista/print de participantes registrada"),
)

ACAO_CAMPOS = ("acao", "mecanica", "previsao_vendas", "responsavel")


def campanha_ativa() -> CampanhaFormulario | None:
    return CampanhaFormulario.objects.filter(ativo=True).order_by("-data_inicio").first()


def campanha_por_slug(slug: str = SLUG_DEZ_2026) -> CampanhaFormulario | None:
    return CampanhaFormulario.objects.filter(slug=slug).first() or CampanhaFormulario.objects.filter(
        slug=SLUG_DEZ_2026_LEGADO
    ).first()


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


def status_cards_visiveis() -> list[tuple[str, str]]:
    """Status usados na UI v1 (sem Aprovado)."""
    return [
        (PlanoOperacaoResposta.Status.RASCUNHO, "Rascunho"),
        (PlanoOperacaoResposta.Status.ENVIADO, "Enviado"),
        (PlanoOperacaoResposta.Status.AJUSTAR, "Aprimorar"),
        (PlanoOperacaoResposta.Status.REENVIADO, "Atualizado"),
    ]


def chave_data(d: date) -> str:
    return d.isoformat()


def _int_ou_zero(valor: Any) -> int:
    if valor is None or valor == "":
        return 0
    try:
        return max(0, int(valor))
    except (TypeError, ValueError):
        return 0


def _acao_vazia() -> dict[str, str]:
    return {c: "" for c in ACAO_CAMPOS}


def normalizar_acoes(lista: Any, minimo: int = 2) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    if isinstance(lista, list):
        for item in lista:
            if not isinstance(item, dict):
                continue
            row = {
                "acao": str(item.get("acao") or "").strip(),
                "mecanica": str(item.get("mecanica") or "").strip(),
                "previsao_vendas": str(item.get("previsao_vendas") or "").strip(),
                "responsavel": str(item.get("responsavel") or "").strip(),
            }
            if any(row.values()):
                out.append(row)
    while len(out) < minimo:
        out.append(_acao_vazia())
    return out


def acao_preenchida(row: dict) -> bool:
    return bool(
        (row.get("acao") or "").strip()
        or (row.get("mecanica") or "").strip()
        or (row.get("previsao_vendas") or "").strip()
    )


def extrair_acoes_post(post, prefixo: str) -> list[dict[str, str]]:
    indices: set[int] = set()
    marcador = f"{prefixo}_"
    for key in post.keys():
        if not str(key).startswith(marcador):
            continue
        resto = str(key)[len(marcador) :]
        if "_" not in resto:
            continue
        idx_str, _campo = resto.split("_", 1)
        try:
            indices.add(int(idx_str))
        except ValueError:
            continue
    out: list[dict[str, str]] = []
    for idx in sorted(indices):
        row = {
            "acao": (post.get(f"{prefixo}_{idx}_acao") or "").strip(),
            "mecanica": (post.get(f"{prefixo}_{idx}_mecanica") or "").strip(),
            "previsao_vendas": (post.get(f"{prefixo}_{idx}_previsao_vendas") or "").strip(),
            "responsavel": (post.get(f"{prefixo}_{idx}_responsavel") or "").strip(),
        }
        if acao_preenchida(row) or (row.get("responsavel") or "").strip():
            out.append(row)
    return out


def _post_tem_prefixo(post, prefixo: str) -> bool:
    marcador = prefixo if str(prefixo).endswith("_") else f"{prefixo}_"
    return any(str(chave).startswith(marcador) for chave in post)


def extrair_grade_post(post, campanha: CampanhaFormulario) -> tuple[dict, dict]:
    escala: dict[str, int] = {}
    metas: dict[str, int] = {}
    for dia in campanha.datas_operacao():
        k = chave_data(dia)
        escala[k] = _int_ou_zero(post.get(f"escala_{k}"))
        metas[k] = _int_ou_zero(post.get(f"meta_{k}"))
    return escala, metas


def aplicar_campos_parceiro(plano: PlanoOperacaoResposta, post, campanha: CampanhaFormulario) -> None:
    """Atualiza só as seções presentes no POST.

    Abas ocultas em alguns navegadores (WebView do WhatsApp) não entram no
    envio. Substituir o plano inteiro nesses casos apagava escala e ações
    já digitadas — em especial a parte da oferta.
    """
    escala = dict(plano.escala_diaria or {})
    metas = dict(plano.metas_vb_du or {})
    for dia in campanha.datas_operacao():
        k = chave_data(dia)
        chave_escala = f"escala_{k}"
        chave_meta = f"meta_{k}"
        if chave_escala in post:
            escala[k] = _int_ou_zero(post.get(chave_escala))
        if chave_meta in post:
            metas[k] = _int_ou_zero(post.get(chave_meta))
    plano.escala_diaria = escala
    plano.metas_vb_du = metas

    if _post_tem_prefixo(post, "acoes_01_20"):
        plano.acoes_01_20 = extrair_acoes_post(post, "acoes_01_20")
    if _post_tem_prefixo(post, "acoes_21_31"):
        plano.acoes_21_31 = extrair_acoes_post(post, "acoes_21_31")

    if "responsavel_nome" in post:
        plano.responsavel_nome = (post.get("responsavel_nome") or "").strip()[:120]
    if "responsavel_contato" in post:
        plano.responsavel_contato = (post.get("responsavel_contato") or "").strip()[:40]
    if "responsavel_funcao" in post:
        plano.responsavel_funcao = (post.get("responsavel_funcao") or "").strip()[:120]
    if "responsavel_substituto" in post:
        plano.responsavel_substituto = (post.get("responsavel_substituto") or "").strip()[:180]

    if "responsavel_nome" in post or "compromisso_confirmado" in post:
        compromisso = (post.get("compromisso_confirmado") or "").strip().lower() in {
            "1",
            "on",
            "true",
            "yes",
            "sim",
        }
        plano.compromisso_confirmado = compromisso
        if compromisso and not plano.compromisso_em:
            plano.compromisso_em = timezone.now()
        if not compromisso:
            plano.compromisso_em = None


def _grade_tem_valor(mapa: dict | None, dias: list[date]) -> bool:
    for dia in dias:
        if int((mapa or {}).get(chave_data(dia), 0) or 0) > 0:
            return True
    return False


def validar_envio(plano: PlanoOperacaoResposta, campanha: CampanhaFormulario) -> list[str]:
    erros: list[str] = []
    dias_a = campanha.datas_01_20()
    dias_b = campanha.datas_21_31()

    if not _grade_tem_valor(plano.escala_diaria, dias_a):
        erros.append("Informe vendedores em pelo menos um dia de 01–20.")
    if not _grade_tem_valor(plano.metas_vb_du, dias_a):
        erros.append("Informe vendas previstas em pelo menos um dia de 01–20.")
    if not _grade_tem_valor(plano.escala_diaria, dias_b):
        erros.append("Informe vendedores em pelo menos um dia de 21–31.")
    if not _grade_tem_valor(plano.metas_vb_du, dias_b):
        erros.append("Informe vendas previstas em pelo menos um dia de 21–31.")

    if not any(acao_preenchida(a) for a in (plano.acoes_01_20 or [])):
        erros.append("Registre ao menos uma ação para 01–20.")
    if not any(acao_preenchida(a) for a in (plano.acoes_21_31 or [])):
        erros.append("Registre ao menos uma ação para 21–31.")

    if not (plano.responsavel_nome or "").strip():
        erros.append("Informe o nome do empresário/responsável.")
    if not (plano.responsavel_contato or "").strip():
        erros.append("Informe o telefone/WhatsApp do responsável.")
    if not plano.compromisso_confirmado:
        erros.append("Confirme o compromisso do parceiro.")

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
        PlanoOperacaoResposta.Status.APROVADO,
    }:
        return PlanoOperacaoResposta.Status.REENVIADO
    return PlanoOperacaoResposta.Status.ENVIADO


def extrair_checkpoint_post(post) -> dict:
    out: dict[str, dict[str, str]] = {}
    for chave, _label in CHECKPOINT_LINHAS:
        out[chave] = {
            col: (post.get(f"checkpoint_{chave}_{col}") or "").strip()[:200]
            for col in CHECKPOINT_COLS
        }
    return out


def extrair_reforco_post(post) -> dict[str, str]:
    out: dict[str, str] = {}
    for chave, _label in REFORCO_ITENS:
        val = (post.get(f"reforco_{chave}") or "").strip().lower()
        out[chave] = val if val in {"sim", "nao"} else ""
    return out


def aplicar_campos_equipe(plano: PlanoOperacaoResposta, post) -> None:
    parecer = (post.get("parecer_especialista") or "").strip()
    if parecer:
        plano.parecer_especialista = parecer
    plano.checkpoint = extrair_checkpoint_post(post)
    plano.reforco_18_12 = extrair_reforco_post(post)


def _achatar_acoes(acoes: list | None) -> str:
    partes = []
    for i, a in enumerate(acoes or [], start=1):
        if not isinstance(a, dict) or not acao_preenchida(a):
            continue
        partes.append(
            f"{i}) {(a.get('acao') or '').strip()} | "
            f"{(a.get('mecanica') or '').strip()} | "
            f"prev={(a.get('previsao_vendas') or '').strip()} | "
            f"resp={(a.get('responsavel') or '').strip()}"
        )
    return "\n".join(partes)


PREENCHIMENTO_CRITERIOS = (
    ("escala_01_20", "Escala 01–20"),
    ("metas_01_20", "Vendas 01–20"),
    ("escala_21_31", "Escala 21–31"),
    ("metas_21_31", "Vendas 21–31"),
    ("acoes_01_20", "Ações 01–20"),
    ("acoes_21_31", "Ações 21–31"),
    ("responsavel_nome", "Responsável"),
    ("responsavel_contato", "Telefone"),
    ("compromisso", "Compromisso"),
)

SITUACAO_ZERADO = "zerado"
SITUACAO_PARCIAL = "parcial"
SITUACAO_COMPLETO = "completo"


def _soma_mapa_dias(mapa: dict | None, dias: list[date]) -> int:
    total = 0
    for dia in dias:
        total += int((mapa or {}).get(chave_data(dia), 0) or 0)
    return total


# Pesos DU_REG de dezembro/2026 da BASE de acompanhamento.
# Usados só quando o calendário fiscal do mês ainda não foi carregado.
PESOS_VL_DEZ_2026 = {
    1: 1.0,
    2: 1.0,
    3: 1.0,
    4: 1.0,
    5: 0.406451,
    6: 0.030653,
    7: 1.0,
    8: 1.0,
    9: 1.0,
    10: 1.0,
    11: 1.0,
    12: 0.406451,
    13: 0.030653,
    14: 1.0,
    15: 1.0,
    16: 1.0,
    17: 1.0,
    18: 1.0,
    19: 0.406451,
    20: 0.030653,
    21: 1.0,
    22: 1.0,
    23: 1.0,
    24: 0.152351,
    25: 0.010000,
    26: 0.339478,
    27: 0.030653,
    28: 0.738793,
    29: 0.738793,
    30: 0.738793,
    31: 0.100106,
}


def _pesos_e_meta_nio(parceiro, ano: int, mes: int) -> tuple[dict[int, float], float, float, str]:
    """Pesos VL do mês, meta VL do PDV, soma dos pesos e origem do calendário."""
    from gestao.models import ConfiguracaoOSAB
    from gestao.pipelines.calendario import pesos_do_mes
    from gestao.pipelines.osab import _resolver_pesos

    cfg = ConfiguracaoOSAB.objects.filter(parceiro=parceiro, ano=ano, mes=mes).first()
    meta = float(cfg.meta_vl or 0) if cfg else 0.0
    origem = ""
    pesos: dict[int, float] = {}
    du = 0.0

    if cfg:
        brutos, _gr, du_cfg, _du_gr = _resolver_pesos(cfg, ano, mes)
        if brutos and float(du_cfg or 0) > 0:
            pesos = {int(k): float(v or 0) for k, v in brutos.items()}
            du = float(du_cfg)
            origem = "configuracao"

    if not pesos:
        cal = pesos_do_mes(ano, mes)
        if cal and float(cal.get("du_vl") or 0) > 0:
            pesos = {int(k): float(v or 0) for k, v in cal["vl"].items()}
            du = float(cal["du_vl"])
            origem = "calendario"

    if not pesos and ano == 2026 and mes == 12:
        pesos = dict(PESOS_VL_DEZ_2026)
        du = round(sum(pesos.values()), 6)
        origem = "base_dezembro"

    if du <= 0 and pesos:
        du = float(sum(pesos.values()))
    return pesos, meta, du, origem


def _real_osab_por_dia(parceiro, inicio: date, fim: date) -> tuple[dict[date, int], bool, date | None]:
    from django.db.models import Count, Q
    from django.db.models.functions import TruncDate

    from gestao.models import VendaOSAB
    from gestao.pipelines.osab import STATUS_IGNORADOS

    no_mes = VendaOSAB.objects.filter(
        data_abertura__date__gte=inicio,
        data_abertura__date__lte=fim,
    )
    disponivel = no_mes.exists()
    if not disponivel:
        return {}, False, None
    ultimo = no_mes.order_by("-data_abertura").values_list("data_abertura", flat=True).first()
    corte = timezone.localtime(ultimo).date() if ultimo else None

    qs = (
        no_mes.filter(Q(parceiro=parceiro) | Q(pdv_sap=str(parceiro.codigo_pdv).strip()))
        .exclude(situacao="")
        .exclude(situacao__in=STATUS_IGNORADOS)
        .annotate(dia=TruncDate("data_abertura"))
        .values("dia")
        .annotate(n=Count("id"))
    )
    por_dia: dict[date, int] = {}
    for row in qs:
        dia = row["dia"]
        if dia:
            por_dia[dia] = int(row["n"] or 0)
    return por_dia, True, corte


def _gap(real, referencia):
    if real is None or referencia is None:
        return None
    return round(float(real) - float(referencia), 2)


def montar_comparativo_diario(plano: PlanoOperacaoResposta, campanha: CampanhaFormulario) -> dict[str, Any]:
    """Compromisso do parceiro, plano Nio rateado e gaps diários."""
    dias = campanha.datas_operacao()
    ano = campanha.data_inicio.year
    mes = campanha.data_inicio.month
    pesos, meta, du, origem = _pesos_e_meta_nio(plano.parceiro, ano, mes)
    real_por_dia, osab_disponivel, corte_osab = _real_osab_por_dia(
        plano.parceiro, campanha.data_inicio, campanha.data_fim
    )
    metas = plano.metas_vb_du or {}
    por_dia: dict[str, dict] = {}
    tot_comp = 0.0
    tot_plano = 0.0
    tot_real = 0
    tot_comp_ate = 0.0
    tot_plano_ate = 0.0
    hoje = timezone.localdate()

    for dia in dias:
        chave = chave_data(dia)
        compromisso = int(metas.get(chave, 0) or 0)
        peso = float(pesos.get(dia.day, 0) or 0)
        plano_nio = round(meta * peso / du, 2) if meta > 0 and du > 0 else None
        dia_fechado = corte_osab is not None and dia <= corte_osab and dia <= hoje
        real = int(real_por_dia.get(dia, 0)) if osab_disponivel and dia_fechado else None
        por_dia[chave] = {
            "compromisso": compromisso,
            "plano_nio": plano_nio,
            "real_osab": real,
            "gap_plano": _gap(real, plano_nio),
            "gap_compromisso": _gap(real, compromisso),
            "gap_promessa": (
                round(float(compromisso) - float(plano_nio), 2) if plano_nio is not None else None
            ),
            "peso": peso,
        }
        tot_comp += compromisso
        if plano_nio is not None:
            tot_plano += plano_nio
        if real is not None:
            tot_real += real
            tot_comp_ate += compromisso
            if plano_nio is not None:
                tot_plano_ate += plano_nio

    return {
        "por_dia": por_dia,
        "meta_nio": meta if meta > 0 else None,
        "du_mes": du if du > 0 else None,
        "origem_pesos": origem,
        "osab_disponivel": osab_disponivel,
        "corte_osab": corte_osab,
        "tem_plano_nio": meta > 0 and du > 0,
        "totais": {
            "compromisso": int(tot_comp),
            "plano_nio": round(tot_plano, 2) if meta > 0 and du > 0 else None,
            "real_osab": tot_real if osab_disponivel else None,
            "gap_plano": _gap(
                tot_real if osab_disponivel else None,
                tot_plano_ate if meta > 0 else None,
            ),
            "gap_compromisso": _gap(tot_real if osab_disponivel else None, tot_comp_ate),
            "gap_promessa": (
                round(tot_comp - tot_plano, 2) if meta > 0 and du > 0 else None
            ),
        },
    }


def avaliar_preenchimento(
    plano: PlanoOperacaoResposta | None, campanha: CampanhaFormulario
) -> dict[str, Any]:
    """Percentual e situação com base nos 9 critérios do envio."""
    dias_a = campanha.datas_01_20()
    dias_b = campanha.datas_21_31()
    dias = campanha.datas_operacao()
    escala = (plano.escala_diaria if plano else None) or {}
    metas = (plano.metas_vb_du if plano else None) or {}

    checks = {
        "escala_01_20": _grade_tem_valor(escala, dias_a),
        "metas_01_20": _grade_tem_valor(metas, dias_a),
        "escala_21_31": _grade_tem_valor(escala, dias_b),
        "metas_21_31": _grade_tem_valor(metas, dias_b),
        "acoes_01_20": any(acao_preenchida(a) for a in ((plano.acoes_01_20 if plano else None) or [])),
        "acoes_21_31": any(acao_preenchida(a) for a in ((plano.acoes_21_31 if plano else None) or [])),
        "responsavel_nome": bool(plano and (plano.responsavel_nome or "").strip()),
        "responsavel_contato": bool(plano and (plano.responsavel_contato or "").strip()),
        "compromisso": bool(plano and plano.compromisso_confirmado),
    }
    feitos = sum(1 for ok in checks.values() if ok)
    total = len(PREENCHIMENTO_CRITERIOS)
    pct = int(round(100 * feitos / total)) if total else 0
    if pct <= 0:
        situacao = SITUACAO_ZERADO
    elif pct >= 100:
        situacao = SITUACAO_COMPLETO
    else:
        situacao = SITUACAO_PARCIAL

    return {
        "checks": checks,
        "feitos": feitos,
        "total": total,
        "pct": pct,
        "situacao": situacao,
        "vb_01_20": _soma_mapa_dias(metas, dias_a),
        "vb_21_31": _soma_mapa_dias(metas, dias_b),
        "vb_total": _soma_mapa_dias(metas, dias),
        "vend_01_20": _soma_mapa_dias(escala, dias_a),
        "vend_21_31": _soma_mapa_dias(escala, dias_b),
        "vend_total": _soma_mapa_dias(escala, dias),
        "compromisso": bool(plano and plano.compromisso_confirmado),
        "status": plano.status if plano else "",
        "status_label": plano.get_status_display() if plano else "Não iniciado",
        "plano_id": plano.pk if plano else None,
        "atualizado_em": plano.atualizado_em if plano else None,
        "enviado_em": plano.enviado_em if plano else None,
    }


def _nome_usuario(user) -> str:
    if not user:
        return "Sem especialista"
    nome = (user.get_full_name() or "").strip()
    return nome or user.username


def agregar_grupo_painel(linhas: list[dict], chave: str, titulo: str) -> list[dict]:
    grupos: dict[str, dict] = {}
    for row in linhas:
        nome = row.get(chave) or titulo
        g = grupos.get(nome)
        if not g:
            g = {
                "nome": nome,
                "pdvs": 0,
                "zerados": 0,
                "parciais": 0,
                "completos": 0,
                "compromissos": 0,
                "pct_soma": 0,
                "vb_total": 0,
                "vend_total": 0,
                "linhas": [],
            }
            grupos[nome] = g
        g["pdvs"] += 1
        g["pct_soma"] += row["pct"]
        g["vb_total"] += row["vb_total"]
        g["vend_total"] += row["vend_total"]
        g["linhas"].append(row)
        if row["situacao"] == SITUACAO_ZERADO:
            g["zerados"] += 1
        elif row["situacao"] == SITUACAO_COMPLETO:
            g["completos"] += 1
        else:
            g["parciais"] += 1
        if row["compromisso"]:
            g["compromissos"] += 1

    out = []
    for g in grupos.values():
        g["pct_medio"] = int(round(g["pct_soma"] / g["pdvs"])) if g["pdvs"] else 0
        del g["pct_soma"]
        out.append(g)
    out.sort(key=lambda item: (-item["pct_medio"], item["nome"].casefold()))
    return out


def listar_empresarios(parceiro: Parceiro) -> list[dict[str, Any]]:
    """Contatos empresário/diretor com WhatsApp cadastrado."""
    out: list[dict[str, Any]] = []
    for c in parceiro.contatos.all():
        if not c.ativo or not c.eh_empresario():
            continue
        fone = (c.telefone or "").strip()
        if not fone:
            continue
        out.append(
            {
                "id": c.pk,
                "nome": c.nome,
                "telefone": fone,
                "cargo": c.cargo or "Empresário",
            }
        )
    return out


def mensagem_plano_whatsapp(linha: dict[str, Any], *, portal_url: str = "") -> dict[str, str]:
    """Textos prontos: agradecimento (completo) ou cobrança amigável (pendente)."""
    nome_pdv = f"{linha.get('pdv') or ''} — {linha.get('nome') or ''}".strip(" —")
    pct = int(linha.get("pct") or 0)
    situacao = linha.get("situacao") or SITUACAO_ZERADO
    if situacao == SITUACAO_COMPLETO:
        texto = (
            f"Olá! Passando para agradecer o *compromisso firmado* no "
            f"*Plano de Operação de dezembro* do PDV *{nome_pdv}*.\n\n"
            f"O plano está completo ({pct}%) e isso ajuda muito a organizar "
            f"a operação 01–20 e 21–31. Contamos com você na execução — "
            f"obrigado pela parceria!"
        )
        titulo = "Agradecer compromisso"
    else:
        texto = (
            f"Olá! Precisamos da sua ajuda para *concluir o Plano de Operação "
            f"de dezembro* do PDV *{nome_pdv}* (hoje em *{pct}%*).\n\n"
            f"O prazo é até *quarta-feira*, mas precisamos *terminar antes* "
            f"para dar tempo de orientar a equipe. Pode completar ainda hoje?\n\n"
            f"Qualquer dúvida, estou à disposição."
        )
        if portal_url:
            texto += f"\n\nAcesse: {portal_url}"
        titulo = "Pedir conclusão"
    return {"titulo": titulo, "texto": texto, "tipo": situacao}


def enviar_whatsapp_empresario_plano(
    user,
    *,
    parceiro: Parceiro,
    contato: ContatoParceiro,
    texto: str,
) -> tuple[bool, str]:
    """Envia mensagem do plano ao empresário via WhatsApp do usuário logado."""
    from gestao.messaging.instancia import instancia_para_envio
    from gestao.messaging.syncwa import (
        SyncWAError,
        enviar_texto,
        normalizar_destino,
        syncwa_configurado,
    )
    from gestao.models import EnvioWhatsApp

    if not syncwa_configurado():
        return False, "WhatsApp não está configurado no sistema."
    if not contato.eh_empresario():
        return False, "O contato selecionado não é empresário."
    if contato.parceiro_id != parceiro.pk:
        return False, "Contato não pertence a este PDV."
    fone = (contato.telefone or "").strip()
    if not fone:
        return False, "Este empresário não tem WhatsApp cadastrado."
    corpo = (texto or "").strip()
    if not corpo:
        return False, "Mensagem vazia."

    try:
        jid = normalizar_destino(fone)
        inst = instancia_para_envio(user)
    except SyncWAError as exc:
        return False, str(exc)
    except Exception as exc:
        return False, f"Destino inválido: {exc}"

    resp = enviar_texto(jid, corpo, instance=inst)
    if not resp.ok:
        return False, resp.error or "Falha ao enviar WhatsApp."

    try:
        EnvioWhatsApp.objects.create(
            tipo=EnvioWhatsApp.Tipo.LIVRE,
            status=EnvioWhatsApp.Status.ENVIADO,
            parceiro=parceiro,
            destino_jid=jid,
            destino_nome=f"{contato.nome} (empresário)",
            mensagem=corpo,
            syncwa_message_id=getattr(resp, "message_id", "") or "",
            criado_por=user if getattr(user, "is_authenticated", False) else None,
        )
    except Exception:
        pass
    return True, f"Mensagem enviada para {contato.nome}."


def montar_painel_acompanhamento(
    user, campanha: CampanhaFormulario, escopo: str = "meus"
) -> dict[str, Any]:
    """PDVs da gerência (recorte Gestão) + preenchimento, por especialista/gerência."""
    from tickets.acesso import gerencia_de, parceiros_gestao

    esc = (escopo or "meus").strip().lower()
    if esc not in {"meus", "outros", "todos"}:
        esc = "meus"
    parceiros = list(
        parceiros_gestao(user, esc)
        .select_related("especialista", "especialista__perfil_staff")
        .prefetch_related("contatos")
        .order_by("nome")
    )
    planos = {
        p.parceiro_id: p
        for p in PlanoOperacaoResposta.objects.filter(
            campanha=campanha, parceiro_id__in=[x.pk for x in parceiros]
        ).select_related("parceiro", "parceiro__especialista")
    }

    linhas: list[dict] = []
    for pdv in parceiros:
        plano = planos.get(pdv.pk)
        avaliacao = avaliar_preenchimento(plano, campanha)
        esp = pdv.especialista
        empresarios = listar_empresarios(pdv)
        msg = mensagem_plano_whatsapp(
            {
                "pdv": pdv.codigo_pdv,
                "nome": pdv.nome,
                "pct": avaliacao["pct"],
                "situacao": avaliacao["situacao"],
            }
        )
        linhas.append(
            {
                "parceiro_id": pdv.pk,
                "pdv": pdv.codigo_pdv,
                "nome": pdv.nome,
                "especialista": _nome_usuario(esp),
                "especialista_id": esp.id if esp else None,
                "gerencia": gerencia_de(esp) if esp else "Sem gerência",
                "empresarios": empresarios,
                "msg_titulo": msg["titulo"],
                "msg_texto": msg["texto"],
                **avaliacao,
            }
        )

    totais = {
        "pdvs": len(linhas),
        "zerados": sum(1 for r in linhas if r["situacao"] == SITUACAO_ZERADO),
        "parciais": sum(1 for r in linhas if r["situacao"] == SITUACAO_PARCIAL),
        "completos": sum(1 for r in linhas if r["situacao"] == SITUACAO_COMPLETO),
        "compromissos": sum(1 for r in linhas if r["compromisso"]),
        "pct_medio": int(round(sum(r["pct"] for r in linhas) / len(linhas))) if linhas else 0,
        "vb_total": sum(r["vb_total"] for r in linhas),
        "vb_01_20": sum(r["vb_01_20"] for r in linhas),
        "vb_21_31": sum(r["vb_21_31"] for r in linhas),
        "vend_total": sum(r["vend_total"] for r in linhas),
    }
    linhas.sort(key=lambda r: (r["situacao"] != SITUACAO_ZERADO, r["pct"], r["nome"].casefold()))
    por_esp = agregar_grupo_painel(linhas, "especialista", "Sem especialista")
    por_ger = agregar_grupo_painel(linhas, "gerencia", "Sem gerência")
    for g in por_esp + por_ger:
        g["linhas"].sort(
            key=lambda r: (r["situacao"] != SITUACAO_ZERADO, r["pct"], r["nome"].casefold())
        )
    return {
        "totais": totais,
        "por_especialista": por_esp,
        "por_gerencia": por_ger,
        "linhas": linhas,
    }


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
        "Contato",
        "Compromisso",
        "Ações 01–20",
        "Ações 21–31",
        "Parecer especialista",
        "Enviado em",
        "Revisado em",
    ]
    for chave, label in CHECKPOINT_LINHAS:
        for col in CHECKPOINT_COLS:
            headers.append(f"CP {label} · {col}")
    for chave, label in REFORCO_ITENS:
        headers.append(f"18/12 · {label}")
    for d in datas:
        headers.append(f"Vend {d.strftime('%d/%m')}")
    for d in datas:
        headers.append(f"Meta VB {d.strftime('%d/%m')}")
    ws.append(headers)

    for r in respostas:
        cp = r.checkpoint or {}
        rf = r.reforco_18_12 or {}
        row = [
            r.parceiro.codigo_pdv,
            r.parceiro.nome,
            r.get_status_display(),
            r.responsavel_nome,
            r.responsavel_contato,
            "Sim" if r.compromisso_confirmado else "Não",
            _achatar_acoes(r.acoes_01_20),
            _achatar_acoes(r.acoes_21_31),
            r.parecer_especialista,
            timezone.localtime(r.enviado_em).strftime("%d/%m/%Y %H:%M") if r.enviado_em else "",
            timezone.localtime(r.revisado_em).strftime("%d/%m/%Y %H:%M") if r.revisado_em else "",
        ]
        for chave, _label in CHECKPOINT_LINHAS:
            bloco = cp.get(chave) or {}
            for col in CHECKPOINT_COLS:
                row.append(bloco.get(col, "") if isinstance(bloco, dict) else "")
        for chave, _label in REFORCO_ITENS:
            row.append(rf.get(chave, ""))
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
