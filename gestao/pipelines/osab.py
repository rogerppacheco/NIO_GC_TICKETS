from __future__ import annotations

import json
from calendar import monthrange
from datetime import date, datetime, timedelta

import pandas as pd
from dateutil.relativedelta import relativedelta
from django.db.models import Max, Q
from django.utils import timezone

from ..excel import as_aware, converter_data_robusto, resolver_coluna, texto
from ..colunas_relatorio import normalizar_osab
from ..models import (
    AnaliseCapilaridade,
    ConfiguracaoOSAB,
    GrossMensal,
    HistoricoChurn,
    HistoricoOSAB,
    MetaCapilaridade,
    PoliticaComissao,
    VendaOSAB,
)
from ..parceiros import (
    indice_parceiros,
    nomes_osab_equivalentes,
    resolver_parceiro_id,
    sincronizar_parceiros_osab,
)
from ..periodo import anomes, hoje
from ..terceiros import (
    CARGOS_AUDITORIA_DEDICADOS,
    cargo_elegivel_capilaridade,
    carregar_indices_terceiros,
    chaves_elegiveis_capilaridade,
    classificar_cargo_auditoria,
    listar_terceiros_do_parceiro,
    mapa_terceiros_por_chave,
    normalizar_cargo_ctps,
    normalizar_chave_tt,
    terceiro_ativo_para_auditoria,
    terceiro_elegivel_capilaridade,
)
from tickets.models import Parceiro

from .comissao import pracas_btu_ativas, receita_mix

ALIASES_PEDIDO = ["PEDIDO", "NUMERO_PEDIDO", "PEDIDO_ID", "NUMERO_ORDEM", "NR ORDEM", "NR_ORDEM"]
ALIASES_DT_REF = ["DT_REF", "DATA_REF", "DT_REFERENCIA", "DATA_REFERENCIA"]
STATUS_IGNORADOS = [
    "Reprovado Analise de Fraude-PAYMENT_NOT_AUTHORIZED_RULE",
    "Aguardando Pagamento-INVALID_SESSION_DATA",
    "Draft-PAYMENT_STATUS_FAILED",
    "Draft-INVALID_SESSION_DATA",
    "Draft-SESSION_DATA_INVALID",
    "Aguardando Pagamento-PAYMENT_STATUS_FAILED",
]
BONUS_M10_VALOR = 150
BONUS_M10_MESES = 10
# Padrão de pagamento Nio: 1º ciclo dias 01 a 15, 2º ciclo dia 16 ao fim do mês.
# Exceções pontuais (ex.: parada do posto fiscal em dez/2026: 1Q até dia 12, 2Q dia 13 a 31).
CORTES_CICLO_EXCECAO: dict[tuple[int, int], int] = {
    (2026, 12): 12,
}
CONVERSAO_VL_GROSS_PLANO_OPERACAO = 0.75


def _atualizar_progresso_osab(lote, progresso: int, etapa: str, *, force: bool = False) -> None:
    """Persiste %/etapa no lote para a UI fazer polling."""
    if lote is None or getattr(lote, "pk", None) is None:
        return
    pct = max(0, min(99, int(progresso)))
    atual = lote.resumo or {}
    prev = int(atual.get("progresso") or -1)
    mesma_etapa = atual.get("etapa") == etapa
    if not force and mesma_etapa and pct <= prev:
        return
    if not force and mesma_etapa and pct - prev < 1:
        return
    resumo = dict(atual)
    resumo["status"] = "processando"
    resumo["progresso"] = pct
    resumo["etapa"] = (etapa or "")[:160]
    lote.resumo = resumo
    lote.save(update_fields=["resumo"])


def data_ref_capilaridade() -> datetime:
    agora = timezone.localtime()
    return (agora - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)


