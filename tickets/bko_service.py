"""Projeto BKO — motor de score, sync de indicadores e utilitários."""
from __future__ import annotations

import logging
from datetime import date
from typing import Any

from django.db import transaction
from django.db.models import Avg
from django.utils import timezone

from gestao.destinatarios_especialista import jid_individual
from gestao.models import HistoricoChurn, HistoricoOSAB, RelatorioFPD

from .models import BkoAvaliacaoParceiro, BkoCompetencia, ContatoParceiro, Parceiro

logger = logging.getLogger(__name__)

# Pesos oficiais (Guia Qualidade Parceiro BKO · nov/2026)
PESOS = {
    "spd": 35.0,
    "fpd": 20.0,
    "match": 20.0,
    "aproveitamento": 15.0,
    "churn": 10.0,
}

# Ordem das faixas (pior → melhor) para aplicar rebaixamento.
_FAIXAS_ORDEM = [
    BkoAvaliacaoParceiro.Faixa.GRAVE,
    BkoAvaliacaoParceiro.Faixa.CRITICO,
    BkoAvaliacaoParceiro.Faixa.ATENCAO,
    BkoAvaliacaoParceiro.Faixa.ADEQUADO,
    BkoAvaliacaoParceiro.Faixa.EXCELENTE,
]

# Qualificação entrar/sair pela faixa da competência (scorecard completo).
FAIXAS_ENTRAR = {
    BkoAvaliacaoParceiro.Faixa.EXCELENTE,
    BkoAvaliacaoParceiro.Faixa.ADEQUADO,
}
FAIXAS_SAIR = {
    BkoAvaliacaoParceiro.Faixa.CRITICO,
    BkoAvaliacaoParceiro.Faixa.GRAVE,
}

SITUACAO_PARTICIPA = "participa"
SITUACAO_ENTRAR = "entrar"
SITUACAO_SAIR = "sair"
SITUACAO_FORA = "fora"

SITUACAO_LABELS = {
    SITUACAO_PARTICIPA: "Participa",
    SITUACAO_ENTRAR: "Qualifica para entrar",
    SITUACAO_SAIR: "Qualifica para sair",
    SITUACAO_FORA: "Fora",
}


def situacao_bko(participa: bool, faixa: str) -> str:
    """Deriva situação do PDV: participa | entrar | sair | fora.

    Participação oficial continua em ``Parceiro.bko_ativo`` (manual).
    Entrar/sair só com faixa completa Excelente/Adequado ou Crítico/Grave.
    """
    if participa:
        if faixa in FAIXAS_SAIR:
            return SITUACAO_SAIR
        return SITUACAO_PARTICIPA
    if faixa in FAIXAS_ENTRAR:
        return SITUACAO_ENTRAR
    return SITUACAO_FORA


def situacao_bko_label(codigo: str) -> str:
    return SITUACAO_LABELS.get(codigo, SITUACAO_LABELS[SITUACAO_FORA])


def _fmt_pct(valor: float | None) -> str:
    if valor is None:
        return "—"
    return f"{float(valor):.1f}".replace(".", ",") + "%"


def _fmt_pts(valor: float | None) -> str:
    if valor is None:
        return "—"
    return f"{float(valor):.1f}".replace(".", ",")


def destino_whatsapp_parceiro(parceiro: Parceiro) -> tuple[str, str]:
    """Melhor destino do PDV (jid, nome): empresário → contato → telefone do cadastro."""
    contatos = [
        c
        for c in parceiro.contatos.all()
        if c.ativo and (c.telefone or "").strip()
    ]
    contatos.sort(key=lambda c: (c.nome or "").casefold())
    preferidos = [c for c in contatos if c.eh_empresario()]
    outros = [c for c in contatos if not c.eh_empresario()]
    for c in preferidos + outros:
        jid = jid_individual(c.telefone)
        if len(jid) >= 12:
            return jid, (c.nome or "Contato").strip()
    jid = jid_individual(getattr(parceiro, "telefone", "") or "")
    if len(jid) >= 12:
        nome = (
            (getattr(parceiro, "contato_nome", "") or "").strip()
            or parceiro.nome
            or "Parceiro"
        )
        return jid, nome
    return "", ""


def telefone_whatsapp_parceiro(parceiro: Parceiro) -> str:
    jid, _ = destino_whatsapp_parceiro(parceiro)
    return jid


def _emoji_vs_canal(pts: float | None, peso: float) -> str:
    if pts is None:
        return "⬜"
    return "✅" if float(pts) >= float(peso) else "❌"


