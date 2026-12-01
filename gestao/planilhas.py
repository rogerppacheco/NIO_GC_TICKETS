from __future__ import annotations

import io
from datetime import datetime
from pathlib import Path

import pandas as pd
from django.utils import timezone

from tickets.models import Parceiro

from .models import HistoricoChurn, RelatorioFPD, VendaOSAB
from .periodo import periodo_ativo
from .pipelines.osab import linhas_capilaridade_pdv


def _celula_excel(valor):
    """OpenPyXL recusa datetime com tz; pd.NaT também quebra utcoffset."""
    if valor is None:
        return None
    try:
        if pd.isna(valor):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(valor, datetime):
        try:
            if timezone.is_aware(valor):
                valor = timezone.localtime(valor)
            return valor.replace(tzinfo=None)
        except (TypeError, ValueError, OverflowError):
            return None
    return valor


def df_para_xlsx(df: pd.DataFrame, nome_arquivo: str) -> tuple[bytes, str]:
    return dfs_para_xlsx({"Planilha1": df}, nome_arquivo)


def dfs_para_xlsx(abas: dict[str, pd.DataFrame], nome_arquivo: str) -> tuple[bytes, str]:
    """Gera Excel com uma ou mais abas (openpyxl)."""
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        for nome_aba, df in abas.items():
            trabalho = df.copy() if df is not None else pd.DataFrame()
            if not trabalho.empty:
                for col in trabalho.columns:
                    trabalho[col] = trabalho[col].map(_celula_excel)
            sheet = (nome_aba or "Planilha")[:31] or "Planilha"
            trabalho.to_excel(writer, sheet_name=sheet, index=False)
    return buf.getvalue(), nome_arquivo


def _tag(parceiro: Parceiro) -> str:
    return (parceiro.nome or "PDV").replace(" ", "_")[:40]


def planilha_capilaridade(parceiro: Parceiro, filtros: dict | None = None) -> tuple[bytes, str]:
    linhas = linhas_capilaridade_pdv(parceiro, filtros)
    df = pd.DataFrame(
        [
            {
                "TT": l.get("matricula_vendedor"),
                "Nome": l.get("nome_vendedor"),
                "Cargo": l.get("cargo_funcao"),
                "Situação": l.get("situacao_funcional"),
                "PDV": l.get("pdv_nome"),
                "Status": l.get("status"),
                "Dias sem vender": l.get("dias_sem_vender"),
                "Última venda": l.get("ultima_venda"),
            }
            for l in linhas
        ]
    )
    if df.empty:
        df = pd.DataFrame(columns=["TT", "Nome", "Cargo", "Situação", "PDV", "Status"])
    return df_para_xlsx(df, f"Capilaridade_{_tag(parceiro)}.xlsx")


# Colunas canônicas do upload OSAB (e-mail / BI), na ordem do relatório.
_COLUNAS_OSAB = [
    "PEDIDO",
    "DT_REF",
    "DESCRICAO",
    "PDV_SAP",
    "MATRICULA_VENDEDOR",
    "NOME_VENDEDOR",
    "DATA_ABERTURA",
    "DATA_FECHAMENTO",
    "SITUACAO",
    "VELOCIDADE",
    "MEIO_PAGAMENTO",
    "LOCALIDADE",
    "OFERTA",
    "NM_GC",
    "GERENCIA",
]


def planilha_osab(parceiro: Parceiro) -> tuple[bytes, str]:
    """Excel OSAB do parceiro no período ativo, com colunas no formato do upload."""
    ano, mes = periodo_ativo()
    qs = VendaOSAB.objects.filter(
        parceiro=parceiro, data_abertura__year=ano, data_abertura__month=mes
    ).order_by("data_abertura", "pedido")
    rows = [
        {
            "PEDIDO": v.pedido,
            "DT_REF": v.dt_ref,
            "DESCRICAO": v.pdv_nome,
            "PDV_SAP": v.pdv_sap,
            "MATRICULA_VENDEDOR": v.matricula_vendedor,
            "NOME_VENDEDOR": v.nome_vendedor,
            "DATA_ABERTURA": v.data_abertura,
            "DATA_FECHAMENTO": v.data_fechamento,
            "SITUACAO": v.situacao,
            "VELOCIDADE": v.velocidade,
            "MEIO_PAGAMENTO": v.meio_pagamento,
            "LOCALIDADE": v.municipio,
            "OFERTA": v.oferta,
            "NM_GC": v.nm_gc,
            "GERENCIA": v.gerencia,
        }
        for v in qs
    ]
    df = pd.DataFrame(rows, columns=_COLUNAS_OSAB) if rows else pd.DataFrame(columns=_COLUNAS_OSAB)
    return df_para_xlsx(df, f"OSAB_{_tag(parceiro)}_{mes:02d}-{ano}.xlsx")


