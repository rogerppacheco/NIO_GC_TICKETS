from __future__ import annotations

import re
from datetime import date, datetime
from io import BytesIO

import pandas as pd
from django.utils import timezone

from .excel import _bytes_planilha, _parece_html, ler_planilha
from .models import CadastroTerceiro
from .parceiros import indice_parceiros, resolver_parceiro_id
from .sysmap_sanitize import sanitizar_planilha_sysmap

CARGO_VENDEDOR_CTPS = "VENDEDOR"
CARGO_VENDEDOR_EXTERNO = "VENDEDOR EXTERNO"
CARGO_PARCEIRO_COMERCIAL_EXTERNO = "PARCEIRO COMERCIAL EXTERNO"
CARGO_CONSULTOR = "CONSULTOR"
CARGO_OPERADOR_BACKOFFICE_INDICADOR = "OPERADOR BACK-OFFICE INDICADOR"
CARGO_OPERADOR_VENDA_INTERNA = "OPERADOR VENDA INTERNA"
CARGOS_VENDEDOR_CAPILARIDADE = frozenset(
    {
        CARGO_VENDEDOR_CTPS,
        CARGO_VENDEDOR_EXTERNO,
        CARGO_PARCEIRO_COMERCIAL_EXTERNO,
        CARGO_CONSULTOR,
    }
)
CARGOS_AUDITORIA_DEDICADOS = frozenset(
    {CARGO_OPERADOR_BACKOFFICE_INDICADOR, CARGO_OPERADOR_VENDA_INTERNA}
)

COLUNAS_ALVO = {
    "razao_social": r"raz.*social",
    "nome_terceiro": r"^terceiro$",
    "cpf": r"^cpf$",
    "email": r"^email$",
    "chave_acesso": r"chave\s*de\s*acesso",
    "vinculo": r"v.*nculo",
    "cargo_funcao": r"cargo.*fun",
    "situacao_empresa": r"(?:situa.*terceiro.*empresa|^status$)",
    "situacao_funcional": r"situa.*funcional",
    "situacao_contrato": r"situa.*terceiro.*contrato",
    "data_alocacao": r"data\s*aloca",
    "data_desalocacao": r"data\s*desaloca",
    "data_inativacao": r"data\s*inativa",
}

# CPF pode ser removido/esvaziado para passar em DLP corporativo.
COLUNAS_OPCIONAIS = frozenset({"cpf"})


def normalizar_chave_tt(valor) -> str | None:
    if valor is None or (isinstance(valor, float) and pd.isna(valor)):
        return None
    texto = str(valor).strip().upper()
    if texto.endswith(".0"):
        texto = texto[:-2]
    return texto or None


def normalizar_cargo_ctps(cargo) -> str:
    return re.sub(r"\s+", " ", str(cargo or "").strip().upper())


def cargo_eh_supervisor(cargo) -> bool:
    cargo_norm = normalizar_cargo_ctps(cargo)
    return cargo_norm == "SUPERVISOR" or cargo_norm.startswith("SUPERVISOR ")


def cargo_elegivel_capilaridade(cargo) -> bool:
    """Volume de capilaridade: VENDEDOR (+ variações), EXTERNO, PARCEIRO COMERCIAL EXTERNO e CONSULTOR."""
    cargo_norm = normalizar_cargo_ctps(cargo)
    if cargo_norm in CARGOS_VENDEDOR_CAPILARIDADE:
        return True
    # Variações futuras ainda prefixadas com VENDEDOR (ex. VENDEDOR EXTERNO REGIONAL).
    return cargo_norm.startswith(f"{CARGO_VENDEDOR_CTPS} ")


def _funcional_elegivel(situacao_funcional) -> bool:
    funcional = str(situacao_funcional or "").strip().lower()
    return funcional in {"ativo", "recontratação", "recontratacao"}


def _situacao_desativada(valor) -> bool:
    return str(valor or "").strip().lower() == "desativado"


def terceiro_elegivel_capilaridade(situacao_empresa, situacao_funcional, situacao_contrato) -> bool:
    empresa = str(situacao_empresa or "").strip().lower()
    if _situacao_desativada(empresa):
        return False
    contrato = str(situacao_contrato or "").strip().lower()
    return empresa == "ativo" and _funcional_elegivel(situacao_funcional) and contrato == "alocado"


def terceiro_ativo_para_auditoria(terceiro: CadastroTerceiro | None) -> bool:
    if terceiro is None:
        return False
    return terceiro_elegivel_capilaridade(
        terceiro.situacao_empresa,
        terceiro.situacao_funcional,
        terceiro.situacao_contrato,
    )