def montar_mensagem_whatsapp_bko(
    avaliacao: BkoAvaliacaoParceiro,
    competencia: BkoCompetencia,
    *,
    situacao: str | None = None,
) -> str:
    """Texto pronto para WhatsApp: Canal Local, números do PDV e qualificação."""
    parceiro = avaliacao.parceiro
    sit = situacao or situacao_bko(bool(parceiro.bko_ativo), avaliacao.faixa)
    sit_label = situacao_bko_label(sit)
    faixa_label = dict(BkoAvaliacaoParceiro.Faixa.choices).get(
        avaliacao.faixa, avaliacao.faixa
    )
    incompleto = "" if avaliacao.completo else " · apuração incompleta"

    emoji_sit = {
        SITUACAO_PARTICIPA: "🟢",
        SITUACAO_ENTRAR: "🟦",
        SITUACAO_SAIR: "🔴",
        SITUACAO_FORA: "⚪",
    }.get(sit, "⚪")

    linhas = [
        f"🏆 *Projeto BKO · {label_anomes(competencia.anomes)}*",
        "",
        f"📍 *PDV:* {parceiro.nome} (`{parceiro.codigo_pdv}`)",
        f"{emoji_sit} *Situação:* {sit_label}",
        f"🎖 *Faixa:* {faixa_label} · Aderência *{_fmt_pct(avaliacao.aderencia_pct)}*{incompleto}",
        "",
        "🎯 *Canal Local (régua)*",
        (
            f"• SPD {_fmt_pct(competencia.canal_spd)}  ·  "
            f"FPD {_fmt_pct(competencia.canal_fpd)}  ·  "
            f"Match {_fmt_pct(competencia.canal_match)}"
        ),
        (
            f"• Aprov. {_fmt_pct(competencia.canal_aproveitamento)}  ·  "
            f"Churn {_fmt_pct(competencia.canal_churn)}"
        ),
        "",
        "📊 *Seus indicadores × Canal*",
        (
            f"{_emoji_vs_canal(avaliacao.pts_spd, PESOS['spd'])} "
            f"*SPD* {_fmt_pct(avaliacao.spd_pct)} → "
            f"{_fmt_pts(avaliacao.pts_spd)}/{_fmt_pts(PESOS['spd'])}"
        ),
        (
            f"{_emoji_vs_canal(avaliacao.pts_fpd, PESOS['fpd'])} "
            f"*FPD* {_fmt_pct(avaliacao.fpd_pct)} → "
            f"{_fmt_pts(avaliacao.pts_fpd)}/{_fmt_pts(PESOS['fpd'])}"
        ),
        (
            f"{_emoji_vs_canal(avaliacao.pts_match, PESOS['match'])} "
            f"*Match* {_fmt_pct(avaliacao.match_pct)} → "
            f"{_fmt_pts(avaliacao.pts_match)}/{_fmt_pts(PESOS['match'])}"
        ),
        (
            f"{_emoji_vs_canal(avaliacao.pts_aproveitamento, PESOS['aproveitamento'])} "
            f"*Aprov.* {_fmt_pct(avaliacao.aproveitamento_pct)} → "
            f"{_fmt_pts(avaliacao.pts_aproveitamento)}/{_fmt_pts(PESOS['aproveitamento'])}"
        ),
        (
            f"{_emoji_vs_canal(avaliacao.pts_churn, PESOS['churn'])} "
            f"*Churn* {_fmt_pct(avaliacao.churn_m3_vol_pct)} → "
            f"{_fmt_pts(avaliacao.pts_churn)}/{_fmt_pts(PESOS['churn'])}"
        ),
        "",
        "✅ peso cheio só se *melhor* que o Canal Local · senão zera",
    ]
    return "\n".join(linhas)