def persistir_vendas_osab(df: pd.DataFrame, indice=None, lote=None) -> dict:
    if indice is None:
        indice = indice_parceiros()
    nome_por_id = {pid: nome_cad for pid, nome_cad, *_ in indice}
    _atualizar_progresso_osab(lote, 10, "Normalizando planilha…")
    trabalho = normalizar_osab(df)
    col_pedido = resolver_coluna(trabalho, ALIASES_PEDIDO)
    col_dt_ref = resolver_coluna(trabalho, ALIASES_DT_REF)
    if not col_pedido or not col_dt_ref:
        raise ValueError(
            "A planilha OSAB precisa de PEDIDO e DT_REF. "
            f"Colunas: {list(df.columns)}"
        )
    trabalho = trabalho.rename(columns={col_pedido: "PEDIDO", col_dt_ref: "DT_REF"}).copy()
    if "NOME_VENDEDOR" not in trabalho.columns and "MATRICULA_VENDEDOR" in trabalho.columns:
        trabalho["NOME_VENDEDOR"] = trabalho["MATRICULA_VENDEDOR"].astype(str)
    for col in ("DATA_ABERTURA", "DATA_FECHAMENTO", "DT_REF"):
        if col in trabalho.columns:
            trabalho[col] = converter_data_robusto(trabalho[col])
    trabalho = trabalho.dropna(subset=["DATA_ABERTURA", "DESCRICAO", "PEDIDO", "DT_REF"])
    trabalho["PEDIDO_STR"] = trabalho["PEDIDO"].astype(str).str.strip()
    trabalho = trabalho[trabalho["PEDIDO_STR"] != ""]
    if trabalho.empty:
        return {"inseridos": 0, "atualizados": 0, "ignorados": 0}

    col_gc = resolver_coluna(trabalho, ["nm_gc", "NM_GC", "NOME_GC", "nome_gc"])
    col_sap = resolver_coluna(trabalho, ["PDV_SAP", "pdv_sap"])
    col_mun = resolver_coluna(trabalho, [
        "LOCALIDADE",
        "NM_LOCALIDADE",
        "MUNICIPIO",
        "NM_MUNICIPIO",
        "CIDADE",
        "MUNICÍPIO",
        "NM_MUNICIPIO_INSTALACAO",
        "CIDADE_INSTALACAO",
        "PRACA",
        "PRAÇA",
        "NM_PRACA",
    ])
    col_oferta = resolver_coluna(trabalho, [
        "OFERTA",
        "NOME_OFERTA",
        "NOME_PLANO",
        "CAMPANHA",
        "PACOTE",
        "DESCRICAO_OFERTA",
        "PLANO",
        "PRODUTO",
    ])
    col_gerencia = resolver_coluna(trabalho, [
        "GERENCIA",
        "GERÊNCIA",
        "NM_GERENCIA",
        "NM_GERÊNCIA",
        "GESTAO",
        "GESTÃO",
    ])
    col_pgto = resolver_coluna(trabalho, [
        "MEIO_PAGAMENTO",
        "meio_pagamento",
        "FORMA_PAGAMENTO",
        "FORMA_PGTO",
        "PAGAMENTO",
    ])

    # Monta registros em lista (evita carregar todas as VendaOSAB na memória).
    registros: list[tuple[str, object, dict]] = []
    for _, row in trabalho.iterrows():
        pedido = texto(row["PEDIDO_STR"], 100)
        dt_ref = as_aware(row["DT_REF"])
        if not pedido or dt_ref is None:
            continue
        pdv_nome = texto(row.get("DESCRICAO"), 150)
        parceiro_id = resolver_parceiro_id(pdv_nome, indice)
        # Grava o nome canônico do cadastro (ACM COMERCIO → SUPORTE SMART).
        if parceiro_id is not None and parceiro_id in nome_por_id:
            pdv_nome = nome_por_id[parceiro_id]
        dados = {
            "dt_ref": dt_ref,
            "matricula_vendedor": texto(row.get("MATRICULA_VENDEDOR"), 100),
            "nome_vendedor": texto(row.get("NOME_VENDEDOR"), 200),
            "pdv_nome": pdv_nome,
            "parceiro_id": parceiro_id,
            "data_abertura": as_aware(row.get("DATA_ABERTURA")),
            "data_fechamento": as_aware(row.get("DATA_FECHAMENTO")),
            "situacao": texto(row.get("SITUACAO"), 200),
            "velocidade": texto(row.get("VELOCIDADE"), 100),
            "meio_pagamento": texto(row.get(col_pgto), 100) if col_pgto else "",
        }
        if col_gc:
            dados["nm_gc"] = texto(row.get(col_gc), 120)
        if col_sap:
            dados["pdv_sap"] = texto(row.get(col_sap), 32)
        if col_mun:
            dados["municipio"] = texto(row.get(col_mun), 120)
        if col_oferta:
            dados["oferta"] = texto(row.get(col_oferta), 200)
        if col_gerencia:
            dados["gerencia"] = texto(row.get(col_gerencia), 120)
        if "NUMERO_BA" in trabalho.columns:
            dados["numero_ba"] = texto(row.get("NUMERO_BA"), 40)
        registros.append((pedido, dt_ref, dados))

    # Libera o DataFrame cedo — planilhas OSAB são grandes.
    del trabalho

    inseridos = atualizados = ignorados = 0
    total_regs = max(len(registros), 1)
    _atualizar_progresso_osab(
        lote, 12, f"Gravando vendas 0/{len(registros)}…", force=True
    )
    CHUNK = 400
    for i in range(0, len(registros), CHUNK):
        chunk = registros[i : i + CHUNK]
        pedidos_chunk = [p for p, _, _ in chunk]
        existentes = {
            v.pedido: v
            for v in VendaOSAB.objects.filter(pedido__in=pedidos_chunk)
        }
        criar: list[VendaOSAB] = []
        for pedido, dt_ref, dados in chunk:
            if pedido in existentes:
                reg = existentes[pedido]
                if reg.pk is None:
                    # Duplicata na mesma planilha ainda não persistida neste chunk.
                    if reg.dt_ref is None or dt_ref > reg.dt_ref:
                        for k, v in dados.items():
                            setattr(reg, k, v)
                    ignorados += 1
                    continue
                mudou_meta = False
                if dados.get("pdv_sap") and dados["pdv_sap"] != (reg.pdv_sap or ""):
                    reg.pdv_sap = dados["pdv_sap"]
                    mudou_meta = True
                if dados.get("nm_gc") and dados["nm_gc"] != (reg.nm_gc or ""):
                    reg.nm_gc = dados["nm_gc"]
                    mudou_meta = True
                if dados.get("municipio") and dados["municipio"] != (reg.municipio or ""):
                    reg.municipio = dados["municipio"]
                    mudou_meta = True
                if dados.get("oferta") and dados["oferta"] != (reg.oferta or ""):
                    reg.oferta = dados["oferta"]
                    mudou_meta = True
                if dados.get("gerencia") and dados["gerencia"] != (reg.gerencia or ""):
                    reg.gerencia = dados["gerencia"]
                    mudou_meta = True
                if dados.get("numero_ba") and dados["numero_ba"] != (reg.numero_ba or ""):
                    reg.numero_ba = dados["numero_ba"]
                    mudou_meta = True
                if reg.dt_ref is None or dt_ref > reg.dt_ref:
                    for k, v in dados.items():
                        setattr(reg, k, v)
                    reg.save()
                    atualizados += 1
                elif mudou_meta:
                    campos = [
                        c
                        for c in (
                            "pdv_sap",
                            "nm_gc",
                            "municipio",
                            "oferta",
                            "gerencia",
                            "numero_ba",
                        )
                        if dados.get(c)
                    ]
                    reg.save(update_fields=campos)
                    ignorados += 1
                else:
                    ignorados += 1
            else:
                obj = VendaOSAB(pedido=pedido, **dados)
                criar.append(obj)
                existentes[pedido] = obj
                inseridos += 1
        if criar:
            VendaOSAB.objects.bulk_create(criar, batch_size=200)
        feitos = min(i + CHUNK, len(registros))
        pct = 12 + int(55 * feitos / total_regs)
        _atualizar_progresso_osab(
            lote,
            pct,
            f"Gravando vendas {feitos}/{len(registros)}",
        )

    from tickets.services import (
        fechar_tickets_osab_cancelado,
        resolver_tickets_osab_concluido,
    )

    # Vendas já estão gravadas; falha no sync de tickets não pode parecer
    # "importação zerada" na próxima tentativa.
    _atualizar_progresso_osab(lote, 68, "Sincronizando tickets OSAB…")
    tickets_resolvidos = tickets_fechados = 0
    aviso_tickets = ""
    try:
        tickets_resolvidos = resolver_tickets_osab_concluido()
        tickets_fechados = fechar_tickets_osab_cancelado()
    except Exception as exc:
        aviso_tickets = str(exc)
    return {
        "inseridos": inseridos,
        "atualizados": atualizados,
        "ignorados": ignorados,
        "tickets_resolvidos": tickets_resolvidos,
        "tickets_fechados": tickets_fechados,
        "aviso_tickets": aviso_tickets,
    }


def _dias_desde(ultima, ref: datetime) -> int | None:
    if ultima is None:
        return None
    ultima_dia = ultima.date() if hasattr(ultima, "date") else ultima
    return (ref.date() - ultima_dia).days