def classificar_cargo_auditoria(cargo_norm: str) -> str | None:
    if not cargo_norm or cargo_elegivel_capilaridade(cargo_norm) or cargo_eh_supervisor(cargo_norm):
        return None
    if cargo_norm == CARGO_OPERADOR_BACKOFFICE_INDICADOR:
        return "operador_backoffice_indicador"
    if cargo_norm == CARGO_OPERADOR_VENDA_INTERNA:
        return "operador_venda_interna"
    return "nao_vendedor"


_CAMPOS_TERCEIRO_CAP = (
    "id",
    "chave_acesso",
    "nome_terceiro",
    "cargo_funcao",
    "situacao_empresa",
    "situacao_funcional",
    "situacao_contrato",
    "razao_social",
    "parceiro_id",
    "ativo",
)


def _qs_terceiros_capilaridade():
    return CadastroTerceiro.objects.only(*_CAMPOS_TERCEIRO_CAP)


def mapa_terceiros_por_chave() -> dict[str, CadastroTerceiro]:
    """Uma passagem leve no cadastro Sysmap → TT normalizada."""
    mapa: dict[str, CadastroTerceiro] = {}
    for registro in _qs_terceiros_capilaridade().iterator(chunk_size=2000):
        chave = normalizar_chave_tt(registro.chave_acesso)
        if chave and chave not in mapa:
            mapa[chave] = registro
    return mapa


def carregar_indices_terceiros(
    indice: list[tuple[int, str, str, str]] | None = None,
) -> tuple[dict[str, CadastroTerceiro], dict[int, list[CadastroTerceiro]]]:
    """
    Carrega o cadastro Sysmap uma única vez (mapa TT + agrupamento por PDV).

    Preferir este helper em loops de capilaridade/importação; evita N full-scans.
    """
    if indice is None:
        indice = indice_parceiros()
    mapa: dict[str, CadastroTerceiro] = {}
    grupos: dict[int, list[CadastroTerceiro]] = {}
    vistos: dict[int, set[int]] = {}

    for registro in _qs_terceiros_capilaridade().iterator(chunk_size=2000):
        chave = normalizar_chave_tt(registro.chave_acesso)
        if chave and chave not in mapa:
            mapa[chave] = registro

        pid = registro.parceiro_id
        if pid is None:
            pid = resolver_parceiro_id(registro.razao_social or "", indice)
        if pid is None:
            continue
        ids = vistos.setdefault(pid, set())
        if registro.id in ids:
            continue
        ids.add(registro.id)
        grupos.setdefault(pid, []).append(registro)

    return mapa, grupos


def chaves_elegiveis_capilaridade() -> set[str]:
    chaves: set[str] = set()
    for registro in _qs_terceiros_capilaridade().iterator(chunk_size=2000):
        if not terceiro_elegivel_capilaridade(
            registro.situacao_empresa,
            registro.situacao_funcional,
            registro.situacao_contrato,
        ):
            continue
        chave = normalizar_chave_tt(registro.chave_acesso)
        if chave:
            chaves.add(chave)
    return chaves


def listar_terceiros_do_parceiro(
    parceiro_id: int,
    *,
    por_parceiro: dict[int, list[CadastroTerceiro]] | None = None,
    indice: list[tuple[int, str, str, str]] | None = None,
) -> list[CadastroTerceiro]:
    if por_parceiro is not None:
        return list(por_parceiro.get(parceiro_id, []))
    if indice is None:
        indice = indice_parceiros()
    por_id = list(_qs_terceiros_capilaridade().filter(parceiro_id=parceiro_id))
    vistos = {t.id for t in por_id}
    extras = []
    for terceiro in _qs_terceiros_capilaridade().filter(parceiro__isnull=True).iterator(
        chunk_size=2000
    ):
        if terceiro.id in vistos:
            continue
        if resolver_parceiro_id(terceiro.razao_social or "", indice) == parceiro_id:
            extras.append(terceiro)
    return por_id + extras


def _flatten_columns(df: pd.DataFrame) -> pd.DataFrame:
    if isinstance(df.columns, pd.MultiIndex):
        df = df.copy()
        df.columns = [
            "__".join(str(x) for x in col if str(x) != "nan").strip("_") for col in df.columns
        ]
    return df


def _normalizar_nome_coluna(nome: str) -> str:
    texto = str(nome)
    if "__" in texto:
        texto = texto.split("__")[-1]
    texto = texto.lower()
    texto = re.sub(r"[^a-z0-9]+", " ", texto)
    return re.sub(r"\s+", " ", texto).strip()


