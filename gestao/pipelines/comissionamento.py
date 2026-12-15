from __future__ import annotations

import io
import re
import tempfile
import unicodedata
from datetime import date, datetime
from pathlib import Path

import pandas as pd
from django.core.files.base import ContentFile

from ..models import Destinatario, LoteImportacao, RelatorioComissionamento
from ..parceiros import indice_parceiros, normalizar_razao, resolver_parceiro_id
from tickets.models import Parceiro


# Prefixo curto ("ALFA", "FENIX") não pode roubar razão longa ("ALFA E OMEGA…").
_MIN_CHARS_PREFIXO = 10
_MIN_TOKENS_PREFIXO = 2


def _chave_aceita_prefixo(chave: str) -> bool:
    """Só permite match por prefixo se a chave tiver peso suficiente."""
    if not chave:
        return False
    return len(chave) >= _MIN_CHARS_PREFIXO or len(chave.split()) >= _MIN_TOKENS_PREFIXO


def _score_match_chave(razao_norm: str, chave: str) -> int:
    """Pontua match: exato >> prefixo substantivo. 0 = sem match."""
    if not razao_norm or not chave:
        return 0
    if razao_norm == chave:
        return 10_000 + len(chave)
    # Cadastro é prefixo da razão da planilha (ex.: BARUCH TELECOM… → … LTDA já normalizado).
    if _chave_aceita_prefixo(chave) and razao_norm.startswith(chave + " "):
        return 1_000 + len(chave)
    return 0


def _razao_casa_com_chaves(razao_norm: str, chaves_norm: set[str]) -> bool:
    """Casa razão da planilha com chaves do PDV (igualdade ou prefixo substantivo)."""
    return any(_score_match_chave(razao_norm, c) > 0 for c in chaves_norm)


def _melhor_pid_por_chaves(
    razao_norm: str, chaves_por_pid: dict[int, set[str]]
) -> int | None:
    """Entre vários PDVs, vence a chave mais específica (mais longa / exata)."""
    melhor_pid = None
    melhor_score = 0
    for pid, chaves in chaves_por_pid.items():
        for chave in chaves:
            score = _score_match_chave(razao_norm, chave)
            if score > melhor_score:
                melhor_score = score
                melhor_pid = pid
    return melhor_pid


def _norm_texto(v) -> str:
    txt = str(v or "").strip().upper()
    txt = unicodedata.normalize("NFKD", txt)
    return "".join(c for c in txt if not unicodedata.combining(c))


def _sanitizar_nome(nome: str) -> str:
    return re.sub(r'[\\/*?:"<>|]', "", str(nome or "").strip()) or "PDV"


def extrair_razoes_sociais(texto: str) -> list[str]:
    partes = re.split(r"[;\n\r]+", str(texto or ""))
    return [p.strip() for p in partes if p.strip()]