def montar_mensagem_ranking_carteira(
    avaliacoes: list[BkoAvaliacaoParceiro],
    competencia: BkoCompetencia,
    *,
    titulo_carteira: str = "sua carteira",
) -> str:
    """Ranking WhatsApp da carteira (ordenado por aderência)."""
    medalhas = ("🥇", "🥈", "🥉")
    linhas = [
        f"🏆 *Ranking BKO · {label_anomes(competencia.anomes)}*",
        f"📁 {titulo_carteira}",
        "",
        "🎯 *Canal Local*",
        (
            f"SPD {_fmt_pct(competencia.canal_spd)} · "
            f"FPD {_fmt_pct(competencia.canal_fpd)} · "
            f"Match {_fmt_pct(competencia.canal_match)} · "
            f"Aprov. {_fmt_pct(competencia.canal_aproveitamento)} · "
            f"Churn {_fmt_pct(competencia.canal_churn)}"
        ),
        "",
        f"📋 *PDVs ({len(avaliacoes)})*",
    ]
    if not avaliacoes:
        linhas.append("_Nenhum PDV neste recorte._")
        return "\n".join(linhas)

    ordenadas = sorted(
        avaliacoes,
        key=lambda a: (-float(a.aderencia_pct or 0), (a.parceiro.nome or "").casefold()),
    )
    for i, av in enumerate(ordenadas, start=1):
        sit = situacao_bko(bool(av.parceiro.bko_ativo), av.faixa)
        faixa_label = dict(BkoAvaliacaoParceiro.Faixa.choices).get(av.faixa, av.faixa)
        prefixo = medalhas[i - 1] if i <= 3 else f"{i}."
        linhas.append(
            f"{prefixo} *{av.parceiro.nome}* (`{av.parceiro.codigo_pdv}`) — "
            f"*{_fmt_pct(av.aderencia_pct)}* · {faixa_label} · {situacao_bko_label(sit)}"
        )
    linhas.extend(["", "_Aderência = soma dos pesos (cheio só se melhor que o Canal)._"])
    return "\n".join(linhas)


def enviar_whatsapp_bko(
    avaliacao: BkoAvaliacaoParceiro,
    competencia: BkoCompetencia,
    user,
    *,
    situacao: str | None = None,
):
    """Envia o scorecard BKO pelo WhatsApp Evolution da instância logada."""
    from gestao.messaging.envio import DestinoEnvio, ResumoEnvio, _enviar_para_lista
    from gestao.models import EnvioWhatsApp

    mensagem = montar_mensagem_whatsapp_bko(
        avaliacao, competencia, situacao=situacao
    )
    jid, nome = destino_whatsapp_parceiro(avaliacao.parceiro)
    if not jid:
        return ResumoEnvio(
            erros=1,
            detalhes=[
                f"{avaliacao.parceiro.nome}: sem WhatsApp cadastrado "
                "(contato empresário/backoffice ou telefone do PDV)."
            ],
        )
    return _enviar_para_lista(
        tipo=EnvioWhatsApp.Tipo.LIVRE,
        mensagem=mensagem,
        destinos=[
            DestinoEnvio(jid=jid, nome=nome, parceiro=avaliacao.parceiro)
        ],
        parceiro=avaliacao.parceiro,
        user=user,
    )


def anomes_atual(hoje: date | None = None) -> int:
    d = hoje or timezone.localdate()
    return d.year * 100 + d.month


def anomes_menos(anomes: int, meses: int) -> int:
    ano, mes = divmod(int(anomes), 100)
    mes -= meses
    while mes <= 0:
        mes += 12
        ano -= 1
    while mes > 12:
        mes -= 12
        ano += 1
    return ano * 100 + mes


def label_anomes(anomes: int) -> str:
    a = int(anomes or 0)
    if a < 100001:
        return str(a)
    return f"{a % 100:02d}/{a // 100}"


def _pts_menor_melhor(valor: float | None, canal: float | None, peso: float) -> float:
    """SPD / FPD / Churn: peso cheio só se melhor que o Canal Local (valor < canal); senão 0."""
    if valor is None or canal is None:
        return 0.0
    if float(valor) < float(canal):
        return float(peso)
    return 0.0


def _pts_maior_melhor(valor: float | None, canal: float | None, peso: float) -> float:
    """Match / Aproveitamento: peso cheio só se melhor que o Canal Local (valor > canal); senão 0."""
    if valor is None or canal is None:
        return 0.0
    if float(valor) > float(canal):
        return float(peso)
    return 0.0


def _nota_indicador(pts: float, peso: float) -> str:
    if peso <= 0:
        return BkoAvaliacaoParceiro.Faixa.PENDENTE
    ratio = pts / peso
    if ratio >= 0.90:
        return BkoAvaliacaoParceiro.Faixa.EXCELENTE
    if ratio >= 0.75:
        return BkoAvaliacaoParceiro.Faixa.ADEQUADO
    if ratio >= 0.60:
        return BkoAvaliacaoParceiro.Faixa.ATENCAO
    if ratio >= 0.40:
        return BkoAvaliacaoParceiro.Faixa.CRITICO
    return BkoAvaliacaoParceiro.Faixa.GRAVE