from .fpd_format import planilha_fpd


def _detalhes_churn_do_arquivo_lote(parceiro: Parceiro, data_analise=None) -> list[dict]:
    """Reconstrói a base detalhada a partir do arquivo salvo no último lote de Churn."""
    from .excel import ler_planilha, resolver_coluna
    from .models import LoteImportacao
    from .parceiros import indice_parceiros, resolver_parceiro_id
    from .pipelines.churn import _linhas_detalhe_pdv
    from .periodo import hoje

    lote = (
        LoteImportacao.objects.filter(tipo=LoteImportacao.Tipo.CHURN, ok=True)
        .exclude(arquivo="")
        .order_by("-criado_em")
        .first()
    )
    if not lote or not lote.arquivo:
        return []
    try:
        with lote.arquivo.open("rb") as fh:
            df = ler_planilha(fh, lote.arquivo_nome or lote.arquivo.name)
    except Exception:
        return []
    col_pdv = resolver_coluna(df, ["DESC_APELIDO", "nm_pdv_rel"])
    col_anomes = resolver_coluna(df, ["ANOMES_GROSS"])
    col_tp = resolver_coluna(df, ["TP_RETIRADA"])
    if not col_pdv:
        return []
    indice = indice_parceiros()
    mask = []
    for valor in df[col_pdv].tolist():
        pid = resolver_parceiro_id(str(valor) if valor is not None else "", indice)
        mask.append(pid == parceiro.id)
    df_pdv = df[pd.Series(mask, index=df.index)].copy()
    if df_pdv.empty:
        # Fallback por nome do PDV na coluna.
        nome = (parceiro.nome or "").strip().upper()
        if nome:
            df_pdv = df[
                df[col_pdv].fillna("").astype(str).str.strip().str.upper() == nome
            ].copy()
    if df_pdv.empty:
        return []
    return _linhas_detalhe_pdv(
        df_pdv,
        col_anomes=col_anomes,
        col_tp=col_tp,
        data_analise=data_analise or hoje(),
    )


def planilha_churn(parceiro: Parceiro) -> tuple[bytes, str]:
    """Excel de churn do PDV: Resumo mês a mês (VOL/NÃO VOL, M3/M6) + Base detalhada."""
    from .periodo import label_anomes, rotulo_mx

    qs = HistoricoChurn.objects.filter(parceiro=parceiro).order_by("-data_analise", "-anomes_gross")
    ultima = qs.values_list("data_analise", flat=True).first()
    if ultima:
        qs = qs.filter(data_analise=ultima)
    historicos = list(qs)
    rows_resumo = []
    for h in historicos:
        nao_vol = max(0, int(h.churn or 0) - int(h.churn_vol or 0))
        rows_resumo.append(
            {
                "PDV": h.pdv_nome,
                "Safra": h.anomes_gross,
                "Safra rótulo": label_anomes(h.anomes_gross),
                "Marcação": rotulo_mx(h.anomes_gross, h.data_analise),
                "Gross": h.gross,
                "Churn": h.churn,
                "Taxa %": round(float(h.taxa_churn or 0), 2),
                "VOL": h.churn_vol,
                "NÃO VOL": nao_vol,
                "Taxa VOL %": round(float(h.taxa_churn_vol or 0), 2),
                "Remanescentes": h.remanescentes,
                "Bônus potencial": h.bonus_m10,
            }
        )
    df_resumo = (
        pd.DataFrame(rows_resumo)
        if rows_resumo
        else pd.DataFrame(
            columns=[
                "PDV",
                "Safra",
                "Safra rótulo",
                "Marcação",
                "Gross",
                "Churn",
                "Taxa %",
                "VOL",
                "NÃO VOL",
                "Taxa VOL %",
                "Remanescentes",
                "Bônus potencial",
            ]
        )
    )

    detalhes: list[dict] = []
    for h in historicos:
        if h.mensagem and h.detalhes:
            detalhes = list(h.detalhes)
            break
    if not detalhes:
        for h in historicos:
            if h.detalhes:
                detalhes = list(h.detalhes)
                break
    if not detalhes:
        detalhes = _detalhes_churn_do_arquivo_lote(
            parceiro, data_analise=ultima or (historicos[0].data_analise if historicos else None)
        )
        # Cacheia no registro da mensagem para os próximos envios.
        if detalhes:
            alvo = next((h for h in historicos if h.mensagem), None) or (
                historicos[0] if historicos else None
            )
            if alvo:
                HistoricoChurn.objects.filter(pk=alvo.pk).update(detalhes=detalhes)

    df_base = pd.DataFrame(detalhes) if detalhes else pd.DataFrame(
        columns=["MARCACAO", "CLASSIFICACAO"]
    )

    abas: dict[str, pd.DataFrame] = {
        "Resumo": df_resumo,
        "Base detalhada": df_base,
    }
    # Uma aba por marcação (M3, M6…) quando houver base.
    if detalhes:
        from collections import defaultdict

        por_mx: dict[str, list[dict]] = defaultdict(list)
        for row in detalhes:
            mx = str(row.get("MARCACAO") or "Sem marcação").strip() or "Sem marcação"
            por_mx[mx].append(row)
        for mx in sorted(por_mx.keys(), key=lambda x: (len(x), x)):
            abas[mx[:31]] = pd.DataFrame(por_mx[mx])

    return dfs_para_xlsx(abas, f"Churn_{_tag(parceiro)}.xlsx")