def mapa_pdv_razoes() -> dict[int, dict]:
    """parceiro_id → {pdv_nome, razoes, email_especialista} a partir do cadastro do PDV (+ legado destinatários).

    Inclui razão social e o nome fantasia do PDV como chaves de casamento com a planilha.
    """
    mapa: dict[int, dict] = {}
    for parceiro in Parceiro.objects.filter(ativo=True).select_related("especialista"):
        email_esp = ""
        nome_esp = ""
        if parceiro.especialista:
            if parceiro.especialista.email:
                email_esp = parceiro.especialista.email.strip()
            nome_esp = (parceiro.especialista.get_full_name() or parceiro.especialista.username).strip()
        razoes: list[str] = []
        if (parceiro.razao_social or "").strip():
            razoes.append(parceiro.razao_social.strip())
        if (parceiro.nome or "").strip():
            razoes.append(parceiro.nome.strip())
        if not razoes:
            continue
        mapa[parceiro.id] = {
            "pdv_nome": parceiro.nome,
            "razoes": razoes,
            "email_especialista": email_esp,
            "especialista_nome": nome_esp,
        }
    qs = (
        Destinatario.objects.filter(
            ativo=True, owner__isnull=True, envio_comissionamento=True
        )
        .exclude(razoes_sociais_comissionamento="")
        .select_related("parceiro__especialista")
    )
    for dest in qs:
        extras = extrair_razoes_sociais(dest.razoes_sociais_comissionamento)
        if not extras:
            continue
        email_esp = ""
        nome_esp = ""
        if dest.parceiro and dest.parceiro.especialista:
            if dest.parceiro.especialista.email:
                email_esp = dest.parceiro.especialista.email.strip()
            nome_esp = (dest.parceiro.especialista.get_full_name() or dest.parceiro.especialista.username).strip()
        info = mapa.setdefault(
            dest.parceiro_id,
            {
                "pdv_nome": dest.parceiro.nome,
                "razoes": [],
                "email_especialista": email_esp,
                "especialista_nome": nome_esp,
            },
        )
        if not info.get("email_especialista") and email_esp:
            info["email_especialista"] = email_esp
        if not info.get("especialista_nome") and nome_esp:
            info["especialista_nome"] = nome_esp
        for razao in extras:
            if razao not in info["razoes"]:
                info["razoes"].append(razao)
    for info in mapa.values():
        info["razoes"] = sorted(info["razoes"])
    return {pid: info for pid, info in mapa.items() if info["razoes"]}


def _resolver_aba(nome_alvo: str, abas) -> str | None:
    alvo = _norm_texto(nome_alvo)
    for aba in abas:
        if _norm_texto(aba) == alvo:
            return aba
    return None


def _resolver_coluna_razao(df: pd.DataFrame):
    for col in df.columns:
        col_norm = _norm_texto(col).replace("_", " ")
        if col_norm == "RAZAO SOCIAL":
            return col
    return None


def _carregar_aba(xls: pd.ExcelFile, sheet_name: str, candidatos: list[str], max_linhas: int = 20):
    """Lê a aba uma vez e promove a linha de cabeçalho (evita 2x read_excel)."""
    df_bruto = pd.read_excel(xls, sheet_name=sheet_name, header=None)
    alvos = {_norm_texto(c).replace("_", " ") for c in candidatos}
    linha_header = None
    for i in range(min(max_linhas, len(df_bruto))):
        valores_norm = {_norm_texto(v).replace("_", " ") for v in df_bruto.iloc[i].tolist()}
        if any(a in valores_norm for a in alvos):
            linha_header = i
            break
    if linha_header is None:
        # Sem cabeçalho reconhecido: usa primeira linha como header.
        linha_header = 0
    header = [str(c).strip() if c is not None and not (isinstance(c, float) and pd.isna(c)) else "" for c in df_bruto.iloc[linha_header].tolist()]
    df = df_bruto.iloc[linha_header + 1 :].copy()
    df.columns = header
    df = df.loc[:, [str(c).strip() != "" and not str(c).startswith("Unnamed") for c in df.columns]]
    df.reset_index(drop=True, inplace=True)
    del df_bruto
    return df


def _find_col(df: pd.DataFrame, aliases: list[str]):
    mapa = {_norm_texto(c).replace("_", " "): c for c in df.columns}
    for a in aliases:
        col = mapa.get(_norm_texto(a).replace("_", " "))
        if col:
            return col
    return None


def _to_float(valor) -> float:
    if valor is None or (isinstance(valor, float) and pd.isna(valor)):
        return 0.0
    if isinstance(valor, (int, float)):
        return float(valor)
    txt = str(valor).strip()
    if not txt:
        return 0.0
    txt = txt.replace("R$", "").replace(".", "").replace(",", ".")
    try:
        return float(txt)
    except Exception:
        return 0.0