def _faixa_aderencia(aderencia: float) -> str:
    if aderencia >= 90:
        return BkoAvaliacaoParceiro.Faixa.EXCELENTE
    if aderencia >= 75:
        return BkoAvaliacaoParceiro.Faixa.ADEQUADO
    if aderencia >= 60:
        return BkoAvaliacaoParceiro.Faixa.ATENCAO
    if aderencia >= 40:
        return BkoAvaliacaoParceiro.Faixa.CRITICO
    return BkoAvaliacaoParceiro.Faixa.GRAVE


def _rebaixar_faixa(faixa: str, degraus: int = 1) -> str:
    try:
        idx = _FAIXAS_ORDEM.index(faixa)
    except ValueError:
        return faixa
    return _FAIXAS_ORDEM[max(0, idx - degraus)]


def calcular_pontos(avaliacao: BkoAvaliacaoParceiro, competencia: BkoCompetencia) -> dict[str, Any]:
    pts_spd = _pts_menor_melhor(avaliacao.spd_pct, competencia.canal_spd, PESOS["spd"])
    pts_fpd = _pts_menor_melhor(avaliacao.fpd_pct, competencia.canal_fpd, PESOS["fpd"])
    pts_match = _pts_maior_melhor(avaliacao.match_pct, competencia.canal_match, PESOS["match"])
    pts_apr = _pts_maior_melhor(
        avaliacao.aproveitamento_pct, competencia.canal_aproveitamento, PESOS["aproveitamento"]
    )
    pts_churn = _pts_menor_melhor(
        avaliacao.churn_m3_vol_pct, competencia.canal_churn, PESOS["churn"]
    )

    preenchidos = [
        ("spd", avaliacao.spd_pct is not None, pts_spd, PESOS["spd"]),
        ("fpd", avaliacao.fpd_pct is not None, pts_fpd, PESOS["fpd"]),
        ("match", avaliacao.match_pct is not None, pts_match, PESOS["match"]),
        ("aproveitamento", avaliacao.aproveitamento_pct is not None, pts_apr, PESOS["aproveitamento"]),
        ("churn", avaliacao.churn_m3_vol_pct is not None, pts_churn, PESOS["churn"]),
    ]
    completo = (
        all(ok for _, ok, _, _ in preenchidos)
        and competencia.canal_spd is not None
        and competencia.canal_fpd is not None
        and competencia.canal_match is not None
        and competencia.canal_aproveitamento is not None
        and competencia.canal_churn is not None
    )

    aderencia = round(pts_spd + pts_fpd + pts_match + pts_apr + pts_churn, 2)
    if not completo:
        faixa = BkoAvaliacaoParceiro.Faixa.PENDENTE
    else:
        faixa = _faixa_aderencia(aderencia)
        for _, ok, pts, peso in preenchidos:
            if not ok:
                continue
            nota = _nota_indicador(pts, peso)
            if nota in {
                BkoAvaliacaoParceiro.Faixa.CRITICO,
                BkoAvaliacaoParceiro.Faixa.GRAVE,
            }:
                faixa = _rebaixar_faixa(faixa, 1)
                break

    return {
        "pts_spd": pts_spd,
        "pts_fpd": pts_fpd,
        "pts_match": pts_match,
        "pts_aproveitamento": pts_apr,
        "pts_churn": pts_churn,
        "aderencia_pct": aderencia,
        "faixa": faixa,
        "completo": completo,
    }


def aplicar_pontos(avaliacao: BkoAvaliacaoParceiro, competencia: BkoCompetencia) -> BkoAvaliacaoParceiro:
    dados = calcular_pontos(avaliacao, competencia)
    for k, v in dados.items():
        setattr(avaliacao, k, v)
    return avaliacao


def _safra_fpd_yyyymm(competencia: BkoCompetencia | None = None) -> str:
    """Safra que fecha em ~60 dias: competência − 2 meses (ex.: 11/2026 → 09/2026)."""
    if competencia is not None:
        return f"{anomes_menos(int(competencia.anomes), 2):06d}"
    from gestao.fpd_format import mes_tratar_yyyymm

    return mes_tratar_yyyymm()


def _totais_mes_fpd(rel: RelatorioFPD, mes_yyyymm: str) -> tuple[int, int] | None:
    from gestao.fpd_format import mes_para_yyyymm

    alvo = mes_para_yyyymm(mes_yyyymm)
    for m in (rel.detalhes or {}).get("meses") or []:
        if mes_para_yyyymm(m.get("mes_yyyymm") or m.get("mes")) == alvo:
            return int(m.get("total") or 0), int(m.get("abertas") or 0)
    return None


