"""Exportação executiva de evolução (Dashboard + Base) via pandas/xlsxwriter."""
from __future__ import annotations

import logging
import math
from datetime import date, datetime, time
from io import BytesIO
from typing import Any

import pandas as pd
import xlsxwriter
from django.http import HttpResponse
from django.utils import timezone

from .acesso import tem_acesso_interno
from .evolucao import _qs_sem_duplicados, _rotulo_mes
from .models import StatusTicket, formatar_duracao

logger = logging.getLogger(__name__)

MESES_JANELA = 6
BRAND = "#0F6B5C"
BRAND_SOFT = "#148F7C"
HEADER_BG = "#15202B"
KPI_BG = "#EEF8F5"
KPI_BORDER = "#0F6B5C"
WARN_BG = "#FEF2F2"

STATUS_PENDENTES_LABELS = {
    StatusTicket.NOVO.label,
    StatusTicket.RETORNO_PARCEIRO.label,
    StatusTicket.EM_ANALISE.label,
    StatusTicket.AGUARDANDO_PARCEIRO.label,
    StatusTicket.ENCAMINHADO.label,
}

BASE_COLUMNS = [
    "Protocolo",
    "Tipo",
    "Status",
    "Prioridade",
    "PDV",
    "Parceiro",
    "Especialista",
    "Gerencia",
    "ANOMES",
    "MesLabel",
    "CriadoEm",
    "ResolvidoEm",
    "Avaliacao",
    "Reincidente",
    "TempoRetorno",
    "TempoRetornoSegundos",
    "Atendente",
    "Resultado",
    "Pedido",
]


def _parse_meses(meses: int | str | None) -> int:
    try:
        n = int(meses) if meses is not None else MESES_JANELA
    except (TypeError, ValueError):
        n = MESES_JANELA
    return 12 if n >= 12 else 6


def _inicio_janela(hoje: date | None = None, meses: int = MESES_JANELA) -> datetime:
    hoje = hoje or timezone.localdate()
    meses = max(1, min(int(meses or MESES_JANELA), 24))
    y, m = hoje.year, hoje.month
    m -= meses - 1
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


def _qs_base(user, meses: int = MESES_JANELA):
    del user
    inicio = _inicio_janela(meses=meses)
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


def _excel_scalar(val: Any) -> Any:
    """Converte NaN/NaT/numpy para tipos nativos aceitos pelo xlsxwriter."""
    if val is None:
        return None
    try:
        if pd.isna(val):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
        return None
    # numpy scalar → Python
    if hasattr(val, "item") and not isinstance(val, (bytes, str, datetime, date)):
        try:
            return val.item()
        except (ValueError, AttributeError):
            pass
    if isinstance(val, datetime):
        return val.replace(tzinfo=None) if val.tzinfo else val
    return val


def _dataframe_tickets(qs) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for t in qs.iterator(chunk_size=500):
        try:
            esp = t.parceiro.especialista if t.parceiro_id else None
            criado = timezone.localtime(t.criado_em) if t.criado_em else None
            resolvido = timezone.localtime(t.resolvido_em) if t.resolvido_em else None
            mes_ref = criado.date().replace(day=1) if criado else None
            segs = t.tempo_retorno_segundos
            rows.append(
                {
                    "Protocolo": t.protocolo or "",
                    "Tipo": t.get_tipo_display() or "",
                    "Status": t.get_status_display() or "",
                    "Prioridade": t.get_prioridade_display() or "",
                    "PDV": t.parceiro.codigo_pdv if t.parceiro_id else "",
                    "Parceiro": t.parceiro.nome if t.parceiro_id else "",
                    "Especialista": _nome_user(esp),
                    "Gerencia": _gerencia_user(esp),
                    "ANOMES": criado.strftime("%Y%m") if criado else "",
                    "MesLabel": _rotulo_mes(mes_ref) if mes_ref else "",
                    "CriadoEm": criado.replace(tzinfo=None) if criado else None,
                    "ResolvidoEm": resolvido.replace(tzinfo=None) if resolvido else None,
                    "Avaliacao": t.avaliacao_retorno if t.avaliacao_retorno is not None else None,
                    "Reincidente": "Sim" if t.reincidente else "Não",
                    "TempoRetorno": formatar_duracao(segs) if segs is not None else "",
                    "TempoRetornoSegundos": int(segs) if segs is not None else None,
                    "Atendente": _nome_user(t.atendente),
                    "Resultado": t.resultado_status or "",
                    "Pedido": t.pedido or "",
                }
            )
        except Exception:
            logger.exception("Falha ao montar linha do ticket id=%s", getattr(t, "pk", "?"))
            continue
    if not rows:
        return pd.DataFrame(columns=BASE_COLUMNS)
    return pd.DataFrame(rows, columns=BASE_COLUMNS)