def _fmt_moeda(v: float) -> str:
    return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _classificar_coluna(nome_coluna: str) -> str:
    norm = _norm_texto(str(nome_coluna)).replace("_", " ")
    if any(k in norm for k in ["VALOR", "COMISSAO", "TOTAL", "PRECO", "RECEITA", "FATURAMENTO", "VALOR UNITARIO"]):
        return "moeda"
    if any(k in norm for k in ["DATA", "DT ", "EMISSAO", "ATIVACAO", "TRANSICAO", "CANCELAMENTO", "CRIADO"]):
        return "data"
    if any(k in norm for k in ["CNPJ", "CPF", "HANA", "FORNECEDOR", "DOCUMENTO", "ITEM", "CENTRO", "CONTRATO", "MATRICULA", "ORDEM", "PEDIDO", "CEP", "TELEFONE"]):
        return "codigo"
    return "texto"


def gerar_planilha_comissionamento_formatada(pedido_df: pd.DataFrame, linha_df: pd.DataFrame) -> bytes:
    """Gera workbook XLSX com apresentação executiva: cabeçalhos navy, bordas, zebra striping e formatação de células."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws_pedido = wb.active
    ws_pedido.title = "PEDIDO"
    ws_linha = wb.create_sheet(title="LINHA_A_LINHA")

    fill_header = PatternFill(start_color="1A365D", end_color="1A365D", fill_type="solid")
    font_header = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    fill_zebra = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
    font_data = Font(name="Calibri", size=10, color="1E293B")

    borda_fina = Border(
        left=Side(style="thin", color="E2E8F0"),
        right=Side(style="thin", color="E2E8F0"),
        top=Side(style="thin", color="E2E8F0"),
        bottom=Side(style="thin", color="E2E8F0"),
    )

    def _formatar_aba(ws, df: pd.DataFrame):
        ws.views.sheetView[0].showGridLines = True
        ws.freeze_panes = "A2"

        if df is None or df.empty:
            ws.append(["Nenhum registro para este PDV."])
            return

        cols = list(df.columns)
        ws.append(cols)
        ws.row_dimensions[1].height = 28
        tipos_col = [_classificar_coluna(c) for c in cols]

        for col_idx in range(1, len(cols) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.fill = fill_header
            cell.font = font_header
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = borda_fina

        max_larguras = {i: len(str(c)) for i, c in enumerate(cols, start=1)}

        for row_idx, (_, row_data) in enumerate(df.iterrows(), start=2):
            ws.row_dimensions[row_idx].height = 20
            is_zebra = (row_idx % 2 == 1)

            for col_idx, (_, val) in enumerate(zip(cols, row_data), start=1):
                tipo = tipos_col[col_idx - 1]
                cell = ws.cell(row=row_idx, column=col_idx)
                cell.font = font_data
                cell.border = borda_fina
                if is_zebra:
                    cell.fill = fill_zebra

                if pd.isna(val) or val is None:
                    cell.value = ""
                    continue

                tam_str = 10
                if tipo == "moeda":
                    num_val = _to_float(val)
                    cell.value = num_val
                    cell.number_format = "R$ #,##0.00"
                    cell.alignment = Alignment(horizontal="right", vertical="center")
                    tam_str = len(f"R$ {num_val:,.2f}")
                elif tipo == "data":
                    if isinstance(val, (datetime, pd.Timestamp)):
                        cell.value = val.to_pydatetime().replace(tzinfo=None) if hasattr(val, "to_pydatetime") else val
                        cell.number_format = "DD/MM/YYYY"
                    elif isinstance(val, date):
                        cell.value = val
                        cell.number_format = "DD/MM/YYYY"
                    else:
                        cell.value = str(val).strip()
                    cell.alignment = Alignment(horizontal="center", vertical="center")
                    tam_str = 12
                elif tipo == "codigo":
                    val_str = str(val).strip()
                    if val_str.endswith(".0"):
                        val_str = val_str[:-2]
                    cell.value = val_str
                    cell.number_format = "@"
                    cell.alignment = Alignment(horizontal="center", vertical="center")
                    tam_str = len(val_str)
                else:
                    if isinstance(val, (int, float)) and not isinstance(val, bool):
                        cell.value = val
                        cell.alignment = Alignment(horizontal="right", vertical="center")
                        tam_str = len(str(val))
                    else:
                        val_str = str(val).strip()
                        cell.value = val_str
                        cell.alignment = Alignment(horizontal="left", vertical="center")
                        tam_str = len(val_str)

                if tam_str > max_larguras.get(col_idx, 0):
                    max_larguras[col_idx] = tam_str

        for col_idx in range(1, len(cols) + 1):
            col_letter = get_column_letter(col_idx)
            largura = max(13, min(max_larguras.get(col_idx, 10) + 4, 50))
            ws.column_dimensions[col_letter].width = largura

    _formatar_aba(ws_pedido, pedido_df)
    _formatar_aba(ws_linha, linha_df)

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


_EMAIL_NF = "recebimentonfes@niointernet.com.br"
_EMAIL_COPIA_GESTAO = "PP-GestaodosParceiros@niointernet.com.br"
_EMAIL_COPIA_PADRAO = "rogerio.pacheco@niointernet.com.br"
_RE_BLOCO_NF = re.compile(
    r"\n*(?:\*EMISSÃO DE NOTA FISCAL\*|EMISSÃO DE NOTA FISCAL|"
    r"Orienta[cç][aã][oõ] para envio do email:?).*\Z",
    flags=re.IGNORECASE | re.DOTALL,
)


def titulo_email_nf(razao: str, ciclo: str) -> str:
    """Título do e-mail da NF: razão social em maiúsculas, sem acento nem caractere especial, mais o ciclo."""
    bruto = unicodedata.normalize("NFKD", str(razao or ""))
    sem_acento = "".join(c for c in bruto if not unicodedata.combining(c))
    empresa = re.sub(r"[^A-Za-z0-9 ]+", " ", sem_acento).upper()
    empresa = re.sub(r"\s+", " ", empresa).strip()

    ciclo_bruto = unicodedata.normalize("NFKD", str(ciclo or ""))
    ciclo_limpo = "".join(c for c in ciclo_bruto if not unicodedata.combining(c))
    ciclo_limpo = re.sub(r"[^A-Za-z0-9]+", "", ciclo_limpo).upper()
    if ciclo_limpo == "-":
        ciclo_limpo = ""

    if empresa and ciclo_limpo:
        return f"{empresa} {ciclo_limpo}"
    if empresa:
        return f"{empresa} [CICLO]"
    if ciclo_limpo:
        return f"[RAZAO SOCIAL] {ciclo_limpo}"
    return "[RAZAO SOCIAL] [CICLO]"


def bloco_orientacao_nf(razao: str, ciclo: str, email_copia: str = "") -> str:
    """Texto que segue a planilha no WhatsApp e no e-mail do especialista."""
    email_dest = (email_copia or "").strip() or _EMAIL_COPIA_PADRAO
    titulo = titulo_email_nf(razao, ciclo)
    return (
        "*EMISSÃO DE NOTA FISCAL*\n"
        "Novo tomador de serviço em Alagoas\n"
        "\n"
        "Em 1/11/2026, a Nio unificou o tomador de serviço das notas fiscais em Alagoas. "
        "Use os dados abaixo em todas as notas, independentemente da sua lotação.\n"
        "\n"
        "*O que preencher na nota fiscal*\n"
        "UF: AL\n"
        "RAZÃO SOCIAL: CLIENT CO SERVICOS DE REDE NORDESTE S.A.\n"
        "CNPJ: 53.420.564/0001-40\n"
        "I.E.: 24167872-2\n"
        "I.M.: 0901708120\n"
        "LOGRADOURO: AV ALVARO OTACILIO, 3731 ANDAR TERREO PAVMTO1\n"
        "BAIRRO: JATIUCA\n"
        "MUNICÍPIO: MACEIÓ\n"
        "CEP: 57.036-850\n"
        "CENTRO LOGÍSTICO: 0140\n"
        "\n"
        "*Campo Observação*\n"
        "Não houve outras mudanças no processo de emissão.\n"
        "Preencha o campo Observação exatamente neste padrão:\n"
        "PEDIDO DE COMPRA: 4500XXXXXXX ITEM: 10\n"
        "\n"
        "Troque 4500XXXXXXX pelo número do pedido e 10 pelo item da planilha. "
        "Se o pedido tiver mais de um item, use uma linha para cada item.\n"
        "\n"
        "Regras deste campo:\n"
        "- Respeite a ordem e o padrão acima\n"
        "- Escreva em CAIXA ALTA\n"
        "- Utilize dois pontos (:)\n"
        "- Não utilize traços nem pontos\n"
        "- Utilize uma linha para cada item do pedido\n"
        "\n"
        "*Como enviar o e-mail*\n"
        "- Anexe a nota fiscal em PDF\n"
        f"- Para: {_EMAIL_NF}\n"
        f"- Com cópia para: {email_dest} e {_EMAIL_COPIA_GESTAO}\n"
        "- Título: razão social em MAIÚSCULAS, sem acento e sem caractere especial, seguida do ciclo\n"
        f"- Título deste envio: *{titulo}*\n"
        "- Exemplo do padrão: XPTO 1QNOV26\n"
        "- Deixe o corpo do e-mail vazio. Não escreva saudação, explicação, imagem ou logo. Não haverá leitura humana.\n"
        "- Envie um pedido por nota fiscal e uma nota fiscal por e-mail."
    )


def sem_bloco_orientacao_nf(mensagem: str) -> str:
    return _RE_BLOCO_NF.sub("", mensagem or "").strip()


def montar_mensagem_dfs(
    pedido_df: pd.DataFrame,
    linha_df: pd.DataFrame,
    pdv_nome: str,
    limite_pedidos: int = 15,
    email_copia: str = "",
) -> tuple[str, float, float]:
    """Monta mensagem WhatsApp a partir dos DataFrames (sem reler XLSX)."""
    if pedido_df is None:
        pedido_df = pd.DataFrame()
    if linha_df is None:
        linha_df = pd.DataFrame()

    c_pedido = _find_col(pedido_df, ["DOCUMENTO DE COMPRAS", "DOCUMENTO"])
    c_item = _find_col(pedido_df, ["ITEM"])
    c_valor = _find_col(pedido_df, ["VALOR"])
    c_hana = _find_col(pedido_df, ["FORNECEDOR"])
    c_razao = _find_col(pedido_df, ["RAZÃO SOCIAL", "RAZAO SOCIAL", "RAZAO_SOCIAL"])
    c_cnpj = _find_col(pedido_df, ["CNPJ"])
    c_canal = _find_col(pedido_df, ["CANAL"])
    c_centro = _find_col(pedido_df, ["CENTRO"])
    c_ciclo = _find_col(pedido_df, ["CICLO"])
    c_sub_evento = _find_col(linha_df, ["SUB_EVENTO", "SUB EVENTO"])
    c_comissao = _find_col(linha_df, ["COMISSAO", "COMISSÃO"])

    msg = [f"📁 *Comissionamento por PDV*", f"PDV: *{pdv_nome}*"]
    total_valor_pedido = 0.0

    if c_pedido and c_item and c_valor and not pedido_df.empty:
        limite = min(len(pedido_df), max(1, int(limite_pedidos)))
        for i in range(limite):
            row = pedido_df.iloc[i]
            valor = _to_float(row.get(c_valor))
            total_valor_pedido += valor
            msg.extend(
                [
                    "",
                    f"Pedido: {row.get(c_pedido, '-')}",
                    f"ITEM: {row.get(c_item, '-')}",
                    f"VALOR: {_fmt_moeda(valor)}",
                    f"CÓDIGO HANA: {row.get(c_hana, '-') if c_hana else '-'}",
                    f"RAZÃO SOCIAL: {row.get(c_razao, '-') if c_razao else '-'}",
                    f"CNPJ: {row.get(c_cnpj, '-') if c_cnpj else '-'}",
                    f"CANAL: {row.get(c_canal, '-') if c_canal else '-'}",
                    f"CENTRO: {row.get(c_centro, '-') if c_centro else '-'}",
                    f"REFERÊNCIA: COMISSAO {row.get(c_ciclo, '-') if c_ciclo else '-'}",
                ]
            )
        if len(pedido_df) > limite:
            msg.append(f"\n... e mais {len(pedido_df) - limite} pedido(s) no anexo.")
    else:
        msg.append("\nNão foi possível montar bloco PEDIDO completo (colunas ausentes).")

    total_comissao = 0.0
    if c_sub_evento and c_comissao and not linha_df.empty:
        linha_tmp = linha_df[[c_sub_evento, c_comissao]].copy()
        linha_tmp[c_comissao] = linha_tmp[c_comissao].apply(_to_float)
        resumo = linha_tmp.groupby(c_sub_evento, dropna=False)[c_comissao].sum().sort_values(ascending=False)
        total_comissao = float(resumo.sum())
        msg.append("\nResumo LINHA_A_LINHA por SUB_EVENTO:")
        for sub_evento, soma in resumo.items():
            msg.append(f"- {sub_evento}: {_fmt_moeda(float(soma))}")
        msg.append(f"\nTOTAL LINHA_A_LINHA: {_fmt_moeda(total_comissao)}")
        msg.append(f"TOTAL PEDIDO: {_fmt_moeda(total_valor_pedido)}")
        diferenca = total_valor_pedido - total_comissao
        status = "OK" if abs(diferenca) < 0.01 else f"Diferença de {_fmt_moeda(diferenca)}"
        msg.append(f"Conferência total: {status}")
        del linha_tmp, resumo
    else:
        msg.append("\nNão foi possível montar resumo de SUB_EVENTO/COMISSAO (colunas ausentes).")

    empresa_assunto = ""
    ciclo_assunto = ""
    if not pedido_df.empty:
        if c_razao:
            s_razao = pedido_df[c_razao].dropna()
            if not s_razao.empty:
                empresa_assunto = str(s_razao.iloc[0]).strip()
        if c_ciclo:
            s_ciclo = pedido_df[c_ciclo].dropna()
            if not s_ciclo.empty:
                raw_c = str(s_ciclo.iloc[0]).strip()
                ciclo_assunto = re.sub(r"^COMISS[ÃA]O\s*", "", raw_c, flags=re.IGNORECASE).strip()

    empresa_final = empresa_assunto or pdv_nome
    msg.append("")
    msg.append(bloco_orientacao_nf(empresa_final, ciclo_assunto, email_copia))

    return "\n".join(msg), total_valor_pedido, total_comissao


def montar_mensagem(
    caminho_anexo: Path | str | None = None,
    pdv_nome: str = "",
    limite_pedidos: int = 15,
    email_copia: str = "",
    *,
    pedido_df: pd.DataFrame | None = None,
    linha_df: pd.DataFrame | None = None,
) -> tuple[str, float, float]:
    """Compat: lê arquivo se DataFrames não forem passados."""
    if pedido_df is not None and linha_df is not None:
        return montar_mensagem_dfs(
            pedido_df, linha_df, pdv_nome, limite_pedidos, email_copia
        )
    if caminho_anexo is None:
        return (
            f"📁 *Comissionamento por PDV*\nPDV: *{pdv_nome}*\n\n"
            "Não foi possível montar resumo detalhado: sem arquivo/DataFrame.",
            0.0,
            0.0,
        )
    path = Path(caminho_anexo)
    engine = "pyxlsb" if path.suffix.lower() == ".xlsb" else None
    try:
        pedido_lido = pd.read_excel(path, sheet_name="PEDIDO", engine=engine)
        linha_lida = pd.read_excel(path, sheet_name="LINHA_A_LINHA", engine=engine)
    except Exception as exc:
        return (
            f"📁 *Comissionamento por PDV*\nPDV: *{pdv_nome}*\n\n"
            f"Não foi possível montar resumo detalhado: {exc}",
            0.0,
            0.0,
        )
    return montar_mensagem_dfs(
        pedido_lido, linha_lida, pdv_nome, limite_pedidos, email_copia
    )


def _salvar_bytes_temporario(arquivo, nome: str) -> Path:
    conteudo = arquivo.read() if hasattr(arquivo, "read") else Path(arquivo).read_bytes()
    if hasattr(arquivo, "seek"):
        arquivo.seek(0)
    sufixo = Path(nome).suffix.lower() or ".xlsx"
    tmp = tempfile.NamedTemporaryFile(suffix=sufixo, delete=False)
    tmp.write(conteudo)
    tmp.close()
    return Path(tmp.name)


def _atualizar_progresso_lote(lote: LoteImportacao, *, progresso: int, etapa: str, **extra):
    resumo = dict(lote.resumo or {})
    resumo["status"] = "processando"
    resumo["progresso"] = max(0, min(99, int(progresso)))
    resumo["etapa"] = (etapa or "")[:160]
    resumo.update(extra)
    lote.resumo = resumo
    lote.ok = False
    lote.save(update_fields=["resumo", "ok"])


def processar_comissionamento(arquivo, nome: str, lote: LoteImportacao) -> dict:
    """Separa ciclo (PEDIDO + LINHA_A_LINHA) por PDV conforme razões dos destinatários."""
    import gc

    mapa = mapa_pdv_razoes()
    if not mapa:
        raise ValueError(
            "Nenhum PDV com razão social cadastrada em Parceiros "
            "(ou em Destinatários, legado)."
        )

    caminho = _salvar_bytes_temporario(arquivo, nome)
    xls = None
    try:
        _atualizar_progresso_lote(lote, progresso=5, etapa="Lendo planilha…")
        engine = "pyxlsb" if caminho.suffix.lower() == ".xlsb" else None
        try:
            xls = pd.ExcelFile(caminho, engine=engine)
        except Exception as exc:
            raise ValueError(f"Não foi possível abrir o arquivo: {exc}") from exc

        aba_pedido = _resolver_aba("PEDIDO", xls.sheet_names)
        aba_linha = _resolver_aba("LINHA_A_LINHA", xls.sheet_names)
        if not aba_pedido or not aba_linha:
            raise ValueError(
                f"Abas PEDIDO e LINHA_A_LINHA obrigatórias. Encontradas: {xls.sheet_names}"
            )

        candidatos = ["RAZÃO SOCIAL", "RAZAO SOCIAL", "RAZAO_SOCIAL"]
        df_pedido = _carregar_aba(xls, aba_pedido, candidatos)
        df_linha = _carregar_aba(xls, aba_linha, candidatos)
        col_razao_pedido = _resolver_coluna_razao(df_pedido)
        col_razao_linha = _resolver_coluna_razao(df_linha)
        if not col_razao_pedido or not col_razao_linha:
            raise ValueError("Coluna 'RAZÃO SOCIAL' não encontrada em PEDIDO ou LINHA_A_LINHA.")

        # Fecha handle do arquivo antes de gerar saídas / limpeza (Windows)
        xls.close()
        xls = None
        try:
            caminho.unlink(missing_ok=True)
        except PermissionError:
            pass

        base_nome = Path(nome).stem
        gerados = 0
        sem_linhas = 0
        razoes_casadas: set[str] = set()
        chaves_por_pid: dict[int, set[str]] = {
            pid: {normalizar_razao(r) for r in info["razoes"] if normalizar_razao(r)}
            for pid, info in mapa.items()
        }
        indice = indice_parceiros()

        def _pid_para_razao(bruto: str) -> int | None:
            n = normalizar_razao(str(bruto))
            if not n:
                return None
            pid = _melhor_pid_por_chaves(n, chaves_por_pid)
            if pid is not None:
                return pid
            return resolver_parceiro_id(str(bruto), indice)

        _atualizar_progresso_lote(lote, progresso=12, etapa="Classificando razões…")
        df_pedido["_pid_comiss"] = df_pedido[col_razao_pedido].map(_pid_para_razao)
        df_linha["_pid_comiss"] = df_linha[col_razao_linha].map(_pid_para_razao)

        itens = list(mapa.items())
        total_cfg = len(itens)
        for idx, (parceiro_id, info) in enumerate(itens, start=1):
            pdv_nome = info["pdv_nome"]
            mask_p = df_pedido["_pid_comiss"] == parceiro_id
            mask_l = df_linha["_pid_comiss"] == parceiro_id
            pedido_pdv = df_pedido.loc[mask_p].drop(columns=["_pid_comiss"])
            linha_pdv = df_linha.loc[mask_l].drop(columns=["_pid_comiss"])
            if pedido_pdv.empty and linha_pdv.empty:
                sem_linhas += 1
                continue

            for serie in (pedido_pdv[col_razao_pedido], linha_pdv[col_razao_linha]):
                for bruto in serie.dropna().astype(str).unique().tolist():
                    n = normalizar_razao(bruto)
                    if n:
                        razoes_casadas.add(n)

            mensagem, total_pedido, total_comissao = montar_mensagem(
                pdv_nome=pdv_nome,
                email_copia=info.get("email_especialista", ""),
                pedido_df=pedido_pdv,
                linha_df=linha_pdv,
            )
            conteudo_xlsx = gerar_planilha_comissionamento_formatada(pedido_pdv, linha_pdv)
            nome_saida = f"{base_nome}_{_sanitizar_nome(pdv_nome)}.xlsx"

            rel = RelatorioComissionamento(
                lote=lote,
                parceiro_id=parceiro_id,
                pdv_nome=pdv_nome,
                qtd_pedido=int(len(pedido_pdv)),
                qtd_linha=int(len(linha_pdv)),
                total_pedido=total_pedido,
                total_comissao=total_comissao,
                mensagem=mensagem,
                detalhes={"razoes": info["razoes"]},
            )
            rel.arquivo.save(nome_saida, ContentFile(conteudo_xlsx), save=True)
            gerados += 1

            del pedido_pdv, linha_pdv, conteudo_xlsx, mensagem, rel
            if idx % 5 == 0 or idx == total_cfg:
                pct = 12 + int(80 * idx / max(1, total_cfg))
                _atualizar_progresso_lote(
                    lote,
                    progresso=pct,
                    etapa=f"PDVs {gerados}/{total_cfg}",
                    pdvs=gerados,
                )
                gc.collect()

        razoes_arquivo: set[str] = set()
        for bruto in df_pedido[col_razao_pedido].dropna().astype(str).unique():
            n = normalizar_razao(bruto)
            if n:
                razoes_arquivo.add(n)
        for bruto in df_linha[col_razao_linha].dropna().astype(str).unique():
            n = normalizar_razao(bruto)
            if n:
                razoes_arquivo.add(n)
        sem_cadastro = sorted(razoes_arquivo - razoes_casadas)

        del df_pedido, df_linha
        gc.collect()

        return {
            "pdvs": gerados,
            "sem_linhas": sem_linhas,
            "pdvs_configurados": len(mapa),
            "arquivo": nome,
            "razoes_sem_cadastro_n": len(sem_cadastro),
            "razoes_sem_cadastro": sem_cadastro[:30],
        }
    finally:
        if xls is not None:
            try:
                xls.close()
            except Exception:
                pass
        try:
            caminho.unlink(missing_ok=True)
        except PermissionError:
            pass