def _fpd_mais_recente(
    parceiro_id: int,
    indicador: str,
    mes_yyyymm: str | None = None,
) -> float | None:
    """% do PDV na safra que fecha (MES_VENC), igual à visão do relatório FPD."""
    from gestao.fpd_format import visao_fpd

    row = (
        RelatorioFPD.objects.filter(
            parceiro_id=parceiro_id,
            indicador=indicador,
            segmento=RelatorioFPD.Segmento.TODOS,
        )
        .order_by("-criado_em")
        .first()
    )
    if not row:
        return None
    mes = mes_yyyymm or _safra_fpd_yyyymm()
    visao = visao_fpd(row, mes)
    if visao is None:
        return None
    return round(float(visao["percentual"]), 2)


def _ids_relatorio_fpd_latest_por_pdv(indicador: str):
    """Último relatório por PDV daquele indicador (não só o último lote).

    Com preservação de indicadores, FPD pode ficar num lote antigo e SPD no
    lote novo — filtrar só o último lote deixava FPD residual (ex.: 3/10=30%).
    """
    from django.db.models import Max

    return (
        RelatorioFPD.objects.filter(
            indicador=indicador,
            segmento=RelatorioFPD.Segmento.TODOS,
            parceiro_id__isnull=False,
        )
        .values("parceiro_id")
        .annotate(uid=Max("id"))
        .values_list("uid", flat=True)
    )


def _canal_indicador_fpd(
    indicador: str,
    mes_yyyymm: str | None = None,
) -> dict[str, float | int | None] | None:
    """
    Mesma conta do relatório por PDV: abertas / total × 100 na safra que fecha.
    Retorna dict com pct e totais (para diagnóstico na sync).
    """
    ids = list(_ids_relatorio_fpd_latest_por_pdv(indicador))
    if not ids:
        return None
    mes = mes_yyyymm or _safra_fpd_yyyymm()
    qs = RelatorioFPD.objects.filter(id__in=ids).only("detalhes")
    total = abertas = pdvs = 0
    for row in qs:
        totais = _totais_mes_fpd(row, mes)
        if totais is None:
            continue
        pdvs += 1
        total += totais[0]
        abertas += totais[1]
    if pdvs <= 0 or total <= 0:
        return None
    return {
        "pct": round(abertas / total * 100.0, 2),
        "total": total,
        "abertas": abertas,
        "pdvs": pdvs,
        "safra": mes,
    }


def _vl_gross_osab(hist: HistoricoOSAB) -> tuple[float, float]:
    """Mesmos numeradores da msg WhatsApp OSAB (realizado_gross / realizado_vl)."""
    vl = float(hist.realizado_vl or 0)
    gross = float(hist.realizado_gross or 0)
    if vl <= 0:
        detalhes = hist.detalhes or {}
        vl = float(detalhes.get("total_vl") or 0)
        gross = float(detalhes.get("total_gross") or gross)
    return vl, gross


def _aproveitamento_pct(vl: float, gross: float) -> float | None:
    """Fórmula da mensagem OSAB: gross / VL × 100."""
    if vl <= 0:
        return None
    return round(gross / vl * 100.0, 2)


def _aproveitamento_osab(parceiro_id: int) -> float | None:
    hist = (
        HistoricoOSAB.objects.filter(parceiro_id=parceiro_id)
        .order_by("-data_processamento")
        .first()
    )
    if not hist:
        return None
    vl, gross = _vl_gross_osab(hist)
    return _aproveitamento_pct(vl, gross)


def _historicos_osab_canal(competencia: BkoCompetencia | None = None):
    """
    Históricos da última geração OSAB (os mesmos da msg WPP).
    Se a competência tiver anomes e os detalhes tiverem ano/mes, prioriza esse mês.
    """
    from datetime import timedelta

    from django.db.models import Max

    qs = HistoricoOSAB.objects.filter(parceiro_id__isnull=False)
    if competencia is not None:
        am = int(competencia.anomes)
        ano, mes = divmod(am, 100)
        do_mes = list(
            qs.filter(detalhes__anomes=am).order_by("parceiro_id", "-data_processamento")
        )
        if not do_mes:
            do_mes = list(
                qs.filter(detalhes__ano=ano, detalhes__mes=mes).order_by(
                    "parceiro_id", "-data_processamento"
                )
            )
        if do_mes:
            # 1 por PDV (mais recente do mês)
            vistos: set[int] = set()
            escolhidos = []
            for h in do_mes:
                if h.parceiro_id in vistos:
                    continue
                vistos.add(h.parceiro_id)
                escolhidos.append(h)
            return escolhidos

    tmax = qs.aggregate(m=Max("data_processamento"))["m"]
    if not tmax:
        return []
    # Lote da última corrida (evita misturar OSAB antiga de outros PDVs)
    return list(
        qs.filter(data_processamento__gte=tmax - timedelta(minutes=30)).order_by(
            "parceiro_id", "-data_processamento"
        )
    )