def planilha_acumulado(resumo: dict) -> tuple[bytes, str]:
    d0 = resumo.get("d0")
    d1 = resumo.get("d1")
    rows = [
        {
            "PDV": l["pdv"],
            "Meta VB": l["meta_vb"],
            "Realizado VB": l["realizado_vb"],
            "% meta VB": None if l["pct_vb"] is None else round(l["pct_vb"], 1),
            "VB D-1": l["d1_vb"],
            "VB D0": l["d0_vb"],
            "Meta Gross": l["meta_gross"],
            "Realizado Gross": l["realizado_gross"],
            "% meta Gross": None if l["pct_gross"] is None else round(l["pct_gross"], 1),
            "Gross D-1": l["d1_gross"],
            "Gross D0": l["d0_gross"],
            "D0": d0.isoformat() if d0 else "",
            "D-1": d1.isoformat() if d1 else "",
        }
        for l in resumo.get("linhas") or []
    ]
    df = pd.DataFrame(rows) if rows else pd.DataFrame(
        columns=["PDV", "Meta VB", "Realizado VB", "% meta VB", "VB D-1", "VB D0"]
    )
    mes, ano = resumo.get("mes"), resumo.get("ano")
    nome = f"Acumulado_{mes:02d}-{ano}.xlsx" if mes and ano else "Acumulado.xlsx"
    return df_para_xlsx(df, nome)


def planilha_ranking(ranking: dict) -> tuple[bytes, str]:
    rotulos = {
        "regular": "Base Regular",
        "iniciante": "Iniciante",
        "sem_cadastro": "Sem cadastro",
    }
    rows = []
    for chave, grupo in (ranking.get("grupos") or {}).items():
        for item in grupo:
            rows.append(
                {
                    "Grupo": rotulos.get(chave, chave),
                    "RKG": item.get("posicao"),
                    "PDV": item.get("pdv"),
                    "Especialista": item.get("especialista"),
                    "Esp. curto": item.get("especialista_curto"),
                    "PTS janela": item.get("pontos_dia"),
                    "BTU": item.get("vb_btu"),
                    "Padrão": item.get("vb_padrao"),
                    "PTS acumulado": item.get("pontos"),
                }
            )
    df = pd.DataFrame(rows) if rows else pd.DataFrame(
        columns=["Grupo", "RKG", "PDV", "Especialista", "PTS acumulado"]
    )
    periodo = ranking.get("periodo") or {}
    fim = periodo.get("fim")
    nome = f"Ranking_VB_{fim.isoformat()}.xlsx" if fim else "Ranking_VB.xlsx"
    return df_para_xlsx(df, nome)


def planilha_vb_sem_municipio(parceiros: list[Parceiro], data_ref=None) -> tuple[bytes, str]:
    from .pipelines.resultados import periodo_ranking, vendas_sem_municipio

    vendas = vendas_sem_municipio(parceiros, data_ref)
    periodo = periodo_ranking(data_ref)
    rows = [
        {
            "Pedido": v.pedido,
            "PDV": v.pdv_nome or (v.parceiro.nome if v.parceiro else ""),
            "Matrícula": v.matricula_vendedor,
            "Vendedor": v.nome_vendedor,
            "Município": v.municipio,
            "Situação": v.situacao,
            "Abertura": v.data_abertura,
            "Fechamento": v.data_fechamento,
            "Velocidade": v.velocidade,
        }
        for v in vendas
    ]
    df = pd.DataFrame(rows) if rows else pd.DataFrame(
        columns=["Pedido", "PDV", "Matrícula", "Vendedor", "Município", "Situação", "Abertura"]
    )
    fim = periodo.get("fim")
    nome = f"VB_sem_municipio_{fim.isoformat()}.xlsx" if fim else "VB_sem_municipio.xlsx"
    return df_para_xlsx(df, nome)


def bytes_arquivo_field(arquivo_field, nome_fallback: str) -> tuple[bytes, str]:
    if not arquivo_field:
        return b"", nome_fallback
    with arquivo_field.open("rb") as fh:
        nome = Path(arquivo_field.name).name or nome_fallback
        return fh.read(), nome