def ultimas_vendas_pdv(pdv_nome: str) -> dict[str, datetime]:
    return ultimas_vendas_multiplos_pdvs([pdv_nome]).get(pdv_nome, {})


def _mesclar_ultima(
    destino: dict[str, datetime], chave: str, quando: datetime
) -> None:
    prev = destino.get(chave)
    if prev is None or quando > prev:
        destino[chave] = quando


def ultimas_vendas_multiplos_pdvs(pdv_nomes: list[str]) -> dict[str, dict[str, datetime]]:
    """Última venda por TT, agrupada por PDV — uma query para o lote.

    Inclui aliases (ACM COMERCIO ↔ SUPORTE SMART) e vendas ligadas por
    ``parceiro_id``, para a capilaridade não zerar quando a OSAB grava o nome antigo.
    """
    pedidos = [n for n in pdv_nomes if (n or "").strip()]
    resultado: dict[str, dict[str, datetime]] = {nome: {} for nome in pedidos}
    if not pedidos:
        return resultado

    # nome pedido → todos os pdv_nome equivalentes a consultar
    equivalentes_por_pedido: dict[str, list[str]] = {
        nome: nomes_osab_equivalentes(nome) for nome in pedidos
    }
    # pdv_nome na base → nomes pedidos que devem receber essa venda
    nome_base_para_pedidos: dict[str, list[str]] = {}
    for pedido, alts in equivalentes_por_pedido.items():
        for alt in alts:
            nome_base_para_pedidos.setdefault(alt, []).append(pedido)

    todos_nomes = list(nome_base_para_pedidos.keys())
    indice = indice_parceiros()
    id_para_pedidos: dict[int, list[str]] = {}
    for nome in pedidos:
        pid = resolver_parceiro_id(nome, indice)
        if pid is not None:
            id_para_pedidos.setdefault(pid, []).append(nome)
    parceiro_ids = set(id_para_pedidos)

    filtro = Q(pdv_nome__in=todos_nomes)
    if parceiro_ids:
        filtro |= Q(parceiro_id__in=parceiro_ids)

    qs = (
        VendaOSAB.objects.filter(filtro, data_abertura__isnull=False)
        .exclude(matricula_vendedor="")
        .values("pdv_nome", "parceiro_id", "matricula_vendedor")
        .annotate(ultima=Max("data_abertura"))
    )
    for row in qs:
        chave = normalizar_chave_tt(row["matricula_vendedor"])
        quando = row["ultima"]
        if not chave or not quando:
            continue
        destinos: set[str] = set()
        for pedido in nome_base_para_pedidos.get(row["pdv_nome"] or "", ()):
            destinos.add(pedido)
        pid = row.get("parceiro_id")
        if pid is not None:
            for pedido in id_para_pedidos.get(pid, ()):
                destinos.add(pedido)
        for pedido in destinos:
            _mesclar_ultima(resultado.setdefault(pedido, {}), chave, quando)
    return resultado


def listar_terceiros_capilaridade_pdv(
    parceiro: Parceiro,
    *,
    mapa: dict | None = None,
    por_parceiro: dict | None = None,
    ultimas: dict[str, datetime] | None = None,
) -> list:
    """Terceiros do PDV: razão social (Sysmap) + TT com venda OSAB no PDV."""
    vistos: set[int] = set()
    resultado = []
    for terceiro in listar_terceiros_do_parceiro(parceiro.id, por_parceiro=por_parceiro):
        if terceiro.id in vistos:
            continue
        vistos.add(terceiro.id)
        resultado.append(terceiro)
    if mapa is None:
        mapa = mapa_terceiros_por_chave()
    if ultimas is None:
        ultimas = ultimas_vendas_pdv(parceiro.nome)
    for chave in ultimas:
        terceiro = mapa.get(chave)
        if terceiro and terceiro.id not in vistos:
            vistos.add(terceiro.id)
            resultado.append(terceiro)
    return resultado


def _terceiro_passa_filtro(terceiro, filtros: dict | None) -> bool:
    filtros = filtros or {}
    tt = (filtros.get("tt") or "").strip().upper()
    nome = (filtros.get("nome") or "").strip().lower()
    cargo = (filtros.get("cargo") or "").strip()
    situacao = (filtros.get("situacao") or "").strip().lower()
    chave = normalizar_chave_tt(terceiro.chave_acesso) or ""
    if tt and tt not in chave:
        return False
    if nome and nome not in (terceiro.nome_terceiro or "").lower():
        return False
    if cargo and normalizar_cargo_ctps(terceiro.cargo_funcao) != normalizar_cargo_ctps(cargo):
        return False
    if situacao:
        campos = {
            (terceiro.situacao_funcional or "").strip().lower(),
            (terceiro.situacao_empresa or "").strip().lower(),
            (terceiro.situacao_contrato or "").strip().lower(),
        }
        if situacao not in campos:
            return False
    return True


def _filtros_ativos(filtros: dict | None) -> bool:
    filtros = filtros or {}
    return any((filtros.get(k) or "").strip() for k in ("tt", "nome", "cargo", "situacao", "pdv"))


def linhas_capilaridade_pdv(
    parceiro: Parceiro,
    filtros: dict | None = None,
    *,
    mapa: dict | None = None,
    por_parceiro: dict | None = None,
    ultimas: dict[str, datetime] | None = None,
    data_ref: datetime | None = None,
) -> list[dict]:
    if data_ref is None:
        data_ref = data_ref_capilaridade()
    if ultimas is None:
        ultimas = ultimas_vendas_pdv(parceiro.nome)
    linhas: list[dict] = []
    vistos: set[str] = set()
    cargo_filtro = (filtros or {}).get("cargo") or ""
    situacao_filtro = (filtros or {}).get("situacao") or ""
    for terceiro in listar_terceiros_capilaridade_pdv(
        parceiro, mapa=mapa, por_parceiro=por_parceiro, ultimas=ultimas
    ):
        if not _terceiro_passa_filtro(terceiro, filtros):
            continue
        if not situacao_filtro and not terceiro_elegivel_capilaridade(
            terceiro.situacao_empresa,
            terceiro.situacao_funcional,
            terceiro.situacao_contrato,
        ):
            continue
        if not cargo_filtro and not cargo_elegivel_capilaridade(terceiro.cargo_funcao):
            continue
        chave = normalizar_chave_tt(terceiro.chave_acesso)
        if not chave or chave in vistos:
            continue
        vistos.add(chave)
        ultima = ultimas.get(chave)
        if ultima is None:
            linhas.append(
                {
                    "matricula_vendedor": chave,
                    "nome_vendedor": terceiro.nome_terceiro,
                    "cargo_funcao": terceiro.cargo_funcao,
                    "situacao_funcional": terceiro.situacao_funcional,
                    "pdv_nome": parceiro.nome,
                    "parceiro_id": parceiro.id,
                    "ultima_venda": None,
                    "dias_sem_vender": None,
                    "sem_venda_osab": True,
                    "status": "Inativo",
                }
            )
            continue
        dias = _dias_desde(ultima, data_ref)
        linhas.append(
            {
                "matricula_vendedor": chave,
                "nome_vendedor": terceiro.nome_terceiro,
                "cargo_funcao": terceiro.cargo_funcao,
                "situacao_funcional": terceiro.situacao_funcional,
                "pdv_nome": parceiro.nome,
                "parceiro_id": parceiro.id,
                "ultima_venda": ultima,
                "dias_sem_vender": dias if dias is not None else 999,
                "sem_venda_osab": False,
                "status": "Ativo" if dias is not None and dias <= 7 else "Inativo",
            }
        )
    return linhas