def _canal_aproveitamento_osab(competencia: BkoCompetencia | None = None) -> float | None:
    """
    Canal = Gross ÷ VL × 100, mesma regra da msg WhatsApp OSAB:
    - VL = pedidos com DATA_ABERTURA no mês (exceto status ignorados)
    - Gross = pedidos com DATA_FECHAMENTO no mês e situação Concluído
    Conta direto na VendaOSAB do mês da competência (evita misturar histórico antigo).
    """
    from gestao.models import VendaOSAB
    from gestao.pipelines.osab import STATUS_IGNORADOS

    if competencia is None:
        historicos = _historicos_osab_canal(None)
        if not historicos:
            return None
        vistos: set[int] = set()
        total_vl = total_gross = 0.0
        for hist in historicos:
            if hist.parceiro_id in vistos:
                continue
            vistos.add(hist.parceiro_id)
            vl, gross = _vl_gross_osab(hist)
            if vl <= 0:
                continue
            total_vl += vl
            total_gross += gross
        return _aproveitamento_pct(total_vl, total_gross)

    ano, mes = divmod(int(competencia.anomes), 100)
    vl_qs = (
        VendaOSAB.objects.filter(
            data_abertura__year=ano,
            data_abertura__month=mes,
        )
        .exclude(pdv_nome="")
        .exclude(situacao="")
        .exclude(situacao__isnull=True)
    )
    for st in STATUS_IGNORADOS:
        vl_qs = vl_qs.exclude(situacao=st)
    total_vl = vl_qs.count()

    from django.db.models.functions import Lower

    gross_qs = VendaOSAB.objects.filter(
        data_fechamento__year=ano,
        data_fechamento__month=mes,
    ).exclude(pdv_nome="")
    # Mesma regra da msg: situacao "concluído" / "concluido"
    total_gross = gross_qs.annotate(sit=Lower("situacao")).filter(
        sit__in=["concluído", "concluido"]
    ).count()

    logger.info(
        "BKO aproveitamento canal anomes=%s vl=%s gross=%s (oficial tipicamente abertos/concluídos do mês)",
        competencia.anomes,
        total_vl,
        total_gross,
    )
    return _aproveitamento_pct(float(total_vl), float(total_gross))


def atualizar_canal_local_auto(competencia: BkoCompetencia) -> dict[str, float | None]:
    """
    Preenche Canal Local · SPD / FPD / Aproveitamento a partir das bases.
    Match e Churn continuam manuais. Não altera competência fechada.
    """
    if competencia.status == BkoCompetencia.Status.FECHADA:
        return {
            "canal_spd": competencia.canal_spd,
            "canal_fpd": competencia.canal_fpd,
            "canal_aproveitamento": competencia.canal_aproveitamento,
            "atualizado": False,
        }

    safra = _safra_fpd_yyyymm(competencia)
    spd_info = _canal_indicador_fpd(RelatorioFPD.Indicador.SPD, safra)
    fpd_info = _canal_indicador_fpd(RelatorioFPD.Indicador.FPD, safra)
    apr = _canal_aproveitamento_osab(competencia)
    spd = None if spd_info is None else spd_info["pct"]
    fpd = None if fpd_info is None else fpd_info["pct"]

    campos: list[str] = []
    if spd is not None and competencia.canal_spd != spd:
        competencia.canal_spd = spd
        campos.append("canal_spd")
    if fpd is not None and competencia.canal_fpd != fpd:
        competencia.canal_fpd = fpd
        campos.append("canal_fpd")
    if apr is not None and competencia.canal_aproveitamento != apr:
        competencia.canal_aproveitamento = apr
        campos.append("canal_aproveitamento")

    if campos:
        campos.append("atualizado_em")
        competencia.save(update_fields=campos)
        logger.info(
            "BKO canal local atualizado anomes=%s spd=%s%s fpd=%s%s apr=%s",
            competencia.anomes,
            competencia.canal_spd,
            f" ({spd_info['abertas']}/{spd_info['total']} pdvs={spd_info['pdvs']})"
            if spd_info
            else "",
            competencia.canal_fpd,
            f" ({fpd_info['abertas']}/{fpd_info['total']} pdvs={fpd_info['pdvs']})"
            if fpd_info
            else "",
            competencia.canal_aproveitamento,
        )

    return {
        "canal_spd": competencia.canal_spd,
        "canal_fpd": competencia.canal_fpd,
        "canal_aproveitamento": competencia.canal_aproveitamento,
        "atualizado": bool(campos),
        "spd_detalhe": spd_info,
        "fpd_detalhe": fpd_info,
    }


