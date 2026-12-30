from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

import pandas as pd
from dateutil.relativedelta import relativedelta
from django.utils import timezone

from ..excel import ler_planilha, resolver_coluna
from ..models import GrossMensal, HistoricoChurn
from ..parceiros import indice_parceiros, resolver_parceiro_id
from ..periodo import label_anomes, rotulo_mx
from tickets.models import Parceiro


def _to_int(valor) -> int:
    try:
        return int(valor or 0)
    except (TypeError, ValueError):
        return 0


def _to_float(valor) -> float:
    try:
        return float(valor or 0)
    except (TypeError, ValueError):
        return 0.0


def _to_bool_mei(valor) -> bool:
    return str(valor or "").strip().lower() in {"1", "true", "t", "sim", "s", "mei"}


def formatar_moeda(valor) -> str:
    return f"R$ {float(valor or 0):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


_LINHAS_SIMULADOR_CHURN = re.compile(
    r"(?im)^[ \t]*(?:-[ \t]*)?\*?B[oô]nus potencial.*$"
    r"|^[ \t]*💰[ \t]*\*?B[oô]nus potencial total:.*$"
    r"|^[ \t]*⚠️[ \t]*_?Valores simulados\..*$"
)


def mensagem_churn_sem_simulador(mensagem: str) -> str:
    """Remove o simulador de retorno financeiro. Grupos recebem só o operacional."""
    texto = _LINHAS_SIMULADOR_CHURN.sub("", mensagem or "")
    texto = re.sub(r"\n{3,}", "\n\n", texto)
    return texto.strip()


def _serializar_celula(valor: Any) -> Any:
    if valor is None:
        return None
    try:
        if pd.isna(valor):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(valor, (datetime, date, pd.Timestamp)):
        try:
            return valor.isoformat()
        except Exception:
            return str(valor)
    if hasattr(valor, "item"):
        try:
            return valor.item()
        except Exception:
            pass
    return valor


def _linhas_detalhe_pdv(
    df_pdv: pd.DataFrame,
    *,
    col_anomes: str | None,
    col_tp: str | None,
    data_analise: date,
) -> list[dict]:
    """Serializa a base do Excel do PDV com marcação Mx e VOL/NÃO VOL."""
    if df_pdv is None or df_pdv.empty:
        return []
    registros: list[dict] = []
    for _, row in df_pdv.iterrows():
        item = {str(col): _serializar_celula(row[col]) for col in df_pdv.columns}
        anomes_val = _to_int(row[col_anomes]) if col_anomes else 0
        item["MARCACAO"] = rotulo_mx(anomes_val, data_analise) if anomes_val else ""
        if col_tp:
            tp = str(row.get(col_tp) or "").strip().upper()
            item["CLASSIFICACAO"] = "VOL" if tp == "VOL" else "NAO_VOL"
        else:
            item["CLASSIFICACAO"] = ""
        registros.append(item)
    return registros