def contar_operadores_ativos(
    parceiro: Parceiro,
    *,
    mapa: dict | None = None,
    ultimas: dict[str, datetime] | None = None,
    data_ref: datetime | None = None,
) -> int:
    if data_ref is None:
        data_ref = data_ref_capilaridade()
    if mapa is None:
        mapa = mapa_terceiros_por_chave()
    if ultimas is None:
        ultimas = ultimas_vendas_pdv(parceiro.nome)
    total = 0
    for chave, ultima in ultimas.items():
        terceiro = mapa.get(chave)
        if not terceiro_ativo_para_auditoria(terceiro):
            continue
        cargo = normalizar_cargo_ctps(terceiro.cargo_funcao if terceiro else "")
        if cargo not in CARGOS_AUDITORIA_DEDICADOS:
            continue
        dias = _dias_desde(ultima, data_ref)
        if dias is not None and dias <= 7:
            total += 1
    return total


def contar_ativos_pdv(
    parceiro: Parceiro,
    linhas: list[dict] | None = None,
    filtros: dict | None = None,
    *,
    mapa: dict | None = None,
    ultimas: dict[str, datetime] | None = None,
    data_ref: datetime | None = None,
) -> int:
    if linhas is None:
        linhas = linhas_capilaridade_pdv(
            parceiro,
            filtros,
            mapa=mapa,
            ultimas=ultimas,
            data_ref=data_ref,
        )
    base = sum(1 for l in linhas if l["status"] == "Ativo")
    if _filtros_ativos(filtros) and any(
        (filtros or {}).get(k) for k in ("tt", "nome", "cargo", "situacao")
    ):
        return base
    return base + contar_operadores_ativos(
        parceiro, mapa=mapa, ultimas=ultimas, data_ref=data_ref
    )


def persistir_capilaridade(ano: int, mes: int, parceiros=None) -> dict:
    """Persiste análise de capilaridade em lote (1 scan Sysmap + 1 query de vendas)."""
    data_analise = hoje()
    data_ref = data_ref_capilaridade()
    qs_pdv = Parceiro.objects.filter(ativo=True)
    if parceiros is not None:
        ids = [getattr(p, "pk", p) for p in parceiros]
        qs_pdv = qs_pdv.filter(pk__in=ids)
        AnaliseCapilaridade.objects.filter(
            ano_referencia=ano, mes_referencia=mes, parceiro_id__in=ids
        ).delete()
    else:
        AnaliseCapilaridade.objects.filter(ano_referencia=ano, mes_referencia=mes).delete()

    pdvs = list(qs_pdv)
    if not pdvs:
        return {"linhas": 0, "ativos": 0, "ano": ano, "mes": mes}

    indice = indice_parceiros()
    mapa, por_parceiro = carregar_indices_terceiros(indice)
    ultimas_por_pdv = ultimas_vendas_multiplos_pdvs([p.nome for p in pdvs])

    a_criar: list[AnaliseCapilaridade] = []
    total = 0
    ativos = 0
    for parceiro in pdvs:
        for linha in linhas_capilaridade_pdv(
            parceiro,
            mapa=mapa,
            por_parceiro=por_parceiro,
            ultimas=ultimas_por_pdv.get(parceiro.nome, {}),
            data_ref=data_ref,
        ):
            a_criar.append(
                AnaliseCapilaridade(
                    data_analise=data_analise,
                    ano_referencia=ano,
                    mes_referencia=mes,
                    matricula_vendedor=linha["matricula_vendedor"],
                    nome_vendedor=linha["nome_vendedor"] or "",
                    pdv_nome=linha["pdv_nome"],
                    parceiro_id=linha["parceiro_id"],
                    dias_sem_vender=linha["dias_sem_vender"],
                    status=linha["status"],
                    ultima_venda=linha["ultima_venda"],
                    sem_venda_osab=linha["sem_venda_osab"],
                )
            )
            total += 1
            if linha["status"] == "Ativo":
                ativos += 1

    if a_criar:
        AnaliseCapilaridade.objects.bulk_create(a_criar, batch_size=500)
    return {"linhas": total, "ativos": ativos, "ano": ano, "mes": mes}


def _bonus_m10(parceiro_id: int, ano: int, mes: int, valor_unitario: int | None = None) -> dict:
    ref = date(int(ano), int(mes), 1) - relativedelta(months=BONUS_M10_MESES)
    anomes_safra = anomes(ref.year, ref.month)
    ultima = HistoricoChurn.objects.filter(parceiro_id=parceiro_id).order_by("-data_analise").first()
    row = None
    if ultima:
        row = HistoricoChurn.objects.filter(
            data_analise=ultima.data_analise,
            parceiro_id=parceiro_id,
            anomes_gross=anomes_safra,
        ).first()
    if row:
        remanescentes = max(0, int(row.remanescentes))
        gross = max(0, int(row.gross))
        churn = max(0, int(row.churn))
    else:
        g = GrossMensal.objects.filter(parceiro_id=parceiro_id, anomes=anomes_safra).first()
        gross = max(0, int(g.gross)) if g else 0
        churn = 0
        remanescentes = gross
    unitario = int(valor_unitario) if valor_unitario is not None else BONUS_M10_VALOR
    return {
        "safra_label": f"{ref.month:02d}/{ref.year}",
        "gross": gross,
        "churn": churn,
        "remanescentes": remanescentes,
        "bonus_total": float(remanescentes * unitario),
    }


def _dias_civis_fechados(hoje_ref: date, ano: int, mes: int) -> int:
    ult = monthrange(ano, mes)[1]
    if hoje_ref.year != ano or hoje_ref.month != mes:
        return ult
    return max(0, min(hoje_ref.day - 1, ult))