def _mapear_colunas(df: pd.DataFrame) -> dict[str, str]:
    mapa: dict[str, str] = {}
    for col in df.columns:
        norm = _normalizar_nome_coluna(col)
        for campo, padrao in COLUNAS_ALVO.items():
            if campo in mapa:
                continue
            if re.search(padrao, norm, re.IGNORECASE):
                mapa[campo] = col
    faltando = [c for c in COLUNAS_ALVO if c not in mapa and c not in COLUNAS_OPCIONAIS]
    if faltando:
        raise ValueError("Colunas obrigatórias não encontradas: " + ", ".join(faltando))
    return mapa


def _parece_cabecalho(linha) -> bool:
    valores = [str(v).strip().lower() for v in linha.values if pd.notna(v)]
    texto = " ".join(valores)
    return "terceiro" in texto and (
        "cpf" in texto or "chave" in texto or "passaporte" in texto or "email" in texto
    )


def _promover_cabecalho(df: pd.DataFrame) -> pd.DataFrame:
    """Sysmap exporta grupo na 1ª linha e o cabeçalho real na 2ª; pandas lê o grupo como coluna."""
    if df.empty or not _parece_cabecalho(df.iloc[0]):
        return df
    usados: dict[str, int] = {}
    nomes: list[str] = []
    for i, valor in enumerate(df.iloc[0].tolist()):
        nome = _limpar_texto(valor) or f"col_{i}"
        n = usados.get(nome, 0)
        usados[nome] = n + 1
        nomes.append(nome if n == 0 else f"{nome}_{n}")
    out = df.iloc[1:].copy()
    out.columns = nomes
    return out.reset_index(drop=True)


def _extrair_data_referencia(nome_arquivo: str) -> date | None:
    match = re.search(r"(\d{4})-(\d{2})-(\d{2})", nome_arquivo or "")
    if not match:
        return None
    ano, mes, dia = map(int, match.groups())
    try:
        return date(ano, mes, dia)
    except ValueError:
        return None


def _parse_data(valor) -> date | None:
    if valor is None:
        return None
    try:
        if pd.isna(valor):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(valor, datetime):
        try:
            return valor.date()
        except (ValueError, OSError, OverflowError):
            return None
    if isinstance(valor, date):
        return valor
    texto = str(valor).strip()
    if not texto or texto.casefold() in {"nat", "nan", "n/a", "na", "none", "00/01/1900"}:
        return None
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(texto[:10], fmt).date()
        except ValueError:
            continue
    parsed = pd.to_datetime(texto, dayfirst=True, errors="coerce")
    if pd.isna(parsed):
        return None
    return parsed.date()


def _limpar_texto(valor) -> str:
    if valor is None or (isinstance(valor, float) and pd.isna(valor)):
        return ""
    return str(valor).strip()


def _datas_linha(linha: pd.Series, mapa: dict[str, str]) -> tuple[date | None, date | None, date | None]:
    return (
        _parse_data(linha.get(mapa["data_inativacao"])),
        _parse_data(linha.get(mapa["data_desalocacao"])),
        _parse_data(linha.get(mapa["data_alocacao"])),
    )


def _alocacao_vigente(linha: pd.Series, mapa: dict[str, str]) -> bool:
    """Alocação aberta: tem data de alocação e não foi desalocada/inativada nesta linha."""
    inativ, desaloc, aloc = _datas_linha(linha, mapa)
    return bool(aloc) and not desaloc and not inativ


def _score_linha(linha: pd.Series, mapa: dict[str, str]) -> tuple:
    """Desempate para linhas encerradas (inativação > desalocação > alocação)."""
    inativ, desaloc, aloc = _datas_linha(linha, mapa)
    if inativ:
        return (3, inativ.toordinal())
    if desaloc:
        return (2, desaloc.toordinal())
    if aloc:
        return (1, aloc.toordinal())
    return (0, 0)


def _escolher_linha_tt(linhas: list[pd.Series], mapa: dict[str, str]) -> pd.Series:
    """
    Sysmap exporta histórico por TT (realocação / inativação).

    - Se há alocação vigente e inativação posterior (ou no mesmo dia) → inativado.
    - Se há alocação vigente sem inativação posterior → vigente (mesmo com
      desalocação histórica no dia seguinte — típico de realocação).
    - Sem vigente → linha encerrada mais recente pelo score.
    """
    vigentes = [l for l in linhas if _alocacao_vigente(l, mapa)]
    if vigentes:
        vigente = max(
            vigentes,
            key=lambda l: (_datas_linha(l, mapa)[2] or date.min).toordinal(),
        )
        aloc_vig = _datas_linha(vigente, mapa)[2]
        inativacoes = []
        for l in linhas:
            inativ = _datas_linha(l, mapa)[0]
            if inativ is not None:
                inativacoes.append((inativ, l))
        if inativacoes and aloc_vig is not None:
            inativ, linha_inativ = max(inativacoes, key=lambda item: item[0])
            if inativ >= aloc_vig:
                return linha_inativ
        return vigente
    return max(linhas, key=lambda l: _score_linha(l, mapa))