def processar_churn(arquivo, nome_arquivo: str) -> dict:
    df = ler_planilha(arquivo, nome_arquivo)
    col_pdv = resolver_coluna(df, ["DESC_APELIDO", "nm_pdv_rel"])
    col_anomes = resolver_coluna(df, ["ANOMES_GROSS"])
    col_tp = resolver_coluna(df, ["TP_RETIRADA"])
    col_mei = resolver_coluna(df, ["FLG_MEI"])
    col_seg = resolver_coluna(df, ["NM_SEG", "nm_seg"])
    col_motivo = resolver_coluna(df, ["DS_MOTIVO_RETIRADA"])
    if not col_pdv or not col_anomes:
        raise ValueError("Colunas obrigatórias: DESC_APELIDO/nm_pdv_rel e ANOMES_GROSS.")

    contagem = df.groupby([col_pdv, col_anomes]).size().reset_index(name="total_churn")
    indice = indice_parceiros()
    mapa_gross = {(g.parceiro_id, g.anomes): g.gross for g in GrossMensal.objects.all()}

    hoje_dt = timezone.localtime()
    inicio = hoje_dt - relativedelta(months=5)
    janela = [int((inicio + relativedelta(months=i)).strftime("%Y%m")) for i in range(6)]
    data_analise = timezone.localdate()

    apelidos = sorted({str(x) for x in df[col_pdv].dropna().unique()})
    ids_arquivo = []
    for apelido in apelidos:
        parceiro_id = resolver_parceiro_id(apelido, indice)
        if parceiro_id:
            ids_arquivo.append(parceiro_id)
    if ids_arquivo:
        HistoricoChurn.objects.filter(parceiro_id__in=ids_arquivo).delete()

    linhas = 0
    mensagens_pdv = 0
    sem_parceiro = set()

    for apelido in apelidos:
        parceiro_id = resolver_parceiro_id(apelido, indice)
        if not parceiro_id:
            sem_parceiro.add(apelido)
            continue
        parceiro = Parceiro.objects.get(pk=parceiro_id)
        churn_pdv = contagem[contagem[col_pdv] == apelido]
        df_pdv = df[df[col_pdv] == apelido].copy()
        mensagem = (
            f"📉 *Relatório de Churn - {parceiro.nome}*\n\n"
            "Análise de cancelamentos por safra de instalação:\n\n"
        )
        bonus_total = 0
        teve = False
        linhas_hist = []

        for anomes in sorted(janela, reverse=True):
            gross = _to_int(mapa_gross.get((parceiro_id, anomes), 0))
            churn_linhas = churn_pdv[churn_pdv[col_anomes] == anomes]
            if churn_linhas.empty:
                churn_linhas = churn_pdv[churn_pdv[col_anomes].astype(str) == str(anomes)]
            churn = _to_int(churn_linhas["total_churn"].sum() if not churn_linhas.empty else 0)
            df_safra = df_pdv[df_pdv[col_anomes].astype(str) == str(anomes)].copy()
            if gross == 0 and churn == 0:
                continue
            teve = True
            taxa = _to_float((churn / gross * 100) if gross > 0 else 0)
            rem = max(0, gross - churn)
            bonus = rem * 150
            bonus_total += bonus
            marcacao = rotulo_mx(anomes, data_analise)
            mensagem += f"🗓️ *Safra:* {label_anomes(anomes)} ({marcacao})\n"
            mensagem += f"   - Instalados (Gross): *{gross}*\n"
            mensagem += f"   - Cancelados (Churn): *{churn}*\n"
            mensagem += f"   - Taxa: *{taxa:.2f}%*\n"
            qtd_vol = 0
            taxa_vol = 0.0
            qtd_nao_vol = churn
            if col_tp and not df_safra.empty:
                qtd_vol = int(
                    df_safra[col_tp].fillna("").astype(str).str.strip().str.upper().eq("VOL").sum()
                )
                qtd_nao_vol = max(0, churn - qtd_vol)
                taxa_vol = _to_float((qtd_vol / gross * 100) if gross else 0)
                mensagem += f"   - VOL: *{qtd_vol}* ({taxa_vol:.2f}% do gross)\n"
                mensagem += f"   - NÃO VOL: *{qtd_nao_vol}*\n"
            if col_mei and not df_safra.empty:
                mei_mask = df_safra[col_mei].apply(_to_bool_mei)
                qtd_mei = int(mei_mask.sum())
                mensagem += f"   - MEI: *{qtd_mei}* ({(qtd_mei / gross * 100) if gross else 0:.2f}% do gross)\n"
                if col_seg:
                    emp = df_safra[col_seg].fillna("").astype(str).str.strip().str.lower().eq("empresarial")
                    qtd_mei_emp = int((mei_mask & emp).sum())
                    mensagem += (
                        f"   - MEI empresarial: *{qtd_mei_emp}* "
                        f"({(qtd_mei_emp / gross * 100) if gross else 0:.2f}% do gross)\n"
                    )
            if col_motivo and churn > 0 and not df_safra.empty:
                top = (
                    df_safra[col_motivo]
                    .fillna("Motivo não informado")
                    .astype(str)
                    .str.strip()
                    .replace("", "Motivo não informado")
                    .value_counts()
                    .head(4)
                )
                if not top.empty:
                    mensagem += "   - Top motivos:\n"
                    for motivo, qtd in top.items():
                        mensagem += f"      · {motivo}: {(qtd / churn * 100):.2f}% ({qtd})\n"
            mensagem += f"   - *Bônus potencial [{rem}] x [R$ 150,00]:* {formatar_moeda(bonus)}\n\n"
            linhas_hist.append(
                HistoricoChurn(
                    data_analise=data_analise,
                    parceiro=parceiro,
                    pdv_nome=parceiro.nome,
                    anomes_gross=anomes,
                    gross=gross,
                    churn=churn,
                    taxa_churn=taxa,
                    churn_vol=qtd_vol,
                    taxa_churn_vol=taxa_vol,
                    remanescentes=rem,
                    bonus_m10=bonus,
                    mensagem="",
                )
            )

        if teve:
            mensagem += f"💰 *Bônus potencial total:* {formatar_moeda(bonus_total)}\n"
            mensagem += "⚠️ _Valores simulados. Elegibilidade exige adimplência e sem downgrade._"
            detalhes_pdv = _linhas_detalhe_pdv(
                df_pdv,
                col_anomes=col_anomes,
                col_tp=col_tp,
                data_analise=data_analise,
            )
            if linhas_hist:
                linhas_hist[0].mensagem = mensagem
                linhas_hist[0].detalhes = detalhes_pdv
            criados = HistoricoChurn.objects.bulk_create(linhas_hist)
            # Garante persistência do JSON no Postgres (bulk_create + update explícito).
            if criados and detalhes_pdv:
                HistoricoChurn.objects.filter(pk=criados[0].pk).update(
                    mensagem=mensagem,
                    detalhes=detalhes_pdv,
                )
            linhas += len(linhas_hist)
            mensagens_pdv += 1

    return {
        "linhas": linhas,
        "pdvs": mensagens_pdv,
        "sem_parceiro": sorted(sem_parceiro),
    }