def _projecao_linear(realizado: float, hoje_ref: date, ano: int, mes: int) -> float:
    dias_totais = monthrange(ano, mes)[1]
    base = max(1, _dias_civis_fechados(hoje_ref, ano, mes))
    return (realizado / base) * dias_totais


def corte_primeiro_ciclo(ano: int, mes: int) -> int:
    """Último dia do 1º ciclo (padrão: dia 15; exceções em CORTES_CICLO_EXCECAO)."""
    return CORTES_CICLO_EXCECAO.get((int(ano), int(mes)), 15)


def metas_plano_operacao_por_parceiro(ano: int, mes: int) -> dict[int, int]:
    """Retorna {parceiro_id: meta_vl} a partir do Plano de Operação do mês."""
    from tickets.models import PlanoOperacaoResposta

    prefixo = f"{int(ano):04d}-{int(mes):02d}-"
    qs = PlanoOperacaoResposta.objects.filter(
        campanha__data_inicio__year=ano,
        campanha__data_inicio__month=mes,
    ).only("parceiro_id", "metas_vb_du")
    resultado: dict[int, int] = {}
    for resp in qs:
        metas = resp.metas_vb_du or {}
        total = 0
        for chave, val in metas.items():
            if not str(chave).startswith(prefixo):
                continue
            try:
                n = int(val or 0)
            except (TypeError, ValueError):
                n = 0
            if n > 0:
                total += n
        if total > 0 and total > resultado.get(resp.parceiro_id, 0):
            resultado[resp.parceiro_id] = total
    return resultado


def _data_local_osab(valor) -> date | None:
    if valor is None:
        return None
    if isinstance(valor, datetime):
        if timezone.is_aware(valor):
            return timezone.localtime(valor).date()
        return valor.date()
    if isinstance(valor, date):
        return valor
    return None


def calcular_ciclos_osab(
    concluidos: list[VendaOSAB],
    politica: PoliticaComissao,
    pesos_gross: dict,
    hoje_ref: date,
    ano: int,
    mes: int,
    *,
    is_mes_passado: bool = False,
    pracas: set[str] | None = None,
) -> list[dict]:
    """Calcula realizado e projeção (comissão básica) dos dois ciclos do mês.

    Projeta o ciclo em andamento pelo ritmo da própria quinzena, para refletir
    imediatamente quedas ou paradas recentes de produção (risco de caixa).
    """
    ultimo_dia = monthrange(ano, mes)[1]
    corte = min(max(1, corte_primeiro_ciclo(ano, mes)), ultimo_dia - 1)
    d_max = ultimo_dia if is_mes_passado else _dias_civis_fechados(hoje_ref, ano, mes)

    vendas_c1: list[VendaOSAB] = []
    vendas_c2: list[VendaOSAB] = []
    for venda in concluidos:
        dt = _data_local_osab(venda.data_fechamento)
        if dt is None:
            continue
        if (dt.year, dt.month) < (ano, mes) or (
            dt.year == ano and dt.month == mes and dt.day <= corte
        ):
            vendas_c1.append(venda)
        else:
            vendas_c2.append(venda)

    eps = 1e-9
    ciclos: list[dict] = []
    for numero, ini, fim, vendas_c in (
        (1, 1, corte, vendas_c1),
        (2, corte + 1, ultimo_dia, vendas_c2),
    ):
        gross_real = len(vendas_c)
        rec = receita_mix(vendas_c, politica, float(gross_real), pracas=pracas)
        comissao_real = float(rec["comissao_realizada"])
        if is_mes_passado or d_max >= fim:
            status = "fechado"
            ate_dia = fim
            gross_proj = float(gross_real)
            comissao_proj = comissao_real
        elif d_max < ini:
            status = "nao_iniciado"
            ate_dia = None
            gross_proj = None
            comissao_proj = None
        else:
            status = "em_andamento"
            ate_dia = d_max
            acc_du = sum(
                float(pesos_gross.get(str(d), 0) or 0) for d in range(ini, d_max + 1)
            )
            total_du = sum(
                float(pesos_gross.get(str(d), 0) or 0) for d in range(ini, fim + 1)
            )
            if acc_du > eps and total_du > eps:
                fator = total_du / acc_du
            else:
                dias_fechados = max(1, d_max - ini + 1)
                dias_totais = fim - ini + 1
                fator = dias_totais / dias_fechados
            gross_proj = gross_real * fator
            comissao_proj = comissao_real * fator

        ciclos.append(
            {
                "numero": numero,
                "inicio": ini,
                "fim": fim,
                "ate_dia": ate_dia,
                "status": status,
                "gross_realizado": gross_real,
                "gross_projetado": gross_proj,
                "comissao_realizada": comissao_real,
                "comissao_projetada": comissao_proj,
            }
        )
    return ciclos


PLANOS_LOW = {"400", "500", "600"}
PLANOS_HIGH = {"800", "1000", "1000_mesh"}


def _brl(valor: float) -> str:
    return "R$ " + f"{float(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _pct(valor: float, casas: int = 2) -> str:
    return f"{float(valor):.{casas}f}%".replace(".", ",")


def _eh_cartao(meio: str) -> bool:
    txt = (meio or "").upper()
    if "DEBIT" in txt or "DÉBIT" in txt or "DACC" in txt:
        return False
    return "CART" in txt or "CRÉDIT" in txt or "CREDIT" in txt


def _contar_cartao(vendas: list) -> int:
    return sum(1 for v in vendas if _eh_cartao(getattr(v, "meio_pagamento", "") or ""))


def relatorios_osab_atuais(parceiros, limite: int = 80, incluir_sem_pdv: bool = False):
    """Um relatório por PDV: o mais recente. Evita misturar o snapshot de ontem com o de hoje."""
    filtro = Q(parceiro__in=parceiros)
    if incluir_sem_pdv:
        filtro |= Q(parceiro__isnull=True)
    qs = (
        HistoricoOSAB.objects.select_related("parceiro", "parceiro__especialista")
        .filter(filtro)
        .order_by("-data_processamento")
    )
    vistos: set = set()
    out = []
    for h in qs:
        chave = h.parceiro_id if h.parceiro_id else f"nome:{h.descricao_pdv}"
        if chave in vistos:
            continue
        vistos.add(chave)
        out.append(h)
        if len(out) >= limite:
            break
    return out