def _kpis_from_df(df: pd.DataFrame) -> dict[str, Any]:
    total = int(len(df))
    if total == 0:
        return {
            "total": 0,
            "pendentes": 0,
            "tempo_medio_label": "—",
            "reincidentes": 0,
            "taxa_reincidencia_pct": 0.0,
        }
    status = df["Status"].astype(str)
    pendentes = int(status.isin(STATUS_PENDENTES_LABELS).sum())
    segs = pd.to_numeric(df["TempoRetornoSegundos"], errors="coerce")
    media = segs.mean(skipna=True)
    tempo_int = int(round(media)) if pd.notna(media) else None
    reincidentes = int((df["Reincidente"].astype(str) == "Sim").sum())
    taxa = round(100.0 * reincidentes / total, 1) if total else 0.0
    return {
        "total": total,
        "pendentes": pendentes,
        "tempo_medio_label": formatar_duracao(tempo_int),
        "reincidentes": reincidentes,
        "taxa_reincidencia_pct": taxa,
    }


def _agg_status(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame({"Status": [], "Tickets": []})
    g = (
        df.groupby("Status", dropna=False)
        .size()
        .reset_index(name="Tickets")
        .sort_values("Tickets", ascending=False)
    )
    g["Status"] = g["Status"].replace("", "—").fillna("—")
    return g


def _agg_parceiros(df: pd.DataFrame, top: int = 10) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame({"Parceiro": [], "Tickets": []})
    g = (
        df.groupby("Parceiro", dropna=False)
        .size()
        .reset_index(name="Tickets")
        .sort_values("Tickets", ascending=False)
        .head(top)
    )
    g["Parceiro"] = g["Parceiro"].replace("", "—").fillna("—")
    return g


def _agg_evolucao(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame({"Mes": [], "Tickets": []})
    # ordem cronológica via ANOMES
    tmp = df.copy()
    tmp["ANOMES"] = tmp["ANOMES"].astype(str)
    tmp["MesLabel"] = tmp["MesLabel"].astype(str)
    g = (
        tmp.groupby(["ANOMES", "MesLabel"], dropna=False)
        .size()
        .reset_index(name="Tickets")
        .sort_values("ANOMES")
    )
    g = g.rename(columns={"MesLabel": "Mes"})
    g["Mes"] = g["Mes"].replace("", "—").fillna("—")
    return g[["Mes", "Tickets"]]


def _autofit(worksheet, df: pd.DataFrame, start_col: int = 0, sample: int = 80):
    for idx, col in enumerate(df.columns):
        widths = [len(str(col)), 8]
        for v in df[col].head(sample).tolist():
            if v is None:
                continue
            try:
                if pd.isna(v):
                    continue
            except (TypeError, ValueError):
                pass
            widths.append(len(str(v)))
        worksheet.set_column(start_col + idx, start_col + idx, min(max(widths) + 2, 42))


def _write_dashboard(
    workbook,
    *,
    df: pd.DataFrame,
    kpis: dict[str, Any],
    periodo_label: str,
    usuario_nome: str,
    gerado_em: datetime,
    janela: int,
):
    ws = workbook.add_worksheet("Dashboard")
    ws.hide_gridlines(2)

    fmt_title = workbook.add_format(
        {
            "bold": True,
            "font_color": "white",
            "font_size": 18,
            "font_name": "Calibri",
            "bg_color": HEADER_BG,
            "align": "left",
            "valign": "vcenter",
        }
    )
    fmt_sub = workbook.add_format(
        {
            "font_color": "#CBD5E1",
            "font_size": 10,
            "font_name": "Calibri",
            "bg_color": HEADER_BG,
            "align": "left",
            "valign": "vcenter",
        }
    )
    fmt_kpi_label = workbook.add_format(
        {
            "bold": True,
            "font_size": 9,
            "font_color": "#64748B",
            "font_name": "Calibri",
            "bg_color": KPI_BG,
            "align": "left",
            "valign": "vcenter",
            "top": 2,
            "left": 2,
            "right": 2,
            "bottom": 0,
            "top_color": KPI_BORDER,
            "left_color": KPI_BORDER,
            "right_color": KPI_BORDER,
        }
    )
    fmt_kpi_value = workbook.add_format(
        {
            "bold": True,
            "font_size": 20,
            "font_color": BRAND,
            "font_name": "Calibri",
            "bg_color": KPI_BG,
            "align": "left",
            "valign": "vcenter",
            "top": 0,
            "left": 2,
            "right": 2,
            "bottom": 2,
            "left_color": KPI_BORDER,
            "right_color": KPI_BORDER,
            "bottom_color": KPI_BORDER,
        }
    )
    fmt_section = workbook.add_format(
        {
            "bold": True,
            "font_size": 12,
            "font_color": BRAND,
            "font_name": "Calibri",
        }
    )
    fmt_meta = workbook.add_format(
        {"font_size": 9, "font_color": "#64748B", "font_name": "Calibri"}
    )
    fmt_hdr = workbook.add_format(
        {
            "bold": True,
            "font_color": "white",
            "bg_color": BRAND,
            "font_name": "Calibri",
            "align": "center",
            "border": 1,
            "border_color": BRAND_SOFT,
        }
    )
    fmt_cell = workbook.add_format(
        {"font_name": "Calibri", "border": 1, "border_color": "#E2E8F0"}
    )

    # Cabecalho
    ws.merge_range("B2:K3", "NIO · Dashboard Analítico de Tickets", fmt_title)
    ws.merge_range(
        "B4:K4",
        f"Período: {periodo_label}  ·  {janela} meses  ·  Gerado por {usuario_nome} em {gerado_em.strftime('%d/%m/%Y %H:%M')}",
        fmt_sub,
    )
    ws.set_row(1, 22)
    ws.set_row(2, 22)
    ws.set_row(3, 18)

    # KPI cards (B6:C7, D6:E7, F6:G7, H6:I7)
    cards = [
        ("B6:C6", "B7:C7", "Total de Tickets", str(kpis["total"])),
        ("D6:E6", "D7:E7", "Pendentes (fila ativa)", str(kpis["pendentes"])),
        ("F6:G6", "F7:G7", "Tempo Médio de Retorno", str(kpis["tempo_medio_label"] or "—")),
        ("H6:I6", "H7:I7", "Taxa de Reincidência", f"{kpis['taxa_reincidencia_pct']}%"),
    ]
    for range_label, range_value, label, value in cards:
        ws.merge_range(range_label, label, fmt_kpi_label)
        ws.merge_range(range_value, value, fmt_kpi_value)
    ws.set_row(5, 18)
    ws.set_row(6, 32)

    ws.write("B9", "Visões gráficas (alimentadas pela Base de Dados)", fmt_section)
    ws.write(
        "B10",
        "Dica: filtre na aba Base de Dados e use os resumos abaixo como referência visual do período exportado.",
        fmt_meta,
    )

    # Tabelas-resumo (alimentam os gráficos) — colunas L+ para não poluir o canvas
    status_df = _agg_status(df)
    parc_df = _agg_parceiros(df)
    evo_df = _agg_evolucao(df)

    # Status @ L2
    ws.write("L1", "Resumo Status", fmt_section)
    ws.write_row("L2", ["Status", "Tickets"], fmt_hdr)
    if status_df.empty:
        ws.write_row("L3", ["—", 0], fmt_cell)
        status_rows = 1
    else:
        for i, row in enumerate(status_df.itertuples(index=False), start=3):
            ws.write(i - 1, 11, str(row.Status or "—"), fmt_cell)
            ws.write_number(i - 1, 12, int(row.Tickets or 0), fmt_cell)
        status_rows = len(status_df)

    # Parceiros @ L20
    ws.write("L19", "Top Parceiros", fmt_section)
    ws.write_row("L20", ["Parceiro", "Tickets"], fmt_hdr)
    if parc_df.empty:
        ws.write_row("L21", ["—", 0], fmt_cell)
        parc_rows = 1
    else:
        for i, row in enumerate(parc_df.itertuples(index=False), start=21):
            ws.write(i - 1, 11, str(row.Parceiro or "—"), fmt_cell)
            ws.write_number(i - 1, 12, int(row.Tickets or 0), fmt_cell)
        parc_rows = len(parc_df)

    # Evolução @ O2
    ws.write("O1", "Evolução Mensal", fmt_section)
    ws.write_row("O2", ["Mes", "Tickets"], fmt_hdr)
    if evo_df.empty:
        ws.write_row("O3", ["—", 0], fmt_cell)
        evo_rows = 1
    else:
        for i, row in enumerate(evo_df.itertuples(index=False), start=3):
            ws.write(i - 1, 14, str(row.Mes or "—"), fmt_cell)
            ws.write_number(i - 1, 15, int(row.Tickets or 0), fmt_cell)
        evo_rows = len(evo_df)

    # Gráfico Rosca — Status
    doughnut = workbook.add_chart({"type": "doughnut"})
    doughnut.add_series(
        {
            "name": "Tickets por Status",
            "categories": ["Dashboard", 2, 11, 1 + status_rows, 11],
            "values": ["Dashboard", 2, 12, 1 + status_rows, 12],
            "data_labels": {"percentage": True, "category": True},
        }
    )
    doughnut.set_title({"name": "Volume por Fila (Status)"})
    doughnut.set_style(10)
    doughnut.set_size({"width": 480, "height": 280})
    ws.insert_chart("B12", doughnut)

    # Colunas — Top parceiros
    col_chart = workbook.add_chart({"type": "column"})
    col_chart.add_series(
        {
            "name": "Tickets",
            "categories": ["Dashboard", 20, 11, 19 + parc_rows, 11],
            "values": ["Dashboard", 20, 12, 19 + parc_rows, 12],
            "fill": {"color": BRAND_SOFT},
            "border": {"color": BRAND},
            "data_labels": {"value": True},
        }
    )
    col_chart.set_title({"name": "Top Parceiros"})
    col_chart.set_y_axis({"name": "Tickets", "major_gridlines": {"visible": False}})
    col_chart.set_legend({"none": True})
    col_chart.set_style(10)
    col_chart.set_size({"width": 520, "height": 280})
    ws.insert_chart("G12", col_chart)

    # Linha — evolução mensal
    line = workbook.add_chart({"type": "line"})
    line.add_series(
        {
            "name": "Tickets",
            "categories": ["Dashboard", 2, 14, 1 + evo_rows, 14],
            "values": ["Dashboard", 2, 15, 1 + evo_rows, 15],
            "line": {"color": BRAND, "width": 2.25},
            "marker": {"type": "circle", "size": 7, "border": {"color": BRAND}, "fill": {"color": "white"}},
            "data_labels": {"value": True},
        }
    )
    line.set_title({"name": "Evolução mensal de tickets"})
    line.set_y_axis({"name": "Tickets", "major_gridlines": {"visible": True}})
    line.set_legend({"none": True})
    line.set_style(10)
    line.set_size({"width": 900, "height": 280})
    ws.insert_chart("B28", line)

    # Larguras do canvas
    ws.set_column("A:A", 2)
    ws.set_column("B:K", 12)
    ws.set_column("L:L", 28)
    ws.set_column("M:M", 10)
    ws.set_column("N:N", 2)
    ws.set_column("O:O", 14)
    ws.set_column("P:P", 10)

    # Esconde a área técnica de dados dos gráficos (colunas L–P) parcialmente:
    # mantém visível para auditoria; usuário foca no canvas B–K.
    ws.set_column("L:P", None, None, {"hidden": True})


def _write_base(workbook, df: pd.DataFrame):
    ws = workbook.add_worksheet("Base de Dados")
    header_fmt = workbook.add_format(
        {
            "bold": True,
            "font_color": "white",
            "bg_color": BRAND,
            "font_name": "Calibri",
            "border": 1,
            "align": "center",
            "valign": "vcenter",
        }
    )
    cell_fmt = workbook.add_format({"font_name": "Calibri", "border": 1, "border_color": "#E2E8F0"})
    date_fmt = workbook.add_format(
        {
            "font_name": "Calibri",
            "border": 1,
            "border_color": "#E2E8F0",
            "num_format": "dd/mm/yyyy hh:mm",
        }
    )
    num_fmt = workbook.add_format(
        {
            "font_name": "Calibri",
            "border": 1,
            "border_color": "#E2E8F0",
            "num_format": "0",
        }
    )

    # Cabeçalhos
    for c, name in enumerate(BASE_COLUMNS):
        ws.write(0, c, name, header_fmt)

    n = len(df)
    if n == 0:
        # tabela precisa de ao menos 1 linha de dados
        for c in range(len(BASE_COLUMNS)):
            ws.write(1, c, "", cell_fmt)
        last_row = 1
    else:
        for r_i, row in enumerate(df.itertuples(index=False), start=1):
            for c_i, raw in enumerate(row):
                col = BASE_COLUMNS[c_i]
                val = _excel_scalar(raw)
                if val is None or val == "":
                    ws.write_blank(r_i, c_i, None, cell_fmt)
                    continue
                if col in ("CriadoEm", "ResolvidoEm") and isinstance(val, datetime):
                    ws.write_datetime(r_i, c_i, val, date_fmt)
                elif col in ("Avaliacao", "TempoRetornoSegundos"):
                    try:
                        ws.write_number(r_i, c_i, float(val), num_fmt)
                    except (TypeError, ValueError):
                        ws.write(r_i, c_i, str(val), cell_fmt)
                elif isinstance(val, (int, float)) and not isinstance(val, bool):
                    ws.write_number(r_i, c_i, float(val), num_fmt)
                else:
                    ws.write(r_i, c_i, str(val), cell_fmt)
        last_row = n

    # Tabela oficial Excel
    cols = [{"header": h} for h in BASE_COLUMNS]
    ws.add_table(
        0,
        0,
        last_row,
        len(BASE_COLUMNS) - 1,
        {
            "name": "tblBaseTickets",
            "style": "TableStyleMedium2",
            "columns": cols,
        },
    )

    ws.freeze_panes(1, 0)
    _autofit(ws, df if n else pd.DataFrame(columns=BASE_COLUMNS))

    # Formatação condicional: Reincidente = Sim
    reinc_col = BASE_COLUMNS.index("Reincidente")
    ws.conditional_format(
        1,
        reinc_col,
        last_row,
        reinc_col,
        {
            "type": "text",
            "criteria": "containing",
            "value": "Sim",
            "format": workbook.add_format({"bg_color": WARN_BG, "font_color": "#991B1B"}),
        },
    )

    # Escala de cores no tempo de retorno (segundos)
    tempo_col = BASE_COLUMNS.index("TempoRetornoSegundos")
    ws.conditional_format(
        1,
        tempo_col,
        last_row,
        tempo_col,
        {
            "type": "3_color_scale",
            "min_color": "#ECFDF5",
            "mid_color": "#FDE68A",
            "max_color": "#FCA5A5",
        },
    )

    # Oculta coluna técnica de segundos (mantém CF / análises)
    ws.set_column(tempo_col, tempo_col, 12, None, {"hidden": True})


def gerar_excel_evolucao(user, meses: int | str | None = MESES_JANELA) -> BytesIO | None:
    if not tem_acesso_interno(user):
        return None

    janela = _parse_meses(meses)
    qs = _qs_base(user, meses=janela)
    df = _dataframe_tickets(qs)
    kpis = _kpis_from_df(df)
    gerado_em = timezone.localtime()
    usuario_nome = _nome_user(user)

    if df.empty:
        periodo_label = "Sem dados no período"
    else:
        anomes = df["ANOMES"].fillna("").astype(str)
        ordenado = (
            df.loc[anomes != "", ["ANOMES", "MesLabel"]]
            .drop_duplicates()
            .sort_values("ANOMES")
        )
        if ordenado.empty:
            periodo_label = "—"
        else:
            periodo_label = f"{ordenado.iloc[0]['MesLabel']} a {ordenado.iloc[-1]['MesLabel']}"

    buf = BytesIO()
    workbook = xlsxwriter.Workbook(buf, {"in_memory": True, "strings_to_urls": False})
    try:
        _write_dashboard(
            workbook,
            df=df,
            kpis=kpis,
            periodo_label=periodo_label,
            usuario_nome=usuario_nome,
            gerado_em=gerado_em,
            janela=janela,
        )
        _write_base(workbook, df)
    finally:
        workbook.close()

    buf.seek(0)
    return buf


# Alias legado (testes / imports antigos)
def gerar_workbook_evolucao(user, meses: int | str | None = MESES_JANELA):
    """Compat: retorna BytesIO do xlsx (não mais openpyxl.Workbook)."""
    return gerar_excel_evolucao(user, meses=meses)


def resposta_excel_evolucao(user, meses: int | str | None = MESES_JANELA) -> HttpResponse | None:
    try:
        buf = gerar_excel_evolucao(user, meses=meses)
    except Exception:
        logger.exception("Falha ao gerar Excel de evolução")
        raise
    if buf is None:
        return None
    stamp = timezone.localtime().strftime("%Y%m%d_%H%M")
    janela = _parse_meses(meses)
    nome = f"evolucao_dashboard_{janela}m_{stamp}.xlsx"
    response = HttpResponse(
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{nome}"'
    return response