def _consolidar(df: pd.DataFrame, mapa: dict[str, str]) -> tuple[pd.DataFrame, int]:
    por_chave: dict[str, list[pd.Series]] = {}
    for _, linha in df.iterrows():
        chave = normalizar_chave_tt(linha.get(mapa["chave_acesso"]))
        if not chave:
            continue
        por_chave.setdefault(chave, []).append(linha)

    melhor: dict[str, pd.Series] = {}
    duplicados = 0
    for chave, linhas in por_chave.items():
        duplicados += max(0, len(linhas) - 1)
        melhor[chave] = _escolher_linha_tt(linhas, mapa)
    if not melhor:
        return pd.DataFrame(), duplicados
    return pd.DataFrame(list(melhor.values())), duplicados


def importar_sysmap(arquivo, nome_arquivo: str = "") -> dict:
    nome = nome_arquivo or getattr(arquivo, "name", "arquivo")
    conteudo, nome = _bytes_planilha(arquivo, nome)
    # DLP/LGPD: esvazia CPF no HTML-as-xls preservando <table> antes de ler.
    if _parece_html(conteudo):
        conteudo = sanitizar_planilha_sysmap(conteudo, nome).conteudo
    df = ler_planilha(BytesIO(conteudo), nome)
    df = _flatten_columns(df)
    df = _promover_cabecalho(df)
    mapa = _mapear_colunas(df)
    linhas_planilha = len(df)
    df, duplicados = _consolidar(df, mapa)
    data_ref = _extrair_data_referencia(nome) or timezone.localdate()
    indice = indice_parceiros()

    inseridos = atualizados = ignorados = 0
    agora = timezone.now()
    for _, linha in df.iterrows():
        chave = normalizar_chave_tt(linha.get(mapa["chave_acesso"]))
        if not chave:
            ignorados += 1
            continue
        empresa = _limpar_texto(linha.get(mapa["situacao_empresa"]))
        funcional = _limpar_texto(linha.get(mapa["situacao_funcional"]))
        contrato = _limpar_texto(linha.get(mapa["situacao_contrato"]))
        razao = _limpar_texto(linha.get(mapa["razao_social"]))
        col_cpf = mapa.get("cpf")
        dados = {
            "nome_terceiro": _limpar_texto(linha.get(mapa["nome_terceiro"]))[:200],
            "cpf": (_limpar_texto(linha.get(col_cpf))[:30] if col_cpf else ""),
            "email": _limpar_texto(linha.get(mapa["email"]))[:200],
            "razao_social": razao[:200],
            "vinculo": _limpar_texto(linha.get(mapa["vinculo"]))[:50],
            "cargo_funcao": _limpar_texto(linha.get(mapa["cargo_funcao"]))[:100],
            "situacao_empresa": empresa[:50],
            "situacao_funcional": funcional[:80],
            "situacao_contrato": contrato[:50],
            "data_alocacao": _parse_data(linha.get(mapa["data_alocacao"])),
            "data_desalocacao": _parse_data(linha.get(mapa["data_desalocacao"])),
            "data_inativacao": _parse_data(linha.get(mapa["data_inativacao"])),
            "data_referencia": data_ref,
            "parceiro_id": resolver_parceiro_id(razao, indice),
            "ativo": terceiro_elegivel_capilaridade(empresa, funcional, contrato),
        }
        _, created = CadastroTerceiro.objects.update_or_create(
            chave_acesso=chave, defaults=dados
        )
        if created:
            inseridos += 1
        else:
            atualizados += 1

    return {
        "arquivo": nome,
        "data_referencia": data_ref.isoformat(),
        "linhas_planilha": linhas_planilha,
        "linhas_unicas": len(df),
        "inseridos": inseridos,
        "atualizados": atualizados,
        "ignorados": ignorados,
        "duplicados_planilha": duplicados,
        "total_cadastro": CadastroTerceiro.objects.count(),
        "total_ativos": CadastroTerceiro.objects.filter(ativo=True).count(),
        "total_vinculados_pdv": CadastroTerceiro.objects.filter(parceiro__isnull=False).count(),
        "processado_em": agora.isoformat(),
    }