def montar_mensagem_osab(
    pdv_nome: str,
    hoje_ref: date,
    ano: int,
    mes: int,
    realizado_vl: int,
    realizado_gross: int,
    config,
    proj_vl: float,
    proj_gross: float,
    atingimento_vl: float,
    atingimento_gross: float,
    mix: dict,
    cartao_vl: int,
    cartao_gross: int,
    comissao_base: float,
    bonus: float,
    comissao_base_proj: float,
    bonus_proj: float,
    comissao_proj: float,
    capilaridade: dict | None,
    ciclos: list[dict] | None = None,
) -> str:
    mes_label = f"{mes:02d}/{ano}"
    fechados = _dias_civis_fechados(hoje_ref, ano, mes)
    if fechados <= 0:
        ate = hoje_ref
    else:
        ate = date(ano, mes, min(fechados, monthrange(ano, mes)[1]))
    ticket = (comissao_proj / proj_gross) if proj_gross else 0.0
    meta_gross_rs = (config.meta_gross * ticket) if config.meta_gross else 0.0
    gap = comissao_proj - meta_gross_rs
    aproveitamento = (realizado_gross / realizado_vl * 100) if realizado_vl else 0.0
    low = sum(int(mix.get(k, 0) or 0) for k in PLANOS_LOW)
    high = sum(int(mix.get(k, 0) or 0) for k in PLANOS_HIGH)
    outros = int(mix.get("outros", 0) or 0)
    total_mix = max(1, realizado_gross)
    pct_cartao_vl = (cartao_vl / realizado_vl * 100) if realizado_vl else 0.0
    pct_cartao_gr = (cartao_gross / realizado_gross * 100) if realizado_gross else 0.0

    partes = [
        f"🤖 *Relatório financeiro e desempenho - {pdv_nome}*",
        f"📊 *Meta VL (Mês {mes_label}):* {config.meta_vl}",
        f"   - Realizado: *{realizado_vl}* (Vendas Válidas)",
        f"   - Projetado: *{proj_vl:.0f}*",
        f"   - Atingimento: *{_pct(atingimento_vl)}*",
        f"📊 *Meta Gross (Mês {mes_label}):* {config.meta_gross} ({_brl(meta_gross_rs)})",
        f"📈 *Desempenho Gross (Até {ate.strftime('%d/%m')}):*",
        f"   - Realizado: *{realizado_gross}*",
        f"   - Projetado: *{proj_gross:.0f}*",
        f"   - Atingimento: *{_pct(atingimento_gross)}*",
        f"   - Aproveitamento: *{_pct(aproveitamento, 1)}*",
    ]
    if capilaridade:
        partes.extend(
            [
                f"📊 *Resumo de Capilaridade - {hoje_ref.strftime('%d/%m/%Y')}*",
                f"🎯 *Meta de Vendedores Ativos:* {capilaridade['meta']}",
                f"🟢 *Vendedores Ativos (≤ 7 dias):* {capilaridade['ativos']}",
                f"🔴 *Vendedores Inativos (≥ 8 dias):* {capilaridade['inativos']}",
                f"📈 *Atingimento da Meta de vendedores:* {_pct(capilaridade['atingimento'])}",
            ]
        )
    partes.extend(
        [
            "🚀 *Mix de Velocidades (Vendas Concluídas):*",
            f"   - Total: *{realizado_gross}*",
            f"   - Low (400/500/600Mbps): *{low} vendas ({_pct(low / total_mix * 100)})*",
            f"   - High (800/1000Mbps): *{high} vendas ({_pct(high / total_mix * 100)})*",
        ]
    )
    if outros:
        partes.append(f"   - Outros: *{outros} vendas ({_pct(outros / total_mix * 100)})*")
    partes.extend(
        [
            "💸 *Mix de Pagamentos:*",
            f"   - Total de Vendas no Mês: *{realizado_vl}*",
            f"   - % Cartão de Crédito s/ VLs: *{_pct(pct_cartao_vl)} ({cartao_vl} vendas)*",
            f"   - % Cartão de Crédito s/ Gross: *{_pct(pct_cartao_gr)} ({cartao_gross} vendas)*",
            f"💰 *Comissão Realizada (Até {ate.strftime('%d/%m')}):*",
            f"   - Básica: {_brl(comissao_base)}",
            f"   - Bônus: {_brl(bonus)}",
            f"   - *Total Realizado: {_brl(comissao_base + bonus)}*",
            "💰 *Comissão Projetada (Final do Mês):*",
            f"   - Básica: {_brl(comissao_base_proj)}",
            f"   - Bônus: {_brl(bonus_proj)}",
            f"   - *Total Projetado: {_brl(comissao_proj)} (Ticket Médio: {_brl(ticket)})*",
            f"   - *GAP Financeiro: {_brl(gap)}*",
        ]
    )
    ciclos_visiveis = [c for c in (ciclos or []) if c.get("status") != "nao_iniciado"]
    if ciclos_visiveis:
        partes.append("📆 *Projeção de Ciclos (Comissão Básica):*")
        for c in ciclos_visiveis:
            num = c["numero"]
            ini_lbl = f"{int(c['inicio']):02d}/{mes:02d}"
            fim_lbl = f"{int(c['fim']):02d}/{mes:02d}"
            if c["status"] == "fechado":
                partes.append(
                    f"   - *{num}º Ciclo ({ini_lbl} a {fim_lbl}) - Fechado:* "
                    f"{_brl(c['comissao_realizada'])} ({int(c['gross_realizado'])} gross)"
                )
            else:
                ate_lbl = f"{int(c['ate_dia']):02d}/{mes:02d}"
                partes.extend(
                    [
                        f"   - *{num}º Ciclo ({ini_lbl} a {fim_lbl}):*",
                        f"     • Realizado ({ini_lbl} a {ate_lbl}): "
                        f"{_brl(c['comissao_realizada'])} ({int(c['gross_realizado'])} gross)",
                        f"     • *Projetado {num}º Ciclo: "
                        f"{_brl(c['comissao_projetada'])} ({float(c['gross_projetado']):.0f} gross)*",
                    ]
                )
    partes.append(
        "_Valores de comissão apenas simulados, não devem ser considerados para validação de ciclo de pagamento._"
    )
    return "\n".join(partes)


def _resolver_pesos(config, ano: int, mes: int) -> tuple[dict, dict, float, float]:
    pesos_vl = json.loads(config.pesos_diarios_vl) if config.pesos_diarios_vl else {}
    pesos_gr = json.loads(config.pesos_diarios_gross) if config.pesos_diarios_gross else {}
    du_vl = float(config.du_vl or 0)
    du_gr = float(config.du_gross or 0)
    if pesos_vl and du_vl > 0:
        return pesos_vl, pesos_gr, du_vl, du_gr
    from .calendario import pesos_do_mes

    cal = pesos_do_mes(ano, mes)
    if not cal:
        return pesos_vl, pesos_gr, du_vl, du_gr
    return (
        cal["vl"],
        cal["gross"],
        du_vl or cal["du_vl"],
        du_gr or cal["du_gross"],
    )