def _churn_m3_vol(parceiro_id: int, anomes_competencia: int) -> float | None:
    """Taxa VOL da safra M-3; senão média das safras disponíveis com VOL."""
    alvo = anomes_menos(anomes_competencia, 3)
    row = (
        HistoricoChurn.objects.filter(parceiro_id=parceiro_id, anomes_gross=alvo)
        .order_by("-data_analise")
        .first()
    )
    if row and (row.taxa_churn_vol or row.churn_vol):
        return float(row.taxa_churn_vol)
    agg = (
        HistoricoChurn.objects.filter(parceiro_id=parceiro_id, churn_vol__gt=0)
        .order_by("-anomes_gross")[:3]
    )
    vals = [float(r.taxa_churn_vol) for r in agg if r.taxa_churn_vol]
    if not vals:
        return None
    return round(sum(vals) / len(vals), 2)


def garantir_competencia(anomes: int | None = None) -> BkoCompetencia:
    am = int(anomes or anomes_atual())
    comp, _ = BkoCompetencia.objects.get_or_create(anomes=am)
    return comp


@transaction.atomic
def sincronizar_avaliacoes(
    competencia: BkoCompetencia,
    *,
    forcar_auto: bool = True,
) -> dict[str, Any]:
    """Atualiza Canal Local (SPD/FPD/Aproveitamento) e avaliações dos PDVs BKO."""
    if competencia.status == BkoCompetencia.Status.FECHADA:
        return {
            "criados": 0,
            "atualizados": 0,
            "ignorados_fechada": 1,
            "canal": atualizar_canal_local_auto(competencia),
        }

    canal = atualizar_canal_local_auto(competencia)
    # Recarrega valores salvos para o cálculo de pontos abaixo.
    competencia.refresh_from_db(
        fields=["canal_spd", "canal_fpd", "canal_aproveitamento", "atualizado_em"]
    )

    # Avalia todos os PDVs ativos: participantes + candidatos a entrar.
    parceiros = list(Parceiro.objects.filter(ativo=True))
    criados = atualizados = 0
    for p in parceiros:
        av, created = BkoAvaliacaoParceiro.objects.get_or_create(
            competencia=competencia,
            parceiro=p,
        )
        dirty = False

        def set_auto(campo_pct: str, origem_campo: str, valor: float | None):
            nonlocal dirty
            origem = getattr(av, origem_campo)
            if valor is None:
                return
            if origem == BkoAvaliacaoParceiro.Origem.MANUAL and not forcar_auto:
                return
            if origem == BkoAvaliacaoParceiro.Origem.MANUAL and forcar_auto:
                # Não sobrescreve manual no sync padrão
                return
            if getattr(av, campo_pct) != valor or origem != BkoAvaliacaoParceiro.Origem.AUTO:
                setattr(av, campo_pct, valor)
                setattr(av, origem_campo, BkoAvaliacaoParceiro.Origem.AUTO)
                dirty = True

        safra_pdv = _safra_fpd_yyyymm(competencia)
        set_auto(
            "spd_pct",
            "origem_spd",
            _fpd_mais_recente(p.pk, RelatorioFPD.Indicador.SPD, safra_pdv),
        )
        set_auto(
            "fpd_pct",
            "origem_fpd",
            _fpd_mais_recente(p.pk, RelatorioFPD.Indicador.FPD, safra_pdv),
        )
        set_auto("aproveitamento_pct", "origem_aproveitamento", _aproveitamento_osab(p.pk))
        set_auto("churn_m3_vol_pct", "origem_churn", _churn_m3_vol(p.pk, competencia.anomes))

        aplicar_pontos(av, competencia)
        av.save()
        if created:
            criados += 1
        elif dirty:
            atualizados += 1
        else:
            # ainda recalcula pontos se canal mudou
            atualizados += 1

    return {
        "criados": criados,
        "atualizados": atualizados,
        "ignorados_fechada": 0,
        "canal": canal,
    }


