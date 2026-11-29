"""Excel dashboard de evolução mensal (abas analíticas + painel interativo)."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time
from io import BytesIO
from typing import Any

from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.formatting.rule import ColorScaleRule, DataBarRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.table import Table, TableStyleInfo

from .acesso import tem_acesso_interno
from .evolucao import (
    _agregar,
    _qs_sem_duplicados,
    _rotulo_mes,
    _tendencia,
    _variacao_pct,
)
from .models import StatusTicket

BRAND = "0F6B5C"
BRAND_SOFT = "148F7C"
HEADER_FILL = PatternFill("solid", fgColor=BRAND)
HEADER_FONT = Font(color="FFFFFF", bold=True, name="Calibri", size=11)
TITLE_FONT = Font(color=BRAND, bold=True, name="Calibri", size=18)
SUBTITLE_FONT = Font(color="334155", name="Calibri", size=11)
KPI_FILL = PatternFill("solid", fgColor="EEF8F5")
KPI_BORDER = Border(
    left=Side(style="thin", color="C9E8DF"),
    right=Side(style="thin", color="C9E8DF"),
    top=Side(style="thin", color="C9E8DF"),
    bottom=Side(style="thin", color="C9E8DF"),
)
THIN = Border(
    left=Side(style="thin", color="E2E8F0"),
    right=Side(style="thin", color="E2E8F0"),
    top=Side(style="thin", color="E2E8F0"),
    bottom=Side(style="thin", color="E2E8F0"),
)
TODOS = "(Todos)"
MESES_JANELA = 6

BASE_HEADERS = [
    "Protocolo",
    "Tipo",
    "Status",
    "Prioridade",
    "PDV",
    "Parceiro",
    "Especialista",
    "Gerência",
    "ANOMES",
    "MesLabel",
    "CriadoEm",
    "ResolvidoEm",
    "Avaliacao",
    "Reincidente",
    "TempoRetorno",
    "Atendente",
    "Resultado",
    "Pedido",
    "Count",
]


def _inicio_janela(hoje: date | None = None) -> datetime:
    hoje = hoje or timezone.localdate()
    # primeiro dia do mês atual, menos (MESES_JANELA - 1) meses
    y, m = hoje.year, hoje.month
    m -= MESES_JANELA - 1
    while m <= 0:
        m += 12
        y -= 1
    inicio = date(y, m, 1)
    tz = timezone.get_current_timezone()
    return timezone.make_aware(datetime.combine(inicio, time.min), tz)


def _nome_user(user) -> str:
    if not user:
        return "—"
    return (user.get_full_name() or user.get_username() or "—").strip() or "—"


def _gerencia_user(user) -> str:
    if not user:
        return "—"
    perfil = getattr(user, "perfil_staff", None)
    return (getattr(perfil, "gerencia", None) or "").strip() or "—"


def _qs_base(user):
    del user  # escopo geral para equipe interna (como aba Geral)
    inicio = _inicio_janela()
    return (
        _qs_sem_duplicados()
        .filter(criado_em__gte=inicio)
        .select_related(
            "parceiro",
            "parceiro__especialista",
            "parceiro__especialista__perfil_staff",
            "atendente",
        )
        .order_by("-criado_em")
    )


def _rows_tickets(qs) -> list[list[Any]]:
    rows = []
    for t in qs.iterator(chunk_size=500):
        esp = t.parceiro.especialista if t.parceiro_id else None
        criado = timezone.localtime(t.criado_em) if t.criado_em else None
        resolvido = timezone.localtime(t.resolvido_em) if t.resolvido_em else None
        mes_ref = criado.date().replace(day=1) if criado else None
        rows.append(
            [
                t.protocolo,
                t.get_tipo_display(),
                t.get_status_display(),
                t.get_prioridade_display(),
                t.parceiro.codigo_pdv if t.parceiro_id else "",
                t.parceiro.nome if t.parceiro_id else "",
                _nome_user(esp),
                _gerencia_user(esp),
                criado.strftime("%Y%m") if criado else "",
                _rotulo_mes(mes_ref) if mes_ref else "",
                criado.replace(tzinfo=None) if criado else None,
                resolvido.replace(tzinfo=None) if resolvido else None,
                t.avaliacao_retorno if t.avaliacao_retorno is not None else "",
                "Sim" if t.reincidente else "Não",
                t.tempo_retorno_tratamento or "",
                _nome_user(t.atendente),
                t.resultado_status or "",
                t.pedido or "",
                1,
            ]
        )
    return rows


def _style_header(ws, row: int = 1, cols: int | None = None):
    cols = cols or ws.max_column
    for c in range(1, cols + 1):
        cell = ws.cell(row, c)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _autosize(ws, min_w=10, max_w=36, sample=80):
    for col in range(1, ws.max_column + 1):
        letter = get_column_letter(col)
        width = min_w
        for row in range(1, min(ws.max_row, sample) + 1):
            val = ws.cell(row, col).value
            if val is None:
                continue
            width = max(width, min(max_w, len(str(val)) + 2))
        ws.column_dimensions[letter].width = width


def _add_table(ws, name: str, ref: str):
    table = Table(displayName=name, ref=ref)
    table.tableStyleInfo = TableStyleInfo(
        name="TableStyleMedium2",
        showFirstColumn=False,
        showLastColumn=False,
        showRowStripes=True,
        showColumnStripes=False,
    )
    ws.add_table(table)
    return table


def _fill_list_sheet(ws, title: str, headers: list[str], rows: list[list[Any]], table_name: str):
    ws["A1"] = title
    ws["A1"].font = TITLE_FONT
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=min(6, len(headers)))
    for i, h in enumerate(headers, 1):
        ws.cell(3, i, h)
    _style_header(ws, 3, len(headers))
    for r_i, row in enumerate(rows, 4):
        for c_i, val in enumerate(row, 1):
            cell = ws.cell(r_i, c_i, val)
            cell.border = THIN
            if isinstance(val, datetime):
                cell.number_format = "DD/MM/YYYY HH:MM"
            elif isinstance(val, float):
                cell.number_format = "0.0"
    last = max(3, 3 + len(rows))
    if rows:
        _add_table(ws, table_name, f"A3:{get_column_letter(len(headers))}{last}")
    ws.freeze_panes = "A4"
    ws.auto_filter.ref = f"A3:{get_column_letter(len(headers))}{last}"
    _autosize(ws)


def _sheet_capa(wb, *, gerado_em, periodo_label, n_tickets, usuario_nome):
    ws = wb.active
    ws.title = "Capa"
    ws["B2"] = "NIO · Dashboard de Evolução"
    ws["B2"].font = TITLE_FONT
    ws["B3"] = "Relatório analítico interativo de tickets"
    ws["B3"].font = SUBTITLE_FONT

    infos = [
        ("Gerado em", gerado_em.strftime("%d/%m/%Y %H:%M")),
        ("Gerado por", usuario_nome),
        ("Período", periodo_label),
        ("Tickets na Base", n_tickets),
        ("Exclusões", "Cancelados com resultado DUPLICADO"),
        ("Escopo", "Geral (plataforma) — equipe interna"),
    ]
    ws["B5"] = "Metadados"
    ws["B5"].font = Font(bold=True, color=BRAND, size=13)
    for i, (k, v) in enumerate(infos, 6):
        ws.cell(i, 2, k).font = Font(bold=True)
        ws.cell(i, 3, v)

    ws["B13"] = "Como usar"
    ws["B13"].font = Font(bold=True, color=BRAND, size=13)
    dicas = [
        "1. Aba Painel: use os dropdowns (Gerência / Especialista / Parceiro / Tipo) — os KPIs recalculam sozinhos.",
        "2. Aba Base: filtre livremente com AutoFiltro da tabela (visão livre linha a linha).",
        "3. Abas Por especialista / Por parceiro / Por tipo / Por status: rankings e tendências prontos.",
        "4. Evolução mensal: matriz tipo × mês com gráfico.",
        "5. Insights: alertas automáticos de alta, queda e outliers.",
        "Dica: no Excel 365 os filtros da Base e os seletores do Painel funcionam sem macros.",
    ]
    for i, txt in enumerate(dicas, 14):
        ws.cell(i, 2, txt)
        ws.merge_cells(start_row=i, start_column=2, end_row=i, end_column=8)

    ws.column_dimensions["B"].width = 22
    ws.column_dimensions["C"].width = 55
    for col in range(4, 9):
        ws.column_dimensions[get_column_letter(col)].width = 14


def _sheet_base(wb, rows: list[list[Any]]):
    ws = wb.create_sheet("Base")
    for i, h in enumerate(BASE_HEADERS, 1):
        ws.cell(1, i, h)
    _style_header(ws, 1, len(BASE_HEADERS))
    for r_i, row in enumerate(rows, 2):
        for c_i, val in enumerate(row, 1):
            cell = ws.cell(r_i, c_i, val)
            if isinstance(val, datetime):
                cell.number_format = "DD/MM/YYYY HH:MM"
    last = max(1, 1 + len(rows))
    if rows:
        _add_table(ws, "tblBase", f"A1:{get_column_letter(len(BASE_HEADERS))}{last}")
    else:
        # linha vazia para a tabela existir
        for c in range(1, len(BASE_HEADERS) + 1):
            ws.cell(2, c, "" if c < len(BASE_HEADERS) else 0)
        _add_table(ws, "tblBase", f"A1:{get_column_letter(len(BASE_HEADERS))}2")
    ws.freeze_panes = "A2"
    _autosize(ws, max_w=28)
    # esconde coluna Count (última) — usada só por fórmulas
    ws.column_dimensions[get_column_letter(len(BASE_HEADERS))].hidden = True
    return ws


def _unique_sorted(values: set[str]) -> list[str]:
    return [TODOS] + sorted(v for v in values if v and v != "—")


def _sheet_listas(wb, rows: list[list[Any]]):
    """Listas ocultas para validação dos dropdowns do Painel."""
    ws = wb.create_sheet("_Listas")
    idx = {h: i for i, h in enumerate(BASE_HEADERS)}
    gerencias, especialistas, parceiros, tipos = set(), set(), set(), set()
    for row in rows:
        gerencias.add(str(row[idx["Gerência"]] or "—"))
        especialistas.add(str(row[idx["Especialista"]] or "—"))
        parceiros.add(str(row[idx["Parceiro"]] or "—"))
        tipos.add(str(row[idx["Tipo"]] or "—"))

    lists = {
        "A": _unique_sorted(gerencias),
        "B": _unique_sorted(especialistas),
        "C": _unique_sorted(parceiros),
        "D": _unique_sorted(tipos),
    }
    ws["A1"], ws["B1"], ws["C1"], ws["D1"] = "Gerência", "Especialista", "Parceiro", "Tipo"
    for col, values in lists.items():
        for i, v in enumerate(values, 2):
            ws[f"{col}{i}"] = v
    ws.sheet_state = "hidden"
    return {
        "gerencia": f"'_Listas'!$A$2:$A${1 + len(lists['A'])}",
        "especialista": f"'_Listas'!$B$2:$B${1 + len(lists['B'])}",
        "parceiro": f"'_Listas'!$C$2:$C${1 + len(lists['C'])}",
        "tipo": f"'_Listas'!$D$2:$D${1 + len(lists['D'])}",
    }


def _kpi_countifs_formula(sel_cells: dict[str, str]) -> str:
    """Fórmula SUMPRODUCT que respeita '(Todos)' nos seletores."""
    # Colunas da tblBase: Gerência=H, Especialista=G, Parceiro=F, Tipo=B, Count=S
    parts = [
        f'((tblBase[Gerência]={sel_cells["gerencia"]})+({sel_cells["gerencia"]}="{TODOS}")>0)',
        f'((tblBase[Especialista]={sel_cells["especialista"]})+({sel_cells["especialista"]}="{TODOS}")>0)',
        f'((tblBase[Parceiro]={sel_cells["parceiro"]})+({sel_cells["parceiro"]}="{TODOS}")>0)',
        f'((tblBase[Tipo]={sel_cells["tipo"]})+({sel_cells["tipo"]}="{TODOS}")>0)',
    ]
    return f"=SUMPRODUCT({'*'.join(parts)},tblBase[Count])"


def _sheet_painel(wb, rows: list[list[Any]], list_refs: dict[str, str], serie_total: list[dict]):
    ws = wb.create_sheet("Painel", 1)
    ws["B2"] = "Painel interativo"
    ws["B2"].font = TITLE_FONT
    ws["B3"] = "Selecione os filtros — os indicadores atualizam automaticamente"
    ws["B3"].font = SUBTITLE_FONT

    # Seletores
    ws["B5"] = "Filtros"
    ws["B5"].font = Font(bold=True, color=BRAND, size=13)
    labels = [
        ("B6", "Gerência", "C6", "gerencia"),
        ("B7", "Especialista", "C7", "especialista"),
        ("B8", "Parceiro", "C8", "parceiro"),
        ("B9", "Tipo", "C9", "tipo"),
    ]
    sel = {
        "gerencia": "$C$6",
        "especialista": "$C$7",
        "parceiro": "$C$8",
        "tipo": "$C$9",
    }
    for bl, label, cl, key in labels:
        ws[bl] = label
        ws[bl].font = Font(bold=True)
        ws[cl] = TODOS
        ws[cl].fill = PatternFill("solid", fgColor="FFF7ED")
        ws[cl].border = KPI_BORDER
        dv = DataValidation(
            type="list",
            formula1=list_refs[key],
            allow_blank=False,
            showDropDown=False,
        )
        dv.error = "Escolha um valor da lista"
        dv.errorTitle = "Filtro"
        ws.add_data_validation(dv)
        dv.add(ws[cl])

    # KPIs
    ws["B11"] = "Indicadores (respeitam os filtros)"
    ws["B11"].font = Font(bold=True, color=BRAND, size=13)
    kpi_defs = [
        ("B12", "C12", "Tickets filtrados", _kpi_countifs_formula(sel)),
        (
            "E12",
            "F12",
            "Reincidentes",
            (
                f'=SUMPRODUCT('
                f'((tblBase[Gerência]={sel["gerencia"]})+({sel["gerencia"]}="{TODOS}")>0)*'
                f'((tblBase[Especialista]={sel["especialista"]})+({sel["especialista"]}="{TODOS}")>0)*'
                f'((tblBase[Parceiro]={sel["parceiro"]})+({sel["parceiro"]}="{TODOS}")>0)*'
                f'((tblBase[Tipo]={sel["tipo"]})+({sel["tipo"]}="{TODOS}")>0)*'
                f'(tblBase[Reincidente]="Sim"),tblBase[Count])'
            ),
        ),
        (
            "B14",
            "C14",
            "Com avaliação",
            (
                f'=SUMPRODUCT('
                f'((tblBase[Gerência]={sel["gerencia"]})+({sel["gerencia"]}="{TODOS}")>0)*'
                f'((tblBase[Especialista]={sel["especialista"]})+({sel["especialista"]}="{TODOS}")>0)*'
                f'((tblBase[Parceiro]={sel["parceiro"]})+({sel["parceiro"]}="{TODOS}")>0)*'
                f'((tblBase[Tipo]={sel["tipo"]})+({sel["tipo"]}="{TODOS}")>0)*'
                f'(tblBase[Avaliacao]<>""),tblBase[Count])'
            ),
        ),
        (
            "E14",
            "F14",
            "Resolvidos",
            (
                f'=SUMPRODUCT('
                f'((tblBase[Gerência]={sel["gerencia"]})+({sel["gerencia"]}="{TODOS}")>0)*'
                f'((tblBase[Especialista]={sel["especialista"]})+({sel["especialista"]}="{TODOS}")>0)*'
                f'((tblBase[Parceiro]={sel["parceiro"]})+({sel["parceiro"]}="{TODOS}")>0)*'
                f'((tblBase[Tipo]={sel["tipo"]})+({sel["tipo"]}="{TODOS}")>0)*'
                f'((tblBase[Status]="Resolvido")+(tblBase[Status]="Fechado")>0),tblBase[Count])'
            ),
        ),
    ]
    for lab_cell, val_cell, label, formula in kpi_defs:
        ws[lab_cell] = label
        ws[lab_cell].font = Font(size=9, color="64748B", bold=True)
        ws[val_cell] = formula
        ws[val_cell].font = Font(size=18, bold=True, color=BRAND)
        ws[val_cell].fill = KPI_FILL
        ws[val_cell].border = KPI_BORDER

    # Série mensal (estática do escopo geral) + gráfico
    ws["B17"] = "Evolução mensal (escopo geral da Base)"
    ws["B17"].font = Font(bold=True, color=BRAND, size=13)
    ws["B18"] = "Mês"
    ws["C18"] = "Tickets"
    _style_header(ws, 18, 2)
    for i, ponto in enumerate(serie_total, 19):
        ws.cell(i, 2, ponto["mes_label"])
        ws.cell(i, 3, ponto["total"])
    if serie_total:
        chart = BarChart()
        chart.type = "col"
        chart.title = "Tickets por mês"
        chart.style = 10
        chart.y_axis.title = None
        chart.x_axis.title = None
        data = Reference(ws, min_col=3, min_row=18, max_row=18 + len(serie_total))
        cats = Reference(ws, min_col=2, min_row=19, max_row=18 + len(serie_total))
        chart.add_data(data, titles_from_data=True)
        chart.set_categories(cats)
        chart.shape = 4
        chart.width = 15
        chart.height = 8
        ws.add_chart(chart, "E17")

    # Breakdown por mês com filtros (SUMIFS por MesLabel)
    ws["B28"] = "Tickets por mês (com filtros do painel)"
    ws["B28"].font = Font(bold=True, color=BRAND, size=13)
    ws["B29"] = "Mês"
    ws["C29"] = "Tickets"
    _style_header(ws, 29, 2)
    for i, ponto in enumerate(serie_total, 30):
        mes = ponto["mes_label"]
        ws.cell(i, 2, mes)
        ws.cell(
            i,
            3,
            (
                f'=SUMPRODUCT('
                f'((tblBase[Gerência]={sel["gerencia"]})+({sel["gerencia"]}="{TODOS}")>0)*'
                f'((tblBase[Especialista]={sel["especialista"]})+({sel["especialista"]}="{TODOS}")>0)*'
                f'((tblBase[Parceiro]={sel["parceiro"]})+({sel["parceiro"]}="{TODOS}")>0)*'
                f'((tblBase[Tipo]={sel["tipo"]})+({sel["tipo"]}="{TODOS}")>0)*'
                f'(tblBase[MesLabel]=B{i}),tblBase[Count])'
            ),
        )

    ws.column_dimensions["B"].width = 18
    ws.column_dimensions["C"].width = 28
    ws.column_dimensions["D"].width = 4
    ws.column_dimensions["E"].width = 16
    ws.column_dimensions["F"].width = 14


def _agregar_dimensao(rows: list[list[Any]], col_idx: int, meses: list[str]):
    """Agrega volume por dimensão × mês a partir das rows da Base."""
    idx_mes = BASE_HEADERS.index("MesLabel")
    idx_status = BASE_HEADERS.index("Status")
    idx_tipo = BASE_HEADERS.index("Tipo")
    por_dim_mes: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    por_dim_status: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    por_dim_tipo: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    totais: dict[str, int] = defaultdict(int)

    for row in rows:
        dim = str(row[col_idx] or "—")
        mes = str(row[idx_mes] or "")
        st = str(row[idx_status] or "")
        tipo = str(row[idx_tipo] or "")
        por_dim_mes[dim][mes] += 1
        por_dim_status[dim][st] += 1
        por_dim_tipo[dim][tipo] += 1
        totais[dim] += 1

    ultimo = meses[-1] if meses else ""
    anterior = meses[-2] if len(meses) >= 2 else ""
    out = []
    for dim, total in sorted(totais.items(), key=lambda kv: (-kv[1], kv[0])):
        serie = [por_dim_mes[dim].get(m, 0) for m in meses]
        n_u = por_dim_mes[dim].get(ultimo, 0)
        n_a = por_dim_mes[dim].get(anterior, 0) if anterior else 0
        tipo_dom = max(por_dim_tipo[dim].items(), key=lambda kv: kv[1])[0] if por_dim_tipo[dim] else "—"
        out.append(
            {
                "dim": dim,
                "total": total,
                "ultimo": n_u,
                "anterior": n_a,
                "variacao_pct": _variacao_pct(n_u, n_a),
                "tendencia": _tendencia(serie),
                "tipo_dominante": tipo_dom,
                "serie": serie,
                "status": por_dim_status[dim],
            }
        )
    return out


def _sheet_evolucao_mensal(wb, agregado: dict[str, Any]):
    ws = wb.create_sheet("Evolucao mensal")
    meses = agregado["meses"]
    headers = ["Tipo", *meses, "Total", "Δ %", "Tendência"]
    rows = []
    for linha in agregado["matriz"]:
        rows.append(
            [
                linha["label"],
                *[c["n"] for c in linha["celulas"]],
                linha["total"],
                linha["variacao_pct"] if linha["variacao_pct"] is not None else "—",
                linha["tendencia"],
            ]
        )
    # totais
    if meses:
        tot_row = ["TOTAL"]
        for i, m in enumerate(meses):
            tot_row.append(sum(linha["celulas"][i]["n"] for linha in agregado["matriz"]))
        tot_row.append(agregado["kpis"]["total_periodo"])
        tot_row.append(agregado["kpis"]["variacao_pct"] if agregado["kpis"]["variacao_pct"] is not None else "—")
        tot_row.append("")
        rows.append(tot_row)

    _fill_list_sheet(ws, "Evolução mensal por tipo de demanda", headers, rows, "tblEvolucao")

    # dados do gráfico (série total)
    start = 4 + len(rows) + 2
    ws.cell(start, 1, "Mês")
    ws.cell(start, 2, "Total")
    _style_header(ws, start, 2)
    for i, ponto in enumerate(agregado["serie_total"], start + 1):
        ws.cell(i, 1, ponto["mes_label"])
        ws.cell(i, 2, ponto["total"])
    if agregado["serie_total"]:
        chart = LineChart()
        chart.title = "Total mensal"
        chart.style = 10
        data = Reference(ws, min_col=2, min_row=start, max_row=start + len(agregado["serie_total"]))
        cats = Reference(ws, min_col=1, min_row=start + 1, max_row=start + len(agregado["serie_total"]))
        chart.add_data(data, titles_from_data=True)
        chart.set_categories(cats)
        chart.width = 16
        chart.height = 8
        ws.add_chart(chart, "D" + str(start))

    # color scale na coluna Total
    if rows:
        tot_col = len(headers) - 2
        letter = get_column_letter(tot_col)
        ws.conditional_formatting.add(
            f"{letter}4:{letter}{3 + len(rows)}",
            ColorScaleRule(
                start_type="min",
                start_color="E2F5F0",
                mid_type="percentile",
                mid_value=50,
                mid_color="7BC4B2",
                end_type="max",
                end_color=BRAND,
            ),
        )


def _sheet_por_especialista(wb, rows: list[list[Any]], meses: list[str]):
    ws = wb.create_sheet("Por especialista")
    idx = BASE_HEADERS.index("Especialista")
    dados = _agregar_dimensao(rows, idx, meses)
    headers = [
        "Especialista",
        "Total período",
        "Último mês",
        "Mês anterior",
        "Δ %",
        "Tendência",
        "Tipo dominante",
        *[f"Vol {m}" for m in meses],
    ]
    out = []
    for d in dados:
        out.append(
            [
                d["dim"],
                d["total"],
                d["ultimo"],
                d["anterior"],
                d["variacao_pct"] if d["variacao_pct"] is not None else "—",
                d["tendencia"],
                d["tipo_dominante"],
                *d["serie"],
            ]
        )
    _fill_list_sheet(ws, "Ranking por especialista", headers, out, "tblEspecialista")
    if out:
        ws.conditional_formatting.add(
            f"B4:B{3 + len(out)}",
            DataBarRule(
                start_type="num",
                start_value=0,
                end_type="max",
                color=BRAND_SOFT,
                showValue=True,
                minLength=None,
                maxLength=None,
            ),
        )


def _sheet_por_parceiro(wb, rows: list[list[Any]], meses: list[str]):
    ws = wb.create_sheet("Por parceiro")
    idx_par = BASE_HEADERS.index("Parceiro")
    idx_pdv = BASE_HEADERS.index("PDV")
    idx_esp = BASE_HEADERS.index("Especialista")
    # enriquecer com PDV + especialista
    meta = {}
    for row in rows:
        nome = str(row[idx_par] or "—")
        if nome not in meta:
            meta[nome] = (str(row[idx_pdv] or ""), str(row[idx_esp] or "—"))

    dados = _agregar_dimensao(rows, idx_par, meses)
    headers = [
        "Parceiro",
        "PDV",
        "Especialista",
        "Total período",
        "Último mês",
        "Δ %",
        "Tendência",
        "Tipo dominante",
    ]
    out = []
    for d in dados[:200]:  # top 200 para não explodir
        pdv, esp = meta.get(d["dim"], ("", "—"))
        out.append(
            [
                d["dim"],
                pdv,
                esp,
                d["total"],
                d["ultimo"],
                d["variacao_pct"] if d["variacao_pct"] is not None else "—",
                d["tendencia"],
                d["tipo_dominante"],
            ]
        )
    _fill_list_sheet(ws, "Ranking por parceiro (PDV)", headers, out, "tblParceiro")
    if out:
        ws.conditional_formatting.add(
            f"D4:D{3 + len(out)}",
            DataBarRule(
                start_type="num",
                start_value=0,
                end_type="max",
                color=BRAND_SOFT,
                showValue=True,
                minLength=None,
                maxLength=None,
            ),
        )


def _sheet_por_tipo(wb, agregado: dict[str, Any]):
    ws = wb.create_sheet("Por tipo")
    meses = agregado["meses"]
    headers = [
        "Tipo",
        "Total",
        "Média mensal",
        "Último mês",
        "Share último %",
        "Δ %",
        "Tendência",
        "Pico",
        "Insight",
        *meses,
    ]
    out = []
    for item in agregado["tipos_detalhe"]:
        insight = (item.get("insights") or ["—"])[0]
        out.append(
            [
                item["label"],
                item["total"],
                item["media_mensal"],
                item["ultimo"],
                item["share_ultimo_pct"] if item["share_ultimo_pct"] is not None else "—",
                item["variacao_pct"] if item["variacao_pct"] is not None else "—",
                item["tendencia"],
                f"{item['pico_mes']} ({item['pico_n']})",
                insight,
                *[p["n"] for p in item["serie"]],
            ]
        )
    _fill_list_sheet(ws, "Análise por tipo de demanda", headers, out, "tblTipo")
    ws.column_dimensions["I"].width = 55


def _sheet_por_status(wb, rows: list[list[Any]], meses: list[str]):
    ws = wb.create_sheet("Por status")
    idx_st = BASE_HEADERS.index("Status")
    idx_mes = BASE_HEADERS.index("MesLabel")
    por = defaultdict(lambda: defaultdict(int))
    totais = defaultdict(int)
    for row in rows:
        st = str(row[idx_st] or "—")
        mes = str(row[idx_mes] or "")
        por[st][mes] += 1
        totais[st] += 1

    # ordem operacional
    ordem = [s.label for s in StatusTicket]
    statuses = sorted(totais.keys(), key=lambda s: (ordem.index(s) if s in ordem else 99, s))
    headers = ["Status", *meses, "Total", "Share %"]
    total_geral = sum(totais.values()) or 1
    out = []
    for st in statuses:
        serie = [por[st].get(m, 0) for m in meses]
        tot = totais[st]
        out.append([st, *serie, tot, round(100.0 * tot / total_geral, 1)])
    _fill_list_sheet(ws, "Distribuição por status", headers, out, "tblStatus")

    if out and meses:
        chart = BarChart()
        chart.type = "col"
        chart.grouping = "stacked"
        chart.title = "Status por mês"
        chart.style = 10
        data = Reference(ws, min_col=2, min_row=3, max_col=1 + len(meses), max_row=3 + len(out))
        cats = Reference(ws, min_col=1, min_row=4, max_row=3 + len(out))
        chart.add_data(data, titles_from_data=True)
        chart.set_categories(cats)
        chart.width = 18
        chart.height = 10
        ws.add_chart(chart, "A" + str(6 + len(out)))


def _sheet_insights(wb, agregado: dict[str, Any], rows_esp: list[dict], rows_par: list[dict]):
    ws = wb.create_sheet("Insights")
    ws["A1"] = "Insights automáticos"
    ws["A1"].font = TITLE_FONT
    ws["A2"] = "Alertas gerados a partir da tendência e dos outliers do período"
    ws["A2"].font = SUBTITLE_FONT

    linhas = []
    kpis = agregado["kpis"]
    var = kpis.get("variacao_pct")
    if var is not None:
        if var >= 10:
            linhas.append(
                f"Volume geral subiu {var}% no último mês ({kpis.get('mes_ultimo_label')})."
            )
        elif var <= -10:
            linhas.append(
                f"Volume geral caiu {abs(var)}% no último mês ({kpis.get('mes_ultimo_label')})."
            )
        else:
            linhas.append(
                f"Volume geral está estável no último mês (Δ {var}%)."
            )

    for item in agregado["tipos_detalhe"][:12]:
        for txt in item.get("insights") or []:
            linhas.append(f"[{item['label']}] {txt}")

    altas = [d for d in rows_esp if d["tendencia"] == "alta"][:5]
    for d in altas:
        linhas.append(
            f"[Especialista] {d['dim']}: tendência de alta "
            f"(último mês {d['ultimo']}, Δ {d['variacao_pct']}%)."
        )
    top_par = rows_par[:5]
    for d in top_par:
        if d["tendencia"] == "alta" and d["ultimo"] >= 5:
            linhas.append(
                f"[Parceiro] {d['dim']}: alta recente "
                f"({d['ultimo']} no último mês, tipo dominante: {d['tipo_dominante']})."
            )

    ws["A4"] = "#"
    ws["B4"] = "Insight"
    _style_header(ws, 4, 2)
    if not linhas:
        linhas = ["Sem alertas relevantes no período."]
    for i, txt in enumerate(linhas, 5):
        ws.cell(i, 1, i - 4)
        ws.cell(i, 2, txt)
        ws.cell(i, 2).alignment = Alignment(wrap_text=True)
    ws.column_dimensions["A"].width = 6
    ws.column_dimensions["B"].width = 110
    ws.freeze_panes = "A5"


def gerar_workbook_evolucao(user) -> Workbook | None:
    if not tem_acesso_interno(user):
        return None

    qs = _qs_base(user)
    # materializa para Base + agregações locais
    ticket_rows = _rows_tickets(qs)
    agregado = _agregar(_qs_base(user))
    meses = agregado["meses"]
    gerado_em = timezone.localtime()
    periodo = agregado["kpis"]["periodo"]
    usuario_nome = _nome_user(user)

    wb = Workbook()
    _sheet_capa(
        wb,
        gerado_em=gerado_em,
        periodo_label=periodo,
        n_tickets=len(ticket_rows),
        usuario_nome=usuario_nome,
    )
    _sheet_base(wb, ticket_rows)
    list_refs = _sheet_listas(wb, ticket_rows)
    _sheet_painel(wb, ticket_rows, list_refs, agregado["serie_total"])
    _sheet_evolucao_mensal(wb, agregado)
    _sheet_por_especialista(wb, ticket_rows, meses)
    _sheet_por_parceiro(wb, ticket_rows, meses)
    _sheet_por_tipo(wb, agregado)
    _sheet_por_status(wb, ticket_rows, meses)

    idx_esp = BASE_HEADERS.index("Especialista")
    idx_par = BASE_HEADERS.index("Parceiro")
    esp_dados = _agregar_dimensao(ticket_rows, idx_esp, meses)
    par_dados = _agregar_dimensao(ticket_rows, idx_par, meses)
    _sheet_insights(wb, agregado, esp_dados, par_dados)

    # ordem amigável
    ordem = [
        "Capa",
        "Painel",
        "Base",
        "Evolucao mensal",
        "Por especialista",
        "Por parceiro",
        "Por tipo",
        "Por status",
        "Insights",
        "_Listas",
    ]
    for i, name in enumerate(ordem):
        if name in wb.sheetnames:
            wb.move_sheet(name, offset=i - wb.sheetnames.index(name))
    return wb


def resposta_excel_evolucao(user) -> HttpResponse | None:
    wb = gerar_workbook_evolucao(user)
    if wb is None:
        return None
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    stamp = timezone.localtime().strftime("%Y%m%d_%H%M")
    nome = f"evolucao_dashboard_{stamp}.xlsx"
    response = HttpResponse(
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{nome}"'
    return response