def calcular_osab(ano: int, mes: int, parceiros=None) -> dict:
    hoje_ref = hoje()
    agora = timezone.now()

    vendas_qs = VendaOSAB.objects.filter(
        data_abertura__year=ano,
        data_abertura__month=mes,
    ).exclude(pdv_nome="")
    fechamentos_qs = VendaOSAB.objects.filter(
        data_fechamento__year=ano,
        data_fechamento__month=mes,
    ).exclude(pdv_nome="")
    if parceiros is not None:
        vendas_qs = vendas_qs.filter(parceiro__in=parceiros)
        fechamentos_qs = fechamentos_qs.filter(parceiro__in=parceiros)
    vendas = list(vendas_qs)
    por_pdv: dict[str, list[VendaOSAB]] = {}
    for v in vendas:
        por_pdv.setdefault(v.pdv_nome, []).append(v)

    fechamentos = list(fechamentos_qs)
    gross_por_pdv: dict[str, list[VendaOSAB]] = {}
    for v in fechamentos:
        gross_por_pdv.setdefault(v.pdv_nome, []).append(v)

    nomes = sorted(set(por_pdv) | set(gross_por_pdv), key=lambda n: -len(por_pdv.get(n, [])))
    if nomes:
        HistoricoOSAB.objects.filter(descricao_pdv__in=nomes).delete()
    indice = indice_parceiros()
    # Pré-carrega Sysmap/últimas vendas uma vez — calcular_osab não pode
    # reabrir o cadastro inteiro por PDV (mesmo gargalo do timeout no upload).
    mapa_tt, por_parceiro = carregar_indices_terceiros(indice)
    ultimas_por_pdv = ultimas_vendas_multiplos_pdvs(nomes)
    data_ref_cap = data_ref_capilaridade()
    metas_cap = {
        m.parceiro_id: m
        for m in MetaCapilaridade.objects.filter(ano=ano, mes=mes).select_related("parceiro")
    }
    configs_osab = {
        c.parceiro_id: c
        for c in ConfiguracaoOSAB.objects.filter(ano=ano, mes=mes).select_related("parceiro")
    }
    planos_op = metas_plano_operacao_por_parceiro(ano, mes)
    parceiros_por_id = {
        p.id: p for p in Parceiro.objects.filter(ativo=True)
    }
    politica = PoliticaComissao.vigente()
    pracas = pracas_btu_ativas()
    gerados = 0
    sem_parceiro = []

    is_mes_passado = (ano < agora.year) or (ano == agora.year and mes < agora.month)

    for pdv_nome in nomes:
        parceiro_id = resolver_parceiro_id(pdv_nome, indice)
        if not parceiro_id:
            sem_parceiro.append(pdv_nome)
            continue
        parceiro = parceiros_por_id.get(parceiro_id)
        if parceiro is None:
            try:
                parceiro = Parceiro.objects.get(pk=parceiro_id)
            except Parceiro.DoesNotExist:
                sem_parceiro.append(pdv_nome)
                continue
        config = configs_osab.get(parceiro.id)
        if not config and parceiro.id in planos_op:
            meta_vl_po = planos_op[parceiro.id]
            config = ConfiguracaoOSAB(
                parceiro=parceiro,
                ano=ano,
                mes=mes,
                meta_vl=meta_vl_po,
                meta_gross=round(meta_vl_po * CONVERSAO_VL_GROSS_PLANO_OPERACAO),
            )
            origem_metas = "plano_operacao"
        else:
            origem_metas = "configuracao" if config else ""

        vls = [
            v
            for v in por_pdv.get(pdv_nome, [])
            if v.situacao and v.situacao.strip() and v.situacao not in STATUS_IGNORADOS
        ]
        concluidos = [
            v
            for v in gross_por_pdv.get(pdv_nome, [])
            if (v.situacao or "").strip().lower() == "concluído"
            or (v.situacao or "").strip().lower() == "concluido"
        ]
        realizado_vl = len(vls)
        realizado_gross = len(concluidos)

        GrossMensal.objects.update_or_create(
            parceiro=parceiro,
            anomes=anomes(ano, mes),
            defaults={"gross": realizado_gross},
        )

        detalhes: dict = {
            "total_vl": realizado_vl,
            "total_gross": realizado_gross,
            "ano": ano,
            "mes": mes,
            "anomes": anomes(ano, mes),
        }
        if origem_metas:
            detalhes["origem_metas"] = origem_metas
        status = "Ok"
        atingimento_vl = atingimento_gross = comissao_proj = None
        capilaridade = None
        meta_cap = metas_cap.get(parceiro.id)
        if meta_cap and meta_cap.meta_vendedores:
            ultimas_pdv = ultimas_por_pdv.get(pdv_nome) or ultimas_por_pdv.get(
                parceiro.nome, {}
            )
            linhas = linhas_capilaridade_pdv(
                parceiro,
                mapa=mapa_tt,
                por_parceiro=por_parceiro,
                ultimas=ultimas_pdv,
                data_ref=data_ref_cap,
            )
            ativos = contar_ativos_pdv(
                parceiro,
                linhas,
                mapa=mapa_tt,
                ultimas=ultimas_pdv,
                data_ref=data_ref_cap,
            )
            inativos = sum(1 for l in linhas if l["status"] == "Inativo")
            pct = (ativos / meta_cap.meta_vendedores * 100) if meta_cap.meta_vendedores else 0
            capilaridade = {
                "meta": meta_cap.meta_vendedores,
                "ativos": ativos,
                "inativos": inativos,
                "atingimento": pct,
            }
            detalhes["capilaridade"] = capilaridade

        if not config:
            status = "Sem metas"
            mensagem = (
                f"🤖 *OSAB {pdv_nome}* · {hoje_ref.strftime('%d/%m/%Y')}\n"
                f"📊 VL: {realizado_vl} | Gross: {realizado_gross}\n"
                "_Cadastre as metas OSAB deste PDV para ver atingimento e comissão._"
            )
        else:
            pesos_gross: dict = {}
            if is_mes_passado:
                proj_vl, proj_gross = float(realizado_vl), float(realizado_gross)
            else:
                pesos_vl, pesos_gross, du_vl, du_gross = _resolver_pesos(config, ano, mes)
                d_max = _dias_civis_fechados(hoje_ref, ano, mes)
                acc_vl = sum(float(pesos_vl.get(str(d), 0)) for d in range(1, d_max + 1))
                acc_g = sum(float(pesos_gross.get(str(d), 0)) for d in range(1, d_max + 1))
                eps = 1e-9
                rest_vl = du_vl - acc_vl
                if abs(acc_vl) > eps and rest_vl > eps:
                    proj_vl = realizado_vl + rest_vl * (realizado_vl / acc_vl)
                else:
                    proj_vl = _projecao_linear(float(realizado_vl), hoje_ref, ano, mes)
                rest_g = du_gross - acc_g
                if abs(acc_g) > eps and rest_g > eps:
                    proj_gross = realizado_gross + rest_g * (realizado_gross / acc_g)
                else:
                    proj_gross = _projecao_linear(float(realizado_gross), hoje_ref, ano, mes)

            atingimento_vl = (proj_vl / config.meta_vl * 100) if config.meta_vl > 0 else 0
            atingimento_gross = (proj_gross / config.meta_gross * 100) if config.meta_gross > 0 else 0

            receita = receita_mix(concluidos, politica, proj_gross, pracas=pracas)
            ciclos = calcular_ciclos_osab(
                concluidos,
                politica,
                pesos_gross,
                hoje_ref,
                ano,
                mes,
                is_mes_passado=is_mes_passado,
                pracas=pracas,
            )
            comissao_base = receita["comissao_realizada"]
            bonus_m10 = None
            if config.tem_bonus_m10:
                bonus_m10 = _bonus_m10(parceiro.id, ano, mes, politica.bonus_m10)
                bonus = bonus_m10["bonus_total"]
            elif config.tem_bonus:
                bonus = realizado_gross * config.comissao_bonus
            else:
                bonus = 0
            comissao_base_proj = receita["comissao_projetada"]
            if config.tem_bonus_m10 and bonus_m10:
                bonus_proj = bonus_m10["bonus_total"]
            elif config.tem_bonus:
                bonus_proj = proj_gross * config.comissao_bonus
            else:
                bonus_proj = 0
            comissao_proj = comissao_base_proj + bonus_proj
            mix = receita["mix"]
            cartao_vl = _contar_cartao(vls)
            cartao_gross = _contar_cartao(concluidos)
            detalhes.update(
                {
                    "meta_vl": config.meta_vl,
                    "meta_gross": config.meta_gross,
                    "atingimento_vl": atingimento_vl,
                    "atingimento_gross": atingimento_gross,
                    "proj_vl": proj_vl,
                    "proj_gross": proj_gross,
                    "mix_400": mix["400"],
                    "mix_500": mix["500"],
                    "mix_600": mix["600"],
                    "mix_700": mix["800"],
                    "mix_800": mix["800"],
                    "mix_1000": mix["1000"],
                    "mix_1000_mesh": mix["1000_mesh"],
                    "mix_outros": mix["outros"],
                    "mix_btu": receita["mix_btu"],
                    "cartao_vl": cartao_vl,
                    "cartao_gross": cartao_gross,
                    "comissao_basica": comissao_base,
                    "comissao_bonus": bonus,
                    "comissao_realizada": comissao_base + bonus,
                    "comissao_projetada": comissao_proj,
                    "ciclos": ciclos,
                }
            )
            if bonus_m10:
                detalhes["bonus_m10"] = bonus_m10
            mensagem = montar_mensagem_osab(
                pdv_nome,
                hoje_ref,
                ano,
                mes,
                realizado_vl,
                realizado_gross,
                config,
                proj_vl,
                proj_gross,
                atingimento_vl,
                atingimento_gross,
                mix,
                cartao_vl,
                cartao_gross,
                comissao_base,
                bonus,
                comissao_base_proj,
                bonus_proj,
                comissao_proj,
                capilaridade,
                ciclos=ciclos,
            )

        HistoricoOSAB.objects.create(
            parceiro=parceiro,
            descricao_pdv=pdv_nome,
            status=status,
            detalhes=detalhes,
            realizado_vl=realizado_vl,
            atingimento_vl=atingimento_vl,
            realizado_gross=realizado_gross,
            atingimento_gross=atingimento_gross,
            comissao_total_projetada=comissao_proj,
            mensagem=mensagem,
        )
        gerados += 1

    return {"pdvs": gerados, "sem_parceiro": sem_parceiro}