def sincronizar_bko_apos_import(*, anomes: int | None = None) -> dict[str, Any]:
    """Chamado após import FPD/OSAB para refrescar Canal Local + scorecards."""
    competencia = garantir_competencia(anomes or anomes_atual())
    if competencia.status == BkoCompetencia.Status.FECHADA:
        logger.info(
            "BKO sync pós-import ignorado: competência %s fechada", competencia.anomes
        )
        return {"ok": False, "motivo": "fechada", "anomes": competencia.anomes}
    resultado = sincronizar_avaliacoes(competencia, forcar_auto=True)
    resultado["ok"] = True
    resultado["anomes"] = competencia.anomes
    return resultado


def recalcular_todas(competencia: BkoCompetencia) -> int:
    n = 0
    for av in competencia.avaliacoes.select_related("parceiro"):
        aplicar_pontos(av, competencia)
        av.save(
            update_fields=[
                "pts_spd",
                "pts_fpd",
                "pts_match",
                "pts_aproveitamento",
                "pts_churn",
                "aderencia_pct",
                "faixa",
                "completo",
                "atualizado_em",
            ]
        )
        n += 1
    return n


def fechar_competencia(competencia: BkoCompetencia, user) -> BkoCompetencia:
    sincronizar_avaliacoes(competencia, forcar_auto=False)
    recalcular_todas(competencia)
    competencia.status = BkoCompetencia.Status.FECHADA
    competencia.fechado_em = timezone.now()
    competencia.fechado_por = user
    competencia.save(
        update_fields=["status", "fechado_em", "fechado_por", "atualizado_em"]
    )
    return competencia


def reabrir_competencia(competencia: BkoCompetencia) -> BkoCompetencia:
    competencia.status = BkoCompetencia.Status.ABERTA
    competencia.fechado_em = None
    competencia.fechado_por = None
    competencia.save(
        update_fields=["status", "fechado_em", "fechado_por", "atualizado_em"]
    )
    return competencia


def medias_carteira(
    competencia: BkoCompetencia,
    *,
    parceiro_ids: set[int] | list[int] | None = None,
) -> dict[str, float | None]:
    """Médias dos participantes oficiais (bko_ativo), opcionalmente no escopo visível."""
    qs = competencia.avaliacoes.filter(parceiro__bko_ativo=True)
    if parceiro_ids is not None:
        qs = qs.filter(parceiro_id__in=parceiro_ids)

    def _avg(field: str) -> float | None:
        v = qs.aggregate(a=Avg(field))["a"]
        return round(float(v), 2) if v is not None else None

    return {
        "spd": _avg("spd_pct"),
        "fpd": _avg("fpd_pct"),
        "match": _avg("match_pct"),
        "aproveitamento": _avg("aproveitamento_pct"),
        "churn": _avg("churn_m3_vol_pct"),
        "aderencia": _avg("aderencia_pct"),
    }


def importar_match_serasa(competencia: BkoCompetencia, linhas: list[dict]) -> dict[str, Any]:
    """linhas: [{parceiro_id|codigo_pdv|nome, match_pct}]"""
    from gestao.parceiros import indice_parceiros, resolver_parceiro_id

    if competencia.status == BkoCompetencia.Status.FECHADA:
        raise ValueError("Competência fechada — reabra para importar Match Serasa.")

    indice = indice_parceiros()
    ok = 0
    erros: list[str] = []
    for i, row in enumerate(linhas, start=1):
        parceiro_id = row.get("parceiro_id")
        if not parceiro_id:
            chave = row.get("codigo_pdv") or row.get("nome") or row.get("pdv")
            if chave:
                p = Parceiro.objects.filter(codigo_pdv__iexact=str(chave).strip()).first()
                if p:
                    parceiro_id = p.pk
                else:
                    parceiro_id = resolver_parceiro_id(str(chave), indice)
        if not parceiro_id:
            erros.append(f"Linha {i}: PDV não encontrado ({row})")
            continue
        try:
            pct = float(str(row.get("match_pct")).replace(",", "."))
        except (TypeError, ValueError):
            erros.append(f"Linha {i}: match_pct inválido")
            continue
        av, _ = BkoAvaliacaoParceiro.objects.get_or_create(
            competencia=competencia,
            parceiro_id=parceiro_id,
        )
        av.match_pct = pct
        av.origem_match = BkoAvaliacaoParceiro.Origem.MANUAL
        aplicar_pontos(av, competencia)
        av.save()
        # Garante flag BKO
        Parceiro.objects.filter(pk=parceiro_id, bko_ativo=False).update(bko_ativo=True)
        ok += 1
    return {"ok": ok, "erros": erros}