def processar_osab(
    arquivo,
    nome_arquivo: str,
    ano: int,
    mes: int,
    gerencia: str = "",
    lote=None,
) -> dict:
    import gc

    from ..excel import ler_planilha
    from tickets.acesso import ids_parceiros_da_gerencia

    _atualizar_progresso_osab(lote, 3, "Lendo planilha…", force=True)
    df = ler_planilha(arquivo, nome_arquivo)
    _atualizar_progresso_osab(lote, 8, "Preparando datas…")
    for col in ("DATA_ABERTURA", "DATA_FECHAMENTO"):
        if col in df.columns:
            df[col] = converter_data_robusto(df[col])
    # Gravação das vendas é o passo crítico. Capilaridade/relatório vêm depois;
    # se estourarem (timeout/memória), a base já ficou salva e a reimportação
    # corretamente mostra 0 inseridos — por isso o pós-processamento não pode
    # derrubar o lote inteiro como falha.
    vendas = persistir_vendas_osab(df, lote=lote)
    del df
    gc.collect()
    _atualizar_progresso_osab(lote, 72, "Sincronizando cadastro de PDVs…")
    cadastro = sincronizar_parceiros_osab()
    recorte = None
    gerencia = (gerencia or "").strip()
    if gerencia:
        recorte = ids_parceiros_da_gerencia(gerencia)
    aviso = (vendas.get("aviso_tickets") or "").strip()
    try:
        _atualizar_progresso_osab(lote, 80, "Calculando capilaridade…")
        cap = persistir_capilaridade(ano, mes, parceiros=recorte)
        _atualizar_progresso_osab(lote, 90, "Calculando relatórios OSAB…")
        osab = calcular_osab(ano, mes, parceiros=recorte)
    except Exception as exc:
        aviso = f"{aviso}; {exc}".strip("; ").strip() if aviso else str(exc)
        cap = {"linhas": 0, "ativos": 0, "ano": ano, "mes": mes}
        osab = {"pdvs": 0, "sem_parceiro": []}
    _atualizar_progresso_osab(lote, 99, "Finalizando…", force=True)
    return {
        "vendas": vendas,
        "capilaridade": cap,
        "osab": osab,
        "parceiros": cadastro,
        "aviso": aviso,
        "progresso": 100,
        "etapa": "Concluído",
    }
