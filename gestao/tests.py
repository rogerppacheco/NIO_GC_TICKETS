from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook

from tickets.models import Parceiro, PerfilStaff

from gestao.models import (
    CadastroTerceiro,
    GrossMensal,
    HistoricoChurn,
    HistoricoOSAB,
    RelatorioFPD,
    VendaOSAB,
)
from gestao.parceiros import indice_parceiros, normalizar_pdv, resolver_parceiro_id
from gestao.periodo import periodo_ativo, salvar_periodo
from gestao.pipelines.churn import processar_churn
from gestao.pipelines.fpd import processar_fpd
from gestao.pipelines.osab import processar_osab
from gestao.terceiros import importar_sysmap
from gestao.models import LoteImportacao


def _xlsx(linhas, colunas):
    wb = Workbook()
    ws = wb.active
    ws.append(colunas)
    for linha in linhas:
        ws.append(linha)
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    buf.name = "base.xlsx"
    return buf


def _xlsx_sysmap_agrupado(linhas):
    """Relatório Executivo do Sysmap: linha de grupo + cabeçalho real."""
    wb = Workbook()
    ws = wb.active
    ws.append(
        [
            "Informações da Empresa",
            None,
            "Informações dos Terceiros",
        ]
        + [None] * 10
    )
    ws.append(
        [
            "Razão Social",
            "Terceiro",
            "CPF",
            "Email",
            "Chave de Acesso",
            "Vínculo",
            "Cargo/Função (CTPS)",
            "Situação do Terceiro na Empresa",
            "Situação Funcional",
            "Situação do Terceiro no Contrato",
            "Data Alocação",
            "Data Desalocação",
            "Data Inativação",
        ]
    )
    for linha in linhas:
        ws.append(linha)
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    buf.name = "Relatório Executivo - Terceiros 2026-09-15 .xlsx"
    return buf


def _gdp_xlsx(linhas, aba="PAP (Local)", nome="gdp.xlsx"):
    wb = Workbook()
    ws = wb.active
    ws.title = aba
    ws.append(["UF", "MUNICIPIO", "PORTFOLIO_GDP_20_08", "COD_IBGE"])
    for linha in linhas:
        ws.append(linha)
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    buf.name = nome
    return buf


class ParceiroMatchTests(TestCase):
    def setUp(self):
        self.pdv = Parceiro.objects.create(codigo_pdv="1068281", nome="INOVA MG")

    def test_alias_razao_social(self):
        self.assertEqual(
            resolver_parceiro_id("LUISA SERVICOS DE TELEFONIA MOVEL LTDA"),
            self.pdv.id,
        )

    def test_nome_exato(self):
        self.assertEqual(resolver_parceiro_id("INOVA MG"), self.pdv.id)

    def test_razao_social_cadastrada_no_parceiro(self):
        pdv = Parceiro.objects.create(
            codigo_pdv="kk",
            nome="K&K",
            razao_social="KEK TELECOM INTERMEDIACAO LTDA",
        )
        self.assertEqual(
            resolver_parceiro_id("KEK TELECOM INTERMEDIACAO LTDA"),
            pdv.id,
        )

    def test_aliases_nexa_e_fibra_facil(self):
        from gestao.parceiros import classificar_parceiros_osab

        nexa = Parceiro.objects.create(codigo_pdv="nx", nome="NEXA")
        fibra = Parceiro.objects.create(codigo_pdv="ff", nome="FIBRA FACIL")
        self.assertEqual(resolver_parceiro_id("NEXA"), nexa.id)
        self.assertEqual(resolver_parceiro_id("DSC CELULARES"), nexa.id)
        self.assertEqual(resolver_parceiro_id("NEXA ENERGIA & FIBRA LTDA"), nexa.id)
        self.assertEqual(resolver_parceiro_id("FIBRA FACIL"), fibra.id)
        self.assertEqual(resolver_parceiro_id("UMUFIBRA"), fibra.id)
        self.assertEqual(resolver_parceiro_id("FS SERVICOS DE TELECOMUNICACOES LTDA"), fibra.id)

        classif = classificar_parceiros_osab(["DSC CELULARES", "UMUFIBRA", "NEXA", "FIBRA FACIL"])
        self.assertEqual(classif["faltando"], [])

    def test_alias_acm_comercio_para_suporte_smart(self):
        from gestao.parceiros import nomes_osab_equivalentes

        suporte = Parceiro.objects.create(codigo_pdv="sup", nome="SUPORTE SMART")
        self.assertEqual(resolver_parceiro_id("SUPORTE SMART"), suporte.id)
        self.assertEqual(resolver_parceiro_id("ACM COMERCIO"), suporte.id)
        self.assertEqual(
            resolver_parceiro_id(
                "ACM COMERCIO VAREJISTA ESPECIALIZADO DE EQUIPAMENTOS DE TELEFONIA E COMUNICACAO LTDA"
            ),
            suporte.id,
        )
        eqs = {normalizar_pdv(n) for n in nomes_osab_equivalentes("SUPORTE SMART")}
        self.assertIn(normalizar_pdv("ACM COMERCIO"), eqs)
        self.assertIn(normalizar_pdv("SUPORTE SMART"), eqs)

    def test_prefixo_curto_nao_rouba_razao_longa(self):
        """ALFA / FENIX / JS não podem casar pedaço de razão de outro PDV."""
        alfa_curto = Parceiro.objects.create(codigo_pdv="alfa1", nome="ALFA")
        alfa_omega = Parceiro.objects.create(
            codigo_pdv="alfa2",
            nome="ALFA&OMEGA",
            razao_social="ALFA E OMEGA TELECOM LTDA",
        )
        fenix = Parceiro.objects.create(codigo_pdv="fen1", nome="FENIX")
        js = Parceiro.objects.create(codigo_pdv="js1", nome="JS")

        self.assertEqual(
            resolver_parceiro_id("ALFA E OMEGA TELECOM LTDA"),
            alfa_omega.id,
        )
        self.assertEqual(resolver_parceiro_id("ALFA"), alfa_curto.id)
        self.assertIsNone(
            resolver_parceiro_id("FENIX TELECOMUNICACOES LTDA"),
        )
        self.assertIsNone(
            resolver_parceiro_id("JS TELECOM SOLUCOES LTDA"),
        )
        self.assertEqual(resolver_parceiro_id("FENIX"), fenix.id)
        self.assertEqual(resolver_parceiro_id("JS"), js.id)

    def test_pdv_inativo_nao_cai_no_prefixo_de_outro_ativo(self):
        """JS TELECOM SC inativo não pode ser vinculado a JS TELECOM ativo."""
        js = Parceiro.objects.create(codigo_pdv="1069206", nome="JS TELECOM")
        Parceiro.objects.create(
            codigo_pdv="1069560",
            nome="JS TELECOM SC",
            ativo=False,
        )
        self.assertEqual(resolver_parceiro_id("JS TELECOM"), js.id)
        self.assertIsNone(resolver_parceiro_id("JS TELECOM SC"))
        self.assertEqual(
            resolver_parceiro_id("JS TELECOM", indice_parceiros()),
            js.id,
        )
        self.assertIsNone(resolver_parceiro_id("JS TELECOM SC", indice_parceiros()))


class SysmapImportTests(TestCase):
    def setUp(self):
        self.pdv = Parceiro.objects.create(codigo_pdv="1", nome="INOVA MG")

    def test_upsert_por_chave(self):
        arquivo = _xlsx(
            [
                [
                    "LUISA SERVICOS DE TELEFONIA MOVEL",
                    "ANA",
                    "123",
                    "a@x.com",
                    "TT1",
                    "CLT",
                    "VENDEDOR",
                    "Ativo",
                    "Ativo",
                    "Alocado",
                    "01/01/2025",
                    "",
                    "",
                ]
            ],
            [
                "Razão Social",
                "Terceiro",
                "CPF",
                "Email",
                "Chave de Acesso",
                "Vínculo",
                "Cargo/Função",
                "Situação Terceiro Empresa",
                "Situação Funcional",
                "Situação Terceiro Contrato",
                "Data Alocação",
                "Data Desalocação",
                "Data Inativação",
            ],
        )
        resumo = importar_sysmap(arquivo, "terceiros.xlsx")
        self.assertEqual(resumo["inseridos"], 1)
        t = CadastroTerceiro.objects.get(chave_acesso="TT1")
        self.assertTrue(t.ativo)
        self.assertEqual(t.parceiro_id, self.pdv.id)
        self.assertEqual(t.cargo_funcao, "VENDEDOR")

    def test_relatorio_executivo_com_linha_de_agrupamento(self):
        arquivo = _xlsx_sysmap_agrupado(
            [
                [
                    "LUISA SERVICOS DE TELEFONIA MOVEL",
                    "ANA",
                    "123",
                    "a@x.com",
                    "TT1",
                    "CLT",
                    "VENDEDOR",
                    "Ativo",
                    "Ativo",
                    "Alocado",
                    "01/01/2025",
                    "",
                    "",
                ]
            ]
        )
        resumo = importar_sysmap(
            arquivo, "Relatório Executivo - Terceiros 2026-09-15 .xlsx"
        )
        self.assertEqual(resumo["inseridos"], 1)
        t = CadastroTerceiro.objects.get(chave_acesso="TT1")
        self.assertEqual(t.nome_terceiro, "ANA")
        self.assertEqual(t.cargo_funcao, "VENDEDOR")
        self.assertEqual(resumo["data_referencia"], "2026-09-15")

    def test_parse_data_ignora_nat_e_na(self):
        import pandas as pd

        from gestao.terceiros import _parse_data

        self.assertIsNone(_parse_data(pd.NaT))
        self.assertIsNone(_parse_data(pd.Timestamp("NaT")))
        self.assertIsNone(_parse_data(float("nan")))
        self.assertIsNone(_parse_data("N/A"))
        self.assertEqual(_parse_data("01/01/2025"), date(2025, 1, 1))

    def test_importa_quando_desalocacao_esta_vazia(self):
        arquivo = _xlsx_sysmap_agrupado(
            [
                [
                    "LUISA SERVICOS DE TELEFONIA MOVEL",
                    "ANA",
                    "123",
                    "a@x.com",
                    "TT1",
                    "CLT",
                    "VENDEDOR",
                    "Ativo",
                    "Ativo",
                    "Alocado",
                    "01/01/2025",
                    "N/A",
                    "",
                ]
            ]
        )
        resumo = importar_sysmap(arquivo, "terceiros.xlsx")
        self.assertEqual(resumo["inseridos"], 1)
        t = CadastroTerceiro.objects.get(chave_acesso="TT1")
        self.assertEqual(t.data_alocacao, date(2025, 1, 1))
        self.assertIsNone(t.data_desalocacao)
        self.assertIsNone(t.data_inativacao)

    def test_html_as_xls_com_bom(self):
        from gestao.excel import ler_planilha

        html = (
            "\ufeff<!DOCTYPE html><html><body>"
            "<table><tr><th>Razão Social</th><th>Terceiro</th><th>Chave de Acesso</th></tr>"
            "<tr><td>ACME</td><td>ANA</td><td>TT9</td></tr>"
            "</table></body></html>"
        ).encode("utf-8")
        # utf-8-sig BOM
        bom = b"\xef\xbb\xbf" + html.lstrip(b"\xef\xbb\xbf")
        df = ler_planilha(BytesIO(bom), "Relatorio.xls")
        self.assertGreaterEqual(len(df), 1)

    def test_xlsx_zip_nunca_vai_para_html(self):
        """PK/ZIP real não entra no parser HTML mesmo com nome .xls."""
        from gestao.excel import _parece_html, ler_planilha

        arquivo = _xlsx(
            [["ACME", "ANA", "TT9"]],
            ["Razão Social", "Terceiro", "Chave de Acesso"],
        )
        conteudo = arquivo.getvalue()
        self.assertTrue(conteudo.startswith(b"PK"))
        self.assertFalse(_parece_html(conteudo))
        df = ler_planilha(BytesIO(conteudo), "falso.xls")
        self.assertGreaterEqual(len(df), 1)

    def test_html_sem_table_mensagem_clara(self):
        from gestao.excel import ler_planilha

        quebrado = b"<!DOCTYPE html><html><body><div>sem tabela</div></body></html>"
        with self.assertRaises(ValueError) as ctx:
            ler_planilha(BytesIO(quebrado), "editado.xls")
        msg = str(ctx.exception)
        self.assertIn("editado.xls", msg)
        self.assertIn("sem tag <table>", msg)

    def test_html_stub_excel_mensagem_clara(self):
        """Excel 'Salvar' (formato 44) gera stub ~10KB com pasta *_arquivos."""
        from gestao.excel import _eh_html_stub_excel, ler_planilha

        stub = (
            b'<html xmlns:v="urn:schemas-microsoft-com:vml"\r\n'
            b'xmlns:o="urn:schemas-microsoft-com:office:office"\r\n'
            b'xmlns:x="urn:schemas-microsoft-com:office:excel">\r\n'
            b"<head><meta charset=utf-8></head><body>\r\n"
            b'<a href="resave_save_arquivos/sheet001.htm">Planilha</a>\r\n'
            b"<table><tr><td>x</td></tr></table></body></html>"
        )
        self.assertTrue(_eh_html_stub_excel(stub))
        with self.assertRaises(ValueError) as ctx:
            ler_planilha(BytesIO(stub), "resave_save.xls")
        msg = str(ctx.exception)
        self.assertIn("HTML stub", msg)
        self.assertIn("97-2003", msg)

    def test_ole_biff_nao_parece_html(self):
        from pathlib import Path

        from gestao.excel import _eh_ole_compound, _parece_html, ler_planilha
        from gestao.terceiros import _flatten_columns, _promover_cabecalho, _mapear_colunas

        fixture = Path(__file__).resolve().parent / "testdata" / "sysmap_biff_sem_cpf.xls"
        self.assertTrue(fixture.is_file())
        bruto = fixture.read_bytes()
        self.assertTrue(_eh_ole_compound(bruto))
        self.assertFalse(_parece_html(bruto))
        df = ler_planilha(BytesIO(bruto), "sysmap_biff_sem_cpf.xls")
        df = _promover_cabecalho(_flatten_columns(df))
        mapa = _mapear_colunas(df)
        self.assertIn("chave_acesso", mapa)
        self.assertEqual(
            str(df.iloc[0][mapa["chave_acesso"]]).strip().upper().replace(".0", ""),
            "TT1",
        )

    def test_importar_sysmap_biff_sem_cpf(self):
        from pathlib import Path

        fixture = Path(__file__).resolve().parent / "testdata" / "sysmap_biff_sem_cpf.xls"
        resumo = importar_sysmap(BytesIO(fixture.read_bytes()), "sysmap_biff_sem_cpf.xls")
        self.assertEqual(resumo["inseridos"], 1)
        t = CadastroTerceiro.objects.get(chave_acesso="TT1")
        self.assertEqual(t.cpf, "")
        self.assertEqual(t.nome_terceiro, "ANA")

    def test_esvaziar_cpf_html_preserva_tabela(self):
        from gestao.sysmap_sanitize import esvaziar_cpf_html
        from gestao.excel import ler_planilha

        # CPF fictício (não é PII real) só para validar o strip.
        html = (
            "<!DOCTYPE html><html><body><table>"
            "<tr><th>Razão Social</th><th>Terceiro</th><th>CPF</th><th>Chave de Acesso</th></tr>"
            "<tr><td>ACME</td><td>ANA</td><td>000.000.000-00</td><td>TT9</td></tr>"
            "</table></body></html>"
        ).encode("utf-8")
        res = esvaziar_cpf_html(html)
        self.assertTrue(res.alterou)
        self.assertEqual(res.celulas_esvaziadas, 1)
        self.assertNotIn(b"000.000.000-00", res.conteudo)
        self.assertIn(b"<table", res.conteudo.lower())
        df = ler_planilha(BytesIO(res.conteudo), "limpo.xls")
        self.assertGreaterEqual(len(df), 1)

    def test_importar_sysmap_html_esvazia_cpf(self):
        html = (
            "<!DOCTYPE html><html><body><table>"
            "<tr><th>Razão Social</th><th>Terceiro</th><th>CPF</th><th>Email</th>"
            "<th>Chave de Acesso</th><th>Vínculo</th><th>Cargo/Função</th>"
            "<th>Situação Terceiro Empresa</th><th>Situação Funcional</th>"
            "<th>Situação Terceiro Contrato</th><th>Data Alocação</th>"
            "<th>Data Desalocação</th><th>Data Inativação</th></tr>"
            "<tr><td>LUISA SERVICOS DE TELEFONIA MOVEL</td><td>ANA</td>"
            "<td>111.444.777-35</td><td>a@x.com</td><td>TT1</td><td>CLT</td>"
            "<td>VENDEDOR</td><td>Ativo</td><td>Ativo</td><td>Alocado</td>"
            "<td>01/01/2025</td><td></td><td></td></tr>"
            "</table></body></html>"
        ).encode("utf-8")
        resumo = importar_sysmap(BytesIO(html), "Relatorio.xls")
        self.assertEqual(resumo["inseridos"], 1)
        t = CadastroTerceiro.objects.get(chave_acesso="TT1")
        self.assertEqual(t.cpf, "")

    def test_importa_sem_coluna_cpf(self):
        """DLP: coluna CPF pode ser removida; demais campos bastam."""
        arquivo = _xlsx(
            [
                [
                    "LUISA SERVICOS DE TELEFONIA MOVEL",
                    "ANA",
                    "a@x.com",
                    "TT1",
                    "CLT",
                    "VENDEDOR",
                    "Ativo",
                    "Ativo",
                    "Alocado",
                    "01/01/2025",
                    "",
                    "",
                ]
            ],
            [
                "Razão Social",
                "Terceiro",
                "Email",
                "Chave de Acesso",
                "Vínculo",
                "Cargo/Função",
                "Situação Terceiro Empresa",
                "Situação Funcional",
                "Situação Terceiro Contrato",
                "Data Alocação",
                "Data Desalocação",
                "Data Inativação",
            ],
        )
        resumo = importar_sysmap(arquivo, "terceiros_sem_cpf.xlsx")
        self.assertEqual(resumo["inseridos"], 1)
        t = CadastroTerceiro.objects.get(chave_acesso="TT1")
        self.assertEqual(t.cpf, "")
        self.assertEqual(t.nome_terceiro, "ANA")

    def test_desativado_nao_elegivel_capilaridade(self):
        from gestao.terceiros import terceiro_elegivel_capilaridade

        self.assertFalse(
            terceiro_elegivel_capilaridade("Desativado", "Desativado", "Desalocado")
        )
        self.assertFalse(
            terceiro_elegivel_capilaridade("Desativado", "Ativo", "Alocado")
        )

    def test_cargos_externos_contam_como_vendedor_capilaridade(self):
        from gestao.terceiros import cargo_elegivel_capilaridade

        self.assertTrue(cargo_elegivel_capilaridade("VENDEDOR"))
        self.assertTrue(cargo_elegivel_capilaridade("VENDEDOR EXTERNO"))
        self.assertTrue(cargo_elegivel_capilaridade("parceiro comercial externo"))
        self.assertTrue(cargo_elegivel_capilaridade("CONSULTOR"))
        self.assertFalse(cargo_elegivel_capilaridade("OPERADOR BACK-OFFICE"))
        self.assertFalse(cargo_elegivel_capilaridade("ESPEC TELECOM CONSULTOR"))

    def test_consolidacao_prefere_linha_desativada_recente(self):
        arquivo = _xlsx(
            [
                [
                    "LUISA SERVICOS DE TELEFONIA MOVEL",
                    "JOAO",
                    "123",
                    "a@x.com",
                    "TT774192",
                    "CLT",
                    "VENDEDOR",
                    "Ativo",
                    "Ativo",
                    "Alocado",
                    "01/01/2024",
                    "",
                    "",
                ],
                [
                    "LUISA SERVICOS DE TELEFONIA MOVEL",
                    "JOAO",
                    "123",
                    "a@x.com",
                    "TT774192",
                    "CLT",
                    "VENDEDOR",
                    "Desativado",
                    "Desativado",
                    "Desalocado",
                    "01/01/2024",
                    "15/08/2025",
                    "15/08/2025",
                ],
            ],
            [
                "Razão Social",
                "Terceiro",
                "CPF",
                "Email",
                "Chave de Acesso",
                "Vínculo",
                "Cargo/Função",
                "Situação Terceiro Empresa",
                "Situação Funcional",
                "Situação Terceiro Contrato",
                "Data Alocação",
                "Data Desalocação",
                "Data Inativação",
            ],
        )
        importar_sysmap(arquivo, "terceiros.xlsx")
        t = CadastroTerceiro.objects.get(chave_acesso="TT774192")
        self.assertEqual(t.situacao_empresa, "Desativado")
        self.assertFalse(t.ativo)

    def test_consolidacao_prefere_realocacao_sobre_desalocacao_historica(self):
        """Realocação: desalocação do contrato antigo não pode vencer a alocação vigente."""
        arquivo = _xlsx(
            [
                [
                    "RECORD PAP LTDA",
                    "BRUNO",
                    "123",
                    "a@x.com",
                    "TT190547",
                    "CLT",
                    "VENDEDOR",
                    "Ativo",
                    "Ativo",
                    "Desalocado",
                    "06/05/2025",
                    "30/01/2026",
                    "",
                ],
                [
                    "RECORD PAP LTDA",
                    "BRUNO",
                    "123",
                    "a@x.com",
                    "TT190547",
                    "CLT",
                    "VENDEDOR",
                    "Ativo",
                    "Ativo",
                    "Alocado",
                    "29/01/2026",
                    "",
                    "",
                ],
            ],
            [
                "Razão Social",
                "Terceiro",
                "CPF",
                "Email",
                "Chave de Acesso",
                "Vínculo",
                "Cargo/Função",
                "Situação Terceiro Empresa",
                "Situação Funcional",
                "Situação Terceiro Contrato",
                "Data Alocação",
                "Data Desalocação",
                "Data Inativação",
            ],
        )
        importar_sysmap(arquivo, "terceiros.xlsx")
        t = CadastroTerceiro.objects.get(chave_acesso="TT190547")
        self.assertEqual(t.situacao_contrato, "Alocado")
        self.assertEqual(t.situacao_empresa, "Ativo")
        self.assertTrue(t.ativo)
        self.assertEqual(t.data_alocacao, date(2026, 1, 29))
        self.assertIsNone(t.data_desalocacao)

    def test_consolidacao_rehire_apos_inativacao(self):
        """Inativação antiga não vence realocação posterior (rehire)."""
        arquivo = _xlsx(
            [
                [
                    "RECORD PAP LTDA",
                    "JOAO",
                    "123",
                    "a@x.com",
                    "TT576724",
                    "CLT",
                    "VENDEDOR",
                    "Desativado",
                    "Desligamento - Término de contrato",
                    "Desativado",
                    "01/01/2024",
                    "01/06/2025",
                    "01/06/2025",
                ],
                [
                    "RECORD PAP LTDA",
                    "JOAO",
                    "123",
                    "a@x.com",
                    "TT576724",
                    "CLT",
                    "VENDEDOR",
                    "Ativo",
                    "Ativo",
                    "Alocado",
                    "15/09/2025",
                    "",
                    "",
                ],
            ],
            [
                "Razão Social",
                "Terceiro",
                "CPF",
                "Email",
                "Chave de Acesso",
                "Vínculo",
                "Cargo/Função",
                "Situação Terceiro Empresa",
                "Situação Funcional",
                "Situação Terceiro Contrato",
                "Data Alocação",
                "Data Desalocação",
                "Data Inativação",
            ],
        )
        importar_sysmap(arquivo, "terceiros.xlsx")
        t = CadastroTerceiro.objects.get(chave_acesso="TT576724")
        self.assertEqual(t.situacao_empresa, "Ativo")
        self.assertEqual(t.situacao_contrato, "Alocado")
        self.assertTrue(t.ativo)

    def test_desativado_nao_entra_na_capilaridade(self):
        from gestao.pipelines.osab import linhas_capilaridade_pdv

        pdv = Parceiro.objects.create(codigo_pdv="2", nome="RECORD")
        CadastroTerceiro.objects.create(
            chave_acesso="TT816374",
            nome_terceiro="MARIA",
            razao_social="RECORD",
            parceiro=pdv,
            cargo_funcao="VENDEDOR",
            situacao_empresa="Desativado",
            situacao_funcional="Desativado",
            situacao_contrato="Desalocado",
            ativo=False,
        )
        chaves = {l["matricula_vendedor"] for l in linhas_capilaridade_pdv(pdv)}
        self.assertNotIn("TT816374", chaves)


class OsabCapilaridadeTests(TestCase):
    def setUp(self):
        self.pdv = Parceiro.objects.create(codigo_pdv="1", nome="RECORD")
        CadastroTerceiro.objects.create(
            chave_acesso="TT99",
            nome_terceiro="JOAO",
            razao_social="RECORD",
            parceiro=self.pdv,
            cargo_funcao="VENDEDOR",
            situacao_empresa="Ativo",
            situacao_funcional="Ativo",
            situacao_contrato="Alocado",
            ativo=True,
        )

    def test_importa_venda_e_gera_capilaridade(self):
        hoje = timezone.localdate()
        abertura = datetime(hoje.year, hoje.month, 1, 10, 0)
        arquivo = _xlsx(
            [
                [
                    "P1",
                    abertura,
                    "TT99",
                    "JOAO",
                    "RECORD",
                    abertura,
                    abertura,
                    "Concluído",
                    "500 MEGA",
                ]
            ],
            [
                "PEDIDO",
                "DT_REF",
                "MATRICULA_VENDEDOR",
                "NOME_VENDEDOR",
                "DESCRICAO",
                "DATA_ABERTURA",
                "DATA_FECHAMENTO",
                "SITUACAO",
                "VELOCIDADE",
            ],
        )
        from tickets.models import StatusTicket, Ticket, TipoDemanda

        ticket_p1 = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.PRIORIDADE_ELITE,
            pedido="P1",
            status=StatusTicket.EM_ANALISE,
        )
        resumo = processar_osab(arquivo, "OSAB.xlsx", hoje.year, hoje.month)
        self.assertEqual(resumo["vendas"]["inseridos"], 1)
        self.assertEqual(resumo["vendas"]["tickets_resolvidos"], 1)
        ticket_p1.refresh_from_db()
        self.assertEqual(ticket_p1.status, StatusTicket.RESOLVIDO)
        self.assertIsNotNone(ticket_p1.resolvido_em)
        self.assertEqual(VendaOSAB.objects.get(pedido="P1").parceiro_id, self.pdv.id)
        self.assertGreaterEqual(resumo["capilaridade"]["linhas"], 1)
        self.assertTrue(HistoricoOSAB.objects.filter(parceiro=self.pdv).exists())

    def test_osab_formato_bi(self):
        hoje = timezone.localdate()
        abertura = datetime(hoje.year, hoje.month, 1, 10, 0)
        arquivo = _xlsx(
            [
                [
                    "P-BI",
                    abertura,
                    "TT99",
                    "RECORD",
                    abertura,
                    abertura,
                    "Concluído",
                    "500MB",
                    "MANAUS",
                    "BL_500MB_VAR",
                    "PP",
                    "CARLA JULIANE",
                    1069075,
                    "Boleto Digital",
                    "APPPAP",
                ],
                [
                    "Filtros aplicados:\nANOMES",
                    abertura,
                    "",
                    "",
                    abertura,
                    abertura,
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "Filtros aplicados:\nANOMES",
                ],
            ],
            [
                "PEDIDO",
                "DT_REF",
                "MATRICULA_VENDEDOR",
                "nm_pdv_rel",
                "DATA_ABERTURA",
                "DATA_FECHAMENTO",
                "SITUACAO",
                "VELOCIDADE",
                "LOCALIDADE",
                "CAMPANHA",
                "GERENCIA",
                "nm_gc",
                "PDV_SAP",
                "meio_pagamento",
                "PRODUTO",
            ],
        )
        resumo = processar_osab(arquivo, "OSAB-BI.xlsx", hoje.year, hoje.month)
        self.assertEqual(resumo["vendas"]["inseridos"], 1)
        venda = VendaOSAB.objects.get(pedido="P-BI")
        self.assertEqual(venda.pdv_nome, "RECORD")
        self.assertEqual(venda.municipio, "MANAUS")
        self.assertEqual(venda.oferta, "BL_500MB_VAR")
        self.assertEqual(venda.nm_gc, "CARLA JULIANE")
        self.assertEqual(venda.gerencia, "PP")
        self.assertEqual(venda.pdv_sap, "1069075")
        self.assertEqual(venda.meio_pagamento, "Boleto Digital")
        self.assertEqual(venda.nome_vendedor, "TT99")

    def test_vendedor_externo_entra_na_mascara(self):
        from gestao.pipelines.osab import linhas_capilaridade_pdv

        CadastroTerceiro.objects.create(
            chave_acesso="TT100",
            nome_terceiro="MARIA EXTERNA",
            razao_social="RECORD",
            parceiro=self.pdv,
            cargo_funcao="VENDEDOR EXTERNO",
            situacao_empresa="Ativo",
            situacao_funcional="Ativo",
            situacao_contrato="Alocado",
            ativo=True,
        )
        linhas = linhas_capilaridade_pdv(self.pdv)
        chaves = {l["matricula_vendedor"] for l in linhas}
        self.assertIn("TT99", chaves)
        self.assertIn("TT100", chaves)

    def test_vendedor_vinculado_por_osab_sem_razao_social(self):
        from gestao.pipelines.osab import linhas_capilaridade_pdv

        pdv_kk = Parceiro.objects.create(codigo_pdv="kk", nome="K&K")
        CadastroTerceiro.objects.create(
            chave_acesso="TT815070",
            nome_terceiro="VENDEDOR KK",
            razao_social="KEK TELECOM INTERMEDIACAO LTDA",
            parceiro=None,
            cargo_funcao="VENDEDOR",
            situacao_empresa="Ativo",
            situacao_funcional="Ativo",
            situacao_contrato="Alocado",
            ativo=True,
        )
        VendaOSAB.objects.create(
            pedido="P-KK-1",
            pdv_nome="K&K",
            matricula_vendedor="TT815070",
            nome_vendedor="VENDEDOR KK",
            data_abertura=timezone.now(),
            situacao="Concluído",
        )
        chaves = {l["matricula_vendedor"] for l in linhas_capilaridade_pdv(pdv_kk)}
        self.assertIn("TT815070", chaves)

    def test_capilaridade_suporte_smart_ve_vendas_acm_comercio(self):
        """OSAB grava ACM COMERCIO; cadastro NIO é SUPORTE SMART — capilaridade deve casar."""
        from gestao.pipelines.osab import linhas_capilaridade_pdv
        from gestao.relatorios import montar_mascara_pdv

        suporte = Parceiro.objects.create(codigo_pdv="sup", nome="SUPORTE SMART")
        CadastroTerceiro.objects.create(
            chave_acesso="TT837391",
            nome_terceiro="ALEXANDRE PEREIRA",
            razao_social="SUPORTE SMART",
            parceiro=suporte,
            cargo_funcao="VENDEDOR",
            situacao_empresa="Ativo",
            situacao_funcional="Ativo",
            situacao_contrato="Alocado",
            ativo=True,
        )
        venda_recente = timezone.now() - timedelta(days=2)
        VendaOSAB.objects.create(
            pedido="P-ACM-1",
            pdv_nome="ACM COMERCIO",
            parceiro=suporte,
            matricula_vendedor="TT837391",
            nome_vendedor="ALEXANDRE PEREIRA",
            data_abertura=venda_recente,
            situacao="Concluído",
        )
        linhas = linhas_capilaridade_pdv(suporte)
        alex = next(l for l in linhas if l["matricula_vendedor"] == "TT837391")
        self.assertFalse(alex["sem_venda_osab"])
        self.assertEqual(alex["status"], "Ativo")
        mascara = montar_mascara_pdv(suporte, venda_recente.year, venda_recente.month)
        self.assertIn("Capilaridade com vendas", mascara)
        self.assertIn("TT837391", mascara)
        self.assertNotIn("TT837391 · ALEXANDRE PEREIRA · sem vendas", mascara)

    def test_vendedor_sem_osab_continua_por_razao_social(self):
        from gestao.pipelines.osab import linhas_capilaridade_pdv

        pdv = Parceiro.objects.create(codigo_pdv="3", nome="INOVA MG")
        CadastroTerceiro.objects.create(
            chave_acesso="TT300",
            nome_terceiro="ANA NOVA",
            razao_social="LUISA SERVICOS DE TELEFONIA MOVEL LTDA",
            parceiro=None,
            cargo_funcao="VENDEDOR",
            situacao_empresa="Ativo",
            situacao_funcional="Ativo",
            situacao_contrato="Alocado",
            ativo=True,
        )
        chaves = {l["matricula_vendedor"] for l in linhas_capilaridade_pdv(pdv)}
        self.assertIn("TT300", chaves)

    def test_desativado_nao_entra_mesmo_com_osab(self):
        from gestao.pipelines.osab import linhas_capilaridade_pdv

        pdv_kk = Parceiro.objects.create(codigo_pdv="kk2", nome="K&K 2")
        CadastroTerceiro.objects.create(
            chave_acesso="TT816374",
            nome_terceiro="MARIA OFF",
            razao_social="KEK TELECOM INTERMEDIACAO LTDA",
            parceiro=None,
            cargo_funcao="VENDEDOR",
            situacao_empresa="Desativado",
            situacao_funcional="Desativado",
            situacao_contrato="Desalocado",
            ativo=False,
        )
        VendaOSAB.objects.create(
            pedido="P-KK-2",
            pdv_nome="K&K 2",
            matricula_vendedor="TT816374",
            data_abertura=timezone.now(),
        )
        chaves = {l["matricula_vendedor"] for l in linhas_capilaridade_pdv(pdv_kk)}
        self.assertNotIn("TT816374", chaves)

    def test_mascara_desativada_com_venda_no_mes(self):
        from gestao.relatorios import montar_mascara_pdv

        CadastroTerceiro.objects.create(
            chave_acesso="TT807399",
            nome_terceiro="ANDRE JUNIO DE OLIVEIRA SANTOS SOUZA",
            razao_social="RECORD",
            parceiro=self.pdv,
            cargo_funcao="VENDEDOR",
            situacao_empresa="Desativado",
            situacao_funcional="Desativado",
            situacao_contrato="Desalocado",
            ativo=False,
        )
        agora = timezone.now()
        VendaOSAB.objects.create(
            pedido="P-DESAT",
            pdv_nome="RECORD",
            matricula_vendedor="TT807399",
            data_abertura=agora,
            parceiro=self.pdv,
        )
        mascara = montar_mascara_pdv(self.pdv, agora.year, agora.month)
        self.assertIn("TTs desativadas com vendas no mês", mascara)
        self.assertIn("TT807399 · ANDRE SOUZA", mascara)
        recuperar = mascara.split("📴")[0]
        self.assertNotIn("TT807399", recuperar)

    def test_filtro_tt_nome_cargo(self):
        from gestao.pipelines.osab import linhas_capilaridade_pdv

        CadastroTerceiro.objects.create(
            chave_acesso="TT200",
            nome_terceiro="CARLOS SUPER",
            razao_social="RECORD",
            parceiro=self.pdv,
            cargo_funcao="SUPERVISOR",
            situacao_empresa="Ativo",
            situacao_funcional="Ativo",
            situacao_contrato="Alocado",
            ativo=True,
        )
        so_tt = linhas_capilaridade_pdv(self.pdv, {"tt": "TT99"})
        self.assertEqual([l["matricula_vendedor"] for l in so_tt], ["TT99"])
        so_nome = linhas_capilaridade_pdv(self.pdv, {"nome": "JOAO"})
        self.assertEqual([l["matricula_vendedor"] for l in so_nome], ["TT99"])
        so_cargo = linhas_capilaridade_pdv(self.pdv, {"cargo": "SUPERVISOR"})
        self.assertEqual([l["matricula_vendedor"] for l in so_cargo], ["TT200"])
        padrao = linhas_capilaridade_pdv(self.pdv)
        self.assertEqual([l["matricula_vendedor"] for l in padrao], ["TT99"])

    def test_mascara_usa_primeiro_e_ultimo_nome(self):
        from gestao.relatorios import _linha_tt, primeiro_ultimo_nome

        self.assertEqual(
            primeiro_ultimo_nome("CAUAN HENRIQUE DE OLIVEIRA DA CRUZ"), "CAUAN CRUZ"
        )
        self.assertEqual(primeiro_ultimo_nome("ANA PAULA"), "ANA PAULA")
        self.assertEqual(primeiro_ultimo_nome("JOAO"), "JOAO")
        linha = _linha_tt("TT99", 2, timezone.now(), "JOAO VITOR VIEIRA DIAS")
        self.assertIn("JOAO DIAS", linha)
        self.assertNotIn("VITOR", linha)

    def test_mascara_auditoria_usa_nome_sysmap_e_titulo_recuperar(self):
        from gestao.relatorios import montar_mascara_pdv
        from gestao.terceiros import CARGO_OPERADOR_VENDA_INTERNA

        CadastroTerceiro.objects.create(
            chave_acesso="TT822566",
            nome_terceiro="MARIA SILVA SANTOS",
            razao_social="RECORD",
            parceiro=self.pdv,
            cargo_funcao=CARGO_OPERADOR_VENDA_INTERNA,
            situacao_empresa="Ativo",
            situacao_funcional="Ativo",
            situacao_contrato="Alocado",
            ativo=True,
        )
        agora = timezone.now()
        VendaOSAB.objects.create(
            pedido="OP1",
            pdv_nome="RECORD",
            matricula_vendedor="TT822566",
            data_abertura=agora,
            parceiro=self.pdv,
        )
        mascara = montar_mascara_pdv(self.pdv, agora.year, agora.month)
        self.assertIn("*Recuperar:", mascara)
        self.assertNotIn("Inativos a recuperar", mascara)
        self.assertIn("Vendas Operador de Vendas interna", mascara)
        self.assertIn("TT822566 · MARIA SANTOS", mascara)

    def test_planilha_capilaridade_aceita_datetime_com_fuso(self):
        from gestao.planilhas import planilha_capilaridade

        VendaOSAB.objects.create(
            pedido="P-TZ",
            pdv_nome="RECORD",
            matricula_vendedor="TT99",
            data_abertura=timezone.now(),
            parceiro=self.pdv,
        )
        dados, nome = planilha_capilaridade(self.pdv)
        self.assertTrue(dados.startswith(b"PK"))
        self.assertIn("RECORD", nome)

    def test_planilha_capilaridade_com_nat_e_venda(self):
        import pandas as pd

        from gestao.planilhas import _celula_excel, df_para_xlsx

        self.assertIsNone(_celula_excel(pd.NaT))
        CadastroTerceiro.objects.create(
            chave_acesso="TT101",
            nome_terceiro="SEM VENDA",
            razao_social="RECORD",
            parceiro=self.pdv,
            cargo_funcao="VENDEDOR",
            situacao_empresa="Ativo",
            situacao_funcional="Ativo",
            situacao_contrato="Alocado",
            ativo=True,
        )
        VendaOSAB.objects.create(
            pedido="P-MIX",
            pdv_nome="RECORD",
            matricula_vendedor="TT99",
            data_abertura=timezone.now(),
            parceiro=self.pdv,
        )
        from gestao.planilhas import planilha_capilaridade

        dados, _ = planilha_capilaridade(self.pdv)
        self.assertTrue(dados.startswith(b"PK"))
        df = pd.DataFrame({"Última venda": [timezone.now(), pd.NaT, None]})
        dados2, _ = df_para_xlsx(df, "mix.xlsx")
        self.assertTrue(dados2.startswith(b"PK"))


class CadastroParceirosOsabTests(TestCase):
    def setUp(self):
        self.existente = Parceiro.objects.create(codigo_pdv="1068281", nome="INOVA MG")
        self.orfao = Parceiro.objects.create(codigo_pdv="999", nome="PDV ANTIGO")

    def test_cria_faltantes_e_nao_exclui(self):
        from gestao.parceiros import sincronizar_parceiros_osab

        agora = timezone.now()
        VendaOSAB.objects.create(pedido="A", pdv_nome="INOVA MG", data_abertura=agora)
        VendaOSAB.objects.create(pedido="B", pdv_nome="NOVO PDV", data_abertura=agora)
        cad = sincronizar_parceiros_osab()
        self.assertIn("INOVA MG", cad["ja_ok"])
        self.assertEqual(cad["criados"], ["NOVO PDV"])
        self.assertIn("PDV ANTIGO", cad["nio_sem_osab"])
        self.assertTrue(Parceiro.objects.filter(pk=self.existente.pk).exists())
        self.assertTrue(
            Parceiro.objects.filter(pk=self.orfao.pk, nome="PDV ANTIGO").exists()
        )
        novo = Parceiro.objects.get(nome="NOVO PDV")
        self.assertTrue(novo.codigo_pdv.startswith("OSAB-"))
        self.assertEqual(VendaOSAB.objects.get(pedido="B").parceiro_id, novo.id)

    def test_define_especialista_pelo_nm_gc(self):
        from gestao.parceiros import formatar_nome_pessoa, sincronizar_parceiros_osab

        self.assertEqual(formatar_nome_pessoa("JOAO"), "Joao")
        self.assertEqual(formatar_nome_pessoa("ANA PAULA"), "Ana Paula")
        agora = timezone.now()
        VendaOSAB.objects.create(
            pedido="C",
            pdv_nome="PDV GC",
            nm_gc="MARIA FERNANDA",
            gerencia="MG INTERIOR",
            data_abertura=agora,
        )
        cad = sincronizar_parceiros_osab()
        pdv = Parceiro.objects.get(nome="PDV GC")
        self.assertEqual(pdv.especialista.first_name, "Maria Fernanda")
        self.assertEqual(pdv.especialista.perfil_staff.gerencia, "MG INTERIOR")
        self.assertIn("Maria Fernanda", cad["especialistas_novos"])
        cad2 = sincronizar_parceiros_osab()
        self.assertEqual(cad2["criados"], [])
        VendaOSAB.objects.create(
            pedido="D", pdv_nome="PDV GC 2", nm_gc="maria fernanda", data_abertura=agora
        )
        sincronizar_parceiros_osab()
        pdv2 = Parceiro.objects.get(nome="PDV GC 2")
        self.assertEqual(pdv2.especialista_id, pdv.especialista_id)

    def test_associa_pdvs_do_gc_ao_especialista_homonimo(self):
        from gestao.parceiros import associar_parceiros_ao_especialista

        User = get_user_model()
        auto = User.objects.create_user(
            "marcella.oliveira.duarte",
            "auto@x.com",
            "x",
            is_staff=True,
            first_name="Marcella Oliveira Duarte",
        )
        PerfilStaff.objects.create(user=auto, papel=PerfilStaff.Papel.ESPECIALISTA)
        manual = User.objects.create_user(
            "Marcella",
            "ma@x.com",
            "x",
            is_staff=True,
            first_name="Marcella Oliveira Duarte",
        )
        PerfilStaff.objects.create(user=manual, papel=PerfilStaff.Papel.ESPECIALISTA)
        outro_esp = User.objects.create_user(
            "samuel", "sa@x.com", "x", is_staff=True, first_name="Samuel Octavio"
        )
        PerfilStaff.objects.create(user=outro_esp, papel=PerfilStaff.Papel.ESPECIALISTA)
        pdv = Parceiro.objects.create(
            codigo_pdv="DF1", nome="DIGITAL FIBRA", especialista=auto
        )
        outro = Parceiro.objects.create(
            codigo_pdv="RC1", nome="RECORD", especialista=outro_esp
        )
        agora = timezone.now()
        VendaOSAB.objects.create(
            pedido="M1",
            pdv_nome="DIGITAL FIBRA",
            nm_gc="MARCELLA OLIVEIRA DUARTE",
            data_abertura=agora,
        )
        VendaOSAB.objects.create(
            pedido="M2",
            pdv_nome="RECORD",
            nm_gc="SAMUEL OCTAVIO",
            data_abertura=agora,
        )
        movidos = associar_parceiros_ao_especialista(manual)
        pdv.refresh_from_db()
        outro.refresh_from_db()
        self.assertEqual(movidos, ["DIGITAL FIBRA"])
        self.assertEqual(pdv.especialista_id, manual.id)
        self.assertEqual(outro.especialista_id, outro_esp.id)

    def test_preenche_gerencia_de_especialista_existente(self):
        from gestao.parceiros import aplicar_gerencias_osab, sincronizar_parceiros_osab

        User = get_user_model()
        user = User.objects.create_user(
            "maria.fernanda", "mf@x.com", "x", is_staff=True, first_name="Maria Fernanda"
        )
        PerfilStaff.objects.create(user=user, papel=PerfilStaff.Papel.ESPECIALISTA)
        agora = timezone.now()
        VendaOSAB.objects.create(
            pedido="GER1",
            pdv_nome="PDV GER",
            nm_gc="MARIA FERNANDA",
            gerencia="MG INTERIOR",
            data_abertura=agora,
        )
        sincronizar_parceiros_osab()
        user.perfil_staff.refresh_from_db()
        self.assertEqual(user.perfil_staff.gerencia, "MG INTERIOR")
        pdv = Parceiro.objects.get(nome="PDV GER")
        self.assertEqual(pdv.especialista_id, user.id)
        aplicar_gerencias_osab()
        user.perfil_staff.refresh_from_db()
        self.assertEqual(user.perfil_staff.gerencia, "MG INTERIOR")

    def test_grafia_nao_cria_duplicata(self):
        from gestao.parceiros import sincronizar_parceiros_osab

        Parceiro.objects.create(codigo_pdv="1068432", nome="HF SERVIÇOS")
        cad = sincronizar_parceiros_osab(["HF SERVICOS"])
        self.assertEqual(cad["criados"], [])
        self.assertEqual(cad["grafia"][0]["cadastro"], "HF SERVIÇOS")
        self.assertEqual(Parceiro.objects.filter(nome__icontains="HF").count(), 1)

    def test_inativo_nao_e_recriado_nem_apagado(self):
        from gestao.parceiros import sincronizar_parceiros_osab

        self.existente.ativo = False
        self.existente.save(update_fields=["ativo"])
        cad = sincronizar_parceiros_osab(["INOVA MG"])
        self.assertEqual(cad["criados"], [])
        self.existente.refresh_from_db()
        self.assertFalse(self.existente.ativo)

    def test_cria_com_codigo_pdv_sap(self):
        from gestao.parceiros import sincronizar_parceiros_osab

        agora = timezone.now()
        VendaOSAB.objects.create(
            pedido="SAP1",
            pdv_nome="AMAZONTECH",
            pdv_sap="1071234",
            data_abertura=agora,
        )
        cad = sincronizar_parceiros_osab()
        self.assertEqual(cad["criados"], ["AMAZONTECH"])
        self.assertEqual(Parceiro.objects.get(nome="AMAZONTECH").codigo_pdv, "1071234")

    def test_placeholder_osab_vira_pdv_sap(self):
        from gestao.parceiros import sincronizar_parceiros_osab

        agora = timezone.now()
        Parceiro.objects.create(codigo_pdv="OSAB-AMAZONTECH", nome="AMAZONTECH")
        VendaOSAB.objects.create(
            pedido="SAP2",
            pdv_nome="AMAZONTECH",
            pdv_sap="1071234",
            data_abertura=agora,
        )
        cad = sincronizar_parceiros_osab()
        self.assertEqual(cad["criados"], [])
        self.assertIn("AMAZONTECH", cad["codigos_sap"])
        self.assertEqual(Parceiro.objects.get(nome="AMAZONTECH").codigo_pdv, "1071234")

    def test_codigo_real_nao_muda_mesmo_com_sap(self):
        from gestao.parceiros import sincronizar_parceiros_osab

        agora = timezone.now()
        VendaOSAB.objects.create(
            pedido="SAP3",
            pdv_nome="INOVA MG",
            pdv_sap="9999999",
            data_abertura=agora,
        )
        sincronizar_parceiros_osab()
        self.existente.refresh_from_db()
        self.assertEqual(self.existente.codigo_pdv, "1068281")

    def test_colisao_sap_mantem_placeholder(self):
        from gestao.parceiros import sincronizar_parceiros_osab

        agora = timezone.now()
        Parceiro.objects.create(codigo_pdv="OSAB-AMAZONTECH", nome="AMAZONTECH")
        VendaOSAB.objects.create(
            pedido="SAP4",
            pdv_nome="AMAZONTECH",
            pdv_sap="1068281",
            data_abertura=agora,
        )
        cad = sincronizar_parceiros_osab()
        self.assertIn("AMAZONTECH", cad["sap_colisoes"])
        self.assertEqual(
            Parceiro.objects.get(nome="AMAZONTECH").codigo_pdv, "OSAB-AMAZONTECH"
        )

    def test_preenche_especialista_e_codigo_no_existente(self):
        from gestao.parceiros import sincronizar_parceiros_osab

        agora = timezone.now()
        p = Parceiro.objects.create(codigo_pdv="OSAB-AMAZONTECH", nome="AMAZONTECH")
        VendaOSAB.objects.create(
            pedido="SAP5",
            pdv_nome="AMAZONTECH",
            pdv_sap="1071234",
            nm_gc="JESSICA TIARA",
            data_abertura=agora,
        )
        sincronizar_parceiros_osab()
        p.refresh_from_db()
        self.assertEqual(p.codigo_pdv, "1071234")
        self.assertEqual(p.especialista.first_name, "Jessica Tiara")

    def test_import_osab_grava_pdv_sap_e_atualiza_codigo(self):
        Parceiro.objects.create(codigo_pdv="OSAB-AMAZONTECH", nome="AMAZONTECH")
        hoje = timezone.localdate()
        abertura = datetime(hoje.year, hoje.month, 1, 10, 0)
        arquivo = _xlsx(
            [
                [
                    "P-SAP",
                    abertura,
                    "TT1",
                    "JOAO",
                    "AMAZONTECH",
                    abertura,
                    abertura,
                    "Concluído",
                    "500",
                    1071234.0,
                ]
            ],
            [
                "PEDIDO",
                "DT_REF",
                "MATRICULA_VENDEDOR",
                "NOME_VENDEDOR",
                "DESCRICAO",
                "DATA_ABERTURA",
                "DATA_FECHAMENTO",
                "SITUACAO",
                "VELOCIDADE",
                "PDV_SAP",
            ],
        )
        processar_osab(arquivo, "OSAB.xlsx", hoje.year, hoje.month)
        self.assertEqual(VendaOSAB.objects.get(pedido="P-SAP").pdv_sap, "1071234")
        self.assertEqual(Parceiro.objects.get(nome="AMAZONTECH").codigo_pdv, "1071234")

    def test_import_osab_grava_numero_ba_e_atualiza_venda_existente(self):
        Parceiro.objects.create(codigo_pdv="1068001", nome="RECORD")
        hoje = timezone.localdate()
        abertura = datetime(hoje.year, hoje.month, 1, 10, 0)
        VendaOSAB.objects.create(
            pedido="10843955",
            pdv_nome="RECORD",
            dt_ref=abertura,
            data_abertura=abertura,
        )
        arquivo = _xlsx(
            [
                [
                    "10843955",
                    abertura,
                    "TT1",
                    "JOAO",
                    "RECORD",
                    abertura,
                    abertura,
                    "Concluído",
                    "500",
                    "SA-50941778",
                ]
            ],
            [
                "PEDIDO",
                "DT_REF",
                "MATRICULA_VENDEDOR",
                "NOME_VENDEDOR",
                "DESCRICAO",
                "DATA_ABERTURA",
                "DATA_FECHAMENTO",
                "SITUACAO",
                "VELOCIDADE",
                "numero_ba",
            ],
        )
        processar_osab(arquivo, "OSAB.xlsx", hoje.year, hoje.month)
        self.assertEqual(VendaOSAB.objects.get(pedido="10843955").numero_ba, "SA-50941778")

        arquivo_bi = _xlsx(
            [
                [
                    "10843956",
                    abertura,
                    "TT1",
                    "JOAO",
                    "RECORD",
                    abertura,
                    "Concluído",
                    "500",
                    "SA-50941779",
                ]
            ],
            [
                "NR ORDEM",
                "DT_REF",
                "MATRICULA_VENDEDOR",
                "NOME_VENDEDOR",
                "DESCRICAO",
                "DATA_ABERTURA",
                "SITUACAO",
                "VELOCIDADE",
                "NR BA",
            ],
        )
        processar_osab(arquivo_bi, "OSAB-BI.xlsx", hoje.year, hoje.month)
        self.assertEqual(VendaOSAB.objects.get(pedido="10843956").numero_ba, "SA-50941779")

    def test_import_osab_grava_gerencia_no_especialista(self):
        hoje = timezone.localdate()
        abertura = datetime(hoje.year, hoje.month, 1, 10, 0)
        arquivo = _xlsx(
            [
                [
                    "P-GER",
                    abertura,
                    "TT1",
                    "JOAO",
                    "PDV GERENCIA",
                    abertura,
                    abertura,
                    "Concluído",
                    "500",
                    "MARIA FERNANDA",
                    "MG INTERIOR",
                ]
            ],
            [
                "PEDIDO",
                "DT_REF",
                "MATRICULA_VENDEDOR",
                "NOME_VENDEDOR",
                "DESCRICAO",
                "DATA_ABERTURA",
                "DATA_FECHAMENTO",
                "SITUACAO",
                "VELOCIDADE",
                "NM_GC",
                "GERENCIA",
            ],
        )
        processar_osab(arquivo, "OSAB.xlsx", hoje.year, hoje.month)
        venda = VendaOSAB.objects.get(pedido="P-GER")
        self.assertEqual(venda.gerencia, "MG INTERIOR")
        pdv = Parceiro.objects.get(nome="PDV GERENCIA")
        self.assertEqual(pdv.especialista.first_name, "Maria Fernanda")
        self.assertEqual(pdv.especialista.perfil_staff.gerencia, "MG INTERIOR")


class FpdChurnTests(TestCase):
    def setUp(self):
        self.pdv = Parceiro.objects.create(codigo_pdv="1", nome="APOLO")
        GrossMensal.objects.create(
            parceiro=self.pdv,
            anomes=int(timezone.localdate().strftime("%Y%m")),
            gross=10,
        )

    def test_status_aberta_nao_conta_aguardando_pagamento(self):
        from gestao.pipelines.fpd import _status_aberta

        self.assertTrue(_status_aberta("Aberta"))
        self.assertTrue(_status_aberta("AGUARDANDO_ARRECADACAO"))
        self.assertTrue(_status_aberta("Aguardando Arrecadação"))
        self.assertFalse(_status_aberta("Aguardando Pagamento-PAYMENT_STATUS_FAILED"))
        self.assertFalse(_status_aberta("Aguardando Pagamento-INVALID_SESSION_DATA"))
        self.assertFalse(_status_aberta("Paga"))
        self.assertFalse(_status_aberta(""))

    def test_fpd(self):
        mes = timezone.localdate().strftime("%m/%Y")
        arquivo = _xlsx(
            [["APOLO", mes, "Aberta", "15 a 30 Dias", "FPD"]],
            ["APELIDO", "REF_VENCTO", "SITUACAO_FATURA_MENSAL", "FAIXA", "INDICADOR"],
        )
        lote = LoteImportacao.objects.create(tipo="fpd", arquivo_nome="f.xlsx", ok=True)
        resumo = processar_fpd(arquivo, "f.xlsx", lote)
        self.assertEqual(resumo["pdvs"], 1)
        self.assertEqual(resumo["linhas_arquivo"], 1)
        self.assertEqual(resumo["linhas_janela"], 1)
        rel = RelatorioFPD.objects.get(parceiro=self.pdv)
        self.assertEqual(rel.total_abertas, 1)
        self.assertIn("Relatório FPD", rel.mensagem)
        self.assertIn("📊", rel.mensagem)
        self.assertIn("🗓️", rel.mensagem)

    def test_fpd_ignora_fora_janela_com_aviso(self):
        mes_ok = timezone.localdate().strftime("%m/%Y")
        mes_velho = (timezone.localdate().replace(day=1) - timedelta(days=120)).strftime("%m/%Y")
        arquivo = _xlsx(
            [
                ["APOLO", mes_ok, "Aberta", "15 a 30 Dias", "FPD"],
                ["APOLO", mes_velho, "Aberta", "15 a 30 Dias", "FPD"],
            ],
            ["APELIDO", "REF_VENCTO", "SITUACAO_FATURA_MENSAL", "FAIXA", "INDICADOR"],
        )
        lote = LoteImportacao.objects.create(tipo="fpd", arquivo_nome="janela.xlsx", ok=True)
        resumo = processar_fpd(arquivo, "janela.xlsx", lote)
        self.assertEqual(resumo["linhas_arquivo"], 2)
        self.assertEqual(resumo["linhas_janela"], 1)
        self.assertIn("fora da janela", resumo["aviso"])
        self.assertEqual(RelatorioFPD.objects.get(parceiro=self.pdv).total_faturas, 1)

    def test_fpd_formato_bi(self):
        anomes = float(timezone.localdate().strftime("%Y%m"))
        arquivo = _xlsx(
            [["APOLO", anomes, "ABERTA", "0 A 15 DIAS", "FPD"]],
            ["nm_pdv_rel", "MES_VENC", "DS_SIT_FATURA", "FAIXA", "INDICADOR"],
        )
        lote = LoteImportacao.objects.create(tipo="fpd", arquivo_nome="fpd-bi.xlsx", ok=True)
        resumo = processar_fpd(arquivo, "fpd-bi.xlsx", lote)
        self.assertEqual(resumo["pdvs"], 1)
        rel = RelatorioFPD.objects.get(parceiro=self.pdv)
        self.assertEqual(rel.total_abertas, 1)
        self.assertIn("10 a 15", rel.mensagem)
        self.assertTrue(rel.detalhes.get("base"))
        self.assertIn("mes_yyyymm", rel.detalhes["meses"][0])

    def test_fpd_planilha_e_email(self):
        from gestao.fpd_format import assunto_email_fpd, html_email_fpd, planilha_fpd
        from openpyxl import load_workbook

        mes = timezone.localdate().strftime("%m/%Y")
        yyyymm = timezone.localdate().strftime("%Y%m")
        arquivo = _xlsx(
            [
                ["APOLO", mes, "Aberta", "15 a 30 Dias", "FPD", "1001"],
                ["APOLO", mes, "Paga", "0 A 15 DIAS", "FPD", "1001"],
            ],
            ["APELIDO", "REF_VENCTO", "SITUACAO_FATURA_MENSAL", "FAIXA", "INDICADOR", "cd_rede"],
        )
        lote = LoteImportacao.objects.create(tipo="fpd", arquivo_nome="f2.xlsx", ok=True)
        processar_fpd(arquivo, "f2.xlsx", lote)
        rel = RelatorioFPD.objects.get(parceiro=self.pdv)
        dados, nome = planilha_fpd(rel)
        wb = load_workbook(BytesIO(dados))
        self.assertIn("Planilha1", wb.sheetnames)
        self.assertIn("BASE_PRE_FPD_ABERTO", wb.sheetnames)
        self.assertEqual(wb["Planilha1"]["A1"].value, "MÊS FATURA")
        self.assertEqual(
            wb["Planilha1"]["B1"].value,
            f"{yyyymm[4:6]}/{yyyymm[:4]}",
        )
        self.assertIn("FATURAS_ABERTAS", nome)
        self.assertIn("1001", assunto_email_fpd(rel))
        html = html_email_fpd(rel)
        self.assertIn("Faixas e Quantidades", html)
        self.assertIn("APOLO", html)
        self.assertIn(f"{yyyymm[4:6]}/{yyyymm[:4]}", html)

    def test_fpd_planilha_datas_no_padrao_brasileiro(self):
        from gestao.fpd_format import planilha_fpd
        from openpyxl import load_workbook

        lote = LoteImportacao.objects.create(tipo="fpd", arquivo_nome="datas.xlsx", ok=True)
        rel = RelatorioFPD.objects.create(
            lote=lote,
            parceiro=self.pdv,
            pdv_nome="APOLO",
            indicador="FPD",
            segmento="todos",
            percentual=50,
            total_faturas=2,
            total_abertas=1,
            mensagem="DATAS",
            detalhes={
                "meses": [
                    {
                        "mes": "Out/2026",
                        "mes_yyyymm": "202610",
                        "total": 2,
                        "pagas": 1,
                        "abertas": 1,
                        "perc_aberto": 50.0,
                        "faixas": {},
                    }
                ],
                "base_colunas": [
                    "NR_FATURA",
                    "MES_EMISSAO",
                    "DT_GERACAO_FATURA",
                    "REF_VENCTO",
                    "DT_VENC_ORIG",
                    "DT_PAGAMENTO",
                    "dt_ativacao_particao",
                ],
                "base": [
                    {
                        "NR_FATURA": 13357752466,
                        "MES_EMISSAO": 202610,
                        "DT_GERACAO_FATURA": "2026-10-05 00:00:00",
                        "REF_VENCTO": 202610,
                        "DT_VENC_ORIG": "2026-10-30 00:00:00",
                        "DT_PAGAMENTO": None,
                        "dt_ativacao_particao": "2026-10-05 00:00:00",
                    }
                ],
            },
        )
        dados, _nome = planilha_fpd(rel)
        wb = load_workbook(BytesIO(dados))
        ws = wb["BASE_PRE_FPD_ABERTO"]
        cabecalhos = [c.value for c in next(ws.iter_rows(min_row=1, max_row=1))]
        linha = [c.value for c in next(ws.iter_rows(min_row=2, max_row=2))]
        valores = dict(zip(cabecalhos, linha))
        self.assertEqual(valores["MES_EMISSAO"], "10/2026")
        self.assertEqual(valores["REF_VENCTO"], "10/2026")
        self.assertEqual(valores["DT_GERACAO_FATURA"], "05/10/2026")
        self.assertEqual(valores["DT_VENC_ORIG"], "30/10/2026")
        self.assertEqual(valores["dt_ativacao_particao"], "05/10/2026")
        self.assertIsNone(valores["DT_PAGAMENTO"])
        self.assertEqual(wb["Planilha1"]["B1"].value, "10/2026")

    def test_mes_tratar_e_visao_fpd(self):
        from gestao.fpd_format import mes_tratar_yyyymm, meses_janela_yyyymm, visao_fpd

        self.assertEqual(mes_tratar_yyyymm(date(2026, 9, 16)), "202607")
        self.assertEqual(mes_tratar_yyyymm(date(2026, 1, 10)), "202511")
        self.assertEqual(
            meses_janela_yyyymm(date(2026, 9, 16)), ["202607", "202608", "202609"]
        )
        lote = LoteImportacao.objects.create(tipo="fpd", arquivo_nome="v.xlsx", ok=True)
        rel = RelatorioFPD.objects.create(
            lote=lote,
            parceiro=self.pdv,
            pdv_nome="APOLO",
            indicador="FPD",
            segmento="todos",
            percentual=50,
            total_faturas=18,
            total_abertas=7,
            mensagem="CONSOLIDADO",
            detalhes={
                "meses": [
                    {
                        "mes": "Mai/2026",
                        "mes_yyyymm": "202605",
                        "total": 10,
                        "pagas": 9,
                        "abertas": 1,
                        "perc_aberto": 10.0,
                        "faixas": {},
                    },
                    {
                        "mes": "Jul/2026",
                        "mes_yyyymm": "202607",
                        "total": 8,
                        "pagas": 2,
                        "abertas": 6,
                        "perc_aberto": 75.0,
                        "faixas": {"15 a 30 Dias": 6},
                    },
                ]
            },
        )
        jul = visao_fpd(rel, "202607")
        self.assertEqual(jul["abertas"], 6)
        self.assertEqual(jul["total"], 8)
        self.assertAlmostEqual(jul["percentual"], 75.0)
        self.assertIn("Jul/2026", jul["mensagem"])
        self.assertNotIn("Mai/2026", jul["mensagem"])
        self.assertIsNone(visao_fpd(rel, "202601"))
        legado = RelatorioFPD.objects.create(
            lote=lote,
            parceiro=self.pdv,
            pdv_nome="APOLO LEGADO",
            indicador="SPD",
            segmento="todos",
            percentual=10,
            total_faturas=10,
            total_abertas=1,
            mensagem="LEGADO",
            detalhes={},
        )
        vis_legado = visao_fpd(legado, "202607")
        self.assertEqual(vis_legado["mensagem"], "LEGADO")
        self.assertEqual(vis_legado["abertas"], 1)

    def test_fpd_reimport_nao_duplica_pdv(self):
        mes = timezone.localdate().strftime("%m/%Y")
        lote1 = LoteImportacao.objects.create(tipo="fpd", arquivo_nome="f1.xlsx", ok=True)
        lote2 = LoteImportacao.objects.create(tipo="fpd", arquivo_nome="f2.xlsx", ok=True)
        for lote, abertas in ((lote1, "Aberta"), (lote2, "Paga")):
            arquivo = _xlsx(
                [["APOLO", mes, abertas, "15 a 30 Dias", "FPD"]],
                ["APELIDO", "REF_VENCTO", "SITUACAO_FATURA_MENSAL", "FAIXA", "INDICADOR"],
            )
            processar_fpd(arquivo, f"{lote.id}.xlsx", lote)
        self.assertEqual(RelatorioFPD.objects.filter(parceiro=self.pdv).count(), 1)

    def test_fpd_atualiza_progresso_no_lote(self):
        mes = timezone.localdate().strftime("%m/%Y")
        lote = LoteImportacao.objects.create(
            tipo="fpd",
            arquivo_nome="prog.xlsx",
            ok=False,
            resumo={"status": "processando", "progresso": 0, "etapa": "Na fila…"},
        )
        processar_fpd(
            _xlsx(
                [["APOLO", mes, "Aberta", "15 a 30 Dias", "FPD"]],
                ["APELIDO", "REF_VENCTO", "SITUACAO_FATURA_MENSAL", "FAIXA", "INDICADOR"],
            ),
            "prog.xlsx",
            lote,
        )
        lote.refresh_from_db()
        self.assertEqual(lote.resumo.get("progresso"), 99)
        self.assertIn("Finalizando", lote.resumo.get("etapa") or "")

    def test_fpd_status_api(self):
        user = get_user_model().objects.create_user("fpdstatus", password="x")
        PerfilStaff.objects.create(user=user, papel=PerfilStaff.Papel.ESPECIALISTA)
        LoteImportacao.objects.create(
            tipo="fpd",
            arquivo_nome="x.xlsx",
            ok=False,
            resumo={"status": "processando", "progresso": 40, "etapa": "PDVs 10/20"},
            criado_por=user,
        )
        self.client.force_login(user)
        resp = self.client.get(reverse("gestao_fpd_status"))
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["pending"])
        self.assertEqual(data["progresso"], 40)
        self.assertIn("PDVs", data["etapa"])

    def test_osab_status_api(self):
        user = get_user_model().objects.create_user("osabstatus", password="x")
        PerfilStaff.objects.create(user=user, papel=PerfilStaff.Papel.ESPECIALISTA)
        LoteImportacao.objects.create(
            tipo="osab",
            arquivo_nome="osab.xlsx",
            ok=False,
            resumo={"status": "processando", "progresso": 55, "etapa": "Gravando vendas 1000/2000"},
            criado_por=user,
        )
        self.client.force_login(user)
        resp = self.client.get(reverse("gestao_osab_status"))
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["pending"])
        self.assertEqual(data["progresso"], 55)
        self.assertIn("Gravando", data["etapa"])

    def test_fpd_base_grande_nao_apaga_indicador_ausente(self):
        """Base nacional com só SPD na janela não pode sumir com o FPD da carteira."""
        mes = timezone.localdate().strftime("%m/%Y")
        lote_fpd = LoteImportacao.objects.create(tipo="fpd", arquivo_nome="carteira.xlsx", ok=True)
        processar_fpd(
            _xlsx(
                [["APOLO", mes, "Aberta", "15 a 30 Dias", "FPD"]],
                ["APELIDO", "REF_VENCTO", "SITUACAO_FATURA_MENSAL", "FAIXA", "INDICADOR"],
            ),
            "carteira.xlsx",
            lote_fpd,
        )
        self.assertTrue(
            RelatorioFPD.objects.filter(parceiro=self.pdv, indicador="FPD").exists()
        )
        lote_spd = LoteImportacao.objects.create(tipo="fpd", arquivo_nome="nacional.xlsx", ok=True)
        processar_fpd(
            _xlsx(
                [["APOLO", mes, "Aberta", "15 a 30 Dias", "SPD"]],
                ["APELIDO", "REF_VENCTO", "SITUACAO_FATURA_MENSAL", "FAIXA", "INDICADOR"],
            ),
            "nacional.xlsx",
            lote_spd,
        )
        self.assertTrue(
            RelatorioFPD.objects.filter(parceiro=self.pdv, indicador="FPD").exists()
        )
        self.assertTrue(
            RelatorioFPD.objects.filter(parceiro=self.pdv, indicador="SPD").exists()
        )

    def test_fpd_pdv_ausente_na_base_mantem_relatorio(self):
        mes = timezone.localdate().strftime("%m/%Y")
        outro = Parceiro.objects.create(codigo_pdv="99", nome="OUTRO PDV")
        lote1 = LoteImportacao.objects.create(tipo="fpd", arquivo_nome="a.xlsx", ok=True)
        processar_fpd(
            _xlsx(
                [
                    ["APOLO", mes, "Aberta", "15 a 30 Dias", "FPD"],
                    ["OUTRO PDV", mes, "Aberta", "15 a 30 Dias", "FPD"],
                ],
                ["APELIDO", "REF_VENCTO", "SITUACAO_FATURA_MENSAL", "FAIXA", "INDICADOR"],
            ),
            "a.xlsx",
            lote1,
        )
        lote2 = LoteImportacao.objects.create(tipo="fpd", arquivo_nome="b.xlsx", ok=True)
        processar_fpd(
            _xlsx(
                [["OUTRO PDV", mes, "Paga", "0 A 15 DIAS", "FPD"]],
                ["APELIDO", "REF_VENCTO", "SITUACAO_FATURA_MENSAL", "FAIXA", "INDICADOR"],
            ),
            "b.xlsx",
            lote2,
        )
        self.assertEqual(
            RelatorioFPD.objects.get(parceiro=self.pdv, indicador="FPD").total_abertas, 1
        )
        self.assertEqual(
            RelatorioFPD.objects.get(parceiro=outro, indicador="FPD").total_abertas, 0
        )

    def test_fpd_gera_spd_tpd_e_segmentos(self):
        mes = timezone.localdate().strftime("%m/%Y")
        arquivo = _xlsx(
            [
                ["APOLO", mes, "Aberta", "15 a 30 Dias", "FPD", "Varejo"],
                ["APOLO", mes, "Paga", "0 A 15 DIAS", "FPD", "Empresarial"],
                ["APOLO", mes, "Aberta", "15 a 30 Dias", "SPD", "Varejo"],
                ["APOLO", mes, "Aberta", "30 a 45 Dias", "TPD", "Empresarial"],
            ],
            [
                "APELIDO",
                "REF_VENCTO",
                "SITUACAO_FATURA_MENSAL",
                "FAIXA",
                "INDICADOR",
                "nm_seg",
            ],
        )
        lote = LoteImportacao.objects.create(tipo="fpd", arquivo_nome="mix.xlsx", ok=True)
        resumo = processar_fpd(arquivo, "mix.xlsx", lote)
        self.assertEqual(resumo["pdvs"], 1)
        self.assertEqual(resumo["relatorios"], 7)
        fpd_todos = RelatorioFPD.objects.get(
            parceiro=self.pdv, indicador="FPD", segmento="todos"
        )
        self.assertEqual(fpd_todos.total_faturas, 2)
        self.assertEqual(fpd_todos.total_abertas, 1)
        self.assertIn("Primeira fatura", fpd_todos.mensagem)
        fpd_emp = RelatorioFPD.objects.get(
            parceiro=self.pdv, indicador="FPD", segmento="empresarial"
        )
        self.assertEqual(fpd_emp.total_abertas, 0)
        self.assertIn("Empresarial", fpd_emp.mensagem)
        spd_var = RelatorioFPD.objects.get(
            parceiro=self.pdv, indicador="SPD", segmento="varejo"
        )
        self.assertEqual(spd_var.total_abertas, 1)
        self.assertIn("Segunda fatura", spd_var.mensagem)
        self.assertFalse(
            RelatorioFPD.objects.filter(
                parceiro=self.pdv, indicador="SPD", segmento="empresarial"
            ).exists()
        )
        tpd_emp = RelatorioFPD.objects.get(
            parceiro=self.pdv, indicador="TPD", segmento="empresarial"
        )
        self.assertEqual(tpd_emp.total_abertas, 1)
        self.assertIn("Terceira fatura", tpd_emp.mensagem)
        self.assertIn("TPD consolidado · Empresarial", tpd_emp.mensagem)

    def test_fpd_pdv_inativo_nao_entra_no_prefixo_de_outro(self):
        mes = timezone.localdate().strftime("%m/%Y")
        js = Parceiro.objects.create(codigo_pdv="1069206", nome="JS TELECOM")
        Parceiro.objects.create(
            codigo_pdv="1069560",
            nome="JS TELECOM SC",
            ativo=False,
        )
        arquivo = _xlsx(
            [
                ["JS TELECOM", mes, "Aberta", "15 a 30 Dias", "FPD"],
                ["JS TELECOM SC", mes, "Aberta", "15 a 30 Dias", "FPD"],
                ["JS TELECOM SC", mes, "Paga", "0 A 15 DIAS", "FPD"],
            ],
            ["APELIDO", "REF_VENCTO", "SITUACAO_FATURA_MENSAL", "FAIXA", "INDICADOR"],
        )
        lote = LoteImportacao.objects.create(tipo="fpd", arquivo_nome="js.xlsx", ok=True)
        resumo = processar_fpd(arquivo, "js.xlsx", lote)
        self.assertEqual(resumo["pdvs"], 1)
        self.assertIn("JS TELECOM SC", resumo["sem_parceiro"])
        rel = RelatorioFPD.objects.get(parceiro=js, indicador="FPD", segmento="todos")
        self.assertEqual(rel.pdv_nome, "JS TELECOM")
        self.assertEqual(rel.total_faturas, 1)
        self.assertFalse(
            RelatorioFPD.objects.filter(parceiro=js, pdv_nome="JS TELECOM SC").exists()
        )

    def test_parse_periodo_yyyymm_float(self):
        from gestao.pipelines.fpd import _parse_periodo

        self.assertEqual(str(_parse_periodo(202608.0)), "2026-08")
        self.assertEqual(str(_parse_periodo(202608)), "2026-08")
        self.assertEqual(str(_parse_periodo("08/2026")), "2026-08")
        anomes = int(timezone.localdate().strftime("%Y%m"))
        arquivo = _xlsx(
            [["APOLO", anomes, "VOL", 0, "residencial", "preço"]],
            ["DESC_APELIDO", "ANOMES_GROSS", "TP_RETIRADA", "FLG_MEI", "NM_SEG", "DS_MOTIVO_RETIRADA"],
        )
        resumo = processar_churn(arquivo, "c.xlsx")
        self.assertEqual(resumo["pdvs"], 1)
        h = HistoricoChurn.objects.get(parceiro=self.pdv, anomes_gross=anomes)
        self.assertEqual(h.churn, 1)
        self.assertEqual(h.gross, 10)
        self.assertIn("📉", h.mensagem)
        self.assertIn("💰", h.mensagem)

    def test_churn_nao_apaga_pdv_fora_do_arquivo(self):
        outro = Parceiro.objects.create(codigo_pdv="2", nome="OUTRO PDV")
        HistoricoChurn.objects.create(
            data_analise=timezone.localdate(),
            parceiro=outro,
            pdv_nome=outro.nome,
            anomes_gross=int(timezone.localdate().strftime("%Y%m")),
            gross=5,
            churn=1,
            taxa_churn=20,
            remanescentes=4,
            bonus_m10=600,
            mensagem="churn do outro",
        )
        anomes = int(timezone.localdate().strftime("%Y%m"))
        arquivo = _xlsx(
            [["APOLO", anomes, "VOL", 0, "residencial", "preço"]],
            [
                "DESC_APELIDO",
                "ANOMES_GROSS",
                "TP_RETIRADA",
                "FLG_MEI",
                "NM_SEG",
                "DS_MOTIVO_RETIRADA",
            ],
        )
        processar_churn(arquivo, "c.xlsx")
        self.assertTrue(
            HistoricoChurn.objects.filter(
                parceiro=outro, mensagem="churn do outro"
            ).exists()
        )
        self.assertTrue(HistoricoChurn.objects.filter(parceiro=self.pdv).exists())

    def test_planilha_churn_tem_resumo_base_e_marcacao_mx(self):
        from io import BytesIO
        from openpyxl import load_workbook
        from gestao.periodo import rotulo_mx
        from gestao.planilhas import planilha_churn

        anomes = int(timezone.localdate().strftime("%Y%m"))
        from dateutil.relativedelta import relativedelta

        anomes_m3 = int((timezone.localdate() - relativedelta(months=3)).strftime("%Y%m"))
        arquivo = _xlsx(
            [
                ["APOLO", anomes_m3, "VOL", 0, "residencial", "preço"],
                ["APOLO", anomes_m3, "INVOL", 0, "residencial", "mudança"],
                ["APOLO", anomes, "VOL", 0, "residencial", "preço"],
            ],
            [
                "DESC_APELIDO",
                "ANOMES_GROSS",
                "TP_RETIRADA",
                "FLG_MEI",
                "NM_SEG",
                "DS_MOTIVO_RETIRADA",
            ],
        )
        processar_churn(arquivo, "c.xlsx")
        msg_row = HistoricoChurn.objects.filter(parceiro=self.pdv).exclude(mensagem="").first()
        self.assertIsNotNone(msg_row)
        self.assertGreaterEqual(len(msg_row.detalhes or []), 2)
        self.assertTrue(any(d.get("CLASSIFICACAO") == "VOL" for d in msg_row.detalhes))
        self.assertTrue(any(d.get("CLASSIFICACAO") == "NAO_VOL" for d in msg_row.detalhes))
        self.assertEqual(rotulo_mx(anomes_m3, msg_row.data_analise), "M3")

        dados, nome = planilha_churn(self.pdv)
        self.assertTrue(nome.endswith(".xlsx"))
        wb = load_workbook(BytesIO(dados))
        self.assertIn("Resumo", wb.sheetnames)
        self.assertIn("Base detalhada", wb.sheetnames)
        self.assertIn("M3", wb.sheetnames)
        resumo = wb["Resumo"]
        headers = [c.value for c in resumo[1]]
        self.assertIn("Marcação", headers)
        self.assertIn("VOL", headers)
        self.assertIn("NÃO VOL", headers)

    def test_churn_grupo_omite_simulador_e_empresario_mantem(self):
        from io import BytesIO
        from unittest.mock import patch

        from openpyxl import load_workbook

        from gestao.messaging.envio import (
            destinos_churn_empresarios,
            destinos_churn_grupos,
            enviar_churn_pdv,
        )
        from gestao.models import Destinatario
        from gestao.pipelines.churn import mensagem_churn_sem_simulador
        from gestao.planilhas import planilha_churn
        from tickets.models import ContatoParceiro

        mensagem = (
            "📉 *Relatório de Churn - APOLO*\n\n"
            "🗓️ *Safra:* 12/2026 (M0)\n"
            "   - Instalados (Gross): *169*\n"
            "   - *Bônus potencial [164] x [R$ 150,00]:* R$ 24.600,00\n\n"
            "💰 *Bônus potencial total:* R$ 24.600,00\n"
            "⚠️ _Valores simulados. Elegibilidade exige adimplência e sem downgrade._"
        )
        limpa = mensagem_churn_sem_simulador(mensagem)
        self.assertIn("Instalados (Gross)", limpa)
        self.assertNotIn("Bônus potencial", limpa)
        self.assertNotIn("Valores simulados", limpa)

        HistoricoChurn.objects.create(
            parceiro=self.pdv,
            pdv_nome=self.pdv.nome,
            data_analise=timezone.localdate(),
            anomes_gross=202612,
            gross=169,
            churn=5,
            taxa_churn=3,
            remanescentes=164,
            bonus_m10=24600,
            mensagem=mensagem,
        )
        ContatoParceiro.objects.create(
            parceiro=self.pdv,
            nome="Dono Apolo",
            telefone="31988887777",
            cargo=ContatoParceiro.Cargo.EMPRESARIO,
        )
        Destinatario.objects.create(
            parceiro=self.pdv,
            nome="Grupo Apolo",
            jid="120363grupo@g.us",
            tipo=Destinatario.TipoDestino.GRUPO,
            envio_churn=True,
        )
        Destinatario.objects.create(
            parceiro=self.pdv,
            nome="Especialista: Ana",
            jid="5531999999999",
            tipo=Destinatario.TipoDestino.INDIVIDUAL,
            envio_churn=True,
        )
        self.assertEqual(
            [d.jid for d in destinos_churn_empresarios(self.pdv)],
            ["5531988887777"],
        )
        self.assertEqual(
            [d.jid for d in destinos_churn_grupos(None, self.pdv)],
            ["120363grupo@g.us"],
        )

        dados_grupo, _ = planilha_churn(self.pdv, incluir_bonus=False)
        headers = [c.value for c in load_workbook(BytesIO(dados_grupo))["Resumo"][1]]
        self.assertNotIn("Bônus potencial", headers)
        dados_emp, _ = planilha_churn(self.pdv)
        headers_emp = [c.value for c in load_workbook(BytesIO(dados_emp))["Resumo"][1]]
        self.assertIn("Bônus potencial", headers_emp)

        enviados = []

        def _fake_enviar(**kwargs):
            enviados.append(kwargs)
            from gestao.messaging.envio import ResumoEnvio

            return ResumoEnvio(enviados=1)

        with patch("gestao.messaging.envio._enviar_com_anexo", side_effect=_fake_enviar):
            enviar_churn_pdv(self.pdv, publico="empresario")
            enviar_churn_pdv(self.pdv, publico="grupos")
        self.assertEqual(len(enviados), 2)
        self.assertIn("Bônus potencial", enviados[0]["mensagem"])
        self.assertEqual([d.jid for d in enviados[0]["destinos"]], ["5531988887777"])
        self.assertNotIn("Bônus potencial", enviados[1]["mensagem"])
        self.assertEqual([d.jid for d in enviados[1]["destinos"]], ["120363grupo@g.us"])

    def test_resumo_capilaridade_tem_icones(self):
        from gestao.periodo import periodo_ativo
        from gestao.relatorios import resumo_geral

        ano, mes = periodo_ativo()
        txt = resumo_geral([self.pdv], ano, mes)
        self.assertIn("📊", txt)
        self.assertIn("🎯", txt)
        self.assertIn("🟢", txt)

    def test_documento_capilaridade_word(self):
        from gestao.periodo import periodo_ativo
        from gestao.word_export import documento_capilaridade_word

        ano, mes = periodo_ativo()
        dados, nome = documento_capilaridade_word([self.pdv], ano, mes)
        self.assertTrue(nome.endswith(".docx"))
        self.assertGreater(len(dados), 1000)
        self.assertEqual(dados[:2], b"PK")  # zip/docx


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    }
)
class GestaoViewsTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.gestor = User.objects.create_superuser("gestor", "g@x.com", "x")
        PerfilStaff.objects.create(user=self.gestor, papel=PerfilStaff.Papel.GESTOR)

    def test_hub_exige_login(self):
        r = self.client.get(reverse("gestao_hub"))
        self.assertEqual(r.status_code, 302)

    def test_hub_gestor(self):
        self.client.force_login(self.gestor)
        r = self.client.get(reverse("gestao_hub"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Gestão de bases")
        self.assertContains(r, "table-importacoes")

    def test_salvar_periodo(self):
        self.client.force_login(self.gestor)
        r = self.client.post(reverse("gestao_hub"), {"action": "periodo", "ano": 2026, "mes": 8})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(periodo_ativo(), (2026, 8))

    def test_paginas_gestao(self):
        self.client.force_login(self.gestor)
        for nome in (
            "gestao_sysmap",
            "gestao_osab",
            "gestao_resultados",
            "gestao_capilaridade",
            "gestao_fpd",
            "gestao_churn",
            "gestao_configs",
            "gestao_destinatarios",
            "gestao_whatsapp",
            "gestao_envios",
        ):
            r = self.client.get(reverse(nome))
            self.assertEqual(r.status_code, 200, nome)
        cap = self.client.get(reverse("gestao_capilaridade"))
        self.assertContains(cap, "Filtros")
        self.assertContains(cap, 'name="tt"')
        self.assertContains(cap, "VENDEDOR EXTERNO")
        self.assertContains(cap, "Meus parceiros")
        self.assertContains(cap, "Outros especialistas")
        self.assertContains(cap, "Baixar Word")
        sysmap = self.client.get(reverse("gestao_sysmap"))
        self.assertContains(sysmap, "Sysmap / Supply")
        self.assertContains(sysmap, "Importar Sysmap")
        cap = self.client.get(reverse("gestao_capilaridade"))
        self.assertContains(cap, "Sysmap")

    def test_export_capilaridade_word(self):
        Parceiro.objects.create(
            codigo_pdv="WORD1", nome="PDV Word Cap", especialista=self.gestor
        )
        self.client.force_login(self.gestor)
        r = self.client.get(reverse("gestao_capilaridade") + "?export=word&escopo=meus")
        self.assertEqual(r.status_code, 200)
        self.assertIn(
            "wordprocessingml.document",
            r["Content-Type"],
        )
        self.assertTrue(r.content.startswith(b"PK"))
        self.assertIn(".docx", r["Content-Disposition"])

    def test_fpd_abas_indicador_e_segmento(self):
        pdv = Parceiro.objects.create(
            codigo_pdv="fpd1", nome="APOLO FPD", especialista=self.gestor
        )
        lote = LoteImportacao.objects.create(tipo="fpd", arquivo_nome="f.xlsx", ok=True)
        RelatorioFPD.objects.create(
            lote=lote,
            parceiro=pdv,
            pdv_nome="APOLO FPD",
            indicador="FPD",
            segmento="todos",
            percentual=10,
            total_faturas=10,
            total_abertas=1,
            mensagem="CARD FPD TODOS",
        )
        RelatorioFPD.objects.create(
            lote=lote,
            parceiro=pdv,
            pdv_nome="APOLO FPD",
            indicador="SPD",
            segmento="empresarial",
            percentual=40,
            total_faturas=5,
            total_abertas=2,
            mensagem="CARD SPD EMPRESARIAL",
        )
        self.client.force_login(self.gestor)
        padrao = self.client.get(reverse("gestao_fpd"))
        self.assertContains(padrao, "CARD FPD TODOS")
        self.assertNotContains(padrao, "CARD SPD EMPRESARIAL")
        self.assertContains(padrao, ">SPD<")
        self.assertContains(padrao, "Empresarial")
        spd = self.client.get(
            reverse("gestao_fpd"),
            {"indicador": "SPD", "segmento": "empresarial"},
        )
        self.assertContains(spd, "CARD SPD EMPRESARIAL")
        self.assertNotContains(spd, "CARD FPD TODOS")
        self.assertContains(spd, "Segunda fatura")

    @override_settings(SMTP_HOST="smtp.test", SMTP_FROM="from@test.com")
    def test_fpd_filtra_parceiro_e_envia_email(self):
        from unittest.mock import patch

        from gestao.messaging.envio import ResumoEnvio

        pdv = Parceiro.objects.create(
            codigo_pdv="fpd1", nome="APOLO FPD", especialista=self.gestor
        )
        outro = Parceiro.objects.create(
            codigo_pdv="fpd2", nome="INOVA FPD", especialista=self.gestor
        )
        lote = LoteImportacao.objects.create(tipo="fpd", arquivo_nome="f.xlsx", ok=True)
        RelatorioFPD.objects.create(
            lote=lote,
            parceiro=pdv,
            pdv_nome="APOLO FPD",
            indicador="FPD",
            segmento="todos",
            percentual=10,
            total_faturas=10,
            total_abertas=1,
            mensagem="CARD APOLO",
        )
        RelatorioFPD.objects.create(
            lote=lote,
            parceiro=outro,
            pdv_nome="INOVA FPD",
            indicador="FPD",
            segmento="todos",
            percentual=20,
            total_faturas=8,
            total_abertas=2,
            mensagem="CARD INOVA",
        )
        self.client.force_login(self.gestor)
        lista = self.client.get(reverse("gestao_fpd"))
        self.assertContains(lista, "CARD APOLO")
        self.assertContains(lista, "CARD INOVA")
        self.assertContains(lista, "Importar FPD")
        self.assertContains(lista, "E-mail todos")
        um = self.client.get(reverse("gestao_fpd"), {"pdv": str(pdv.id)})
        self.assertContains(um, "CARD APOLO")
        self.assertNotContains(um, "CARD INOVA")
        self.assertContains(um, "Ver todos")
        with patch(
            "gestao.views.enviar_fpd_pdv",
            return_value=ResumoEnvio(enviados=1, detalhes=["ok"]),
        ) as mock_env:
            r = self.client.post(
                reverse("gestao_fpd"),
                {
                    "action": "enviar_email_pdv",
                    "parceiro": str(pdv.id),
                    "indicador": "FPD",
                    "segmento": "todos",
                    "pdv": str(pdv.id),
                },
            )
        self.assertEqual(r.status_code, 302)
        mock_env.assert_called_once()
        kwargs = mock_env.call_args.kwargs
        self.assertEqual(kwargs.get("canal"), "email")
        self.assertEqual(kwargs.get("indicador"), "FPD")
        from gestao.fpd_format import mes_tratar_yyyymm

        self.assertEqual(kwargs.get("mes_venc"), mes_tratar_yyyymm())

    def test_fpd_filtra_mes_venc(self):
        from gestao.fpd_format import mes_tratar_yyyymm, meses_janela_yyyymm, rotulo_mes_venc

        tratar = mes_tratar_yyyymm()
        outro = next(m for m in meses_janela_yyyymm() if m != tratar)
        pdv = Parceiro.objects.create(
            codigo_pdv="fpd-mes", nome="APOLO MES", especialista=self.gestor
        )
        so_antigo = Parceiro.objects.create(
            codigo_pdv="fpd-old", nome="PDV ANTIGO", especialista=self.gestor
        )
        legado = Parceiro.objects.create(
            codigo_pdv="fpd-leg", nome="PDV LEGADO", especialista=self.gestor
        )
        lote = LoteImportacao.objects.create(tipo="fpd", arquivo_nome="m.xlsx", ok=True)
        RelatorioFPD.objects.create(
            lote=lote,
            parceiro=pdv,
            pdv_nome="APOLO MES",
            indicador="FPD",
            segmento="todos",
            percentual=50,
            total_faturas=18,
            total_abertas=7,
            mensagem="CARD CONSOLIDADO",
            detalhes={
                "meses": [
                    {
                        "mes": rotulo_mes_venc(outro),
                        "mes_yyyymm": outro,
                        "total": 10,
                        "pagas": 9,
                        "abertas": 1,
                        "perc_aberto": 10.0,
                        "faixas": {},
                    },
                    {
                        "mes": rotulo_mes_venc(tratar),
                        "mes_yyyymm": tratar,
                        "total": 8,
                        "pagas": 2,
                        "abertas": 6,
                        "perc_aberto": 75.0,
                        "faixas": {"15 a 30 Dias": 6},
                    },
                ]
            },
        )
        RelatorioFPD.objects.create(
            lote=lote,
            parceiro=so_antigo,
            pdv_nome="PDV ANTIGO",
            indicador="FPD",
            segmento="todos",
            percentual=90,
            total_faturas=5,
            total_abertas=5,
            mensagem="CARD ANTIGO",
            detalhes={
                "meses": [
                    {
                        "mes": "Jan/2020",
                        "mes_yyyymm": "202001",
                        "total": 5,
                        "pagas": 0,
                        "abertas": 5,
                        "perc_aberto": 100.0,
                        "faixas": {},
                    }
                ]
            },
        )
        RelatorioFPD.objects.create(
            lote=lote,
            parceiro=legado,
            pdv_nome="PDV LEGADO",
            indicador="FPD",
            segmento="todos",
            percentual=10,
            total_faturas=10,
            total_abertas=1,
            mensagem="CARD LEGADO",
            detalhes={},
        )
        self.client.force_login(self.gestor)
        padrao = self.client.get(reverse("gestao_fpd"))
        self.assertEqual(padrao.context["mes_venc"], tratar)
        self.assertContains(padrao, 'name="mes"')
        self.assertContains(padrao, "MES_VENC")
        self.assertContains(padrao, "CARD LEGADO")
        self.assertNotContains(padrao, "CARD ANTIGO")
        ids_padrao = [r.parceiro_id for r in padrao.context["relatorios"]]
        self.assertIn(pdv.id, ids_padrao)
        self.assertIn(legado.id, ids_padrao)
        self.assertNotIn(so_antigo.id, ids_padrao)
        apolo = next(r for r in padrao.context["relatorios"] if r.parceiro_id == pdv.id)
        self.assertEqual(apolo.visao_abertas, 6)
        self.assertEqual(apolo.visao_total, 8)
        self.assertAlmostEqual(apolo.visao_percentual, 75.0)
        outro_resp = self.client.get(reverse("gestao_fpd"), {"mes": outro})
        self.assertEqual(outro_resp.context["mes_venc"], outro)
        apolo_outro = next(
            r for r in outro_resp.context["relatorios"] if r.parceiro_id == pdv.id
        )
        self.assertEqual(apolo_outro.visao_abertas, 1)
        self.assertEqual(apolo_outro.visao_total, 10)
        self.assertContains(outro_resp, rotulo_mes_venc(outro))
        antigo = self.client.get(reverse("gestao_fpd"), {"mes": "202001"})
        ids_antigo = [r.parceiro_id for r in antigo.context["relatorios"]]
        self.assertIn(so_antigo.id, ids_antigo)
        self.assertNotIn(pdv.id, ids_antigo)
        self.assertIn(legado.id, ids_antigo)

    @override_settings(
        EVOLUTION_API_URL="https://evo.test",
        EVOLUTION_API_KEY="evo.key",
        EVOLUTION_INSTANCE_NAME="nio_gc_tickets",
    )
    def test_tarefas_tem_enviar_todos(self):
        self.client.force_login(self.gestor)
        r = self.client.get(reverse("gestao_tarefas"))
        self.assertContains(r, "Enviar todos (WhatsApp)")

    @override_settings(
        EVOLUTION_API_URL="https://evo.test",
        EVOLUTION_API_KEY="evo.key",
        EVOLUTION_INSTANCE_NAME="nio_gc_tickets",
    )
    def test_churn_pede_destino_empresario_ou_grupo(self):
        self.client.force_login(self.gestor)
        r = self.client.get(reverse("gestao_churn"))
        self.assertContains(r, "Enviar todos (WhatsApp)")
        self.assertContains(r, "Enviar para os empresários")
        self.assertContains(r, "Enviar para os grupos")
        envios = self.client.get(reverse("gestao_envios"))
        self.assertContains(envios, "Churn para empresários")
        self.assertContains(envios, "Churn para grupos")

    @override_settings(
        EVOLUTION_API_URL="https://evo.test",
        EVOLUTION_API_KEY="evo.key",
        EVOLUTION_INSTANCE_NAME="nio_gc_tickets",
    )
    def test_tarefas_enviar_todos_post(self):
        from unittest.mock import patch

        from gestao.messaging.envio import ResumoEnvio

        self.client.force_login(self.gestor)
        with patch(
            "gestao.views.enviar_tarefas_todos",
            return_value=ResumoEnvio(enviados=1, detalhes=["ok"]),
        ) as mock_env:
            r = self.client.post(reverse("gestao_tarefas"), {"action": "enviar_todos"})
        self.assertEqual(r.status_code, 302)
        mock_env.assert_called_once()

    def test_cadastrar_parceiros_da_osab(self):
        self.client.force_login(self.gestor)
        VendaOSAB.objects.create(
            pedido="Z1", pdv_nome="PDV NOVO OSAB", data_abertura=timezone.now()
        )
        osab = self.client.get(reverse("gestao_osab"))
        self.assertContains(osab, "Cadastrar PDVs que faltam")
        self.assertContains(osab, "PDV NOVO OSAB")
        r = self.client.post(
            reverse("gestao_osab"), {"action": "cadastrar_parceiros"}
        )
        self.assertEqual(r.status_code, 302)
        self.assertTrue(Parceiro.objects.filter(nome="PDV NOVO OSAB").exists())

    def test_osab_lista_um_relatorio_por_pdv(self):
        from gestao.models import HistoricoOSAB

        pdv = Parceiro.objects.create(
            codigo_pdv="dup1", nome="ALLVO TELECOM", especialista=self.gestor
        )
        HistoricoOSAB.objects.create(
            parceiro=pdv,
            descricao_pdv="ALLVO TELECOM",
            status="Sem metas",
            mensagem="snapshot ontem",
        )
        HistoricoOSAB.objects.create(
            parceiro=pdv,
            descricao_pdv="ALLVO TELECOM",
            status="Ok",
            mensagem="Relatório financeiro e desempenho",
        )
        self.client.force_login(self.gestor)
        html = self.client.get(reverse("gestao_osab")).content.decode()
        self.assertEqual(html.count('class="mask-card"'), 1)
        self.assertIn("Relatório financeiro e desempenho", html)
        self.assertNotIn("snapshot ontem", html)

    def test_paginas_especialista_sem_whatsapp_qr(self):
        User = get_user_model()
        spec = User.objects.create_user("specg", "sg@x.com", "x", is_staff=True)
        PerfilStaff.objects.create(user=spec, papel=PerfilStaff.Papel.ESPECIALISTA)
        self.client.force_login(spec)
        for nome in (
            "gestao_hub",
            "gestao_osab",
            "gestao_resultados",
            "gestao_capilaridade",
            "gestao_fpd",
            "gestao_churn",
            "gestao_comissionamento",
            "gestao_tarefas",
            "gestao_venda_indevida",
            "gestao_recompra",
            "gestao_configs",
            "gestao_envios",
        ):
            r = self.client.get(reverse(nome))
            self.assertEqual(r.status_code, 200, nome)
            self.assertContains(r, "Capilaridade")
            self.assertContains(r, "Meus parceiros")
        self.assertEqual(self.client.get(reverse("gestao_whatsapp")).status_code, 200)
        self.assertEqual(self.client.get(reverse("gestao_destinatarios")).status_code, 200)
        churn = self.client.get(reverse("gestao_churn"))
        self.assertEqual(churn.status_code, 200)

    def test_especialista_importa_bases(self):
        from gestao.periodo import periodo_ativo

        User = get_user_model()
        spec = User.objects.create_user("specimp", "si@x.com", "x", is_staff=True)
        PerfilStaff.objects.create(user=spec, papel=PerfilStaff.Papel.ESPECIALISTA)
        self.client.force_login(spec)
        self.assertContains(self.client.get(reverse("gestao_osab")), "Importar OSAB")
        self.assertContains(self.client.get(reverse("gestao_sysmap")), "Importar Sysmap")
        self.assertContains(self.client.get(reverse("gestao_fpd")), "Importar FPD")
        self.assertContains(self.client.get(reverse("gestao_tarefas")), "Importar tarefas")
        self.assertContains(
            self.client.get(reverse("gestao_configs") + "?aba=importar"),
            "Acompanhamento semanal",
        )
        r = self.client.post(
            reverse("gestao_hub"), {"action": "periodo", "ano": 2026, "mes": 7}
        )
        self.assertEqual(r.status_code, 302)
        self.assertEqual(periodo_ativo(), (2026, 7))
        bloqueado = self.client.post(
            reverse("gestao_configs"), {"action": "salvar_politica"}
        )
        self.assertEqual(bloqueado.status_code, 302)


class SyncWAClientTests(TestCase):
    def test_normalizar_numero_br(self):
        from gestao.messaging.syncwa import normalizar_destino, numero_para_evolution

        self.assertEqual(normalizar_destino("31999999999"), "5531999999999@s.whatsapp.net")
        self.assertEqual(normalizar_destino("5531999999999"), "5531999999999@s.whatsapp.net")
        self.assertEqual(normalizar_destino("120363@g.us"), "120363@g.us")
        self.assertEqual(numero_para_evolution("5531999999999@s.whatsapp.net"), "5531999999999")
        self.assertEqual(numero_para_evolution("120363418335765186@g.us"), "120363418335765186@g.us")

    @override_settings(
        EVOLUTION_API_URL="https://evo.test",
        EVOLUTION_API_KEY="evo.key",
        EVOLUTION_INSTANCE_NAME="nio_gc_tickets",
        N8N_OUTBOUND_WEBHOOK_URL="",
        SYNCWA_MODO_TESTE=False,
    )
    def test_enviar_documento_usa_base64_puro(self):
        import base64
        from unittest.mock import MagicMock, patch

        from gestao.messaging.syncwa import enviar_documento

        fake = MagicMock()
        fake.status_code = 200
        fake.json.return_value = {"key": {"id": "doc-1"}}
        with patch("gestao.messaging.syncwa.requests.post", return_value=fake) as post:
            result = enviar_documento(
                "5531999999999", conteudo=b"abc", file_name="Tarefas VISION.xlsx"
            )
        self.assertTrue(result.ok)
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["media"], base64.b64encode(b"abc").decode("ascii"))
        self.assertFalse(payload["media"].startswith("data:"))
        self.assertEqual(payload["fileName"], "Tarefas_VISION.xlsx")
        self.assertEqual(
            payload["mimetype"],
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        self.assertIn("/message/sendMedia/nio_gc_tickets", post.call_args.args[0])

    @override_settings(
        EVOLUTION_API_URL="https://evo.test",
        EVOLUTION_API_KEY="evo.key",
        EVOLUTION_INSTANCE_NAME="nio_gc_tickets",
        N8N_OUTBOUND_WEBHOOK_URL="",
        SYNCWA_MODO_TESTE=False,
    )
    def test_enviar_documento_tenta_data_uri_se_base64_rejeitado(self):
        from unittest.mock import MagicMock, patch

        from gestao.messaging.syncwa import enviar_documento

        ruim = MagicMock()
        ruim.status_code = 400
        ruim.json.return_value = {
            "status": 400,
            "error": "Bad Request",
            "response": {"message": ["Owned media must be a url or base64"]},
        }
        bom = MagicMock()
        bom.status_code = 200
        bom.json.return_value = {"key": {"id": "doc-2"}}
        with patch("gestao.messaging.syncwa.requests.post", side_effect=[ruim, bom]) as post:
            result = enviar_documento("5531999999999", conteudo=b"xyz", file_name="a.xlsx")
        self.assertTrue(result.ok)
        self.assertEqual(post.call_count, 2)
        self.assertTrue(post.call_args_list[1].kwargs["json"]["media"].startswith("data:"))

    @override_settings(
        EVOLUTION_API_URL="https://evo.test",
        EVOLUTION_API_KEY="evo.key",
        EVOLUTION_INSTANCE_NAME="nio_gc_tickets",
        N8N_OUTBOUND_WEBHOOK_URL="",
        SYNCWA_MODO_TESTE=False,
    )
    def test_enviar_texto_registra_ok(self):
        from unittest.mock import MagicMock, patch

        from gestao.messaging.syncwa import enviar_texto

        fake = MagicMock()
        fake.status_code = 200
        fake.json.return_value = {"key": {"id": "ml-1"}}
        with patch("gestao.messaging.syncwa.requests.post", return_value=fake) as post:
            result = enviar_texto("5531999999999", "oi")
        self.assertTrue(result.ok)
        self.assertEqual(result.message_log_id, "ml-1")
        post.assert_called_once()
        kwargs = post.call_args.kwargs
        self.assertEqual(kwargs["json"]["number"], "5531999999999")
        self.assertEqual(kwargs["headers"]["apikey"], "evo.key")
        self.assertIn("/message/sendText/nio_gc_tickets", post.call_args.args[0])

    @override_settings(
        EVOLUTION_API_URL="https://evo.test",
        EVOLUTION_API_KEY="evo.key",
        EVOLUTION_INSTANCE_NAME="nio_gc_tickets",
        N8N_OUTBOUND_WEBHOOK_URL="https://n8n.test/hook",
        SYNCWA_MODO_TESTE=False,
    )
    def test_enviar_texto_instancia_pessoal_nao_usa_n8n_nem_chip_admin(self):
        from unittest.mock import MagicMock, patch

        from gestao.messaging.syncwa import enviar_texto

        fake = MagicMock()
        fake.status_code = 200
        fake.json.return_value = {"key": {"id": "ml-p"}}
        with patch("gestao.messaging.syncwa.requests.post", return_value=fake) as post:
            result = enviar_texto("5531999999999", "oi", instance="nio_u42")
        self.assertTrue(result.ok)
        self.assertEqual(post.call_count, 1)
        self.assertIn("/message/sendText/nio_u42", post.call_args.args[0])
        self.assertNotIn("n8n.test", post.call_args.args[0])

    @override_settings(
        EVOLUTION_API_URL="https://evo.test",
        EVOLUTION_API_KEY="evo.key",
        EVOLUTION_INSTANCE_NAME="nio_gc_tickets",
        N8N_OUTBOUND_WEBHOOK_URL="",
        SYNCWA_MODO_TESTE=True,
        SYNCWA_TEST_JID="5531888888888",
    )
    def test_modo_teste_redireciona(self):
        from unittest.mock import MagicMock, patch

        from gestao.messaging.syncwa import enviar_texto

        fake = MagicMock()
        fake.status_code = 200
        fake.json.return_value = {"key": {"id": "ml-2"}}
        with patch("gestao.messaging.syncwa.requests.post", return_value=fake) as post:
            result = enviar_texto("120363xxx@g.us", "teste")
        self.assertTrue(result.ok)
        self.assertEqual(post.call_args.kwargs["json"]["number"], "5531888888888")

    def test_eh_erro_rate_limit_detecta_marcadores(self):
        from gestao.messaging.syncwa import eh_erro_rate_limit

        self.assertTrue(eh_erro_rate_limit(429))
        self.assertTrue(
            eh_erro_rate_limit(400, {"response": {"message": "rate-overlimit"}})
        )
        self.assertTrue(eh_erro_rate_limit(400, {"message": "[object Object]"}))
        self.assertFalse(eh_erro_rate_limit(400, {"message": "number not in WhatsApp"}))
        self.assertFalse(eh_erro_rate_limit(500, {"error": "internal"}))

    @override_settings(
        EVOLUTION_API_URL="https://evo.test",
        EVOLUTION_API_KEY="evo.key",
        EVOLUTION_INSTANCE_NAME="nio_gc_tickets",
        N8N_OUTBOUND_WEBHOOK_URL="",
        SYNCWA_MODO_TESTE=False,
        SYNCWA_RATE_LIMIT_RETRIES=2,
        SYNCWA_RATE_LIMIT_BACKOFF_SEG=0.01,
    )
    def test_enviar_texto_retry_em_rate_overlimit(self):
        from unittest.mock import MagicMock, patch

        from gestao.messaging.syncwa import enviar_texto

        ruim = MagicMock()
        ruim.status_code = 400
        ruim.json.return_value = {
            "status": 400,
            "error": "Bad Request",
            "response": {"message": [{"message": "rate-overlimit"}]},
        }
        bom = MagicMock()
        bom.status_code = 200
        bom.json.return_value = {"key": {"id": "ml-retry"}}
        with (
            patch("gestao.messaging.syncwa.requests.post", side_effect=[ruim, bom]) as post,
            patch("gestao.messaging.syncwa.time.sleep") as sleep,
        ):
            result = enviar_texto("5531999999999", "oi motivacional")
        self.assertTrue(result.ok)
        self.assertEqual(result.message_log_id, "ml-retry")
        self.assertEqual(post.call_count, 2)
        sleep.assert_called()

    @override_settings(
        EVOLUTION_API_URL="https://evo.test",
        EVOLUTION_API_KEY="evo.key",
        EVOLUTION_INSTANCE_NAME="nio_gc_tickets",
        N8N_OUTBOUND_WEBHOOK_URL="",
        SYNCWA_MODO_TESTE=False,
        SYNCWA_RATE_LIMIT_RETRIES=1,
        SYNCWA_RATE_LIMIT_BACKOFF_SEG=0.01,
    )
    def test_enviar_texto_nao_retry_erro_comum(self):
        from unittest.mock import MagicMock, patch

        from gestao.messaging.syncwa import enviar_texto

        ruim = MagicMock()
        ruim.status_code = 400
        ruim.json.return_value = {"message": "number not in WhatsApp"}
        with (
            patch("gestao.messaging.syncwa.requests.post", return_value=ruim) as post,
            patch("gestao.messaging.syncwa.time.sleep") as sleep,
        ):
            result = enviar_texto("5531999999999", "oi")
        self.assertFalse(result.ok)
        self.assertEqual(post.call_count, 1)
        sleep.assert_not_called()


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    },
    EVOLUTION_API_URL="https://evo.test",
    EVOLUTION_API_KEY="evo.key",
    EVOLUTION_INSTANCE_NAME="nio_gc_tickets",
    N8N_OUTBOUND_WEBHOOK_URL="",
)
class WhatsAppPareamentoTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.gestor = User.objects.create_superuser("gwa", "gwa@x.com", "x")
        PerfilStaff.objects.create(user=self.gestor, papel=PerfilStaff.Papel.GESTOR)
        self.client.force_login(self.gestor)

    def test_pagina_gestor(self):
        r = self.client.get(reverse("gestao_whatsapp"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Gerar QR Code")
        self.assertContains(r, "se renova sozinho")
        self.assertContains(r, "refresh=1")
        self.assertContains(r, "nio_gc_tickets")
        self.assertContains(r, "Chip de envio")
        self.assertContains(r, "Instância da gestão")

    def test_especialista_acessa_instancia_propria(self):
        User = get_user_model()
        spec = User.objects.create_user("specwa", "sw@x.com", "x", is_staff=True)
        PerfilStaff.objects.create(user=spec, papel=PerfilStaff.Papel.ESPECIALISTA)
        self.client.force_login(spec)
        r = self.client.get(reverse("gestao_whatsapp"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, f"nio_u{spec.pk}")
        self.assertContains(r, "chip da gestão")
        self.assertNotContains(r, "Chip de envio")
        self.assertNotContains(r, "Instância da gestão")
        from gestao.models import InstanciaWhatsApp

        self.assertTrue(
            InstanciaWhatsApp.objects.filter(user=spec, nome=f"nio_u{spec.pk}").exists()
        )

    @override_settings(EVOLUTION_API_URL="", EVOLUTION_API_KEY="")
    def test_status_sem_config(self):
        r = self.client.get(reverse("gestao_whatsapp_status"))
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()["state"], "unconfigured")

    def test_status_conectado(self):
        from unittest.mock import patch

        with patch(
            "gestao.messaging.evolution_connection.EvolutionConnectionService.get_status",
            return_value={
                "instanceName": "nio_gc_tickets",
                "state": "open",
                "connected": True,
                "n8nConfigured": False,
                "evolutionConfigured": True,
            },
        ):
            r = self.client.get(reverse("gestao_whatsapp_status"))
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["connected"])
        self.assertEqual(r.json()["state"], "open")

    def test_qrcode(self):
        from unittest.mock import patch

        with patch(
            "gestao.messaging.evolution_connection.EvolutionConnectionService.get_qrcode",
            return_value={
                "instanceName": "nio_gc_tickets",
                "base64": "data:image/png;base64,AAA",
                "count": 1,
            },
        ):
            r = self.client.get(reverse("gestao_whatsapp_qrcode"))
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["base64"].startswith("data:image/png;base64,"))

    def test_disconnect_http_500_depois_de_sessao_aberta(self):
        from unittest.mock import patch

        from gestao.messaging.evolution_connection import EvolutionConnectionService

        svc = EvolutionConnectionService(instance_name="nio_u9")
        leituras = {"n": 0}

        def fake_request(method, path, payload=None, timeout=30, *, allow_statuses=(200, 201)):
            if "/logout/" in path:
                return {
                    "_http_status": 500,
                    "response": {"message": ["Error: Connection Closed"]},
                }
            if "/connectionState/" in path:
                leituras["n"] += 1
                estado = "open" if leituras["n"] == 1 else "close"
                return {"_http_status": 200, "instance": {"state": estado}}
            raise AssertionError(path)

        with patch.object(svc, "_request", side_effect=fake_request) as req:
            data = svc.disconnect()
        self.assertTrue(data["success"])
        self.assertFalse(data["status"]["connected"])
        self.assertEqual(data["status"]["state"], "close")
        self.assertTrue(any("/logout/" in call.args[1] for call in req.call_args_list))
        self.assertFalse(any("/delete/" in call.args[1] for call in req.call_args_list))

    def test_disconnect_connecting_reinicia_sem_logout(self):
        from unittest.mock import patch

        from gestao.messaging.evolution_connection import EvolutionConnectionService

        svc = EvolutionConnectionService(instance_name="nio_u9")

        def fake_request(method, path, payload=None, timeout=30, *, allow_statuses=(200, 201)):
            if "/connectionState/" in path:
                return {"_http_status": 200, "instance": {"state": "connecting"}}
            if "/restart/" in path:
                return {
                    "_http_status": 200,
                    "base64": "data:image/png;base64,BBB",
                    "count": 2,
                }
            raise AssertionError(path)

        with patch.object(svc, "_request", side_effect=fake_request) as req:
            data = svc.disconnect()
        self.assertTrue(data["success"])
        self.assertTrue(data["reset"])
        self.assertTrue(data["base64"].startswith("data:image/png;base64,"))
        self.assertEqual(data["status"]["state"], "connecting")
        paths = [call.args[1] for call in req.call_args_list]
        self.assertTrue(any("/restart/" in path for path in paths))
        self.assertFalse(any("/logout/" in path for path in paths))

    def test_desconectar(self):
        from unittest.mock import patch

        with patch(
            "gestao.messaging.evolution_connection.EvolutionConnectionService.disconnect",
            return_value={
                "success": True,
                "instanceName": "nio_gc_tickets",
                "message": "Instância desconectada com sucesso.",
                "status": {"state": "close", "connected": False},
            },
        ):
            r = self.client.post(reverse("gestao_whatsapp_disconnect"))
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["success"])

    def test_gestor_salva_chip_de_envio(self):
        from gestao.messaging.instancia import modo_envio_whatsapp

        r = self.client.post(
            reverse("gestao_whatsapp"),
            {"action": "modo_envio", "modo_envio": "pessoal"},
        )
        self.assertEqual(r.status_code, 302)
        self.assertEqual(modo_envio_whatsapp(), "pessoal")
        r2 = self.client.post(
            reverse("gestao_whatsapp"),
            {"action": "modo_envio", "modo_envio": "central"},
        )
        self.assertEqual(r2.status_code, 302)
        self.assertEqual(modo_envio_whatsapp(), "central")

    def test_especialista_nao_altera_chip_de_envio(self):
        from gestao.messaging.instancia import modo_envio_whatsapp

        User = get_user_model()
        spec = User.objects.create_user("specmodo", "smw@x.com", "x", is_staff=True)
        PerfilStaff.objects.create(user=spec, papel=PerfilStaff.Papel.ESPECIALISTA)
        self.client.force_login(spec)
        r = self.client.post(
            reverse("gestao_whatsapp"),
            {"action": "modo_envio", "modo_envio": "pessoal"},
        )
        self.assertEqual(r.status_code, 404)
        self.assertEqual(modo_envio_whatsapp(), "central")

    def test_ensure_exists_cria_quando_fechada(self):
        from unittest.mock import patch

        from gestao.messaging.evolution_connection import EvolutionConnectionService

        svc = EvolutionConnectionService(instance_name="nio_u9")
        with patch.object(
            svc, "get_status", return_value={"state": "close", "connected": False}
        ):
            with patch.object(svc, "create_instance") as create:
                svc.ensure_exists()
        create.assert_called_once()

    def test_ensure_exists_nao_recria_quando_conectada(self):
        from unittest.mock import patch

        from gestao.messaging.evolution_connection import EvolutionConnectionService

        svc = EvolutionConnectionService(instance_name="nio_u9")
        with patch.object(
            svc, "get_status", return_value={"state": "open", "connected": True}
        ):
            with patch.object(svc, "create_instance") as create:
                svc.ensure_exists()
        create.assert_not_called()

    def test_especialista_qr_garante_instancia_evolution(self):
        from unittest.mock import patch

        User = get_user_model()
        spec = User.objects.create_user("specqr", "sqr@x.com", "x", is_staff=True)
        PerfilStaff.objects.create(user=spec, papel=PerfilStaff.Papel.ESPECIALISTA)
        self.client.force_login(spec)
        with patch(
            "gestao.messaging.evolution_connection.EvolutionConnectionService.get_status",
            return_value={
                "instanceName": f"nio_u{spec.pk}",
                "state": "close",
                "connected": False,
            },
        ), patch(
            "gestao.messaging.evolution_connection.EvolutionConnectionService.create_instance",
            return_value={},
        ) as create, patch(
            "gestao.messaging.evolution_connection.EvolutionConnectionService._request",
            return_value={"base64": "data:image/png;base64,AAA", "count": 1},
        ):
            r = self.client.get(reverse("gestao_whatsapp_qrcode"))
        self.assertEqual(r.status_code, 200)
        create.assert_called()
        self.assertTrue(r.json()["base64"].startswith("data:image/png;base64,"))

    def test_qr_reinicia_connecting_sem_codigo(self):
        from unittest.mock import patch

        from gestao.messaging.evolution_connection import EvolutionConnectionService

        svc = EvolutionConnectionService(instance_name="nio_u9")
        connect_calls = {"n": 0}

        def fake_request(method, path, payload=None, timeout=30, *, allow_statuses=(200, 201)):
            if "/instance/connect/" in path:
                connect_calls["n"] += 1
                if connect_calls["n"] == 1:
                    return {}
                return {"base64": "data:image/png;base64,BBB", "count": 2}
            return {"_http_status": 200}

        with patch.object(
            svc, "get_status", return_value={"state": "connecting", "connected": False}
        ), patch.object(svc, "_request", side_effect=fake_request) as req:
            data = svc.get_qrcode()
        self.assertEqual(data["base64"], "data:image/png;base64,BBB")
        paths = [call.args[1] for call in req.call_args_list]
        self.assertTrue(any("/restart/" in path for path in paths))

    def test_refresh_nao_reinicia_pareamento(self):
        from unittest.mock import patch

        from gestao.messaging.evolution_connection import (
            EvolutionConnectionError,
            EvolutionConnectionService,
        )

        svc = EvolutionConnectionService(instance_name="nio_u9")
        with patch.object(
            svc, "get_status", return_value={"state": "connecting", "connected": False}
        ), patch.object(svc, "_request", return_value={}), patch.object(
            svc, "_reset_pairing"
        ) as reset:
            with self.assertRaises(EvolutionConnectionError):
                svc.get_qrcode(max_attempts=1, delay_seconds=0, restart_if_missing=False)
        reset.assert_not_called()

    def test_qr_nao_altera_sessao_conectada(self):
        from unittest.mock import patch

        from gestao.messaging.evolution_connection import EvolutionConnectionService

        svc = EvolutionConnectionService(instance_name="nio_u9")
        with patch.object(
            svc, "get_status", return_value={"state": "open", "connected": True}
        ), patch.object(svc, "_request") as req:
            data = svc.get_qrcode()
        req.assert_not_called()
        self.assertTrue(data["connected"])
        self.assertEqual(data["base64"], "")

    def test_qrcode_refresh_consulta_sem_reiniciar(self):
        from unittest.mock import patch

        with patch(
            "gestao.messaging.evolution_connection.EvolutionConnectionService.get_qrcode",
            return_value={
                "instanceName": "nio_gc_tickets",
                "base64": "data:image/png;base64,AAA",
                "count": 2,
                "connected": False,
            },
        ) as qr:
            r = self.client.get(reverse("gestao_whatsapp_qrcode"), {"refresh": "1"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(qr.call_args.kwargs["max_attempts"], 1)
        self.assertFalse(qr.call_args.kwargs["restart_if_missing"])


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    },
    EVOLUTION_API_URL="https://evo.test",
    EVOLUTION_API_KEY="evo.key",
    EVOLUTION_INSTANCE_NAME="nio_gc_tickets",
    N8N_OUTBOUND_WEBHOOK_URL="",
    SYNCWA_MODO_TESTE=False,
)
class InstanciaEnvioTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.gestor = User.objects.create_superuser("ginst", "gi@x.com", "x")
        PerfilStaff.objects.create(user=self.gestor, papel=PerfilStaff.Papel.GESTOR)
        self.spec = User.objects.create_user("specinst", "si@x.com", "x", is_staff=True)
        PerfilStaff.objects.create(user=self.spec, papel=PerfilStaff.Papel.ESPECIALISTA)
        self.ger = User.objects.create_user("gerinst", "ge@x.com", "x", is_staff=True)
        PerfilStaff.objects.create(user=self.ger, papel=PerfilStaff.Papel.GERENCIA)
        self.pdv = Parceiro.objects.create(codigo_pdv="inst1", nome="PDV INST")
        from gestao.models import Destinatario

        self.dest = Destinatario.objects.create(
            parceiro=self.pdv,
            nome="Contato",
            jid="5531999999999",
            envio_capilaridade=True,
        )

    def _enviar(self, user):
        from gestao.messaging.envio import _enviar_para_lista
        from gestao.models import EnvioWhatsApp

        return _enviar_para_lista(
            tipo=EnvioWhatsApp.Tipo.CAPILARIDADE,
            mensagem="Bom dia carteira",
            destinos=[self.dest],
            parceiro=self.pdv,
            user=user,
        )

    def test_padrao_especialista_envia_pelo_chip_gestao(self):
        from unittest.mock import MagicMock, patch

        fake = MagicMock()
        fake.status_code = 200
        fake.json.return_value = {"key": {"id": "ml-c"}}
        with patch("gestao.messaging.syncwa.requests.post", return_value=fake) as post:
            resumo = self._enviar(self.spec)
        self.assertEqual(resumo.enviados, 1)
        self.assertEqual(resumo.erros, 0)
        self.assertIn("/message/sendText/nio_gc_tickets", post.call_args.args[0])
        self.assertNotIn(f"nio_u{self.spec.pk}", post.call_args.args[0])

    def test_especialista_conectado_envia_pela_instancia_propria(self):
        from unittest.mock import MagicMock, patch

        from gestao.messaging.instancia import salvar_modo_envio
        from gestao.models import InstanciaWhatsApp

        salvar_modo_envio("pessoal")
        InstanciaWhatsApp.objects.create(
            user=self.spec, nome=f"nio_u{self.spec.pk}", estado="open"
        )
        fake = MagicMock()
        fake.status_code = 200
        fake.json.return_value = {"key": {"id": "ml-u"}}
        with patch(
            "gestao.messaging.instancia.EvolutionConnectionService.get_status",
            return_value={"state": "open", "connected": True, "owner": "5531888888888"},
        ), patch("gestao.messaging.syncwa.requests.post", return_value=fake) as post:
            resumo = self._enviar(self.spec)
        self.assertEqual(resumo.enviados, 1)
        self.assertEqual(resumo.erros, 0)
        self.assertEqual(post.call_count, 1)
        url = post.call_args.args[0]
        self.assertIn(f"/message/sendText/nio_u{self.spec.pk}", url)
        self.assertNotIn("nio_gc_tickets", url)
        self.assertNotIn("n8n.test", url)

    def test_especialista_desconectado_nao_cai_no_chip_admin(self):
        from unittest.mock import patch

        from gestao.messaging.instancia import salvar_modo_envio
        from gestao.models import InstanciaWhatsApp

        salvar_modo_envio("pessoal")
        InstanciaWhatsApp.objects.create(
            user=self.spec, nome=f"nio_u{self.spec.pk}", estado="close"
        )
        with patch(
            "gestao.messaging.instancia.EvolutionConnectionService.get_status",
            return_value={"state": "close", "connected": False},
        ), patch("gestao.messaging.syncwa.requests.post") as post:
            resumo = self._enviar(self.spec)
        self.assertEqual(resumo.enviados, 0)
        self.assertEqual(resumo.erros, 1)
        self.assertTrue(any("Conecte seu WhatsApp" in d for d in resumo.detalhes))
        post.assert_not_called()

    def test_especialista_sem_registro_nao_usa_chip_admin(self):
        from unittest.mock import patch

        from gestao.messaging.instancia import salvar_modo_envio

        salvar_modo_envio("pessoal")
        with patch("gestao.messaging.syncwa.requests.post") as post:
            resumo = self._enviar(self.spec)
        self.assertEqual(resumo.enviados, 0)
        self.assertEqual(resumo.erros, 1)
        self.assertTrue(any("Conecte seu WhatsApp" in d for d in resumo.detalhes))
        post.assert_not_called()

    def test_gerencia_usa_instancia_propria(self):
        from unittest.mock import MagicMock, patch

        from gestao.messaging.instancia import salvar_modo_envio
        from gestao.models import InstanciaWhatsApp

        salvar_modo_envio("pessoal")
        InstanciaWhatsApp.objects.create(
            user=self.ger, nome=f"nio_u{self.ger.pk}", estado="open"
        )
        fake = MagicMock()
        fake.status_code = 200
        fake.json.return_value = {"key": {"id": "ml-g"}}
        with patch(
            "gestao.messaging.instancia.EvolutionConnectionService.get_status",
            return_value={"state": "open", "connected": True},
        ), patch("gestao.messaging.syncwa.requests.post", return_value=fake) as post:
            resumo = self._enviar(self.ger)
        self.assertEqual(resumo.enviados, 1)
        self.assertIn(f"/message/sendText/nio_u{self.ger.pk}", post.call_args.args[0])
        self.assertNotIn("nio_gc_tickets", post.call_args.args[0])

    def test_gestor_usa_instancia_central(self):
        from unittest.mock import MagicMock, patch

        fake = MagicMock()
        fake.status_code = 200
        fake.json.return_value = {"key": {"id": "ml-a"}}
        with patch("gestao.messaging.syncwa.requests.post", return_value=fake) as post:
            resumo = self._enviar(self.gestor)
        self.assertEqual(resumo.enviados, 1)
        url = post.call_args.args[0]
        self.assertIn("/message/sendText/nio_gc_tickets", url)
        self.assertNotIn(f"nio_u{self.gestor.pk}", url)


@override_settings(
    EVOLUTION_API_URL="https://evo.test",
    EVOLUTION_API_KEY="evo.key",
    EVOLUTION_INSTANCE_NAME="nio_gc_tickets",
    N8N_OUTBOUND_WEBHOOK_URL="",
    SYNCWA_MODO_TESTE=False,
)
class EnvioAnexoLegendaTests(TestCase):
    def setUp(self):
        from gestao.models import Destinatario

        User = get_user_model()
        self.gestor = User.objects.create_superuser("gleg", "gl@x.com", "x")
        PerfilStaff.objects.create(user=self.gestor, papel=PerfilStaff.Papel.GESTOR)
        self.pdv = Parceiro.objects.create(codigo_pdv="leg1", nome="PDV LEGENDA")
        self.dest = Destinatario.objects.create(
            parceiro=self.pdv,
            nome="Contato Legenda",
            jid="5531999111222",
            envio_osab=True,
        )

    def test_mensagem_longa_vai_em_texto_separado_da_legenda(self):
        """Legenda do WhatsApp corta em ~1024; mensagem completa vai em sendText."""
        from unittest.mock import MagicMock, patch

        from gestao.messaging.envio import _enviar_com_anexo
        from gestao.models import EnvioWhatsApp

        fake = MagicMock()
        fake.status_code = 200
        fake.json.return_value = {"key": {"id": "ml-leg"}}
        msg = "A" * 1500
        caption = "📁 OSAB curto"
        with patch("gestao.messaging.syncwa.requests.post", return_value=fake) as post:
            resumo = _enviar_com_anexo(
                tipo=EnvioWhatsApp.Tipo.OSAB,
                mensagem=msg,
                caption=caption,
                destinos=[self.dest],
                parceiro=self.pdv,
                user=self.gestor,
                arquivo_bytes=b"xlsx-bytes",
                nome_arquivo="osab.xlsx",
            )
        self.assertEqual(resumo.enviados, 1)
        self.assertEqual(resumo.erros, 0)
        self.assertEqual(post.call_count, 2)
        urls = [c.args[0] for c in post.call_args_list]
        self.assertIn("/message/sendMedia/", urls[0])
        self.assertIn("/message/sendText/", urls[1])
        payload_media = post.call_args_list[0].kwargs["json"]
        self.assertEqual(payload_media["caption"], caption)
        payload_txt = post.call_args_list[1].kwargs["json"]
        self.assertEqual(payload_txt["text"], msg)


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    },
    EVOLUTION_API_URL="https://evo.test",
    EVOLUTION_API_KEY="evo.key",
    EVOLUTION_INSTANCE_NAME="nio_gc_tickets",
    N8N_OUTBOUND_WEBHOOK_URL="",
    SYNCWA_MODO_TESTE=False,
)
class DestinatarioEnvioTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.gestor = User.objects.create_superuser("g2", "g2@x.com", "x")
        PerfilStaff.objects.create(user=self.gestor, papel=PerfilStaff.Papel.GESTOR)
        self.pdv = Parceiro.objects.create(codigo_pdv="99", nome="INOVA TESTE")
        self.client.force_login(self.gestor)

    def test_jid_individual_insere_nove_apos_ddd(self):
        from gestao.destinatarios_especialista import jid_individual

        self.assertEqual(jid_individual("559281997561"), "5592981997561")
        self.assertEqual(jid_individual("55 92 8199-7561"), "5592981997561")
        self.assertEqual(jid_individual("5592981997561"), "5592981997561")
        self.assertEqual(jid_individual("92981997561"), "5592981997561")

    def test_sincroniza_destinatario_ao_atualizar_whatsapp_no_form(self):
        from gestao.models import Destinatario
        from tickets.forms import EspecialistaForm

        User = get_user_model()
        spec = User.objects.create_user(
            "carlafix", "c@x.com", "x", is_staff=True, first_name="Carla Fix"
        )
        PerfilStaff.objects.create(
            user=spec, papel=PerfilStaff.Papel.ESPECIALISTA, whatsapp="5599281997561"
        )
        pdv = Parceiro.objects.create(codigo_pdv="am1", nome="AMAZONTECH", especialista=spec)
        Destinatario.objects.create(
            parceiro=pdv,
            nome="Especialista: Carla Fix",
            jid="5599281997561",
            tipo=Destinatario.TipoDestino.INDIVIDUAL,
            ativo=True,
            envio_capilaridade=True,
        )
        form = EspecialistaForm(
            {
                "first_name": "Carla Fix",
                "username": "carlafix",
                "email": "c@x.com",
                "password": "",
                "fte": "1.00",
                "whatsapp": "559281997561",
                "is_active": True,
                "eh_admin": False,
                "tipo_destino_mascara": "proprio",
            },
            instance=spec,
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        dest = Destinatario.objects.get(parceiro=pdv)
        self.assertEqual(dest.jid, "5592981997561")

    def test_cria_destinatario(self):
        from gestao.models import Destinatario

        r = self.client.post(
            reverse("gestao_destinatarios"),
            {
                "parceiro": self.pdv.id,
                "nome": "Grupo Inova",
                "jid": "120363abc@g.us",
                "tipo": Destinatario.TipoDestino.GRUPO,
                "prioridade": 10,
                "ativo": "on",
                "envio_capilaridade": "on",
                "envio_osab": "on",
            },
        )
        self.assertEqual(r.status_code, 302)
        dest = Destinatario.objects.get(nome="Grupo Inova")
        self.assertTrue(dest.envio_capilaridade)
        self.assertFalse(dest.envio_fpd)
        self.assertIsNone(dest.owner_id)

    def test_sincroniza_whatsapp_do_especialista_em_massa(self):
        from gestao.models import Destinatario

        User = get_user_model()
        spec = User.objects.create_user(
            "ana.gc", "ana@x.com", "x", is_staff=True, first_name="Ana GC"
        )
        PerfilStaff.objects.create(
            user=spec, papel=PerfilStaff.Papel.ESPECIALISTA, whatsapp="31988887777"
        )
        self.pdv.especialista = spec
        self.pdv.save(update_fields=["especialista"])
        grupo = Destinatario.objects.create(
            parceiro=self.pdv,
            nome="Grupo PDV",
            jid="120363grupo@g.us",
            tipo=Destinatario.TipoDestino.GRUPO,
            envio_capilaridade=True,
        )
        r = self.client.post(
            reverse("gestao_destinatarios"),
            {"action": "sincronizar_especialistas"},
        )
        self.assertEqual(r.status_code, 302)
        dest = Destinatario.objects.get(
            parceiro=self.pdv, tipo=Destinatario.TipoDestino.INDIVIDUAL
        )
        self.assertEqual(dest.jid, "5531988887777")
        self.assertTrue(dest.nome.startswith("Especialista:"))
        self.assertFalse(dest.envio_osab)
        self.assertTrue(dest.envio_tarefas)
        self.assertTrue(Destinatario.objects.filter(pk=grupo.pk).exists())
        r2 = self.client.post(
            reverse("gestao_destinatarios"),
            {"action": "sincronizar_especialistas"},
        )
        self.assertEqual(r2.status_code, 302)
        self.assertEqual(
            Destinatario.objects.filter(
                parceiro=self.pdv, tipo=Destinatario.TipoDestino.INDIVIDUAL
            ).count(),
            1,
        )
        spec.perfil_staff.whatsapp = "5531911112222"
        spec.perfil_staff.save(update_fields=["whatsapp"])
        self.client.post(
            reverse("gestao_destinatarios"),
            {"action": "sincronizar_especialistas"},
        )
        dest.refresh_from_db()
        self.assertEqual(dest.jid, "5531911112222")

    def test_troca_especialista_do_parceiro_atualiza_destinatario(self):
        from gestao.models import Destinatario

        User = get_user_model()
        antiga = User.objects.create_user(
            "aline.old", "aline@x.com", "x", is_staff=True, first_name="Aline Antiga"
        )
        PerfilStaff.objects.create(
            user=antiga, papel=PerfilStaff.Papel.ESPECIALISTA, whatsapp="4196098378"
        )
        nova = User.objects.create_user(
            "samuel.novo", "samuel@x.com", "x", is_staff=True, first_name="Samuel Novo"
        )
        PerfilStaff.objects.create(
            user=nova, papel=PerfilStaff.Papel.ESPECIALISTA, whatsapp="31988882895"
        )
        self.pdv.especialista = antiga
        self.pdv.save(update_fields=["especialista"])
        Destinatario.objects.create(
            parceiro=self.pdv,
            nome="Especialista: Aline Antiga",
            jid="554196098378",
            tipo=Destinatario.TipoDestino.INDIVIDUAL,
            ativo=True,
            envio_churn=True,
        )
        resposta = self.client.post(
            reverse("parceiro_editar", args=[self.pdv.pk]),
            {
                "action": "salvar_parceiro",
                "codigo_pdv": self.pdv.codigo_pdv,
                "nome": self.pdv.nome,
                "razao_social": "",
                "especialista": nova.pk,
                "ativo": "on",
            },
        )
        self.assertEqual(resposta.status_code, 302)
        dest = Destinatario.objects.get(parceiro=self.pdv, owner__isnull=True)
        self.assertEqual(dest.nome, "Especialista: Samuel Novo")
        self.assertEqual(dest.jid, "5531988882895")
        self.assertTrue(dest.ativo)
        self.assertTrue(dest.envio_churn)

    def test_especialista_sem_whatsapp_desativa_destino_anterior(self):
        from gestao.destinatarios_especialista import sincronizar_destinatarios_especialistas
        from gestao.models import Destinatario

        User = get_user_model()
        spec = User.objects.create_user(
            "sem.wpp", "sw@x.com", "x", is_staff=True, first_name="Sem Whats"
        )
        PerfilStaff.objects.create(user=spec, papel=PerfilStaff.Papel.ESPECIALISTA, whatsapp="")
        self.pdv.especialista = spec
        self.pdv.save(update_fields=["especialista"])
        dest = Destinatario.objects.create(
            parceiro=self.pdv,
            nome="Especialista: Aline Antiga",
            jid="554196098378",
            tipo=Destinatario.TipoDestino.INDIVIDUAL,
            ativo=True,
            envio_churn=True,
        )
        grupo = Destinatario.objects.create(
            parceiro=self.pdv,
            nome="Grupo PDV",
            jid="120363grupo@g.us",
            tipo=Destinatario.TipoDestino.GRUPO,
            ativo=True,
        )
        sincronizar_destinatarios_especialistas(Parceiro.objects.filter(pk=self.pdv.pk))
        dest.refresh_from_db()
        grupo.refresh_from_db()
        self.assertFalse(dest.ativo)
        self.assertTrue(grupo.ativo)

    def test_sincroniza_nao_cria_dest_do_admin_e_remove_o_existente(self):
        from gestao.models import Destinatario

        self.pdv.especialista = self.gestor
        self.pdv.save(update_fields=["especialista"])
        self.gestor.perfil_staff.whatsapp = "21979630377"
        self.gestor.perfil_staff.save(update_fields=["whatsapp"])
        Destinatario.objects.create(
            parceiro=self.pdv,
            nome="Especialista: Rogério Pereira Pacheco",
            jid="5521979630377",
            tipo=Destinatario.TipoDestino.INDIVIDUAL,
            envio_osab=True,
        )
        grupo = Destinatario.objects.create(
            parceiro=self.pdv,
            nome="Grupo PDV",
            jid="120363grupo@g.us",
            tipo=Destinatario.TipoDestino.GRUPO,
        )
        r = self.client.post(
            reverse("gestao_destinatarios"),
            {"action": "sincronizar_especialistas"},
        )
        self.assertEqual(r.status_code, 302)
        self.assertFalse(
            Destinatario.objects.filter(
                parceiro=self.pdv, tipo=Destinatario.TipoDestino.INDIVIDUAL
            ).exists()
        )
        self.assertTrue(Destinatario.objects.filter(pk=grupo.pk).exists())

    def test_destinos_osab_empresario_e_especialista(self):
        from gestao.messaging.envio import destinos_para_envio
        from gestao.models import Destinatario
        from tickets.models import ContatoParceiro

        User = get_user_model()
        spec = User.objects.create_user(
            "specosab", "so@x.com", "x", is_staff=True, first_name="Ana"
        )
        PerfilStaff.objects.create(
            user=spec, papel=PerfilStaff.Papel.ESPECIALISTA, whatsapp="31988887777"
        )
        self.pdv.especialista = spec
        self.pdv.save(update_fields=["especialista"])
        ContatoParceiro.objects.create(
            parceiro=self.pdv,
            nome="Dono",
            telefone="21987654321",
            cargo=ContatoParceiro.Cargo.EMPRESARIO,
        )
        ContatoParceiro.objects.create(
            parceiro=self.pdv,
            nome="BO",
            telefone="21911112222",
            cargo=ContatoParceiro.Cargo.BACKOFFICE,
        )
        Destinatario.objects.create(
            parceiro=self.pdv,
            nome="Grupo PDV",
            jid="120363grupo@g.us",
            tipo=Destinatario.TipoDestino.GRUPO,
            envio_osab=True,
        )
        destinos = destinos_para_envio(self.gestor, "envio_osab", self.pdv)
        jids = [d.jid for d in destinos]
        self.assertEqual(jids, ["5521987654321", "5531988887777"])
        self.assertNotIn("120363grupo@g.us", jids)

        so_empresario = destinos_para_envio(spec, "envio_osab", self.pdv)
        self.assertEqual([d.jid for d in so_empresario], ["5521987654321"])

    def test_destinos_osab_pdv_do_admin_nao_inclui_o_proprio_numero(self):
        from gestao.messaging.envio import destinos_para_envio
        from tickets.models import ContatoParceiro

        self.pdv.especialista = self.gestor
        self.pdv.save(update_fields=["especialista"])
        self.gestor.perfil_staff.whatsapp = "21979630377"
        self.gestor.perfil_staff.save(update_fields=["whatsapp"])
        ContatoParceiro.objects.create(
            parceiro=self.pdv,
            nome="Empresário do PDV",
            telefone="11999998888",
            cargo="Empresário",
        )
        destinos = destinos_para_envio(self.gestor, "envio_osab", self.pdv)
        self.assertEqual([d.jid for d in destinos], ["5511999998888"])

    def test_destinos_osab_sem_empresario_usa_grupo(self):
        from gestao.messaging.envio import destinos_para_envio
        from gestao.models import Destinatario

        self.pdv.especialista = self.gestor
        self.pdv.save(update_fields=["especialista"])
        Destinatario.objects.create(
            parceiro=self.pdv,
            nome="GERÊNCIA VISION",
            jid="120363424950507669@g.us",
            tipo=Destinatario.TipoDestino.GRUPO,
            envio_osab=True,
        )
        destinos = destinos_para_envio(self.gestor, "envio_osab", self.pdv)
        self.assertEqual([d.jid for d in destinos], ["120363424950507669@g.us"])
        self.assertEqual(destinos[0].nome, "GERÊNCIA VISION")

    def test_destinos_comissionamento_empresario(self):
        from gestao.messaging.envio import destinos_para_envio
        from tickets.models import ContatoParceiro

        ContatoParceiro.objects.create(
            parceiro=self.pdv,
            nome="Empresário 1",
            telefone="31999990001",
            cargo=ContatoParceiro.Cargo.EMPRESARIO,
        )
        ContatoParceiro.objects.create(
            parceiro=self.pdv,
            nome="Backoffice",
            telefone="31999990002",
            cargo=ContatoParceiro.Cargo.BACKOFFICE,
        )
        destinos = destinos_para_envio(self.gestor, "envio_comissionamento", self.pdv)
        self.assertEqual([d.jid for d in destinos], ["5531999990001"])
        self.assertEqual(destinos[0].nome, "Empresário 1")

    def test_destinos_comissionamento_fallback_telefone_ou_destinatario(self):
        from gestao.messaging.envio import destinos_para_envio
        from gestao.models import Destinatario

        # 1. Sem contatos empresário, usa o telefone do parceiro
        self.pdv.telefone = "31988887777"
        self.pdv.save(update_fields=["telefone"])
        destinos = destinos_para_envio(self.gestor, "envio_comissionamento", self.pdv)
        self.assertEqual([d.jid for d in destinos], ["5531988887777"])

        # 2. Sem telefone no parceiro, fallback para Destinatario legado
        self.pdv.telefone = ""
        self.pdv.save(update_fields=["telefone"])
        Destinatario.objects.create(
            parceiro=self.pdv,
            nome="Grupo Comissao",
            jid="120363comissao@g.us",
            tipo=Destinatario.TipoDestino.GRUPO,
            envio_comissionamento=True,
        )
        destinos2 = destinos_para_envio(self.gestor, "envio_comissionamento", self.pdv)
        self.assertEqual([d.jid for d in destinos2], ["120363comissao@g.us"])

    def test_destinos_comissionamento_diretora_e_empresaria(self):
        from gestao.messaging.envio import destinos_para_envio
        from tickets.models import ContatoParceiro

        ContatoParceiro.objects.create(
            parceiro=self.pdv,
            nome="Anacleto",
            telefone="33984590017",
            cargo="Diretor",
        )
        ContatoParceiro.objects.create(
            parceiro=self.pdv,
            nome="Janaina",
            telefone="33988310607",
            cargo="Diretora",
        )
        destinos = destinos_para_envio(self.gestor, "envio_comissionamento", self.pdv)
        self.assertEqual(
            [d.jid for d in destinos],
            ["5533984590017", "5533988310607"],
        )

    def test_enviar_capilaridade_registra_log(self):
        from unittest.mock import MagicMock, patch

        from gestao.models import Destinatario, EnvioWhatsApp

        Destinatario.objects.create(
            parceiro=self.pdv,
            nome="Contato",
            jid="5531999999999",
            envio_capilaridade=True,
        )
        fake = MagicMock()
        fake.status_code = 200
        fake.json.return_value = {"key": {"id": "ml-9"}}
        with patch("gestao.messaging.syncwa.requests.post", return_value=fake):
            r = self.client.post(
                reverse("gestao_capilaridade"),
                {"action": "enviar_pdv", "parceiro": self.pdv.id, "escopo": "outros"},
            )
        self.assertEqual(r.status_code, 302)
        logs = EnvioWhatsApp.objects.filter(tipo=EnvioWhatsApp.Tipo.CAPILARIDADE)
        self.assertTrue(logs.exists())
        self.assertTrue(all(l.status == EnvioWhatsApp.Status.ENVIADO for l in logs))
        self.assertTrue(any(l.syncwa_message_id == "ml-9" for l in logs))
        self.assertTrue(
            any(
                s in l.mensagem
                for l in logs
                for s in ("Bom dia", "Boa tarde", "Boa noite")
            )
        )

    def test_enviar_capilaridade_sem_saudacao(self):
        from unittest.mock import MagicMock, patch

        from gestao.models import Destinatario, EnvioWhatsApp

        Destinatario.objects.create(
            parceiro=self.pdv,
            nome="Contato",
            jid="5531999999999",
            envio_capilaridade=True,
        )
        fake = MagicMock()
        fake.status_code = 200
        fake.json.return_value = {"key": {"id": "ml-10"}}
        with patch("gestao.messaging.syncwa.requests.post", return_value=fake):
            r = self.client.post(
                reverse("gestao_capilaridade"),
                {
                    "action": "enviar_pdv",
                    "parceiro": self.pdv.id,
                    "escopo": "outros",
                    "saudacao": "0",
                },
            )
        self.assertEqual(r.status_code, 302)
        logs = EnvioWhatsApp.objects.filter(tipo=EnvioWhatsApp.Tipo.CAPILARIDADE)
        self.assertTrue(logs.exists())
        self.assertFalse(any("time " + self.pdv.nome in l.mensagem for l in logs))

    @override_settings(CAPILARIDADE_LOTE_DELAY_SEG=1.5)
    def test_enviar_capilaridade_todos_throttle_entre_pdvs(self):
        from unittest.mock import MagicMock, patch

        from gestao.messaging.envio import enviar_capilaridade_todos
        from gestao.models import Destinatario

        pdv2 = Parceiro.objects.create(codigo_pdv="88", nome="VISION TESTE")
        for p in (self.pdv, pdv2):
            Destinatario.objects.create(
                parceiro=p,
                nome=f"Contato {p.nome}",
                jid="5531999999999",
                envio_capilaridade=True,
            )
        fake = MagicMock()
        fake.status_code = 200
        fake.json.return_value = {"key": {"id": "ml-lote"}}
        with (
            patch("gestao.messaging.syncwa.requests.post", return_value=fake),
            patch("time.sleep") as sleep,
            patch("gestao.messaging.envio.planilha_osab", return_value=(b"xlsx", "osab.xlsx")),
            patch("gestao.messaging.envio.montar_mascara_pdv", return_value="mascara"),
        ):
            resumo = enviar_capilaridade_todos(
                [self.pdv, pdv2], self.gestor, enviar_motivacional=True
            )
        self.assertGreaterEqual(resumo.enviados, 2)
        # Pausa entre PDVs (1.5) + pausa motivacional→planilha por PDV (max(1, 1.5*0.6)=1.0) x2
        sleeps = [c.args[0] for c in sleep.call_args_list if c.args]
        self.assertIn(1.5, sleeps)
        self.assertGreaterEqual(sleeps.count(1.0), 2)

    def test_motivacional_capilaridade(self):
        from datetime import date, datetime
        from gestao.motivacional import (
            CHAMADAS_FECHAMENTO_CAPILARIDADE,
            FRASES_MOTIVACIONAIS_VENDAS,
            montar_mensagem_motivacional_pdv,
            obter_frase_do_dia,
        )

        self.assertGreaterEqual(len(FRASES_MOTIVACIONAIS_VENDAS), 100)
        self.assertEqual(len(set(FRASES_MOTIVACIONAIS_VENDAS)), len(FRASES_MOTIVACIONAIS_VENDAS))
        self.assertGreaterEqual(len(CHAMADAS_FECHAMENTO_CAPILARIDADE), 10)
        d1 = date(2026, 9, 4)
        d2 = date(2026, 9, 5)
        f1 = obter_frase_do_dia(d1)
        f2 = obter_frase_do_dia(d2)
        self.assertNotEqual(f1, f2)
        self.assertIn(f1, FRASES_MOTIVACIONAIS_VENDAS)

        manha = datetime(2026, 9, 4, 8, 0)
        msg = montar_mensagem_motivacional_pdv(self.pdv, agora=manha)
        self.assertIn("☀️ *Bom dia, time", msg)
        self.assertIn(self.pdv.nome, msg)
        self.assertIn(f1, msg)
        tarde = montar_mensagem_motivacional_pdv(self.pdv, d1, datetime(2026, 9, 4, 14, 0))
        self.assertIn("🌤️ *Boa tarde, time", tarde)
        noite = montar_mensagem_motivacional_pdv(self.pdv, d1, datetime(2026, 9, 4, 20, 0))
        self.assertIn("🌙 *Boa noite, time", noite)

        # Se a frase do dia já foi enviada no histórico do PDV, pula para a próxima inédita
        from gestao.models import EnvioWhatsApp

        EnvioWhatsApp.objects.create(
            tipo=EnvioWhatsApp.Tipo.CAPILARIDADE,
            status=EnvioWhatsApp.Status.ENVIADO,
            parceiro=self.pdv,
            destino_jid="5531999999999",
            mensagem=msg,
        )
        msg_seguinte = montar_mensagem_motivacional_pdv(self.pdv, agora=manha)
        self.assertNotIn(f"_{f1}_", msg_seguinte)

    def test_destinos_especialista_usa_whatsapp_do_perfil(self):
        from gestao.messaging.envio import destinos_para_envio
        from gestao.models import Destinatario

        Destinatario.objects.create(
            parceiro=self.pdv,
            nome="Grupo PDV",
            jid="120363grupo@g.us",
            envio_capilaridade=True,
        )
        User = get_user_model()
        spec = User.objects.create_user("specenvio", "se@x.com", "x", is_staff=True, first_name="Ana")
        perfil = PerfilStaff.objects.create(
            user=spec, papel=PerfilStaff.Papel.ESPECIALISTA, whatsapp="5531988887777"
        )
        destinos = destinos_para_envio(spec, "envio_capilaridade", self.pdv)
        self.assertEqual(len(destinos), 1)
        self.assertEqual(destinos[0].jid, "5531988887777")
        self.assertIsNone(destinos[0].destinatario)

        gestor_dest = destinos_para_envio(self.gestor, "envio_capilaridade", self.pdv)
        self.assertEqual(len(gestor_dest), 1)
        self.assertEqual(gestor_dest[0].jid, "120363grupo@g.us")

        perfil.whatsapp = ""
        perfil.save(update_fields=["whatsapp"])
        self.assertEqual(destinos_para_envio(spec, "envio_capilaridade", self.pdv), [])

    def test_emails_so_gestor(self):
        from gestao.messaging.envio import emails_para_envio
        from gestao.models import Destinatario

        Destinatario.objects.create(
            parceiro=self.pdv,
            nome="Grupo PDV",
            jid="120363grupo@g.us",
            email="grupo@x.com",
            email_capilaridade=True,
            envio_capilaridade=True,
        )
        User = get_user_model()
        spec = User.objects.create_user("specmailg", "smg@x.com", "x", is_staff=True)
        PerfilStaff.objects.create(user=spec, papel=PerfilStaff.Papel.ESPECIALISTA)
        self.assertEqual(emails_para_envio(spec, "envio_capilaridade", self.pdv), [])
        self.assertEqual(
            emails_para_envio(self.gestor, "envio_capilaridade", self.pdv),
            ["grupo@x.com"],
        )

    def test_email_fpd_vai_para_especialista_pdv(self):
        from gestao.messaging.envio import emails_fpd_especialista

        User = get_user_model()
        spec = User.objects.create_user(
            "specfpd", "rogerio.pacheco@niointernet.com.br", "x", is_staff=True
        )
        PerfilStaff.objects.create(user=spec, papel=PerfilStaff.Papel.ESPECIALISTA)
        self.pdv.especialista = spec
        self.pdv.save(update_fields=["especialista"])
        self.assertEqual(
            emails_fpd_especialista(self.pdv),
            ["rogerio.pacheco@niointernet.com.br"],
        )
        self.pdv.especialista = None
        self.pdv.save(update_fields=["especialista"])
        self.assertEqual(emails_fpd_especialista(self.pdv), [])

    def test_especialista_envia_capilaridade_para_si(self):
        from unittest.mock import MagicMock, patch

        from gestao.models import Destinatario, EnvioWhatsApp

        Destinatario.objects.create(
            parceiro=self.pdv,
            nome="Grupo PDV",
            jid="120363grupo@g.us",
            envio_capilaridade=True,
        )
        User = get_user_model()
        spec = User.objects.create_user("specmask", "sm@x.com", "x", is_staff=True)
        PerfilStaff.objects.create(
            user=spec, papel=PerfilStaff.Papel.ESPECIALISTA, whatsapp="5531911112222"
        )
        self.pdv.especialista = spec
        self.pdv.save(update_fields=["especialista"])
        self.client.force_login(spec)
        from gestao.models import InstanciaWhatsApp

        InstanciaWhatsApp.objects.create(
            user=spec, nome=f"nio_u{spec.pk}", estado="open"
        )
        fake = MagicMock()
        fake.status_code = 200
        fake.json.return_value = {"key": {"id": "ml-esp"}}
        with patch(
            "gestao.messaging.instancia.EvolutionConnectionService.get_status",
            return_value={"state": "open", "connected": True},
        ), patch("gestao.messaging.syncwa.requests.post", return_value=fake) as post:
            r = self.client.post(
                reverse("gestao_capilaridade"),
                {"action": "enviar_pdv", "parceiro": self.pdv.id},
            )
        self.assertEqual(r.status_code, 302)
        logs = EnvioWhatsApp.objects.filter(tipo=EnvioWhatsApp.Tipo.CAPILARIDADE)
        self.assertTrue(logs.exists())
        self.assertEqual(logs.first().criado_por, spec)
        for log in logs:
            self.assertIn("5531911112222", log.destino_jid)
            self.assertNotIn("120363grupo", log.destino_jid)
        for call in post.call_args_list:
            self.assertNotIn("120363grupo", call.kwargs["json"]["number"])
            self.assertIn(f"/message/", call.args[0])
            self.assertIn("nio_gc_tickets", call.args[0])
            self.assertNotIn(f"nio_u{spec.pk}", call.args[0])

    def test_enviar_teste_via_envios(self):
        from unittest.mock import MagicMock, patch

        from gestao.models import EnvioWhatsApp

        fake = MagicMock()
        fake.status_code = 200
        fake.json.return_value = {"key": {"id": "ml-t"}}
        with patch("gestao.messaging.syncwa.requests.post", return_value=fake):
            with override_settings(SYNCWA_TEST_JID="5531777777777"):
                r = self.client.post(reverse("gestao_envios"), {"action": "teste"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(EnvioWhatsApp.objects.filter(tipo=EnvioWhatsApp.Tipo.TESTE).exists())

    def test_especialista_cadastra_e_envia_pela_lista_propria(self):
        from unittest.mock import MagicMock, patch

        from gestao.messaging.envio import destinos_para_envio
        from gestao.models import Destinatario, InstanciaWhatsApp

        User = get_user_model()
        spec = User.objects.create_user("specdest", "sd@x.com", "x", is_staff=True)
        PerfilStaff.objects.create(
            user=spec, papel=PerfilStaff.Papel.ESPECIALISTA, whatsapp="5531911112222"
        )
        self.pdv.especialista = spec
        self.pdv.save(update_fields=["especialista"])
        Destinatario.objects.create(
            parceiro=self.pdv,
            nome="Grupo gestão",
            jid="120363gestao@g.us",
            envio_capilaridade=True,
        )
        pessoal = Destinatario.objects.create(
            parceiro=self.pdv,
            owner=spec,
            nome="Grupo da Ana",
            jid="120363ana@g.us",
            envio_capilaridade=True,
        )
        destinos = destinos_para_envio(spec, "envio_capilaridade", self.pdv)
        self.assertEqual([d.jid for d in destinos], ["120363ana@g.us"])
        self.assertEqual(destinos[0].destinatario, pessoal)
        gestor_dest = destinos_para_envio(self.gestor, "envio_capilaridade", self.pdv)
        self.assertEqual([d.jid for d in gestor_dest], ["120363gestao@g.us"])

        InstanciaWhatsApp.objects.create(
            user=spec, nome=f"nio_u{spec.pk}", estado="open"
        )
        self.client.force_login(spec)
        fake = MagicMock()
        fake.status_code = 200
        fake.json.return_value = {"key": {"id": "ml-lista"}}
        with patch(
            "gestao.messaging.instancia.EvolutionConnectionService.get_status",
            return_value={"state": "open", "connected": True},
        ), patch("gestao.messaging.syncwa.requests.post", return_value=fake) as post:
            r = self.client.post(
                reverse("gestao_capilaridade"),
                {"action": "enviar_pdv", "parceiro": self.pdv.id},
            )
        self.assertEqual(r.status_code, 302)
        for call in post.call_args_list:
            num = call.kwargs["json"].get("number", "")
            self.assertNotIn("120363gestao", num)
            self.assertNotIn("5531911112222", num)
            self.assertIn("120363ana", num)

    def test_especialista_acessa_lista_propria_e_nao_a_da_gestao(self):
        from gestao.models import Destinatario

        User = get_user_model()
        spec = User.objects.create_user("speclista", "sl@x.com", "x", is_staff=True)
        PerfilStaff.objects.create(user=spec, papel=PerfilStaff.Papel.ESPECIALISTA)
        colega = User.objects.create_user("colega", "co@x.com", "x", is_staff=True)
        PerfilStaff.objects.create(user=colega, papel=PerfilStaff.Papel.ESPECIALISTA)
        self.pdv.especialista = spec
        self.pdv.save(update_fields=["especialista"])
        pdv_colega = Parceiro.objects.create(
            codigo_pdv="col1", nome="PDV Colega", especialista=colega
        )
        gestao_dest = Destinatario.objects.create(
            parceiro=self.pdv, nome="Grupo gestão secreto", jid="120363sec@g.us"
        )
        dest_colega = Destinatario.objects.create(
            parceiro=pdv_colega,
            owner=colega,
            nome="Grupo do colega",
            jid="120363col@g.us",
        )
        self.client.force_login(spec)
        r = self.client.get(reverse("gestao_destinatarios"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "sua")
        self.assertNotContains(r, "Grupo gestão secreto")
        self.assertNotContains(r, "Grupo do colega")
        criar = self.client.post(
            reverse("gestao_destinatarios"),
            {
                "parceiro": self.pdv.id,
                "nome": "Meu grupo",
                "jid": "120363meu@g.us",
                "tipo": Destinatario.TipoDestino.GRUPO,
                "prioridade": 10,
                "ativo": "on",
                "envio_capilaridade": "on",
            },
        )
        self.assertEqual(criar.status_code, 302)
        meu = Destinatario.objects.get(nome="Meu grupo")
        self.assertEqual(meu.owner, spec)
        self.assertEqual(
            self.client.get(reverse("gestao_destinatario_editar", args=[gestao_dest.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("gestao_destinatario_editar", args=[dest_colega.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("gestao_destinatario_editar", args=[meu.pk])).status_code,
            200,
        )

    def test_gerencia_acessa_destinatarios(self):
        User = get_user_model()
        ger = User.objects.create_user("gerdest", "gd@x.com", "x", is_staff=True)
        PerfilStaff.objects.create(
            user=ger, papel=PerfilStaff.Papel.GERENCIA, gerencia="PP"
        )
        spec = User.objects.create_user("specpp", "spp@x.com", "x", is_staff=True)
        PerfilStaff.objects.create(
            user=spec, papel=PerfilStaff.Papel.ESPECIALISTA, gerencia="PP"
        )
        self.pdv.especialista = spec
        self.pdv.save(update_fields=["especialista"])
        self.client.force_login(ger)
        r = self.client.get(reverse("gestao_destinatarios"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "sua")
        self.assertIn(
            self.pdv.pk,
            r.context["form"].fields["parceiro"].queryset.values_list("pk", flat=True),
        )


class ComissionamentoTests(TestCase):
    def setUp(self):
        self.pdv = Parceiro.objects.create(
            codigo_pdv="31",
            nome="INOVA MG",
            razao_social="LUISA SERVICOS DE TELEFONIA MOVEL LTDA",
        )

    def _ciclo_xlsx(self):
        wb = Workbook()
        ws_p = wb.active
        ws_p.title = "PEDIDO"
        ws_p.append(
            [
                "DOCUMENTO DE COMPRAS",
                "ITEM",
                "VALOR",
                "FORNECEDOR",
                "RAZAO SOCIAL",
                "CNPJ",
                "CANAL",
                "CENTRO",
                "CICLO",
            ]
        )
        ws_p.append(
            [
                "450001",
                "10",
                "100,50",
                "HANA1",
                "LUISA SERVICOS DE TELEFONIA MOVEL LTDA",
                "123",
                "VAREJO",
                "MG",
                "202608",
            ]
        )
        ws_p.append(
            [
                "450002",
                "20",
                "50,00",
                "HANA2",
                "OUTRA EMPRESA LTDA",
                "999",
                "VAREJO",
                "MG",
                "202608",
            ]
        )
        ws_l = wb.create_sheet("LINHA_A_LINHA")
        ws_l.append(["RAZAO SOCIAL", "SUB_EVENTO", "COMISSAO"])
        ws_l.append(["LUISA SERVICOS DE TELEFONIA MOVEL LTDA", "ATIVACAO", "100,50"])
        ws_l.append(["OUTRA EMPRESA LTDA", "ATIVACAO", "50,00"])
        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        buf.name = "ciclo.xlsx"
        return buf

    def test_processar_filtra_por_razao(self):
        from gestao.models import LoteImportacao, RelatorioComissionamento
        from gestao.pipelines.comissionamento import processar_comissionamento

        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            arquivo_nome="ciclo.xlsx",
            ok=True,
        )
        resumo = processar_comissionamento(self._ciclo_xlsx(), "ciclo.xlsx", lote)
        self.assertEqual(resumo["pdvs"], 1)
        rel = RelatorioComissionamento.objects.get()
        self.assertEqual(rel.parceiro_id, self.pdv.id)
        self.assertEqual(rel.qtd_pedido, 1)
        self.assertEqual(rel.qtd_linha, 1)
        self.assertTrue(rel.arquivo)
        self.assertIn("Comissionamento", rel.mensagem)
        self.assertIn("*EMISSÃO DE NOTA FISCAL*", rel.mensagem)
        self.assertIn("CLIENT CO SERVICOS DE REDE NORDESTE S.A.", rel.mensagem)
        self.assertIn("CNPJ: 53.420.564/0001-40", rel.mensagem)
        self.assertIn("PEDIDO DE COMPRA: 4500XXXXXXX ITEM: 10", rel.mensagem)
        self.assertIn("recebimentonfes@niointernet.com.br", rel.mensagem)
        self.assertIn("rogerio.pacheco@niointernet.com.br", rel.mensagem)
        self.assertIn("PP-GestaodosParceiros@niointernet.com.br", rel.mensagem)
        self.assertIn("Deixe o corpo do e-mail vazio.", rel.mensagem)
        self.assertIn(
            "Título deste envio: *LUISA SERVICOS DE TELEFONIA MOVEL LTDA 202608*",
            rel.mensagem,
        )

        import openpyxl
        rel.arquivo.open("rb")
        wb = openpyxl.load_workbook(rel.arquivo)
        self.assertIn("PEDIDO", wb.sheetnames)
        self.assertIn("LINHA_A_LINHA", wb.sheetnames)
        ws_pedido = wb["PEDIDO"]
        self.assertEqual(ws_pedido.cell(1, 1).fill.start_color.rgb, "001A365D")
        self.assertEqual(ws_pedido.cell(1, 1).font.color.rgb, "00FFFFFF")
        self.assertTrue(ws_pedido.views.sheetView[0].showGridLines)

    def test_comissionamento_email_copia_especialista_do_parceiro(self):
        from django.contrib.auth import get_user_model
        from gestao.models import LoteImportacao, RelatorioComissionamento
        from gestao.pipelines.comissionamento import processar_comissionamento

        User = get_user_model()
        especialista = User.objects.create(
            username="samuel",
            email="samuel.pires@niointernet.com.br",
        )
        self.pdv.especialista = especialista
        self.pdv.save(update_fields=["especialista"])

        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            arquivo_nome="ciclo.xlsx",
            ok=True,
        )
        processar_comissionamento(self._ciclo_xlsx(), "ciclo.xlsx", lote)
        rel = RelatorioComissionamento.objects.get()
        self.assertIn("Com cópia para: samuel.pires@niointernet.com.br e PP-GestaodosParceiros@niointernet.com.br", rel.mensagem)
        self.assertNotIn("rogerio.pacheco@niointernet.com.br", rel.mensagem)

    def test_mensagem_antiga_ganha_tomador_de_alagoas(self):
        from gestao.models import LoteImportacao, RelatorioComissionamento
        from gestao.messaging.envio import formatar_mensagem_comissionamento

        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            arquivo_nome="ciclo.xlsx",
            ok=True,
        )
        rel = RelatorioComissionamento.objects.create(
            lote=lote,
            parceiro=self.pdv,
            pdv_nome="INOVA MG",
            mensagem=(
                "📁 *Comissionamento por PDV*\n"
                "PDV: *INOVA MG*\n"
                "\n"
                "RAZÃO SOCIAL: LUISA SERVICOS DE TELEFONIA MOVEL LTDA\n"
                "REFERÊNCIA: COMISSAO 1QNOV26\n"
                "\n"
                "Orientação para envio do email: \n"
                "Enviar o email para recebimentonfes@niointernet.com.br\n"
                "E o assunto do email deverá ser LUISA SERVICOS_1QNOV26"
            ),
        )
        texto = formatar_mensagem_comissionamento(rel)
        self.assertIn("*Comissionamento por PDV*", texto)
        self.assertIn("CLIENT CO SERVICOS DE REDE NORDESTE S.A.", texto)
        self.assertIn("PEDIDO DE COMPRA: 4500XXXXXXX ITEM: 10", texto)
        self.assertIn(
            "Título deste envio: *LUISA SERVICOS DE TELEFONIA MOVEL LTDA 1QNOV26*",
            texto,
        )
        self.assertNotIn("Orientação para envio do email", texto)
        self.assertNotIn("E o assunto do email deverá ser", texto)

    def test_botao_baixar_planilha_presente_na_view(self):
        from django.contrib.auth import get_user_model
        from gestao.models import LoteImportacao, RelatorioComissionamento
        from gestao.pipelines.comissionamento import processar_comissionamento
        from tickets.models import PerfilStaff

        User = get_user_model()
        user = User.objects.create_superuser("admin_comiss", "admin@teste.com", "senha123")
        PerfilStaff.objects.create(user=user, papel=PerfilStaff.Papel.GESTOR)
        self.pdv.especialista = user
        self.pdv.save(update_fields=["especialista"])
        self.client.force_login(user)

        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            arquivo_nome="ciclo.xlsx",
            ok=True,
        )
        processar_comissionamento(self._ciclo_xlsx(), "ciclo.xlsx", lote)
        resp = self.client.get("/gestao/comissionamento/")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "📥 Baixar Planilha")

        rel = RelatorioComissionamento.objects.get()
        url_download = f"/gestao/comissionamento/{rel.id}/download/"
        self.assertContains(resp, url_download)

        resp_down = self.client.get(url_download)
        self.assertEqual(resp_down.status_code, 200)
        self.assertEqual(
            resp_down["Content-Type"],
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        self.assertIn("attachment; filename=", resp_down["Content-Disposition"])

        import io, openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(resp_down.content))
        self.assertIn("PEDIDO", wb.sheetnames)
        self.assertIn("LINHA_A_LINHA", wb.sheetnames)

    def test_enviar_comissionamento_email_especialista(self):
        from unittest.mock import patch
        from django.contrib.auth import get_user_model
        from gestao.models import LoteImportacao, RelatorioComissionamento
        from gestao.messaging.envio import enviar_comissionamento_email_especialista
        from gestao.pipelines.comissionamento import processar_comissionamento

        User = get_user_model()
        esp = User.objects.create(username="samuel_test", email="samuel.pires@niointernet.com.br", first_name="Samuel Pires")
        self.pdv.especialista = esp
        self.pdv.save(update_fields=["especialista"])

        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            arquivo_nome="ciclo.xlsx",
            ok=True,
        )
        processar_comissionamento(self._ciclo_xlsx(), "ciclo.xlsx", lote)
        rel = RelatorioComissionamento.objects.get()

        with patch("gestao.messaging.envio.smtp_configurado", return_value=True), \
             patch("gestao.messaging.envio.enviar_email_com_anexos", return_value=(True, "")) as mock_send:
            ok, msg = enviar_comissionamento_email_especialista(rel)
            self.assertTrue(ok)
            self.assertIn("samuel.pires@niointernet.com.br", msg)
            mock_send.assert_called_once()
            args, kwargs = mock_send.call_args
            self.assertEqual(args[0], ["samuel.pires@niointernet.com.br"])
            self.assertIn("Comissionamento", kwargs["assunto"])
            self.assertTrue(len(kwargs["anexos"]) >= 1)
            self.assertIn(".xlsx", kwargs["anexos"][0][0])

    def test_botao_e_action_enviar_email_especialista_view(self):
        from unittest.mock import patch
        from django.contrib.auth import get_user_model
        from gestao.models import LoteImportacao, RelatorioComissionamento
        from gestao.pipelines.comissionamento import processar_comissionamento
        from tickets.models import PerfilStaff

        User = get_user_model()
        user = User.objects.create_superuser("admin_esp", "admin_esp@teste.com", "senha123")
        PerfilStaff.objects.create(user=user, papel=PerfilStaff.Papel.GESTOR)
        esp = User.objects.create(username="jessica_test", email="jessica.kaster@niointernet.com.br")
        self.pdv.especialista = esp
        self.pdv.save(update_fields=["especialista"])
        self.client.force_login(user)

        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            arquivo_nome="ciclo.xlsx",
            ok=True,
        )
        processar_comissionamento(self._ciclo_xlsx(), "ciclo.xlsx", lote)
        rel = RelatorioComissionamento.objects.get()

        resp = self.client.get("/gestao/comissionamento/?escopo=todos")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "✉️ Enviar para Especialista")

        with patch("gestao.messaging.envio.smtp_configurado", return_value=True), \
             patch("gestao.messaging.envio.enviar_email_com_anexos", return_value=(True, "")):
            resp_post = self.client.post(
                "/gestao/comissionamento/?escopo=todos",
                {"action": "enviar_email_especialista", "relatorio_id": rel.id, "escopo": "todos"},
                follow=True,
            )
            self.assertEqual(resp_post.status_code, 200)
            self.assertContains(resp_post, "enviados para jessica.kaster@niointernet.com.br com sucesso")

    def test_formatar_html_email_comissionamento(self):
        from gestao.models import LoteImportacao, RelatorioComissionamento
        from gestao.messaging.envio import formatar_html_email_comissionamento
        from gestao.pipelines.comissionamento import processar_comissionamento

        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            arquivo_nome="ciclo.xlsx",
            ok=True,
        )
        processar_comissionamento(self._ciclo_xlsx(), "ciclo.xlsx", lote)
        rel = RelatorioComissionamento.objects.get()

        html_out = formatar_html_email_comissionamento(rel, "Samuel Pires")
        self.assertIn("Olá, <strong>Samuel Pires</strong>!", html_out)
        self.assertIn("<strong>Comissionamento por PDV</strong>", html_out)
        self.assertIn("PDV: <strong>INOVA MG</strong>", html_out)
        self.assertIn("LUISA SERVICOS DE TELEFONIA MOVEL LTDA", html_out)
        self.assertIn("EMISSÃO DE NOTA FISCAL", html_out)
        self.assertIn("CLIENT CO SERVICOS DE REDE NORDESTE S.A.", html_out)
        self.assertIn("Como enviar o e-mail", html_out)
        self.assertIn("#fefce8", html_out)  # Bloco de destaque para instruções

    def test_enviar_lote_email_view(self):
        from unittest.mock import patch
        from django.contrib.auth import get_user_model
        from gestao.models import LoteImportacao, RelatorioComissionamento
        from gestao.pipelines.comissionamento import processar_comissionamento
        from tickets.models import PerfilStaff

        User = get_user_model()
        user = User.objects.create_superuser("admin_lote", "admin_lote@teste.com", "senha123")
        PerfilStaff.objects.create(user=user, papel=PerfilStaff.Papel.GESTOR)
        esp = User.objects.create(username="samuel_lote", email="samuel@niointernet.com.br")
        self.pdv.especialista = esp
        self.pdv.save(update_fields=["especialista"])
        self.client.force_login(user)

        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            arquivo_nome="ciclo.xlsx",
            ok=True,
        )
        processar_comissionamento(self._ciclo_xlsx(), "ciclo.xlsx", lote)

        with patch("gestao.messaging.envio.smtp_configurado", return_value=True), \
             patch("gestao.messaging.envio.enviar_email_com_anexos", return_value=(True, "")):
            resp = self.client.post(
                "/gestao/comissionamento/?escopo=todos",
                {"action": "enviar_lote_email", "lote": lote.id, "escopo": "todos"},
                follow=True,
            )
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, "Comissionamento (lote E-mail)")

    def test_destinos_comissionamento_especialista_nao_admin(self):
        from django.contrib.auth import get_user_model
        from gestao.messaging.envio import destinos_para_envio
        from tickets.models import ContatoParceiro, PerfilStaff

        User = get_user_model()
        esp = User.objects.create(username="ricardo_test", first_name="Ricardo Santos")
        PerfilStaff.objects.create(user=esp, papel=PerfilStaff.Papel.ESPECIALISTA, whatsapp="5521999575120")
        self.pdv.especialista = esp
        self.pdv.save(update_fields=["especialista"])

        ContatoParceiro.objects.create(
            parceiro=self.pdv,
            nome="Empresario",
            cargo=ContatoParceiro.Cargo.EMPRESARIO,
            telefone="5511999999999",
            ativo=True,
        )

        destinos = destinos_para_envio(None, "envio_comissionamento", self.pdv)
        self.assertEqual(len(destinos), 1)
        self.assertEqual(destinos[0].jid, "5521999575120")
        self.assertIn("Ricardo", destinos[0].nome)

    def test_destinos_comissionamento_especialista_admin(self):
        from django.contrib.auth import get_user_model
        from gestao.messaging.envio import destinos_para_envio
        from tickets.models import ContatoParceiro

        User = get_user_model()
        admin_user = User.objects.create(username="admin", first_name="Admin")
        self.pdv.especialista = admin_user
        self.pdv.save(update_fields=["especialista"])

        ContatoParceiro.objects.create(
            parceiro=self.pdv,
            nome="Empresario Dono",
            cargo=ContatoParceiro.Cargo.EMPRESARIO,
            telefone="5511888888888",
            ativo=True,
        )

        destinos = destinos_para_envio(None, "envio_comissionamento", self.pdv)
        self.assertEqual(len(destinos), 1)
        self.assertEqual(destinos[0].jid, "5511888888888")
        self.assertEqual(destinos[0].nome, "Empresario Dono")

    def test_destinos_comissionamento_especialista_sem_whatsapp(self):
        from django.contrib.auth import get_user_model
        from gestao.messaging.envio import enviar_comissionamento_pdv
        from gestao.models import LoteImportacao, RelatorioComissionamento
        from gestao.pipelines.comissionamento import processar_comissionamento

        User = get_user_model()
        esp = User.objects.create(username="ricardo_sem_wpp", first_name="Ricardo Santos")
        self.pdv.especialista = esp
        self.pdv.save(update_fields=["especialista"])

        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            arquivo_nome="ciclo.xlsx",
            ok=True,
        )
        processar_comissionamento(self._ciclo_xlsx(), "ciclo.xlsx", lote)
        rel = RelatorioComissionamento.objects.get()

        resumo = enviar_comissionamento_pdv(self.pdv, relatorio=rel)
        self.assertEqual(resumo.erros, 1)
        self.assertTrue(any("não possui WhatsApp cadastrado" in d for d in resumo.detalhes))

    def test_mapa_pdv_razoes_inclui_especialista_nome(self):
        from django.contrib.auth import get_user_model
        from gestao.pipelines.comissionamento import mapa_pdv_razoes

        User = get_user_model()
        esp = User.objects.create(username="ricardo_mapa", first_name="Ricardo Duarte")
        self.pdv.especialista = esp
        self.pdv.save(update_fields=["especialista"])

        mapa = mapa_pdv_razoes()
        self.assertIn(self.pdv.id, mapa)
        self.assertEqual(mapa[self.pdv.id]["especialista_nome"], "Ricardo Duarte")

    def test_mapa_inclui_pdv_sem_razao_usando_nome(self):
        from gestao.pipelines.comissionamento import mapa_pdv_razoes

        self.pdv.razao_social = ""
        self.pdv.save(update_fields=["razao_social"])
        mapa = mapa_pdv_razoes()
        self.assertIn(self.pdv.id, mapa)
        self.assertEqual(mapa[self.pdv.id]["razoes"], ["INOVA MG"])

    def test_exige_pdvs_ativos_para_processar(self):
        from gestao.models import LoteImportacao
        from gestao.pipelines.comissionamento import processar_comissionamento
        from tickets.models import Parceiro

        Parceiro.objects.all().update(ativo=False)
        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            arquivo_nome="ciclo.xlsx",
            ok=True,
        )
        with self.assertRaises(ValueError):
            processar_comissionamento(self._ciclo_xlsx(), "ciclo.xlsx", lote)

    def test_casa_razao_por_prefixo_do_nome_pdv(self):
        """Planilha com razão longa casa com PDV cadastrado só pelo nome curto (ex.: BARUCH)."""
        from gestao.models import LoteImportacao, RelatorioComissionamento
        from gestao.pipelines.comissionamento import processar_comissionamento

        baruch = Parceiro.objects.create(
            codigo_pdv="77",
            nome="BARUCH TELECOMUNICACOES",
            razao_social="",
        )
        wb = Workbook()
        ws_p = wb.active
        ws_p.title = "PEDIDO"
        ws_p.append(
            [
                "DOCUMENTO DE COMPRAS",
                "ITEM",
                "VALOR",
                "FORNECEDOR",
                "RAZAO SOCIAL",
                "CNPJ",
                "CANAL",
                "CENTRO",
                "CICLO",
            ]
        )
        ws_p.append(
            [
                "450099",
                "10",
                "10,00",
                "H",
                "BARUCH TELECOMUNICACOES LTDA",
                "1",
                "PAP",
                "140",
                "202611",
            ]
        )
        ws_l = wb.create_sheet("LINHA_A_LINHA")
        ws_l.append(["RAZAO SOCIAL", "SUB_EVENTO", "COMISSAO"])
        ws_l.append(["BARUCH TELECOMUNICACOES LTDA", "ATIVACAO", "10,00"])
        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        buf.name = "baruch.xlsx"

        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            arquivo_nome="baruch.xlsx",
            ok=True,
        )
        resumo = processar_comissionamento(buf, "baruch.xlsx", lote)
        self.assertGreaterEqual(resumo["pdvs"], 1)
        self.assertTrue(
            RelatorioComissionamento.objects.filter(parceiro=baruch).exists()
        )

    def test_comissionamento_nao_atribui_alfa_omega_ao_pdv_alfa(self):
        """Razão ALFA E OMEGA… não pode ir para o PDV fantasia ALFA (prefixo curto)."""
        from gestao.models import LoteImportacao, RelatorioComissionamento
        from gestao.pipelines.comissionamento import processar_comissionamento

        alfa = Parceiro.objects.create(codigo_pdv="a1", nome="ALFA", razao_social="")
        alfa_omega = Parceiro.objects.create(
            codigo_pdv="a2",
            nome="ALFA&OMEGA",
            razao_social="ALFA E OMEGA TELECOM LTDA",
        )
        wb = Workbook()
        ws_p = wb.active
        ws_p.title = "PEDIDO"
        ws_p.append(
            [
                "DOCUMENTO DE COMPRAS",
                "ITEM",
                "VALOR",
                "FORNECEDOR",
                "RAZAO SOCIAL",
                "CNPJ",
                "CANAL",
                "CENTRO",
                "CICLO",
            ]
        )
        ws_p.append(
            [
                "4500166663",
                "10",
                "30470,00",
                "H",
                "ALFA E OMEGA TELECOM LTDA",
                "62463154000177",
                "PAP",
                "140",
                "202612",
            ]
        )
        ws_l = wb.create_sheet("LINHA_A_LINHA")
        ws_l.append(["RAZAO SOCIAL", "SUB_EVENTO", "COMISSAO"])
        ws_l.append(["ALFA E OMEGA TELECOM LTDA", "ATIVACAO", "100,00"])
        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        buf.name = "alfa.xlsx"

        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            arquivo_nome="alfa.xlsx",
            ok=True,
        )
        processar_comissionamento(buf, "alfa.xlsx", lote)
        self.assertFalse(
            RelatorioComissionamento.objects.filter(parceiro=alfa).exists()
        )
        self.assertTrue(
            RelatorioComissionamento.objects.filter(parceiro=alfa_omega).exists()
        )

    def test_enviar_pdv_usa_relatorio_do_lote_exibido_nao_o_mais_recente(self):
        """Reenvio de ciclo anterior: WhatsApp do card deve usar o relatório exibido, não o NOV mais novo."""
        from unittest.mock import patch
        from django.contrib.auth import get_user_model
        from django.core.files.base import ContentFile
        from gestao.models import LoteImportacao, RelatorioComissionamento
        from tickets.models import ContatoParceiro, PerfilStaff

        User = get_user_model()
        user = User.objects.create_superuser("admin_ciclo", "admin_ciclo@teste.com", "senha123")
        PerfilStaff.objects.create(user=user, papel=PerfilStaff.Papel.GESTOR)
        ContatoParceiro.objects.create(
            parceiro=self.pdv,
            nome="Empresario",
            telefone="5511999990000",
            cargo=ContatoParceiro.Cargo.EMPRESARIO,
            ativo=True,
        )
        self.client.force_login(user)

        lote_out = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            arquivo_nome="202610_1Q_OUT.xlsx",
            ok=True,
        )
        lote_nov = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            arquivo_nome="202611_1Q_NOV.xlsx",
            ok=True,
        )
        rel_out = RelatorioComissionamento.objects.create(
            lote=lote_out,
            parceiro=self.pdv,
            pdv_nome=self.pdv.nome,
            mensagem="*Comissionamento*\nREFERÊNCIA: COMISSAO 1QOUT26\nVALOR: R$ 10,00",
            qtd_pedido=1,
            qtd_linha=1,
        )
        rel_out.arquivo.save("out.xlsx", ContentFile(b"out"), save=True)
        rel_nov = RelatorioComissionamento.objects.create(
            lote=lote_nov,
            parceiro=self.pdv,
            pdv_nome=self.pdv.nome,
            mensagem="*Comissionamento*\nREFERÊNCIA: COMISSAO 1QNOV26\nVALOR: R$ 99,00",
            qtd_pedido=1,
            qtd_linha=1,
        )
        rel_nov.arquivo.save("nov.xlsx", ContentFile(b"nov"), save=True)

        with patch("gestao.views.syncwa_configurado", return_value=True), patch(
            "gestao.messaging.envio._enviar_com_anexo"
        ) as mock_envio:
            from gestao.messaging.envio import ResumoEnvio

            mock_envio.return_value = ResumoEnvio(enviados=1)
            resp = self.client.post(
                f"/gestao/comissionamento/?escopo=todos&lote={lote_out.id}",
                {
                    "action": "enviar_pdv",
                    "parceiro": self.pdv.id,
                    "relatorio_id": rel_out.id,
                    "lote": lote_out.id,
                    "escopo": "todos",
                },
            )
            self.assertEqual(resp.status_code, 302)
            self.assertIn(f"lote={lote_out.id}", resp.url)
            mock_envio.assert_called_once()
            mensagem = mock_envio.call_args.kwargs["mensagem"]
            self.assertIn("REFERÊNCIA: COMISSAO 1QOUT26", mensagem)
            self.assertNotIn("REFERÊNCIA: COMISSAO 1QNOV26", mensagem)

    def test_trava_bloqueia_segundo_upload_em_andamento(self):
        from django.contrib.auth import get_user_model
        from django.core.files.uploadedfile import SimpleUploadedFile
        from gestao.models import LoteImportacao
        from tickets.models import PerfilStaff

        User = get_user_model()
        user = User.objects.create_superuser("admin_trava", "trava@teste.com", "senha123")
        PerfilStaff.objects.create(user=user, papel=PerfilStaff.Papel.GESTOR)
        self.client.force_login(user)

        LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            arquivo_nome="ciclo_em_andamento.xlsx",
            ok=False,
            gerencia="",
            criado_por=user,
            resumo={"status": "processando", "progresso": 10, "etapa": "Processando"},
        )
        buf = self._ciclo_xlsx()
        uploaded = SimpleUploadedFile(
            "ciclo.xlsx",
            buf.read(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        resp = self.client.post(
            "/gestao/comissionamento/?escopo=todos",
            {"escopo": "todos", "arquivo": uploaded},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            LoteImportacao.objects.filter(
                tipo=LoteImportacao.Tipo.COMISSIONAMENTO, ok=True
            ).count(),
            0,
        )
        self.assertEqual(
            LoteImportacao.objects.filter(
                tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
                ok=False,
                resumo__status="processando",
            ).count(),
            1,
        )

        resp_get = self.client.get("/gestao/comissionamento/?escopo=todos")
        self.assertEqual(resp_get.status_code, 200)
        self.assertContains(resp_get, "ciclo_em_andamento.xlsx")
        self.assertContains(resp_get, "comiss-import-btn")
        self.assertIsNone(resp_get.context["form"])

    def test_upload_enfileira_task_sem_processar_no_request(self):
        from unittest.mock import MagicMock, patch
        from django.contrib.auth import get_user_model
        from django.core.files.uploadedfile import SimpleUploadedFile
        from gestao.models import LoteImportacao, RelatorioComissionamento
        from tickets.models import PerfilStaff

        User = get_user_model()
        user = User.objects.create_superuser("admin_fila", "fila@teste.com", "senha123")
        PerfilStaff.objects.create(user=user, papel=PerfilStaff.Papel.GESTOR)
        self.client.force_login(user)

        buf = self._ciclo_xlsx()
        uploaded = SimpleUploadedFile(
            "ciclo.xlsx",
            buf.read(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        mock_async = MagicMock()
        mock_async.id = "task-fake-1"
        with patch(
            "gestao.tasks.importar_comissionamento_task.delay", return_value=mock_async
        ) as mock_delay:
            resp = self.client.post(
                "/gestao/comissionamento/?escopo=todos",
                {"escopo": "todos", "arquivo": uploaded},
            )
        self.assertEqual(resp.status_code, 302)
        mock_delay.assert_called_once()
        lote = LoteImportacao.objects.get(tipo=LoteImportacao.Tipo.COMISSIONAMENTO)
        self.assertFalse(lote.ok)
        self.assertEqual((lote.resumo or {}).get("status"), "enfileirado")
        self.assertEqual(lote.gerencia, "")
        self.assertEqual(RelatorioComissionamento.objects.count(), 0)

    def test_status_json_pending_comissionamento(self):
        from django.contrib.auth import get_user_model
        from gestao.models import LoteImportacao
        from tickets.models import PerfilStaff

        User = get_user_model()
        user = User.objects.create_superuser("admin_st", "st@teste.com", "senha123")
        PerfilStaff.objects.create(user=user, papel=PerfilStaff.Papel.GESTOR)
        self.client.force_login(user)
        LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            arquivo_nome="ciclo.xlsx",
            ok=False,
            gerencia="",
            resumo={"status": "processando", "progresso": 40, "etapa": "PDVs 10/50"},
        )
        resp = self.client.get("/gestao/comissionamento/status/")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["pending"])
        self.assertEqual(data["progresso"], 40)
        self.assertIn("PDVs", data["etapa"])

    def test_montar_mensagem_via_dataframe(self):
        import pandas as pd
        from gestao.pipelines.comissionamento import montar_mensagem

        pedido = pd.DataFrame(
            [
                {
                    "DOCUMENTO DE COMPRAS": "450001",
                    "ITEM": "10",
                    "VALOR": "100,50",
                    "FORNECEDOR": "HANA1",
                    "RAZAO SOCIAL": "LUISA SERVICOS DE TELEFONIA MOVEL LTDA",
                    "CNPJ": "123",
                    "CANAL": "VAREJO",
                    "CENTRO": "MG",
                    "CICLO": "202608",
                }
            ]
        )
        linha = pd.DataFrame(
            [{"RAZAO SOCIAL": "LUISA SERVICOS DE TELEFONIA MOVEL LTDA", "SUB_EVENTO": "ATIVACAO", "COMISSAO": "100,50"}]
        )
        texto, total_p, total_c = montar_mensagem(
            pdv_nome="INOVA MG",
            pedido_df=pedido,
            linha_df=linha,
        )
        self.assertIn("Comissionamento por PDV", texto)
        self.assertIn("LUISA SERVICOS", texto)
        self.assertGreater(total_p, 0)
        self.assertGreater(total_c, 0)

    def test_lote_global_aparece_para_outra_gerencia(self):
        from django.contrib.auth import get_user_model
        from gestao.models import LoteImportacao
        from tickets.models import PerfilStaff

        User = get_user_model()
        uploader = User.objects.create_user("uploader_pp", password="x")
        PerfilStaff.objects.create(
            user=uploader, papel=PerfilStaff.Papel.GESTOR, gerencia="PP"
        )
        outro = User.objects.create_superuser("gestor_mg", "mg@teste.com", "senha123")
        PerfilStaff.objects.create(
            user=outro, papel=PerfilStaff.Papel.GESTOR, gerencia="MG INTERIOR"
        )

        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            arquivo_nome="ciclo_global.xlsx",
            ok=True,
            gerencia="",
            criado_por=uploader,
            resumo={"status": "ok", "pdvs": 1},
        )

        self.client.force_login(outro)
        resp = self.client.get("/gestao/comissionamento/?escopo=todos")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["ultima_importacao"].id, lote.id)
        self.assertIn(lote.id, {l.id for l in resp.context["lotes"]})
        self.assertContains(resp, "ciclo_global.xlsx")
        self.assertContains(resp, "todas as gerências")

    def test_processar_gera_pdvs_de_especialistas_diferentes(self):
        from django.contrib.auth import get_user_model
        from gestao.models import LoteImportacao, RelatorioComissionamento
        from gestao.pipelines.comissionamento import processar_comissionamento
        from tickets.models import PerfilStaff

        User = get_user_model()
        esp_a = User.objects.create_user("esp_a", password="x")
        PerfilStaff.objects.create(
            user=esp_a, papel=PerfilStaff.Papel.ESPECIALISTA, gerencia="PP"
        )
        esp_b = User.objects.create_user("esp_b", password="x")
        PerfilStaff.objects.create(
            user=esp_b, papel=PerfilStaff.Papel.ESPECIALISTA, gerencia="MG INTERIOR"
        )
        self.pdv.especialista = esp_a
        self.pdv.save(update_fields=["especialista"])
        pdv_b = Parceiro.objects.create(
            codigo_pdv="88",
            nome="OUTRO PDV",
            razao_social="OUTRA EMPRESA LTDA",
            especialista=esp_b,
        )

        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            arquivo_nome="ciclo.xlsx",
            ok=False,
            gerencia="",
            resumo={"status": "processando", "progresso": 0},
        )
        resumo = processar_comissionamento(self._ciclo_xlsx(), "ciclo.xlsx", lote)
        self.assertEqual(resumo["pdvs"], 2)
        self.assertTrue(
            RelatorioComissionamento.objects.filter(lote=lote, parceiro=self.pdv).exists()
        )
        self.assertTrue(
            RelatorioComissionamento.objects.filter(lote=lote, parceiro=pdv_b).exists()
        )

    def test_importar_pela_tela_cria_lote_global_e_libera_trava(self):
        """Com CELERY_ALWAYS_EAGER a task roda no POST e finaliza o lote global."""
        from django.contrib.auth import get_user_model
        from django.core.files.uploadedfile import SimpleUploadedFile
        from gestao.models import LoteImportacao
        from tickets.models import PerfilStaff

        User = get_user_model()
        user = User.objects.create_superuser("admin_global", "global@teste.com", "senha123")
        PerfilStaff.objects.create(
            user=user, papel=PerfilStaff.Papel.GESTOR, gerencia="PP"
        )
        self.client.force_login(user)

        buf = self._ciclo_xlsx()
        uploaded = SimpleUploadedFile(
            "ciclo.xlsx",
            buf.read(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        resp = self.client.post(
            "/gestao/comissionamento/?escopo=todos",
            {"escopo": "todos", "arquivo": uploaded},
        )
        self.assertEqual(resp.status_code, 302)
        lote = LoteImportacao.objects.get(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO, ok=True
        )
        self.assertEqual(lote.gerencia, "")
        self.assertEqual((lote.resumo or {}).get("status"), "ok")
        self.assertFalse(
            LoteImportacao.objects.filter(
                tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
                ok=False,
                resumo__status__in=["enfileirado", "processando"],
            ).exists()
        )

    def test_timeout_libera_trava_comissionamento(self):
        from datetime import timedelta
        from django.utils import timezone
        from gestao.models import LoteImportacao
        from gestao.views import (
            COMISSIONAMENTO_LOCK_TIMEOUT_MIN,
            _lote_comissionamento_pendente,
        )

        antigo = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            arquivo_nome="travado.xlsx",
            ok=False,
            gerencia="",
            resumo={"status": "processando", "progresso": 5},
        )
        LoteImportacao.objects.filter(pk=antigo.pk).update(
            criado_em=timezone.now()
            - timedelta(minutes=COMISSIONAMENTO_LOCK_TIMEOUT_MIN + 1)
        )
        self.assertIsNone(_lote_comissionamento_pendente())
        antigo.refresh_from_db()
        self.assertEqual((antigo.resumo or {}).get("status"), "erro")
        self.assertIn("expirada", antigo.erro.lower())


class TarefasTests(TestCase):
    def setUp(self):
        self.pdv = Parceiro.objects.create(codigo_pdv="31", nome="INOVA MG")

    def _xlsx_abertas(self, data_agendamento):
        from datetime import date as d

        if isinstance(data_agendamento, d):
            data_agendamento = data_agendamento.isoformat()
        wb = Workbook()
        ws = wb.active
        ws.append(
            [
                "sg_uf",
                "nm_municipio",
                "INDICADOR",
                "nm_pdv_rel",
                "DT_AGENDAMENTO",
                "nr_ordem",
            ]
        )
        ws.append(["MG", "BH", "TAREFAS ABERTAS", "INOVA MG", data_agendamento, "1"])
        ws.append(["MG", "Uberlândia", "TAREFAS ABERTAS", "INOVA MG", data_agendamento, "2"])
        ws.append(["SP", "SP", "TAREFAS ABERTAS", "OUTRO", data_agendamento, "3"])
        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        buf.name = "tarefas.xlsx"
        return buf

    def test_abertas_por_pdv(self):
        from gestao.models import LoteImportacao, RelatorioTarefa
        from gestao.periodo import hoje
        from gestao.pipelines.tarefas import processar_tarefas

        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.TAREFAS, arquivo_nome="t.xlsx", ok=True
        )
        resumo = processar_tarefas(self._xlsx_abertas(hoje()), "t.xlsx", lote)
        self.assertEqual(resumo["modo"], "abertas")
        self.assertEqual(resumo["relatorios"], 2)
        self.assertEqual(resumo["total_hoje"], 3)
        rel = RelatorioTarefa.objects.get(parceiro=self.pdv)
        self.assertEqual(rel.total, 2)
        self.assertIn("Resumo de Tarefas", rel.mensagem)
        self.assertNotIn("(MG) -", rel.mensagem)
        self.assertIn("BH (MG)", rel.mensagem)
        outro = RelatorioTarefa.objects.get(pdv_nome="OUTRO")
        self.assertEqual(outro.total, 1)
        self.assertIn("SP (SP)", outro.mensagem)
        self.assertIsNone(outro.parceiro_id)

    def test_abertas_inclui_todas_as_ufs(self):
        from gestao.models import LoteImportacao, RelatorioTarefa
        from gestao.periodo import hoje
        from gestao.pipelines.tarefas import processar_tarefas

        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.TAREFAS, arquivo_nome="t.xlsx", ok=True
        )
        processar_tarefas(self._xlsx_abertas(hoje()), "t.xlsx", lote)
        totais = {
            r.pdv_nome: r.total for r in RelatorioTarefa.objects.all()
        }
        self.assertEqual(totais["INOVA MG"], 2)
        self.assertEqual(totais["OUTRO"], 1)

    def test_fechadas_consolidado(self):
        from gestao.models import LoteImportacao, RelatorioTarefa
        from gestao.periodo import hoje
        from gestao.pipelines.tarefas import processar_tarefas

        wb = Workbook()
        ws = wb.active
        ws.append(["sg_uf", "nm_municipio", "INDICADOR", "dt_fim_execucao_real"])
        ws.append(["MG", "BH", "TAREFAS FECHADAS", hoje().isoformat()])
        ws.append(["RJ", "Rio de Janeiro", "TAREFAS FECHADAS", hoje().isoformat()])
        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        buf.name = "fechadas.xlsx"
        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.TAREFAS, arquivo_nome="f.xlsx", ok=True
        )
        resumo = processar_tarefas(buf, "f.xlsx", lote)
        self.assertEqual(resumo["modo"], "fechadas")
        rel = RelatorioTarefa.objects.get()
        self.assertIsNone(rel.parceiro_id)
        self.assertEqual(rel.total, 2)
        self.assertIn("RJ", rel.mensagem)
        self.assertIn("Rio de Janeiro (RJ)", rel.mensagem)
        self.assertNotIn("(MG) -", rel.mensagem)

    def test_enviar_lote_acumula_resumo(self):
        from unittest.mock import patch

        from gestao.messaging.envio import ResumoEnvio, enviar_tarefas_lote
        from gestao.models import LoteImportacao, RelatorioTarefa
        from gestao.periodo import hoje

        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.TAREFAS, arquivo_nome="t.xlsx", ok=True
        )
        RelatorioTarefa.objects.create(
            lote=lote,
            tipo_relatorio=RelatorioTarefa.TipoRelatorio.ABERTAS,
            parceiro=self.pdv,
            pdv_nome="INOVA MG",
            total=2,
            data_referencia=hoje(),
            mensagem="resumo",
        )
        with patch(
            "gestao.messaging.envio.enviar_tarefa",
            return_value=ResumoEnvio(enviados=1, detalhes=["ok"]),
        ):
            r = enviar_tarefas_lote(lote.id)
        self.assertEqual(r.enviados, 1)
        self.assertTrue(any("INOVA MG" in d for d in r.detalhes))


class VendaIndevidaTests(TestCase):
    def setUp(self):
        self.pdv = Parceiro.objects.create(codigo_pdv="31", nome="INOVA MG")

    def _xlsx_vi(self):
        wb = Workbook()
        ws = wb.active
        ws.title = "BASE_VI"
        ws.append(["ANOMES_ABERTURA", "MOTIVO_CRV", "SUBMOTIVO_CRV", "REDE", "NUMERO_PEDIDO"])
        ws.append(["202601", "INDEVIDA", "DOC", "INOVA MG", "P1"])
        ws.append(["202602", "ERRADA", "END", "INOVA MG", "P2"])
        ws.append(["202601", "INDEVIDA", "DOC", "OUTRO PDV X", "P3"])
        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        buf.name = "vi.xlsx"
        return buf

    def test_processar_vi(self):
        from gestao.models import LoteImportacao, RelatorioVendaIndevida
        from gestao.pipelines.venda_indevida import processar_venda_indevida

        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.VENDA_INDEVIDA, arquivo_nome="vi.xlsx", ok=True
        )
        resumo = processar_venda_indevida(self._xlsx_vi(), "vi.xlsx", lote)
        self.assertEqual(resumo["total_linhas"], 3)
        self.assertEqual(resumo["pdvs"], 2)
        self.assertTrue(RelatorioVendaIndevida.objects.filter(consolidado=True).exists())
        por_pdv = RelatorioVendaIndevida.objects.filter(parceiro=self.pdv, consolidado=False)
        self.assertEqual(por_pdv.count(), 1)
        self.assertEqual(por_pdv.get().total, 2)
        self.assertIn("VENDA INDEVIDA", por_pdv.get().mensagem)


class RecompraTests(TestCase):
    def setUp(self):
        self.pdv = Parceiro.objects.create(codigo_pdv="31", nome="INOVA MG")

    def _xlsx_recompra(self):
        wb = Workbook()
        ws = wb.active
        ws.title = "BASE"
        ws.append(["ds_anomes", "resultado", "REDE", "nr_ordem"])
        ws.append(["202601", "RECOMPRA", "INOVA MG", "1"])
        ws.append(["202602", "SEM RECOMPRA", "INOVA MG", "2"])
        ws.append(["202601", "RECOMPRA", "OUTRO PDV", "3"])
        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        buf.name = "recompra.xlsx"
        return buf

    def test_processar_recompra(self):
        from gestao.models import LoteImportacao, RelatorioRecompra
        from gestao.pipelines.recompra import processar_recompra

        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.RECOMPRA, arquivo_nome="r.xlsx", ok=True
        )
        resumo = processar_recompra(self._xlsx_recompra(), "r.xlsx", lote)
        self.assertEqual(resumo["total_linhas"], 3)
        self.assertEqual(resumo["pdvs"], 2)
        self.assertTrue(RelatorioRecompra.objects.filter(consolidado=True).exists())
        por_pdv = RelatorioRecompra.objects.filter(parceiro=self.pdv, consolidado=False)
        self.assertEqual(por_pdv.count(), 1)
        self.assertEqual(por_pdv.get().total, 2)
        self.assertIn("RECOMPRA", por_pdv.get().mensagem)


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    },
)
class GestaoEscopoTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.gestor = User.objects.create_superuser("gesc", "gesc@x.com", "x")
        PerfilStaff.objects.create(user=self.gestor, papel=PerfilStaff.Papel.GESTOR)
        self.spec = User.objects.create_user(
            "specesc", "se@x.com", "x", is_staff=True, first_name="Carla"
        )
        PerfilStaff.objects.create(user=self.spec, papel=PerfilStaff.Papel.ESPECIALISTA)
        self.outro = User.objects.create_user(
            "outroesc", "oe@x.com", "x", is_staff=True, first_name="Diego"
        )
        PerfilStaff.objects.create(user=self.outro, papel=PerfilStaff.Papel.ESPECIALISTA)
        self.pdv_spec = Parceiro.objects.create(
            codigo_pdv="s1", nome="PDV Carla", especialista=self.spec
        )
        self.pdv_outro = Parceiro.objects.create(
            codigo_pdv="s2", nome="PDV Diego", especialista=self.outro
        )

    def test_especialista_meus_e_outros(self):
        self.client.force_login(self.spec)
        meus = self.client.get(reverse("gestao_capilaridade") + "?escopo=meus")
        self.assertContains(meus, "PDV Carla")
        self.assertNotContains(meus, "PDV Diego")
        outros = self.client.get(reverse("gestao_capilaridade") + "?escopo=outros")
        self.assertNotContains(outros, "PDV Diego")
        self.assertNotContains(outros, "PDV Carla")

    def test_gestor_meus_vazio_outros_lista_pdvs(self):
        self.client.force_login(self.gestor)
        meus = self.client.get(reverse("gestao_capilaridade") + "?escopo=meus")
        self.assertNotContains(meus, "PDV Carla")
        self.assertNotContains(meus, "PDV Diego")
        outros = self.client.get(reverse("gestao_capilaridade") + "?escopo=outros")
        self.assertContains(outros, "PDV Carla")
        self.assertContains(outros, "PDV Diego")
        self.assertContains(outros, "Carla")

    def test_sysmap_admin_com_gerencia_ve_terceiro_sem_pdv(self):
        self.spec.perfil_staff.gerencia = "MG INTERIOR"
        self.spec.perfil_staff.save(update_fields=["gerencia"])
        self.gestor.perfil_staff.gerencia = "MG INTERIOR"
        self.gestor.perfil_staff.save(update_fields=["gerencia"])
        CadastroTerceiro.objects.create(
            chave_acesso="TTSEM1",
            nome_terceiro="ANA SEM PDV",
            razao_social="EMPRESA SEM MATCH",
            ativo=True,
        )
        self.client.force_login(self.gestor)
        meus = self.client.get(reverse("gestao_sysmap") + "?escopo=meus")
        self.assertEqual(meus.context["total"], 1)
        self.assertEqual(meus.context["ativos"], 1)
        self.assertEqual(meus.context["vinculados"], 0)
        self.assertEqual(meus.context["sem_pdv"], 1)
        self.assertContains(meus, "ANA SEM PDV")
        self.assertContains(meus, "TT(s) sem PDV")

    def test_sysmap_especialista_nao_ve_terceiro_sem_pdv(self):
        CadastroTerceiro.objects.create(
            chave_acesso="TTSEM2",
            nome_terceiro="ANA SEM PDV",
            razao_social="EMPRESA SEM MATCH",
            ativo=True,
        )
        self.client.force_login(self.spec)
        meus = self.client.get(reverse("gestao_sysmap") + "?escopo=meus")
        self.assertEqual(meus.context["total"], 0)
        self.assertNotContains(meus, "ANA SEM PDV")

    def test_importar_sysmap_meus_vazio_abre_todos(self):
        self.client.force_login(self.gestor)
        arquivo = _xlsx_sysmap_agrupado(
            [
                [
                    "LUISA SERVICOS DE TELEFONIA MOVEL",
                    "ANA",
                    "123",
                    "a@x.com",
                    "TT1",
                    "CLT",
                    "VENDEDOR",
                    "Ativo",
                    "Ativo",
                    "Alocado",
                    "01/01/2025",
                    "",
                    "",
                ]
            ]
        )
        r = self.client.post(
            reverse("gestao_sysmap"),
            {"arquivo": arquivo, "escopo": "meus"},
        )
        self.assertEqual(r.status_code, 302)
        self.assertIn("escopo=todos", r["Location"])
        follow = self.client.get(r["Location"])
        self.assertContains(follow, "vinculados a PDV")
        self.assertContains(follow, "ANA")

    def test_especialista_nao_ve_outra_gerencia(self):
        self.spec.perfil_staff.gerencia = "MG INTERIOR"
        self.spec.perfil_staff.save(update_fields=["gerencia"])
        self.outro.perfil_staff.gerencia = "MG METROPOLITANA"
        self.outro.perfil_staff.save(update_fields=["gerencia"])
        self.client.force_login(self.spec)
        outros = self.client.get(reverse("gestao_capilaridade") + "?escopo=outros")
        self.assertNotContains(outros, "PDV Diego")
        meus = self.client.get(reverse("gestao_capilaridade") + "?escopo=meus")
        self.assertContains(meus, "PDV Carla")
        self.assertNotContains(meus, "PDV Diego")

    def test_mesma_gerencia_aparece_em_outros(self):
        self.spec.perfil_staff.gerencia = "MG INTERIOR"
        self.spec.perfil_staff.save(update_fields=["gerencia"])
        self.outro.perfil_staff.gerencia = "MG INTERIOR"
        self.outro.perfil_staff.save(update_fields=["gerencia"])
        self.client.force_login(self.spec)
        outros = self.client.get(reverse("gestao_capilaridade") + "?escopo=outros")
        self.assertContains(outros, "PDV Diego")

    def test_fpd_escopo_outros_respeita_gerencia(self):
        """Outros no FPD deve listar só a gerência (não a base nacional inteira)."""
        from gestao.models import LoteImportacao, RelatorioFPD

        self.spec.perfil_staff.gerencia = "MG INTERIOR"
        self.spec.perfil_staff.save(update_fields=["gerencia"])
        self.outro.perfil_staff.gerencia = "MG INTERIOR"
        self.outro.perfil_staff.save(update_fields=["gerencia"])
        User = get_user_model()
        outra_ger = User.objects.create_user(
            "outraesc", "oa@x.com", "x", is_staff=True, first_name="Ana"
        )
        PerfilStaff.objects.create(
            user=outra_ger, papel=PerfilStaff.Papel.ESPECIALISTA, gerencia="MG METROPOLITANA"
        )
        pdv_outra = Parceiro.objects.create(
            codigo_pdv="s3", nome="PDV Ana Metro", especialista=outra_ger
        )
        lote = LoteImportacao.objects.create(tipo="fpd", arquivo_nome="f.xlsx", ok=True)
        for pdv, msg in (
            (self.pdv_spec, "CARD CARLA FPD"),
            (self.pdv_outro, "CARD DIEGO FPD"),
            (pdv_outra, "CARD ANA FPD"),
        ):
            RelatorioFPD.objects.create(
                lote=lote,
                parceiro=pdv,
                pdv_nome=pdv.nome,
                indicador="FPD",
                segmento="todos",
                percentual=20,
                total_faturas=10,
                total_abertas=2,
                mensagem=msg,
            )
        self.client.force_login(self.spec)
        outros = self.client.get(reverse("gestao_fpd") + "?escopo=outros")
        self.assertEqual(outros.status_code, 200)
        self.assertContains(outros, "CARD DIEGO FPD")
        self.assertNotContains(outros, "CARD CARLA FPD")
        self.assertNotContains(outros, "CARD ANA FPD")

    def test_gestor_com_gerencia_so_ve_a_sua(self):
        self.spec.perfil_staff.gerencia = "MG INTERIOR"
        self.spec.perfil_staff.save(update_fields=["gerencia"])
        self.outro.perfil_staff.gerencia = "MG METROPOLITANA"
        self.outro.perfil_staff.save(update_fields=["gerencia"])
        self.gestor.perfil_staff.gerencia = "MG INTERIOR"
        self.gestor.perfil_staff.save(update_fields=["gerencia"])
        self.client.force_login(self.gestor)
        outros = self.client.get(reverse("gestao_capilaridade") + "?escopo=outros")
        self.assertContains(outros, "PDV Carla")
        self.assertNotContains(outros, "PDV Diego")

    def test_admin_troca_gerencia_das_bases(self):
        self.spec.perfil_staff.gerencia = "PP"
        self.spec.perfil_staff.save(update_fields=["gerencia"])
        self.outro.perfil_staff.gerencia = "CMGES"
        self.outro.perfil_staff.save(update_fields=["gerencia"])
        self.gestor.perfil_staff.gerencia = "PP"
        self.gestor.perfil_staff.save(update_fields=["gerencia"])
        self.client.force_login(self.gestor)
        padrao = self.client.get(reverse("gestao_capilaridade") + "?escopo=outros")
        self.assertContains(padrao, "PDV Carla")
        self.assertNotContains(padrao, "PDV Diego")
        r = self.client.post(
            reverse("gestao_gerencia"),
            {
                "gerencia": "CMGES",
                "next": reverse("gestao_capilaridade") + "?escopo=outros",
            },
        )
        self.assertEqual(r.status_code, 302)
        cmges = self.client.get(reverse("gestao_capilaridade") + "?escopo=outros")
        self.assertContains(cmges, "PDV Diego")
        self.assertNotContains(cmges, "PDV Carla")
        self.client.post(
            reverse("gestao_gerencia"),
            {
                "gerencia": "__todas__",
                "next": reverse("gestao_capilaridade") + "?escopo=outros",
            },
        )
        todas = self.client.get(reverse("gestao_capilaridade") + "?escopo=outros")
        self.assertContains(todas, "PDV Carla")
        self.assertContains(todas, "PDV Diego")

    def test_especialista_nao_troca_gerencia(self):
        self.client.force_login(self.spec)
        r = self.client.post(reverse("gestao_gerencia"), {"gerencia": "CMGES"})
        self.assertEqual(r.status_code, 404)

    def test_admin_destinatarios_ve_todas_as_gerencias(self):
        self.spec.perfil_staff.gerencia = "PP"
        self.spec.perfil_staff.save(update_fields=["gerencia"])
        self.outro.perfil_staff.gerencia = "CMGES"
        self.outro.perfil_staff.save(update_fields=["gerencia"])
        self.gestor.perfil_staff.gerencia = "PP"
        self.gestor.perfil_staff.save(update_fields=["gerencia"])
        self.client.force_login(self.gestor)
        r = self.client.get(reverse("gestao_destinatarios"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "PDV Carla")
        self.assertContains(r, "PDV Diego")
        self.assertContains(r, "CMGES")
        nomes = list(r.context["form"].fields["parceiro"].queryset.values_list("nome", flat=True))
        self.assertEqual(set(nomes), {"PDV Carla", "PDV Diego"})

    def test_admin_parceiros_ve_todas_as_gerencias(self):
        self.spec.perfil_staff.gerencia = "PP"
        self.spec.perfil_staff.save(update_fields=["gerencia"])
        self.outro.perfil_staff.gerencia = "CMGES"
        self.outro.perfil_staff.save(update_fields=["gerencia"])
        self.gestor.perfil_staff.gerencia = "PP"
        self.gestor.perfil_staff.save(update_fields=["gerencia"])
        self.client.force_login(self.gestor)
        r = self.client.get(reverse("parceiros") + "?escopo=outros")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "PDV Carla")
        self.assertContains(r, "PDV Diego")
        self.assertContains(r, "CMGES")
        self.assertEqual(r.context["gestao_qtd_outros"], 2)

    def test_relatorios_osab_e_tarefas_seguem_a_gerencia(self):
        from gestao.models import HistoricoOSAB, LoteImportacao, RelatorioTarefa
        from gestao.periodo import hoje

        self.spec.perfil_staff.gerencia = "MG INTERIOR"
        self.spec.perfil_staff.save(update_fields=["gerencia"])
        self.outro.perfil_staff.gerencia = "MG METROPOLITANA"
        self.outro.perfil_staff.save(update_fields=["gerencia"])
        HistoricoOSAB.objects.create(
            parceiro=self.pdv_spec,
            descricao_pdv="PDV Carla",
            status="Ok",
            mensagem="Relatório Carla gerência interior",
        )
        HistoricoOSAB.objects.create(
            parceiro=self.pdv_outro,
            descricao_pdv="PDV Diego",
            status="Ok",
            mensagem="Relatório Diego gerência metro",
        )
        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.TAREFAS, arquivo_nome="t.xlsx", ok=True
        )
        RelatorioTarefa.objects.create(
            lote=lote,
            tipo_relatorio=RelatorioTarefa.TipoRelatorio.FECHADAS,
            pdv_nome="MG consolidado",
            data_referencia=hoje(),
            mensagem="Tarefas de todas as gerências",
        )
        RelatorioTarefa.objects.create(
            lote=lote,
            tipo_relatorio=RelatorioTarefa.TipoRelatorio.ABERTAS,
            parceiro=self.pdv_outro,
            pdv_nome="PDV Diego",
            data_referencia=hoje(),
            mensagem="Tarefas só do Diego",
        )
        self.client.force_login(self.spec)
        osab_meus = self.client.get(reverse("gestao_osab") + "?escopo=meus")
        self.assertContains(osab_meus, "Relatório Carla gerência interior")
        self.assertNotContains(osab_meus, "Relatório Diego gerência metro")
        osab_outros = self.client.get(reverse("gestao_osab") + "?escopo=outros")
        self.assertNotContains(osab_outros, "Relatório Diego gerência metro")
        self.assertNotContains(osab_outros, "Relatório Carla gerência interior")
        tarefas = self.client.get(reverse("gestao_tarefas") + "?escopo=outros")
        self.assertNotContains(tarefas, "Tarefas de todas as gerências")
        self.assertNotContains(tarefas, "Tarefas só do Diego")

    def test_ultima_importacao_e_cadastro_osab_por_gerencia(self):
        self.spec.perfil_staff.gerencia = "PP"
        self.spec.perfil_staff.save(update_fields=["gerencia"])
        self.outro.perfil_staff.gerencia = "P"
        self.outro.perfil_staff.save(update_fields=["gerencia"])
        agora = timezone.now()
        VendaOSAB.objects.create(
            pedido="PP1",
            pdv_nome="PDV Carla",
            parceiro=self.pdv_spec,
            gerencia="PP",
            data_abertura=agora,
        )
        LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.OSAB,
            arquivo_nome="osab-pp.xlsx",
            ok=True,
            gerencia="PP",
            criado_por=self.spec,
        )
        LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.OSAB,
            arquivo_nome="osab-p.xlsx",
            ok=True,
            gerencia="P",
            criado_por=self.outro,
        )
        self.client.force_login(self.gestor)
        self.client.post(
            reverse("gestao_gerencia"),
            {"gerencia": "PP", "next": reverse("gestao_osab")},
        )
        pp = self.client.get(reverse("gestao_osab") + "?escopo=todos")
        self.assertContains(pp, "osab-pp.xlsx")
        self.assertNotContains(pp, "osab-p.xlsx")
        self.assertEqual(pp.context["cadastro_osab"]["ja_ok"], ["PDV Carla"])
        self.assertNotIn("PDV Diego", pp.context["cadastro_osab"]["ja_ok"])
        self.client.post(
            reverse("gestao_gerencia"),
            {"gerencia": "P", "next": reverse("gestao_osab")},
        )
        p = self.client.get(reverse("gestao_osab") + "?escopo=todos")
        self.assertContains(p, "osab-p.xlsx")
        self.assertNotContains(p, "osab-pp.xlsx")
        self.assertNotIn("PDV Carla", p.context["cadastro_osab"]["ja_ok"])
        self.assertIn("PDV Diego", p.context["cadastro_osab"]["nio_sem_osab"])
        self.client.force_login(self.spec)
        spec_pp = self.client.get(reverse("gestao_osab") + "?escopo=todos")
        self.assertContains(spec_pp, "osab-pp.xlsx")
        self.assertNotContains(spec_pp, "osab-p.xlsx")

    def test_importacao_osab_grava_gerencia_no_lote(self):
        self.spec.perfil_staff.gerencia = "PP"
        self.spec.perfil_staff.save(update_fields=["gerencia"])
        self.client.force_login(self.spec)
        hoje = timezone.localdate()
        abertura = datetime(hoje.year, hoje.month, 1, 10, 0)
        arquivo = _xlsx(
            [
                [
                    "P1",
                    abertura,
                    "TT1",
                    "JOAO",
                    "PDV Carla",
                    abertura,
                    abertura,
                    "Concluído",
                    "500",
                ]
            ],
            [
                "PEDIDO",
                "DT_REF",
                "MATRICULA_VENDEDOR",
                "NOME_VENDEDOR",
                "DESCRICAO",
                "DATA_ABERTURA",
                "DATA_FECHAMENTO",
                "SITUACAO",
                "VELOCIDADE",
            ],
        )
        r = self.client.post(
            reverse("gestao_osab"), {"arquivo": arquivo, "escopo": "meus"}
        )
        self.assertEqual(r.status_code, 302)
        lote = LoteImportacao.objects.get(tipo=LoteImportacao.Tipo.OSAB, ok=True)
        self.assertEqual(lote.gerencia, "PP")
        self.assertEqual(lote.criado_por_id, self.spec.id)

    def test_osab_recalculo_nao_apaga_historico_da_outra_gerencia(self):
        from gestao.pipelines.osab import calcular_osab

        HistoricoOSAB.objects.create(
            parceiro=self.pdv_outro,
            descricao_pdv="PDV Diego",
            status="Ok",
            mensagem="relatório da P",
        )
        agora = timezone.now()
        VendaOSAB.objects.create(
            pedido="PP1",
            pdv_nome="PDV Carla",
            parceiro=self.pdv_spec,
            data_abertura=agora,
            situacao="Concluído",
        )
        calcular_osab(agora.year, agora.month, parceiros=[self.pdv_spec])
        self.assertTrue(
            HistoricoOSAB.objects.filter(
                parceiro=self.pdv_outro, mensagem="relatório da P"
            ).exists()
        )

    def test_fila_nao_muda_com_escopo_gestao(self):
        from tickets.acesso import tickets_visiveis

        self.assertEqual(tickets_visiveis(self.spec).count(), 0)
        from tickets.models import Ticket, TipoDemanda

        Ticket.objects.create(
            parceiro=self.pdv_outro, tipo=TipoDemanda.RESET_SENHA, tt="TTX"
        )
        Ticket.objects.create(
            parceiro=self.pdv_spec, tipo=TipoDemanda.RESET_SENHA, tt="TTY"
        )
        self.assertEqual(tickets_visiveis(self.spec).count(), 1)
        self.assertEqual(tickets_visiveis(self.gestor).count(), 2)


class PlanilhaGestaoTests(TestCase):
    def setUp(self):
        self.pdv = Parceiro.objects.create(codigo_pdv="px", nome="INOVA MG")

    def test_capilaridade_e_osab_geram_xlsx(self):
        from gestao.planilhas import planilha_capilaridade, planilha_osab

        dados, nome = planilha_capilaridade(self.pdv)
        self.assertTrue(nome.endswith(".xlsx"))
        self.assertTrue(dados.startswith(b"PK"))
        dados2, nome2 = planilha_osab(self.pdv)
        self.assertTrue(nome2.endswith(".xlsx"))
        self.assertTrue(dados2.startswith(b"PK"))
        self.assertTrue(nome2.startswith("OSAB_"))

    def test_planilha_osab_colunas_formato_upload(self):
        from io import BytesIO

        import openpyxl
        from django.utils import timezone

        from gestao.models import VendaOSAB
        from gestao.planilhas import planilha_osab

        agora = timezone.now()
        VendaOSAB.objects.create(
            pedido="P-OSAB-X",
            parceiro=self.pdv,
            pdv_nome="INOVA MG",
            pdv_sap="1070001",
            matricula_vendedor="TT1",
            nome_vendedor="JOAO",
            data_abertura=agora,
            data_fechamento=agora,
            situacao="Concluído",
            velocidade="500M",
            meio_pagamento="Boleto",
            municipio="Uberlândia",
            oferta="Fibra 500",
            nm_gc="GC Teste",
            gerencia="MG",
            dt_ref=agora,
        )
        dados, nome = planilha_osab(self.pdv)
        self.assertIn("INOVA", nome)
        wb = openpyxl.load_workbook(BytesIO(dados))
        ws = wb.active
        cabecalhos = [c.value for c in next(ws.iter_rows(min_row=1, max_row=1))]
        self.assertEqual(
            cabecalhos[:5],
            ["PEDIDO", "DT_REF", "DESCRICAO", "PDV_SAP", "MATRICULA_VENDEDOR"],
        )
        self.assertIn("OFERTA", cabecalhos)
        self.assertIn("GERENCIA", cabecalhos)
        valores = [c.value for c in next(ws.iter_rows(min_row=2, max_row=2))]
        self.assertEqual(valores[0], "P-OSAB-X")
        self.assertEqual(valores[2], "INOVA MG")


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    }
)
class ResultadosTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.gestor = User.objects.create_superuser("gres", "gr@x.com", "x")
        PerfilStaff.objects.create(user=self.gestor, papel=PerfilStaff.Papel.GESTOR)
        self.pdv = Parceiro.objects.create(codigo_pdv="r1", nome="INOVA MG")
        self.client.force_login(self.gestor)

    def _dt(self, y, m, d, h=12):
        return timezone.make_aware(datetime(y, m, d, h, 0, 0))

    def test_pagina_resultados(self):
        r = self.client.get(reverse("gestao_resultados"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Parcial de vendas")
        self.assertContains(r, "Acumulado do mês")
        self.assertContains(r, "Ranking de VB")
        self.assertContains(r, "Importe a base Excel")
        self.assertContains(r, "Especialistas")
        r2 = self.client.get(reverse("gestao_resultados"), {"aba": "ranking"})
        self.assertContains(r2, "ranking-preview-img")

    def test_especialista_ve_a_mesma_parcial_da_gerencia(self):
        from tickets.acesso import parceiros_gestao
        from gestao.pipelines.parcial_vendas import processar_parcial_excel

        User = get_user_model()
        spec = User.objects.create_user(
            "caio", "caio@x.com", "x", is_staff=True, first_name="Caio"
        )
        colega = User.objects.create_user(
            "ana", "ana@x.com", "x", is_staff=True, first_name="Ana"
        )
        PerfilStaff.objects.create(
            user=spec, papel=PerfilStaff.Papel.ESPECIALISTA, gerencia="PP"
        )
        PerfilStaff.objects.create(
            user=colega, papel=PerfilStaff.Papel.ESPECIALISTA, gerencia="PP"
        )
        PerfilStaff.objects.filter(user=self.gestor).update(gerencia="PP")
        self.pdv.especialista = spec
        self.pdv.save(update_fields=["especialista"])
        Parceiro.objects.create(
            codigo_pdv="r2", nome="ATOS TELECOM", especialista=colega
        )
        todos = list(parceiros_gestao(spec, "todos"))
        arquivo = _xlsx(
            [["INOVA MG", 11, 15], ["ATOS TELECOM", 8, 8]],
            ["PDV", "Vendas Total", "Plano Dia"],
        )
        resumo = processar_parcial_excel(
            arquivo,
            "parcial.xlsx",
            todos,
            ids_gerencia={p.pk for p in todos},
            turno=15,
            ano=2026,
            mes=9,
        )
        LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.PARCIAL,
            arquivo_nome="parcial.xlsx",
            ok=True,
            gerencia="PP",
            resumo=resumo,
        )
        self.client.force_login(spec)
        r = self.client.get(reverse("gestao_resultados"), {"escopo": "meus"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["parcial_sub"], "consolidado")
        self.assertContains(r, "Carteira PP")
        self.assertContains(r, "escopo=todos")
        ger = self.client.get(
            reverse("gestao_resultados"),
            {"escopo": "meus", "aba": "parcial", "parcial_sub": "gerencia"},
        )
        pdvs = [l["pdv"] for l in ger.context["parcial_gerencia_linhas"]]
        self.assertIn("INOVA MG", pdvs)
        self.assertIn("ATOS TELECOM", pdvs)
        esp = self.client.get(
            reverse("gestao_resultados"),
            {"escopo": "meus", "aba": "parcial", "parcial_sub": "especialistas"},
        )
        ids = {g["especialista_id"] for g in esp.context["parcial_especialistas"]}
        self.assertEqual(ids, {spec.id, colega.id})
        prev = self.client.get(
            reverse("gestao_parcial_preview"),
            {"visao": "gerencia", "escopo": "meus"},
        )
        self.assertEqual(prev.status_code, 200)
        self.assertEqual(prev["Content-Type"], "image/png")
        cap = self.client.get(reverse("gestao_capilaridade"))
        self.assertNotContains(cap, "escopo=todos")

    def test_parcial_excel_e_imagens(self):
        from gestao.parcial_imagem import imagem_parcial_gerencia, imagem_parcial_pdv, imagem_parcial_especialistas
        from gestao.pipelines.parcial_vendas import (
            agrupar_por_especialista,
            caption_imagem_parcial,
            processar_parcial_excel,
            turno_parcial,
        )

        self.assertEqual(turno_parcial(11), (12, "12h"))
        self.assertEqual(turno_parcial(14), (15, "15h"))
        self.assertEqual(turno_parcial(16), (18, "18h"))
        self.assertEqual(turno_parcial(20), (18, "18h"))

        arquivo = _xlsx(
            [["INOVA MG", 45, 38]],
            ["PDV", "Vendas Total", "Plano Dia"],
        )
        resumo = processar_parcial_excel(arquivo, "parcial.xlsx", [self.pdv], turno=15, ano=2026, mes=9)
        self.assertEqual(resumo["total_pp"], 45)
        self.assertAlmostEqual(resumo["total_plano"], 38.0)
        self.assertAlmostEqual(resumo["pct_pp"], 45 / 38)
        self.assertEqual(resumo["rotulo_turno"], "15h")
        self.assertEqual(len(resumo["linhas"]), 1)
        self.assertTrue(resumo["linhas"][0]["elegivel"])
        self.assertAlmostEqual(resumo["linhas"][0]["pct_plano"], 45 / 38)

        png, nome = imagem_parcial_gerencia(resumo)
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertIn("Gerencia", nome)

        linha = resumo["linhas"][0]
        png_pdv, _ = imagem_parcial_pdv(linha, resumo)
        self.assertTrue(png_pdv.startswith(b"\x89PNG"))

        grupos = agrupar_por_especialista(resumo["linhas"])
        self.assertEqual(len(grupos), 1)
        png_esp, _ = imagem_parcial_especialistas(resumo, titulo="Carteira PP")
        self.assertTrue(png_esp.startswith(b"\x89PNG"))

        msg = caption_imagem_parcial(resumo, sufixo="Gerência PP")
        self.assertIn("Parcial", msg)
        com_nota = caption_imagem_parcial(
            resumo, sufixo="Gerência PP", nota="Vendas que entraram até 12:26:36"
        )
        self.assertIn("Vendas que entraram até 12:26:36", com_nota)
        self.assertIn(msg, com_nota.split("\n\n")[0])

    def test_top_e_piores_sem_repetir(self):
        from gestao.pipelines.parcial_vendas import _top_e_piores

        # Total: A 6, B 6, C 4, VISION 2 — empate A/B resolve por % (A 300% > B 200%)
        linhas = [
            {"parceiro_id": 1, "pdv": "A", "vendas": 6, "plano": 2, "pct_plano": 3.0, "elegivel": True},
            {"parceiro_id": 2, "pdv": "B", "vendas": 6, "plano": 3, "pct_plano": 2.0, "elegivel": True},
            {"parceiro_id": 3, "pdv": "C", "vendas": 4, "plano": 4, "pct_plano": 1.0, "elegivel": True},
            {"parceiro_id": 4, "pdv": "VISION", "vendas": 2, "plano": 4, "pct_plano": 0.5, "elegivel": True},
        ]
        top, pior = _top_e_piores(linhas)
        self.assertEqual(len(top), 4)
        self.assertEqual(pior, [])
        self.assertEqual([l["pdv"] for l in top], ["A", "B", "C", "VISION"])

        # GENESIS plano 0,11 e CENTRALNET sem plano ficam fora do ranking
        linhas6 = linhas + [
            {"parceiro_id": 5, "pdv": "E", "vendas": 3, "plano": 2, "pct_plano": 1.5, "elegivel": True},
            {"parceiro_id": 6, "pdv": "F", "vendas": 1, "plano": 2, "pct_plano": 0.5, "elegivel": True},
            {"parceiro_id": 7, "pdv": "GENESIS", "vendas": 5, "plano": 0.11, "pct_plano": 45.0, "elegivel": False},
            {"parceiro_id": 8, "pdv": "CENTRALNET", "vendas": 4, "plano": None, "pct_plano": None, "elegivel": False},
        ]
        top6, pior6 = _top_e_piores(linhas6)
        self.assertEqual(len(top6), 5)
        self.assertEqual(len(pior6), 1)
        # Top por total: A, B, C, E, VISION
        self.assertEqual([l["pdv"] for l in top6], ["A", "B", "C", "E", "VISION"])
        # Bottom do restante após top: só F
        self.assertEqual(pior6[0]["pdv"], "F")
        ids_top = {l["parceiro_id"] for l in top6}
        ids_pior = {l["parceiro_id"] for l in pior6}
        self.assertFalse(ids_top & ids_pior)
        self.assertNotIn(7, ids_top | ids_pior)
        self.assertNotIn(8, ids_top | ids_pior)

    def test_top_desempate_por_pct_plano(self):
        from gestao.pipelines.parcial_vendas import _top_e_piores

        # Mesmo total: maior % do plano fica na frente
        linhas = [
            {"parceiro_id": 1, "pdv": "PEQ", "vendas": 10, "plano": 10, "pct_plano": 1.0, "elegivel": True},
            {"parceiro_id": 2, "pdv": "GRD", "vendas": 10, "plano": 5, "pct_plano": 2.0, "elegivel": True},
        ]
        top, _ = _top_e_piores(linhas)
        self.assertEqual(top[0]["pdv"], "GRD")
        self.assertEqual(top[1]["pdv"], "PEQ")

        # Bottom: mesmo total baixo — menor % entra primeiro
        bottom_linhas = [
            {"parceiro_id": 1, "pdv": "TOPA", "vendas": 20, "plano": 5, "pct_plano": 4.0, "elegivel": True},
            {"parceiro_id": 2, "pdv": "TOPB", "vendas": 18, "plano": 5, "pct_plano": 3.6, "elegivel": True},
            {"parceiro_id": 3, "pdv": "TOPC", "vendas": 16, "plano": 5, "pct_plano": 3.2, "elegivel": True},
            {"parceiro_id": 4, "pdv": "TOPD", "vendas": 14, "plano": 5, "pct_plano": 2.8, "elegivel": True},
            {"parceiro_id": 5, "pdv": "TOPE", "vendas": 12, "plano": 5, "pct_plano": 2.4, "elegivel": True},
            {"parceiro_id": 6, "pdv": "BAIXO_ALTO_PCT", "vendas": 1, "plano": 2, "pct_plano": 0.5, "elegivel": True},
            {"parceiro_id": 7, "pdv": "BAIXO_BAIXO_PCT", "vendas": 1, "plano": 10, "pct_plano": 0.1, "elegivel": True},
        ]
        _, pior = _top_e_piores(bottom_linhas)
        self.assertEqual([l["pdv"] for l in pior], ["BAIXO_BAIXO_PCT", "BAIXO_ALTO_PCT"])

    def test_parcial_aplica_escopo_todos(self):
        from gestao.pipelines.parcial_vendas import aplicar_escopo_parcial, montar_parcial

        outro = Parceiro.objects.create(codigo_pdv="r3", nome="OUTRO PDV")
        base = montar_parcial(
            [
                {
                    "parceiro_id": self.pdv.pk,
                    "pdv": self.pdv.nome,
                    "vendas": 10,
                    "plano": 8,
                    "pct_plano": 1.25,
                    "elegivel": True,
                    "especialista_id": None,
                    "especialista": "—",
                }
            ],
            ano=2026,
            mes=9,
            turno=15,
            rotulo_turno="15h",
        )
        expandido = aplicar_escopo_parcial(base, [self.pdv, outro])
        self.assertEqual(expandido["qtd_pdvs"], 2)
        self.assertEqual(expandido["total_pp"], 10)
        linha_zero = next(l for l in expandido["linhas"] if l["pdv"] == "OUTRO PDV")
        self.assertEqual(linha_zero["vendas"], 0)
        self.assertIsNone(linha_zero["plano"])
        self.assertFalse(linha_zero["elegivel"])

    def test_parcial_completa_ausentes_com_zero(self):
        from gestao.pipelines.parcial_vendas import processar_parcial_excel

        outro = Parceiro.objects.create(codigo_pdv="r2", nome="POINT CELL")
        arquivo = _xlsx(
            [["INOVA MG", 45, 38]],
            ["PDV", "Vendas Total", "Plano Dia"],
        )
        resumo = processar_parcial_excel(
            arquivo, "parcial.xlsx", [self.pdv, outro], turno=15, ano=2026, mes=9
        )
        self.assertEqual(resumo["qtd_pdvs"], 2)
        self.assertEqual(resumo["total_pp"], 45)
        linha_zero = next(l for l in resumo["linhas"] if l["pdv"] == "POINT CELL")
        self.assertEqual(linha_zero["vendas"], 0)
        self.assertIsNone(linha_zero["plano"])
        self.assertFalse(linha_zero["elegivel"])
        self.assertEqual(resumo["qtd_sem_plano"], 1)

    def test_parcial_usa_plano_cadastrado_em_metas(self):
        from gestao.models import ConfiguracaoOSAB
        from gestao.pipelines.parcial_vendas import processar_parcial_excel

        outro = Parceiro.objects.create(codigo_pdv="r2b", nome="POINT CELL")
        ConfiguracaoOSAB.objects.create(
            parceiro=outro, ano=2026, mes=9, meta_vl=10, plano_dia=4.5
        )
        # Excel sem POINT CELL; INOVA com plano próprio (não usa Metas)
        ConfiguracaoOSAB.objects.create(
            parceiro=self.pdv, ano=2026, mes=9, meta_vl=20, plano_dia=99
        )
        arquivo = _xlsx(
            [["INOVA MG", 45, 38]],
            ["PDV", "Vendas Total", "Plano Dia"],
        )
        resumo = processar_parcial_excel(
            arquivo, "parcial.xlsx", [self.pdv, outro], turno=15, ano=2026, mes=9
        )
        inova = next(l for l in resumo["linhas"] if l["pdv"] == "INOVA MG")
        self.assertEqual(inova["plano"], 38)
        point = next(l for l in resumo["linhas"] if l["pdv"] == "POINT CELL")
        self.assertEqual(point["vendas"], 0)
        self.assertEqual(point["plano"], 5)  # 4.5 arredonda para cima
        self.assertTrue(point["elegivel"])
        self.assertEqual(point["pct_pct"], 0)

    def test_parcial_sincroniza_plano_dia_em_metas(self):
        from gestao.models import ConfiguracaoOSAB
        from gestao.pipelines.parcial_vendas import (
            processar_parcial_excel,
            sincronizar_planos_dia_metas,
        )

        arquivo = _xlsx(
            [["INOVA MG", 45, 38]],
            ["PDV", "Vendas Total", "Plano Dia"],
        )
        resumo = processar_parcial_excel(
            arquivo, "parcial.xlsx", [self.pdv], turno=15, ano=2026, mes=9
        )
        n = sincronizar_planos_dia_metas(resumo)
        self.assertEqual(n, 1)
        cfg = ConfiguracaoOSAB.objects.get(parceiro=self.pdv, ano=2026, mes=9)
        self.assertAlmostEqual(cfg.plano_dia, 38.0)

    def test_parcial_respeita_plano_dia_fixo(self):
        from gestao.models import ConfiguracaoOSAB
        from gestao.pipelines.parcial_vendas import (
            processar_parcial_excel,
            sincronizar_planos_dia_metas,
        )

        ConfiguracaoOSAB.objects.create(
            parceiro=self.pdv,
            ano=2026,
            mes=9,
            meta_vl=20,
            plano_dia=12.3,
            plano_dia_fixo=True,
        )
        arquivo = _xlsx(
            [["INOVA MG", 45, 99]],
            ["PDV", "Vendas Total", "Plano Dia"],
        )
        resumo = processar_parcial_excel(
            arquivo, "parcial.xlsx", [self.pdv], turno=15, ano=2026, mes=9
        )
        linha = resumo["linhas"][0]
        self.assertEqual(linha["plano"], 13)  # 12.3 → ceil
        self.assertEqual(linha["pct_pct"], int(round(45 / 13 * 100)))
        n = sincronizar_planos_dia_metas(resumo)
        self.assertEqual(n, 0)
        cfg = ConfiguracaoOSAB.objects.get(parceiro=self.pdv, ano=2026, mes=9)
        self.assertAlmostEqual(cfg.plano_dia, 12.3)
        self.assertTrue(cfg.plano_dia_fixo)

    def test_parcial_excel_ignora_coluna_pct_plano_dia(self):
        """Export do BI traz 'Plano Dia' e '% Plano Dia' — não pode colidir na chave."""
        from gestao.excel import aplicar_aliases, chave_coluna, ler_planilha, resolver_coluna
        from gestao.models import ConfiguracaoOSAB
        from gestao.pipelines.parcial_vendas import (
            ALIASES_PARCIAL,
            processar_parcial_excel,
            sincronizar_planos_dia_metas,
        )

        self.assertNotEqual(chave_coluna("Plano Dia"), chave_coluna("% Plano Dia"))
        self.assertEqual(chave_coluna("% Plano Dia"), "pctplanodia")

        arquivo = _xlsx(
            [["INOVA MG", 16, 15.729182034999988, 1.017217549164184]],
            ["Parceiro", "Vendas", "Plano Dia", "% Plano Dia"],
        )
        df = ler_planilha(arquivo, "bi.xlsx")
        df = aplicar_aliases(df, ALIASES_PARCIAL)
        self.assertEqual(resolver_coluna(df, ALIASES_PARCIAL["plano_dia"]), "plano_dia")
        self.assertAlmostEqual(float(df["plano_dia"].iloc[0]), 15.729182034999988)

        ConfiguracaoOSAB.objects.create(
            parceiro=self.pdv,
            ano=2026,
            mes=9,
            plano_dia=1.0,
            plano_dia_fixo=False,
        )
        arquivo.seek(0)
        resumo = processar_parcial_excel(
            arquivo, "bi.xlsx", [self.pdv], turno=15, ano=2026, mes=9
        )
        linha = resumo["linhas"][0]
        self.assertEqual(linha["vendas"], 16)
        self.assertEqual(linha["plano"], 16)  # ceil(15.73), não ceil(1.017)=2
        n = sincronizar_planos_dia_metas(resumo)
        self.assertEqual(n, 1)
        cfg = ConfiguracaoOSAB.objects.get(parceiro=self.pdv, ano=2026, mes=9)
        # Metas recebe o plano já arredondado (ceil) usado na parcial.
        self.assertAlmostEqual(cfg.plano_dia, 16.0)
        self.assertFalse(cfg.plano_dia_fixo)

    def test_forecast_nov_pp_atualiza_planos_e_lote(self):
        from django.apps import apps
        from importlib import import_module
        from gestao.models import ConfiguracaoOSAB, LoteImportacao

        fab = Parceiro.objects.create(codigo_pdv="fab1", nome="FABRETTI")
        fsm = Parceiro.objects.create(codigo_pdv="fsm1", nome="F.S.M")
        norte = Parceiro.objects.create(codigo_pdv="nor1", nome="NORTE TECNOLOGIA")
        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.PARCIAL,
            arquivo_nome="parcial.xlsx",
            ok=True,
            resumo={
                "ano": 2026,
                "mes": 11,
                "turno": 15,
                "rotulo_turno": "15h",
                "vendas_por_id": {
                    str(fab.id): {"parceiro_id": fab.id, "pdv": "FABRETTI", "vendas": 12, "plano": 10.0},
                },
                "linhas": [
                    {"parceiro_id": fab.id, "pdv": "FABRETTI", "vendas": 12, "plano": 10.0},
                ],
            },
        )
        mig = import_module("gestao.migrations.0032_atualizar_plano_dia_forecast_nov_pp")
        mig.aplicar_forecast_nov_pp(apps, None)
        self.assertAlmostEqual(
            ConfiguracaoOSAB.objects.get(parceiro=fab, ano=2026, mes=11).plano_dia,
            11.235141229275127,
        )
        self.assertAlmostEqual(
            ConfiguracaoOSAB.objects.get(parceiro=fsm, ano=2026, mes=11).plano_dia,
            9.894152522960209,
        )
        self.assertAlmostEqual(
            ConfiguracaoOSAB.objects.get(parceiro=norte, ano=2026, mes=11).plano_dia,
            1.460067135421973,
        )
        lote.refresh_from_db()
        self.assertEqual(lote.resumo["vendas_por_id"][str(fab.id)]["plano"], 12.0)

    def test_forecast_nov_pp_fixa_planos_apos_parcial(self):
        from django.apps import apps
        from importlib import import_module
        from gestao.models import ConfiguracaoOSAB, LoteImportacao
        from gestao.pipelines.parcial_vendas import sincronizar_planos_dia_metas

        fab = Parceiro.objects.create(codigo_pdv="fab2", nome="FABRETTI")
        fsm = Parceiro.objects.create(codigo_pdv="fsm2", nome="F.S.M")
        ConfiguracaoOSAB.objects.create(
            parceiro=fab, ano=2026, mes=11, plano_dia=99.0, plano_dia_fixo=False
        )
        ConfiguracaoOSAB.objects.create(
            parceiro=fsm, ano=2026, mes=11, plano_dia=9.45, plano_dia_fixo=False
        )
        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.PARCIAL,
            arquivo_nome="data.xlsx",
            ok=True,
            resumo={
                "ano": 2026,
                "mes": 11,
                "turno": 15,
                "rotulo_turno": "15h",
                "vendas_por_id": {
                    str(fsm.id): {
                        "parceiro_id": fsm.id,
                        "pdv": "F.S.M",
                        "vendas": 5,
                        "plano": 9.45,
                    },
                },
                "linhas": [
                    {"parceiro_id": fsm.id, "pdv": "F.S.M", "vendas": 5, "plano": 9.45},
                ],
            },
        )
        mig = import_module("gestao.migrations.0033_fixar_plano_dia_forecast_nov_pp")
        mig.aplicar_e_fixar_forecast_nov_pp(apps, None)

        cfg_fab = ConfiguracaoOSAB.objects.get(parceiro=fab, ano=2026, mes=11)
        cfg_fsm = ConfiguracaoOSAB.objects.get(parceiro=fsm, ano=2026, mes=11)
        self.assertAlmostEqual(cfg_fab.plano_dia, 11.235141229275127)
        self.assertTrue(cfg_fab.plano_dia_fixo)
        self.assertAlmostEqual(cfg_fsm.plano_dia, 9.894152522960209)
        self.assertTrue(cfg_fsm.plano_dia_fixo)

        lote.refresh_from_db()
        self.assertEqual(lote.resumo["vendas_por_id"][str(fsm.id)]["plano"], 10.0)

        # Novo parcial com plano diferente não deve alterar Metas fixadas
        n = sincronizar_planos_dia_metas(
            {
                "ano": 2026,
                "mes": 11,
                "vendas_por_id": {
                    str(fsm.id): {"parceiro_id": fsm.id, "plano": 1.0},
                },
            }
        )
        self.assertEqual(n, 0)
        cfg_fsm.refresh_from_db()
        self.assertAlmostEqual(cfg_fsm.plano_dia, 9.894152522960209)

    def test_renomeia_dsc_e_umufibra_migration(self):
        from django.apps import apps
        from importlib import import_module
        from gestao.models import ConfiguracaoOSAB, LoteImportacao

        dsc = Parceiro.objects.create(codigo_pdv="dsc1", nome="DSC CELULARES")
        umu = Parceiro.objects.create(codigo_pdv="umu1", nome="UMUFIBRA")
        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.PARCIAL,
            arquivo_nome="data - 2026-11-12T082122.323.xlsx",
            ok=True,
            resumo={
                "ano": 2026,
                "mes": 11,
                "turno": 8,
                "rotulo_turno": "8h",
                "data_ref": "2026-11-12",
                "sem_cadastro": ["FIBRA FACIL", "NEXA"],
                "vendas_por_id": {},
                "linhas": [
                    {"parceiro_id": dsc.id, "pdv": "DSC CELULARES", "vendas": 0, "plano": 9.0, "elegivel": True},
                    {"parceiro_id": umu.id, "pdv": "UMUFIBRA", "vendas": 0, "plano": 5.0, "elegivel": True},
                ],
                "total_pp": 347,
            },
        )
        mig = import_module("gestao.migrations.0034_renomear_dsc_umufibra")
        mig.renomear_dsc_e_umufibra(apps, None)
        dsc.refresh_from_db()
        umu.refresh_from_db()
        self.assertEqual(dsc.nome, "NEXA")
        self.assertEqual(umu.nome, "FIBRA FACIL")
        lote.refresh_from_db()
        self.assertEqual(lote.resumo["sem_cadastro"], [])
        self.assertEqual(lote.resumo["total_pp"], 18)
        self.assertEqual(lote.resumo["vendas_por_id"][str(dsc.id)]["vendas"], 8)
        self.assertEqual(lote.resumo["vendas_por_id"][str(umu.id)]["vendas"], 10)

    def test_parcial_import_lê_excel_da_gerencia_inteira(self):
        from gestao.pipelines.parcial_vendas import aplicar_escopo_parcial, processar_parcial_excel

        User = get_user_model()
        esp = User.objects.create_user("esp1", "e@x.com", "x")
        PerfilStaff.objects.create(user=esp, papel=PerfilStaff.Papel.ESPECIALISTA, gerencia="PP")
        PerfilStaff.objects.filter(user=self.gestor).update(gerencia="PP")
        self.pdv.especialista = self.gestor
        self.pdv.save()
        outro = Parceiro.objects.create(codigo_pdv="r9", nome="FABRETTI", especialista=esp)

        arquivo = _xlsx(
            [
                ["INOVA MG", 10, 8],
                ["FABRETTI", 20, 15],
            ],
            ["PDV", "Vendas Total", "Plano Dia"],
        )
        todos = list(__import__("tickets.acesso", fromlist=["parceiros_gestao"]).parceiros_gestao(self.gestor, "todos"))
        ids_g = {p.pk for p in todos}
        resumo = processar_parcial_excel(
            arquivo,
            "parcial.xlsx",
            [self.pdv],
            ids_gerencia=ids_g,
            turno=15,
            ano=2026,
            mes=9,
        )
        self.assertIn(str(outro.pk), resumo.get("vendas_por_id", {}))
        expandido = aplicar_escopo_parcial(resumo, todos)
        fabretti = next(l for l in expandido["linhas"] if l["pdv"] == "FABRETTI")
        self.assertEqual(fabretti["vendas"], 20)
        self.assertEqual(expandido["total_pp"], 30)
        self.assertIn("FABRETTI", [l["pdv"] for l in expandido["top5"]])

    def test_agrupar_por_especialista_volume_e_nome_curto(self):
        from gestao.pipelines.parcial_vendas import agrupar_por_especialista, nome_especialista_curto

        self.assertEqual(nome_especialista_curto("CAIO VINICIUS SILVA DE GRAAFF"), "CAIO GRAAFF")
        self.assertEqual(nome_especialista_curto("Rogério Pereira Pacheco"), "Rogério Pacheco")

        linhas = [
            {
                "parceiro_id": 1,
                "pdv": "PDV A",
                "vendas": 5,
                "plano": 2,
                "pct_plano": 2.5,
                "elegivel": True,
                "especialista_id": 1,
                "especialista": "Ana Silva Costa",
            },
            {
                "parceiro_id": 2,
                "pdv": "PDV B",
                "vendas": 10,
                "plano": 5,
                "pct_plano": 2.0,
                "elegivel": True,
                "especialista_id": 2,
                "especialista": "Bruno Santos Lima",
            },
            {
                "parceiro_id": 3,
                "pdv": "PDV C",
                "vendas": 3,
                "plano": 3,
                "pct_plano": 1.0,
                "elegivel": True,
                "especialista_id": 1,
                "especialista": "Ana Silva Costa",
            },
        ]
        grupos = agrupar_por_especialista(linhas)
        self.assertEqual(grupos[0]["especialista"], "Bruno Lima")
        self.assertEqual(grupos[0]["total_vendas"], 10)
        self.assertEqual(grupos[1]["especialista"], "Ana Costa")
        self.assertEqual(grupos[1]["total_vendas"], 8)
        self.assertEqual(grupos[1]["linhas"][0]["vendas"], 5)

    def test_ordenar_linhas_parcial_zerados_alfabeticos(self):
        from gestao.pipelines.parcial_vendas import ordenar_linhas_parcial

        linhas = [
            {"pdv": "ZULU", "vendas": 0, "pct_plano": 0},
            {"pdv": "ALFA", "vendas": 0, "pct_plano": 0},
            {"pdv": "BETA", "vendas": 5, "pct_plano": 1.0},
            {"pdv": "GAMA", "vendas": 5, "pct_plano": 2.0},
            {"pdv": "MEIO", "vendas": 3, "pct_plano": 1.5},
        ]
        ordenado = ordenar_linhas_parcial(linhas)
        self.assertEqual(
            [l["pdv"] for l in ordenado],
            ["GAMA", "BETA", "MEIO", "ALFA", "ZULU"],
        )

    def test_importar_parcial_pela_tela(self):
        arquivo = _xlsx(
            [["INOVA MG", 30, 25]],
            ["PDV", "Vendas Total", "Plano Dia"],
        )
        r = self.client.post(
            reverse("gestao_resultados"),
            {
                "action": "importar_parcial",
                "escopo": "todos",
                "turno": "15",
                "arquivo": arquivo,
            },
        )
        self.assertEqual(r.status_code, 302)
        self.assertTrue(
            LoteImportacao.objects.filter(tipo=LoteImportacao.Tipo.PARCIAL, ok=True).exists()
        )
        r2 = self.client.get(reverse("gestao_parcial_preview"), {"visao": "gerencia"})
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2["Content-Type"], "image/png")

    def test_imagem_ranking_gera_png(self):
        from gestao.pipelines.resultados import montar_ranking
        from gestao.ranking_imagem import imagem_ranking

        ranking = montar_ranking([self.pdv])
        png, nome = imagem_ranking(ranking)
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertTrue(nome.endswith(".png"))

    def test_ranking_preview(self):
        r = self.client.get(reverse("gestao_ranking_preview"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "image/png")
        self.assertTrue(r.content.startswith(b"\x89PNG"))

    def test_mensagem_parcial_saudacao_e_frase_do_dia(self):
        from gestao.pipelines.resultados import (
            FRASES_COMERCIAIS,
            caption_parcial_envio,
            frase_comercial_do_dia,
            mensagem_parcial,
            saudacao_horario,
        )

        self.assertEqual(len(set(FRASES_COMERCIAIS)), len(FRASES_COMERCIAIS))
        self.assertGreaterEqual(len(FRASES_COMERCIAIS), 31)
        self.assertEqual(saudacao_horario(8), ("☀️", "Bom dia"))
        self.assertEqual(saudacao_horario(12), ("🌤️", "Boa tarde"))
        self.assertEqual(saudacao_horario(18), ("🌙", "Boa noite"))

        manha = self._dt(2026, 9, 2, 8)
        msg = mensagem_parcial(pdv="INOVA MG", agora=manha, ano=2026, mes=9)
        self.assertIn("Bom dia, *INOVA MG*!", msg)
        self.assertIn("🎯 *Meta do mês — 09/2026*", msg)
        self.assertIn("Segue o acompanhamento. Foco no resultado.", msg)
        self.assertIn(f"_{frase_comercial_do_dia(manha.date())}_", msg)
        self.assertEqual(msg.count("\n\n"), 3)

        tarde = mensagem_parcial(pdv="time", agora=self._dt(2026, 9, 2, 15), ano=2026, mes=9)
        self.assertIn("Boa tarde, *time*!", tarde)
        noite = mensagem_parcial(pdv="time", agora=self._dt(2026, 9, 2, 21), ano=2026, mes=9)
        self.assertIn("Boa noite, *time*!", noite)

        d1, d2 = date(2026, 9, 2), date(2026, 9, 3)
        self.assertNotEqual(frase_comercial_do_dia(d1), frase_comercial_do_dia(d2))
        self.assertEqual(frase_comercial_do_dia(d1), frase_comercial_do_dia(d1))

        gerada = mensagem_parcial(agora=manha, ano=2026, mes=9)
        personalizada = caption_parcial_envio(gerada, self.pdv, agora=manha, ano=2026, mes=9)
        self.assertIn("*INOVA MG*", personalizada)
        self.assertNotIn("*time*", personalizada)
        self.assertEqual(
            caption_parcial_envio("Texto livre", self.pdv),
            "Texto livre",
        )
        vazia = caption_parcial_envio("", self.pdv, agora=manha, ano=2026, mes=9)
        self.assertIn("Bom dia, *INOVA MG*!", vazia)

    def test_import_osab_persiste_municipio(self):
        hoje = timezone.localdate()
        abertura = datetime(hoje.year, hoje.month, 1, 10, 0)
        arquivo = _xlsx(
            [
                [
                    "PMUN",
                    abertura,
                    "TT1",
                    "JOAO",
                    "INOVA MG",
                    abertura,
                    abertura,
                    "Concluído",
                    "500 MEGA",
                    "Betim",
                ]
            ],
            [
                "PEDIDO",
                "DT_REF",
                "MATRICULA_VENDEDOR",
                "NOME_VENDEDOR",
                "DESCRICAO",
                "DATA_ABERTURA",
                "DATA_FECHAMENTO",
                "SITUACAO",
                "VELOCIDADE",
                "MUNICIPIO",
            ],
        )
        processar_osab(arquivo, "OSAB.xlsx", hoje.year, hoje.month)
        self.assertEqual(VendaOSAB.objects.get(pedido="PMUN").municipio, "Betim")

    def test_import_osab_persiste_localidade(self):
        hoje = timezone.localdate()
        abertura = datetime(hoje.year, hoje.month, 1, 10, 0)
        arquivo = _xlsx(
            [
                [
                    "PLoc",
                    abertura,
                    "TT1",
                    "JOAO",
                    "INOVA MG",
                    abertura,
                    abertura,
                    "Concluído",
                    "500 MEGA",
                    "Contagem",
                ]
            ],
            [
                "PEDIDO",
                "DT_REF",
                "MATRICULA_VENDEDOR",
                "NOME_VENDEDOR",
                "DESCRICAO",
                "DATA_ABERTURA",
                "DATA_FECHAMENTO",
                "SITUACAO",
                "VELOCIDADE",
                "LOCALIDADE",
            ],
        )
        processar_osab(arquivo, "OSAB.xlsx", hoje.year, hoje.month)
        self.assertEqual(VendaOSAB.objects.get(pedido="PLoc").municipio, "Contagem")

    def test_acumulado_d0_d1(self):
        from gestao.models import ConfiguracaoOSAB
        from gestao.pipelines.resultados import linhas_acumulado

        ConfiguracaoOSAB.objects.create(
            parceiro=self.pdv, ano=2026, mes=8, meta_vl=10, meta_gross=8
        )
        VendaOSAB.objects.create(
            pedido="A1",
            pdv_nome="INOVA MG",
            parceiro=self.pdv,
            matricula_vendedor="TT1",
            situacao="Concluído",
            data_abertura=self._dt(2026, 8, 20),
            data_fechamento=self._dt(2026, 8, 20),
        )
        VendaOSAB.objects.create(
            pedido="A2",
            pdv_nome="INOVA MG",
            parceiro=self.pdv,
            matricula_vendedor="TT1",
            situacao="Concluído",
            data_abertura=self._dt(2026, 8, 21),
            data_fechamento=self._dt(2026, 8, 21),
        )
        resumo = linhas_acumulado(
            [self.pdv], 2026, 8, data_ref=timezone.localdate().replace(year=2026, month=8, day=26)
        )
        self.assertEqual(resumo["d0"].isoformat(), "2026-08-21")
        self.assertEqual(resumo["d1"].isoformat(), "2026-08-20")
        linha = resumo["linhas"][0]
        self.assertEqual(linha["realizado_vb"], 2)
        self.assertEqual(linha["d0_vb"], 1)
        self.assertEqual(linha["d1_vb"], 1)
        self.assertEqual(linha["pct_vb"], 20.0)

    def test_janela_segunda_feira(self):
        from datetime import date as d

        from gestao.pipelines.resultados import janela_dia_anterior

        self.assertEqual(janela_dia_anterior(d(2026, 9, 7)), (d(2026, 9, 4), d(2026, 9, 6)))
        self.assertEqual(janela_dia_anterior(d(2026, 9, 8)), (d(2026, 9, 7), d(2026, 9, 7)))

    def test_ranking_pontos_e_grupos(self):
        from datetime import date as d

        from gestao.pipelines.resultados import cadastrar_praca_btu, montar_ranking

        cadastrar_praca_btu("Betim")
        self.pdv.data_credenciamento = d(2025, 1, 1)
        self.pdv.save(update_fields=["data_credenciamento"])
        VendaOSAB.objects.create(
            pedido="R1",
            pdv_nome="INOVA MG",
            parceiro=self.pdv,
            matricula_vendedor="TTREG",
            nome_vendedor="ANA",
            situacao="Concluído",
            municipio="Belo Horizonte",
            data_abertura=self._dt(2026, 9, 3),
        )
        VendaOSAB.objects.create(
            pedido="R2",
            pdv_nome="INOVA MG",
            parceiro=self.pdv,
            matricula_vendedor="TTREG",
            nome_vendedor="ANA",
            situacao="Concluído",
            municipio="Betim",
            data_abertura=self._dt(2026, 9, 5),
        )
        VendaOSAB.objects.create(
            pedido="I1",
            pdv_nome="INOVA MG",
            parceiro=self.pdv,
            matricula_vendedor="TTINI",
            nome_vendedor="BIA",
            situacao="Concluído",
            municipio="Contagem",
            data_abertura=self._dt(2026, 9, 6),
        )
        ranking = montar_ranking([self.pdv], data_ref=d(2026, 9, 7))
        self.assertTrue(ranking["periodo"]["oficial"])
        self.assertEqual(ranking["periodo"]["janela_ini"], d(2026, 9, 4))
        regular = ranking["grupos"]["regular"]
        iniciante = ranking["grupos"]["iniciante"]
        self.assertEqual(len(regular), 1)
        self.assertEqual(regular[0]["pontos"], 2.5)
        self.assertEqual(regular[0]["pontos_dia"], 1.5)
        self.assertEqual(regular[0]["vb_btu"], 1)
        self.assertEqual(regular[0]["vb_padrao"], 2)
        self.assertEqual(len(iniciante), 0)

    def test_cadastra_praca_btu(self):
        from gestao.models import PracaBTU

        r = self.client.post(
            reverse("gestao_resultados"),
            {"action": "add_praca_btu", "nome": "Betim"},
        )
        self.assertEqual(r.status_code, 302)
        self.assertTrue(PracaBTU.objects.filter(nome_norm="BETIM").exists())

    def test_gdp_importa_so_especial(self):
        from gestao.models import PracaBTU
        from gestao.pipelines.gdp import processar_gdp

        arquivo = _gdp_xlsx(
            [
                ["MG", "IPATINGA", "NOVO ESPECIAL", "3131307"],
                ["MG", "BETIM", "NOVO REGULAR", "3106705"],
                ["MG", "SABARA", "NOVO ESPECIAL", "3156700"],
                ["PR", "CURITIBA", "PILOTO MVNO", "4106902"],
            ]
        )
        resumo = processar_gdp([(arquivo, "b2c.xlsx")])
        self.assertEqual(resumo["especial_uniao"], 2)
        self.assertEqual(resumo["mg"], 2)
        self.assertTrue(PracaBTU.objects.filter(nome_norm="IPATINGA", ativo=True).exists())
        self.assertTrue(PracaBTU.objects.filter(nome_norm="SABARA", ativo=True).exists())
        self.assertFalse(PracaBTU.objects.filter(nome_norm="BETIM").exists())
        self.assertFalse(PracaBTU.objects.filter(nome_norm="CURITIBA").exists())

    def test_gdp_desativa_quem_saiu_da_oferta(self):
        from gestao.models import PracaBTU
        from gestao.pipelines.gdp import processar_gdp

        processar_gdp(
            [
                (
                    _gdp_xlsx(
                        [
                            ["MG", "IPATINGA", "NOVO ESPECIAL", "1"],
                            ["MG", "LAVRAS", "NOVO ESPECIAL", "2"],
                        ]
                    ),
                    "a.xlsx",
                )
            ]
        )
        processar_gdp(
            [(_gdp_xlsx([["MG", "IPATINGA", "NOVO ESPECIAL", "1"]]), "b.xlsx")]
        )
        self.assertTrue(PracaBTU.objects.get(nome_norm="IPATINGA").ativo)
        self.assertFalse(PracaBTU.objects.get(nome_norm="LAVRAS").ativo)

    def test_gdp_uniao_b2c_b2b(self):
        from gestao.models import PracaBTU
        from gestao.pipelines.gdp import processar_gdp

        b2c = _gdp_xlsx([["MG", "IPATINGA", "NOVO ESPECIAL", "1"]], nome="b2c.xlsx")
        b2b = _gdp_xlsx([["MG", "MURIAE", "NOVO ESPECIAL", "2"]], nome="b2b.xlsx")
        resumo = processar_gdp([(b2c, "b2c.xlsx"), (b2b, "b2b.xlsx")])
        self.assertEqual(resumo["especial_uniao"], 2)
        self.assertEqual(
            set(PracaBTU.objects.filter(ativo=True).values_list("nome_norm", flat=True)),
            {"IPATINGA", "MURIAE"},
        )

    def test_importar_gdp_pela_tela(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from gestao.models import PracaBTU

        buf = _gdp_xlsx([["MG", "ITABIRA", "NOVO ESPECIAL", "3131703"]])
        upload = SimpleUploadedFile(
            "20260820_B2C_GDP.xlsx",
            buf.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        r = self.client.post(
            reverse("gestao_resultados"),
            {"action": "importar_gdp", "arquivo_b2c": upload},
        )
        self.assertEqual(r.status_code, 302)
        self.assertTrue(PracaBTU.objects.filter(nome_norm="ITABIRA", fonte="gdp").exists())

    @skipUnless(
        Path(r"c:\Users\rogge\Downloads\20260820_B2C_GDP.xlsx").exists(),
        "GDP B2C local não encontrado",
    )
    def test_gdp_arquivo_real_b2c(self):
        from gestao.models import PracaBTU
        from gestao.pipelines.gdp import processar_gdp

        caminho = Path(r"c:\Users\rogge\Downloads\20260820_B2C_GDP.xlsx")
        with caminho.open("rb") as fh:
            resumo = processar_gdp([(fh, caminho.name)])
        self.assertEqual(resumo["especial_uniao"], 158)
        self.assertEqual(resumo["mg"], 17)
        self.assertTrue(PracaBTU.objects.filter(nome_norm="IPATINGA", uf="MG", ativo=True).exists())
        self.assertFalse(PracaBTU.objects.filter(nome_norm="BETIM", ativo=True).exists())


def _acompanhamento_xlsx(linhas_meta, linhas_cal, ano_mes=202608):
    wb = Workbook()
    ws = wb.active
    ws.title = "BASE_FISICOS"
    ws.append(["INDB", "INDICADOR", "QTDE", "ANOMES", "SEMANA", "NM_PDV_GRUPO"])
    for linha in linhas_meta:
        ws.append(linha)
    cal = wb.create_sheet("CALENDARIO")
    cal.append(["DATA", "ANOMES", "DU_REG", "DU_GROSS"])
    for linha in linhas_cal:
        cal.append(linha)
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    buf.name = "acompanhamento.xlsx"
    return buf


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    }
)
class MetasAcompanhamentoTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.gestor = User.objects.create_superuser("gmeta", "gm@x.com", "x")
        PerfilStaff.objects.create(user=self.gestor, papel=PerfilStaff.Papel.GESTOR)
        self.pdv = Parceiro.objects.create(codigo_pdv="m1", nome="INOVA MG")
        self.client.force_login(self.gestor)
        salvar_periodo(2026, 8)

    def test_pagina_tem_importacao(self):
        r = self.client.get(reverse("gestao_configs"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Importar acompanhamento semanal")
        self.assertContains(r, "orçado mensal")
        self.assertContains(r, "BASE_FISICOS")
        self.assertContains(r, "Comissão PAP")
        self.assertContains(r, "Super 800 Mb")
        self.assertContains(r, "Ultra 1 Gb com mesh")
        self.assertContains(r, "calendário de pesos")
        self.assertContains(r, "DU VL")

    def test_inputs_du_usam_ponto_nao_virgula(self):
        from gestao.models import ConfiguracaoOSAB
        from gestao.pipelines.calendario import aplicar_nos_pdvs, garantir_mes

        garantir_mes(2026, 8)
        self.pdv.especialista = self.gestor
        self.pdv.save(update_fields=["especialista"])
        ConfiguracaoOSAB.objects.create(
            parceiro=self.pdv, ano=2026, mes=8, meta_vl=80, meta_gross=66
        )
        aplicar_nos_pdvs(2026, 8)
        html = self.client.get(reverse("gestao_configs")).content.decode()
        self.assertIn('name="peso_vl"', html)
        self.assertNotIn('value="0,5"', html)
        self.assertRegex(html, r'name="peso_vl" value="0\.5')
        self.assertRegex(
            html,
            rf'name="p{self.pdv.id}_du_vl"[^>]*value="[0-9]+\.[0-9]',
        )
        self.assertNotRegex(
            html,
            rf'name="p{self.pdv.id}_du_vl"[^>]*value="[0-9]+,[0-9]',
        )

    def test_importa_vl_gross_cap_e_du(self):
        from gestao.models import ConfiguracaoOSAB, MetaCapilaridade
        from gestao.pipelines.metas import processar_metas

        arquivo = _acompanhamento_xlsx(
            [
                ["META", "VL", 113.14, 202608, "S1", "INOVA MG"],
                ["META", "GROSS", 96.71, 202608, "S1", "INOVA MG"],
                ["META", "CAPILARIDADE", 7.77, 202608, "S1", "INOVA MG"],
                ["FCAST", "VL", 107, 202608, None, "INOVA MG"],
                ["FCAST", "GROSS", 84, 202608, None, "INOVA MG"],
                ["FCAST", "CAPILARIDADE", 3, 202608, None, "INOVA MG"],
                ["REAL", "VL", 50, 202608, "S1", "INOVA MG"],
                ["META", "VL", 200, 202608, "S1", "PDV FANTASMA"],
            ],
            [
                [datetime(2026, 8, 1), 202608, 0.4, 0.8],
                [datetime(2026, 8, 3), 202608, 1.0, 1.0],
            ],
        )
        resumo = processar_metas(arquivo, "a.xlsx", 2026, 8)
        self.assertEqual(resumo["atualizados"], 1)
        self.assertEqual(resumo["sem_cadastro_n"], 1)
        self.assertAlmostEqual(resumo["du_vl"], 1.4)
        self.assertAlmostEqual(resumo["du_gross"], 1.8)
        cap = MetaCapilaridade.objects.get(parceiro=self.pdv, ano=2026, mes=8)
        self.assertEqual(cap.meta_vendedores, 8)
        osab = ConfiguracaoOSAB.objects.get(parceiro=self.pdv, ano=2026, mes=8)
        self.assertEqual(osab.meta_vl, 113)
        self.assertEqual(osab.meta_gross, 97)
        self.assertAlmostEqual(osab.du_vl, 1.4)
        self.assertAlmostEqual(osab.du_gross, 1.8)
        pesos = __import__("json").loads(osab.pesos_diarios_vl)
        self.assertAlmostEqual(pesos["1"], 0.4)
        self.assertAlmostEqual(pesos["3"], 1.0)

    def test_preserva_comissao(self):
        from gestao.models import ConfiguracaoOSAB
        from gestao.pipelines.metas import processar_metas

        ConfiguracaoOSAB.objects.create(
            parceiro=self.pdv,
            ano=2026,
            mes=8,
            meta_vl=1,
            comissao_500=15,
            tem_bonus=True,
        )
        arquivo = _acompanhamento_xlsx(
            [["META", "VL", 80, 202608, "S1", "INOVA MG"]],
            [[datetime(2026, 8, 2), 202608, 1, 1]],
        )
        processar_metas(arquivo, "a.xlsx", 2026, 8)
        osab = ConfiguracaoOSAB.objects.get(parceiro=self.pdv, ano=2026, mes=8)
        self.assertEqual(osab.meta_vl, 80)
        self.assertEqual(osab.comissao_500, 15)
        self.assertTrue(osab.tem_bonus)

    def test_importar_pela_tela(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from gestao.models import ConfiguracaoOSAB

        buf = _acompanhamento_xlsx(
            [["META", "VL", 50, 202608, "S1", "INOVA MG"]],
            [[datetime(2026, 8, 1), 202608, 1, 1]],
        )
        upload = SimpleUploadedFile(
            "BASE_Acompanhamento.xlsx",
            buf.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        r = self.client.post(
            reverse("gestao_configs"),
            {"action": "importar_metas", "arquivo": upload},
        )
        self.assertEqual(r.status_code, 302)
        self.assertEqual(
            ConfiguracaoOSAB.objects.get(parceiro=self.pdv, ano=2026, mes=8).meta_vl, 50
        )

    @skipUnless(
        Path(r"c:\Users\rogge\Downloads\BASE_Acompanhamento Semanal_AGO_S4 2 (1).xlsb").exists(),
        "acompanhamento semanal local não encontrado",
    )
    def test_arquivo_real_agosto(self):
        from gestao.models import ConfiguracaoOSAB, MetaCapilaridade
        from gestao.pipelines.metas import processar_metas

        caminho = Path(
            r"c:\Users\rogge\Downloads\BASE_Acompanhamento Semanal_AGO_S4 2 (1).xlsb"
        )
        with caminho.open("rb") as fh:
            resumo = processar_metas(fh, caminho.name, 2026, 8)
        self.assertEqual(resumo["atualizados"], 1)
        osab = ConfiguracaoOSAB.objects.get(parceiro=self.pdv, ano=2026, mes=8)
        # Orçado (INDB=META / coluna ORÇADO), não o plano semanal FCAST 107/84/3.
        self.assertEqual(osab.meta_vl, 113)
        self.assertEqual(osab.meta_gross, 97)
        self.assertAlmostEqual(osab.du_vl, 23.1855, places=3)
        cap = MetaCapilaridade.objects.get(parceiro=self.pdv, ano=2026, mes=8)
        self.assertEqual(cap.meta_vendedores, 8)


class ComissaoPapTests(TestCase):
    def test_classifica_planos_novos(self):
        from gestao.pipelines.comissao import classificar_plano

        self.assertEqual(classificar_plano("400 MEGA"), "400")
        self.assertEqual(classificar_plano("500 MEGA"), "500")
        self.assertEqual(classificar_plano("600 MEGA"), "600")
        self.assertEqual(classificar_plano("700 MEGA"), "800")
        self.assertEqual(classificar_plano("800 MEGA"), "800")
        self.assertEqual(classificar_plano("1000 MEGA"), "1000")
        self.assertEqual(classificar_plano("1 GB"), "1000")
        self.assertEqual(classificar_plano("1000 MEGA", "ULTRA 1GB COM MESH"), "1000_mesh")
        self.assertIsNone(classificar_plano("900 MEGA"))

    def test_receita_regular_btu_e_mesh(self):
        from gestao.models import PoliticaComissao, PracaBTU, VendaOSAB
        from gestao.pipelines.comissao import receita_mix

        pdv = Parceiro.objects.create(codigo_pdv="c1", nome="INOVA MG")
        PoliticaComissao.objects.get_or_create(pk=1)
        PracaBTU.objects.create(nome="Ipatinga", nome_norm="IPATINGA", uf="MG", ativo=True)
        vendas = [
            VendaOSAB(velocidade="500 MEGA", municipio="Belo Horizonte"),
            VendaOSAB(velocidade="700 MEGA", municipio="Contagem"),
            VendaOSAB(velocidade="1000 MEGA", oferta="ULTRA COM MESH", municipio="Betim"),
            VendaOSAB(velocidade="600 MEGA", municipio="Ipatinga"),
            VendaOSAB(velocidade="400 MEGA", municipio="Contagem"),
        ]
        for i, v in enumerate(vendas, start=1):
            v.pedido = f"C{i}"
            v.pdv_nome = pdv.nome
            v.situacao = "Concluído"
        rec = receita_mix(vendas, PoliticaComissao.vigente(), proj_gross=5)
        self.assertEqual(rec["mix"]["500"], 1)
        self.assertEqual(rec["mix"]["800"], 1)
        self.assertEqual(rec["mix"]["1000_mesh"], 1)
        self.assertEqual(rec["mix"]["600"], 1)
        self.assertEqual(rec["mix"]["400"], 1)
        self.assertEqual(rec["mix_btu"], 1)
        self.assertEqual(rec["comissao_realizada"], 350 + 450 + 385 + 245 + 120)

    def test_osab_usa_receita_gerada(self):
        from gestao.models import ConfiguracaoOSAB, HistoricoOSAB, PoliticaComissao

        pdv = Parceiro.objects.create(codigo_pdv="c2", nome="RECORD")
        PoliticaComissao.objects.get_or_create(pk=1)
        hoje = timezone.localdate()
        ConfiguracaoOSAB.objects.create(
            parceiro=pdv,
            ano=hoje.year,
            mes=hoje.month,
            meta_vl=10,
            meta_gross=10,
            du_vl=20,
            du_gross=20,
        )
        abertura = datetime(hoje.year, hoje.month, 1, 10, 0)
        arquivo = _xlsx(
            [
                [
                    "P80",
                    abertura,
                    "TT1",
                    "JOAO",
                    "RECORD",
                    abertura,
                    abertura,
                    "Concluído",
                    "800 MEGA",
                ]
            ],
            [
                "PEDIDO",
                "DT_REF",
                "MATRICULA_VENDEDOR",
                "NOME_VENDEDOR",
                "DESCRICAO",
                "DATA_ABERTURA",
                "DATA_FECHAMENTO",
                "SITUACAO",
                "VELOCIDADE",
            ],
        )
        processar_osab(arquivo, "OSAB.xlsx", hoje.year, hoje.month)
        hist = HistoricoOSAB.objects.get(parceiro=pdv)
        self.assertIn("Relatório financeiro e desempenho", hist.mensagem)
        self.assertIn("Comissão Projetada", hist.mensagem)
        self.assertIn("Mix de Pagamentos", hist.mensagem)
        self.assertIn("GAP Financeiro", hist.mensagem)
        self.assertEqual(hist.detalhes.get("mix_800"), 1)

    def test_salvar_politica_na_tela(self):
        from gestao.models import ConfiguracaoOSAB, PoliticaComissao

        User = get_user_model()
        gestor = User.objects.create_superuser("gpap", "gp@x.com", "x")
        PerfilStaff.objects.create(user=gestor, papel=PerfilStaff.Papel.GESTOR)
        pdv = Parceiro.objects.create(codigo_pdv="c3", nome="VISION")
        ConfiguracaoOSAB.objects.create(parceiro=pdv, ano=2026, mes=8, meta_vl=1)
        salvar_periodo(2026, 8)
        self.client.force_login(gestor)
        r = self.client.post(
            reverse("gestao_configs"),
            {"action": "salvar_politica", "comissao_800": "450", "comissao_500": "350"},
        )
        self.assertEqual(r.status_code, 302)
        self.assertEqual(PoliticaComissao.vigente().comissao_800, 450)
        self.assertEqual(
            ConfiguracaoOSAB.objects.get(parceiro=pdv, ano=2026, mes=8).comissao_700, 450
        )


class ProjecaoCiclosOsabTests(TestCase):
    def _venda(self, pdv: Parceiro, pedido: str, dia: int, mes: int = 12, ano: int = 2026, vel: str = "500 MEGA"):
        from gestao.models import VendaOSAB

        dt = timezone.make_aware(datetime(ano, mes, dia, 12, 0))
        return VendaOSAB.objects.create(
            pedido=pedido,
            dt_ref=dt,
            pdv_nome=pdv.nome,
            parceiro=pdv,
            data_abertura=dt,
            data_fechamento=dt,
            situacao="Concluído",
            velocidade=vel,
        )

    def test_corte_padrao_e_excecao_dezembro_2026(self):
        from gestao.pipelines.osab import corte_primeiro_ciclo

        self.assertEqual(corte_primeiro_ciclo(2026, 12), 12)
        self.assertEqual(corte_primeiro_ciclo(2026, 11), 15)
        self.assertEqual(corte_primeiro_ciclo(2027, 1), 15)

    def test_projecao_ciclos_dezembro_2026_com_producao_2q(self):
        from datetime import date as d

        from gestao.models import ConfiguracaoOSAB, PoliticaComissao
        from gestao.pipelines.osab import calcular_ciclos_osab, montar_mensagem_osab

        pdv = Parceiro.objects.create(codigo_pdv="c_ciclo1", nome="SUPORTE SMART")
        politica = PoliticaComissao.vigente()
        politica.comissao_500 = 350
        politica.save()
        # 2 vendas no 1º ciclo (01..12/12) e 2 vendas no 2º ciclo (13..20/12)
        v1 = self._venda(pdv, "C1", 5)
        v2 = self._venda(pdv, "C2", 12)
        v3 = self._venda(pdv, "C3", 13)
        v4 = self._venda(pdv, "C4", 18)
        # Pesos uniformes (1.0 por dia) para facilitar conferência exata
        pesos_gross = {str(dia): 1.0 for dia in range(1, 32)}
        # Hoje = 21/12/2026 -> d_max = 20
        # 2º ciclo: dias 13..31 (19 dias), fechados 13..20 (8 dias) -> fator = 19 / 8 = 2.375
        ciclos = calcular_ciclos_osab(
            [v1, v2, v3, v4],
            politica,
            pesos_gross,
            d(2026, 12, 21),
            2026,
            12,
            is_mes_passado=False,
            pracas=set(),
        )
        self.assertEqual(len(ciclos), 2)
        c1, c2 = ciclos
        self.assertEqual(c1["status"], "fechado")
        self.assertEqual(c1["inicio"], 1)
        self.assertEqual(c1["fim"], 12)
        self.assertEqual(c1["gross_realizado"], 2)
        self.assertAlmostEqual(c1["comissao_realizada"], 700.0)

        self.assertEqual(c2["status"], "em_andamento")
        self.assertEqual(c2["inicio"], 13)
        self.assertEqual(c2["fim"], 31)
        self.assertEqual(c2["ate_dia"], 20)
        self.assertEqual(c2["gross_realizado"], 2)
        self.assertAlmostEqual(c2["comissao_realizada"], 700.0)
        self.assertAlmostEqual(c2["gross_projetado"], 2 * (19 / 8))
        self.assertAlmostEqual(c2["comissao_projetada"], 700.0 * (19 / 8))

        cfg = ConfiguracaoOSAB.objects.create(
            parceiro=pdv, ano=2026, mes=12, meta_vl=50, meta_gross=40
        )
        msg = montar_mensagem_osab(
            pdv.nome,
            d(2026, 12, 21),
            2026,
            12,
            10,
            4,
            cfg,
            15.0,
            6.0,
            30.0,
            15.0,
            {"500": 4},
            0,
            0,
            1400.0,
            0.0,
            2100.0,
            0.0,
            2100.0,
            None,
            ciclos=ciclos,
        )
        self.assertIn("📆 *Projeção de Ciclos (Comissão Básica):*", msg)
        self.assertIn("*1º Ciclo (01/12 a 12/12) - Fechado:* R$ 700,00 (2 gross)", msg)
        self.assertIn("*2º Ciclo (13/12 a 31/12):*", msg)
        self.assertIn("Realizado (13/12 a 20/12): R$ 700,00 (2 gross)", msg)
        self.assertIn("*Projetado 2º Ciclo: R$ 1.662,50 (5 gross)*", msg)

    def test_projecao_ciclos_alerta_caixa_quando_2q_zerado(self):
        from datetime import date as d

        from gestao.models import PoliticaComissao
        from gestao.pipelines.osab import calcular_ciclos_osab

        pdv = Parceiro.objects.create(codigo_pdv="c_ciclo2", nome="PARADO 2Q")
        politica = PoliticaComissao.vigente()
        politica.comissao_500 = 350
        politica.save()
        # Só produziu no 1º ciclo; 2º ciclo zerado até 20/12
        v1 = self._venda(pdv, "Z1", 8)
        pesos_gross = {str(dia): 1.0 for dia in range(1, 32)}
        ciclos = calcular_ciclos_osab(
            [v1],
            politica,
            pesos_gross,
            d(2026, 12, 21),
            2026,
            12,
            is_mes_passado=False,
            pracas=set(),
        )
        c1, c2 = ciclos
        self.assertEqual(c1["comissao_realizada"], 350.0)
        self.assertEqual(c2["status"], "em_andamento")
        self.assertEqual(c2["gross_realizado"], 0)
        self.assertEqual(c2["comissao_realizada"], 0.0)
        self.assertEqual(c2["comissao_projetada"], 0.0)

    def test_projecao_ciclos_primeira_quinzena_omite_segundo_ciclo(self):
        from datetime import date as d

        from gestao.models import ConfiguracaoOSAB, PoliticaComissao
        from gestao.pipelines.osab import calcular_ciclos_osab, montar_mensagem_osab

        pdv = Parceiro.objects.create(codigo_pdv="c_ciclo3", nome="INICIO MES")
        politica = PoliticaComissao.vigente()
        politica.comissao_500 = 350
        politica.save()
        v1 = self._venda(pdv, "N1", 4, mes=11, ano=2026)
        pesos_gross = {str(dia): 1.0 for dia in range(1, 31)}
        ciclos = calcular_ciclos_osab(
            [v1],
            politica,
            pesos_gross,
            d(2026, 11, 10),
            2026,
            11,
            is_mes_passado=False,
            pracas=set(),
        )
        self.assertEqual(ciclos[0]["status"], "em_andamento")
        self.assertEqual(ciclos[0]["inicio"], 1)
        self.assertEqual(ciclos[0]["fim"], 15)
        self.assertEqual(ciclos[1]["status"], "nao_iniciado")

        cfg = ConfiguracaoOSAB.objects.create(
            parceiro=pdv, ano=2026, mes=11, meta_vl=10, meta_gross=10
        )
        msg = montar_mensagem_osab(
            pdv.nome,
            d(2026, 11, 10),
            2026,
            11,
            2,
            1,
            cfg,
            5.0,
            3.0,
            50.0,
            30.0,
            {"500": 1},
            0,
            0,
            350.0,
            0.0,
            1050.0,
            0.0,
            1050.0,
            None,
            ciclos=ciclos,
        )
        self.assertIn("*1º Ciclo (01/11 a 15/11):*", msg)
        self.assertNotIn("2º Ciclo", msg)

    def test_fallback_metas_pelo_plano_operacao_e_comando_cli(self):
        from datetime import date as d
        from django.core.management import call_command

        from gestao.models import ConfiguracaoOSAB, HistoricoOSAB
        from gestao.pipelines.osab import calcular_osab
        from tickets.models import CampanhaFormulario, PlanoOperacaoResposta

        pdv = Parceiro.objects.create(codigo_pdv="c_po1", nome="ORIGAMI MULTI")
        campanha = CampanhaFormulario.objects.create(
            slug="plano-op-dez-2026-test",
            titulo="Plano Dezembro 2026",
            data_inicio=d(2026, 12, 1),
            data_fim=d(2026, 12, 31),
            ativo=True,
        )
        PlanoOperacaoResposta.objects.create(
            campanha=campanha,
            parceiro=pdv,
            status=PlanoOperacaoResposta.Status.ENVIADO,
            metas_vb_du={"2026-12-02": 10, "2026-12-15": 10},  # Meta VL = 20 -> Meta Gross = 15 (75%)
        )
        self._venda(pdv, "PO1", 5, mes=12, ano=2026)

        # Sem ConfiguracaoOSAB: calcular_osab usa fallback do Plano de Operação
        calcular_osab(2026, 12, parceiros=[pdv])
        hist = HistoricoOSAB.objects.get(parceiro=pdv)
        self.assertEqual(hist.status, "Ok")
        self.assertEqual(hist.detalhes.get("origem_metas"), "plano_operacao")
        self.assertEqual(hist.detalhes.get("meta_vl"), 20)
        self.assertEqual(hist.detalhes.get("meta_gross"), 15)
        self.assertIn("Relatório financeiro e desempenho - ORIGAMI MULTI", hist.mensagem)
        self.assertIn("Projeção de Ciclos (Comissão Básica)", hist.mensagem)

        # Comando CLI persiste ConfiguracaoOSAB e recalcula
        self.assertFalse(ConfiguracaoOSAB.objects.filter(parceiro=pdv, ano=2026, mes=12).exists())
        call_command("preencher_metas_plano_operacao", "--ano", "2026", "--mes", "12")
        cfg = ConfiguracaoOSAB.objects.get(parceiro=pdv, ano=2026, mes=12)
        self.assertEqual(cfg.meta_vl, 20)
        self.assertEqual(cfg.meta_gross, 15)


class CalendarioDuTests(TestCase):
    def test_garante_mes_com_padrao_e_feriado(self):
        from datetime import date as d

        from gestao.models import DiaFiscal
        from gestao.pipelines.calendario import garantir_mes, marcar_feriado, totais_mes

        dias = garantir_mes(2026, 8)
        self.assertEqual(len(dias), 31)
        sab = DiaFiscal.objects.get(data=d(2026, 8, 1))
        self.assertEqual(sab.peso_vl, 0.5)
        self.assertEqual(sab.peso_gross, 0.0)
        marcar_feriado(d(2026, 8, 15), "Padroeira")
        fer = DiaFiscal.objects.get(data=d(2026, 8, 15))
        self.assertTrue(fer.feriado)
        self.assertEqual(fer.peso_vl, 0.0)
        tot = totais_mes(2026, 8)
        self.assertGreater(tot["du_vl"], 0)
        self.assertGreater(tot["du_gross"], 0)

    def test_aplica_du_no_pdv_e_osab_usa_calendario(self):
        from gestao.models import ConfiguracaoOSAB
        from gestao.pipelines.calendario import aplicar_nos_pdvs, garantir_mes

        pdv = Parceiro.objects.create(codigo_pdv="gm", nome="GM TELECOM")
        garantir_mes(2026, 8)
        ConfiguracaoOSAB.objects.create(
            parceiro=pdv, ano=2026, mes=8, meta_vl=100, meta_gross=80
        )
        n = aplicar_nos_pdvs(2026, 8)
        self.assertEqual(n, 1)
        cfg = ConfiguracaoOSAB.objects.get(parceiro=pdv, ano=2026, mes=8)
        self.assertGreater(cfg.du_vl, 0)
        self.assertGreater(cfg.du_gross, 0)
        self.assertTrue(cfg.pesos_diarios_vl)
        from gestao.pipelines.osab import _resolver_pesos

        pesos_vl, _pesos_gr, du_vl, du_gr = _resolver_pesos(cfg, 2026, 8)
        self.assertGreater(du_vl, 0)
        self.assertGreater(du_gr, 0)
        self.assertTrue(pesos_vl)

    def test_import_grava_dia_fiscal(self):
        from datetime import date as d

        from gestao.models import DiaFiscal
        from gestao.pipelines.metas import processar_metas

        pdv = Parceiro.objects.create(codigo_pdv="m2", nome="INOVA MG")
        arquivo = _acompanhamento_xlsx(
            [["META", "VL", 10, 202608, "S1", "INOVA MG"]],
            [[datetime(2026, 8, 3), 202608, 1.0, 1.2]],
        )
        processar_metas(arquivo, "a.xlsx", 2026, 8)
        dia = DiaFiscal.objects.get(data=d(2026, 8, 3))
        self.assertEqual(dia.peso_vl, 1.0)
        self.assertEqual(dia.peso_gross, 1.2)


@override_settings(
    EVOLUTION_API_URL="https://evo.test",
    EVOLUTION_API_KEY="evo.key",
    EVOLUTION_INSTANCE_NAME="nio_gc_tickets",
    N8N_OUTBOUND_WEBHOOK_URL="",
    SYNCWA_MODO_TESTE=False,
)
class ClimaOperacionalTests(TestCase):
    def setUp(self):
        from gestao.models import Destinatario

        User = get_user_model()
        self.gestor = User.objects.create_superuser("climadir", "cd@x.com", "x")
        PerfilStaff.objects.create(user=self.gestor, papel=PerfilStaff.Papel.GESTOR)
        self.spec = User.objects.create_user(
            "climaspec", "cs@x.com", "x", is_staff=True, first_name="Spec"
        )
        PerfilStaff.objects.create(
            user=self.spec, papel=PerfilStaff.Papel.ESPECIALISTA, gerencia="PP"
        )
        self.outro = User.objects.create_user(
            "climaoutro", "co@x.com", "x", is_staff=True, first_name="Outro"
        )
        PerfilStaff.objects.create(
            user=self.outro, papel=PerfilStaff.Papel.ESPECIALISTA, gerencia="PP"
        )
        self.pdv = Parceiro.objects.create(
            codigo_pdv="clima1", nome="PDV CLIMA", especialista=self.spec
        )
        self.grupo = Destinatario.objects.create(
            nome="Parceiros_PP_Nio",
            jid="120363pp@g.us",
            tipo=Destinatario.TipoDestino.GRUPO,
            ativo=True,
            ranking_consolidado=True,
            envio_resultados=True,
            owner=None,
        )
        self.meu_grupo = Destinatario.objects.create(
            nome="Grupo carteira Spec",
            jid="120363spec@g.us",
            tipo=Destinatario.TipoDestino.GRUPO,
            ativo=True,
            envio_resultados=True,
            owner=self.spec,
            parceiro=self.pdv,
        )
        self.meu_contato = Destinatario.objects.create(
            nome="Empresário PDV",
            jid="5531999887766",
            tipo=Destinatario.TipoDestino.INDIVIDUAL,
            ativo=True,
            envio_resultados=True,
            owner=self.spec,
            parceiro=self.pdv,
        )
        self.contato_outro = Destinatario.objects.create(
            nome="BO Outro",
            jid="5531888776655",
            tipo=Destinatario.TipoDestino.INDIVIDUAL,
            ativo=True,
            owner=self.outro,
        )

    def _fake_post(self):
        from unittest.mock import MagicMock

        fake = MagicMock()
        fake.status_code = 200
        fake.json.return_value = {"key": {"id": "ml-clima"}}
        return fake

    def test_pagina_clima_ok(self):
        self.client.force_login(self.gestor)
        r = self.client.get(reverse("gestao_clima"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Clima operacional")
        self.assertContains(r, "Grupo da parcial")
        self.assertContains(r, self.grupo.nome)

    def test_enviar_grupo_parcial(self):
        from unittest.mock import patch

        from gestao.models import EnvioWhatsApp

        self.client.force_login(self.gestor)
        with patch("gestao.messaging.syncwa.requests.post", return_value=self._fake_post()):
            r = self.client.post(
                reverse("gestao_clima"),
                {
                    "action": "enviar_clima_grupo",
                    "destinatario": str(self.grupo.id),
                    "mensagem": "Clima: foco em recuperação hoje.",
                },
            )
        self.assertEqual(r.status_code, 302)
        envio = EnvioWhatsApp.objects.get(tipo=EnvioWhatsApp.Tipo.CLIMA)
        self.assertEqual(envio.status, EnvioWhatsApp.Status.ENVIADO)
        self.assertEqual(envio.destino_jid, "120363pp@g.us")
        self.assertIn("recuperação", envio.mensagem)
        self.assertEqual(envio.criado_por_id, self.gestor.id)

    def test_texto_vazio_nao_envia(self):
        from gestao.models import EnvioWhatsApp

        self.client.force_login(self.gestor)
        r = self.client.post(
            reverse("gestao_clima"),
            {
                "action": "enviar_clima_grupo",
                "destinatario": str(self.grupo.id),
                "mensagem": "   ",
            },
        )
        self.assertEqual(r.status_code, 302)
        self.assertEqual(EnvioWhatsApp.objects.filter(tipo=EnvioWhatsApp.Tipo.CLIMA).count(), 0)

    def test_especialista_envia_somente_seus_destinatarios(self):
        from unittest.mock import patch

        from gestao.models import EnvioWhatsApp

        self.client.force_login(self.spec)
        with patch("gestao.messaging.syncwa.requests.post", return_value=self._fake_post()):
            r = self.client.post(
                reverse("gestao_clima"),
                {
                    "action": "enviar_clima_destinatarios",
                    "destinatarios": [str(self.meu_contato.id), str(self.contato_outro.id)],
                    "mensagem": "Bom dia, equipe.",
                },
            )
        self.assertEqual(r.status_code, 302)
        envios = list(EnvioWhatsApp.objects.filter(tipo=EnvioWhatsApp.Tipo.CLIMA))
        self.assertEqual(len(envios), 1)
        self.assertTrue(envios[0].destino_jid.startswith("5531999887766"))
        self.assertEqual(envios[0].criado_por_id, self.spec.id)

    @override_settings(EVOLUTION_API_URL="", EVOLUTION_API_KEY="")
    def test_sem_permissao_nao_envia_grupo(self):
        from gestao.models import EnvioWhatsApp

        self.client.force_login(self.gestor)
        r = self.client.post(
            reverse("gestao_clima"),
            {
                "action": "enviar_clima_grupo",
                "destinatario": str(self.grupo.id),
                "mensagem": "Não deve sair.",
            },
        )
        self.assertEqual(r.status_code, 302)
        self.assertEqual(EnvioWhatsApp.objects.filter(tipo=EnvioWhatsApp.Tipo.CLIMA).count(), 0)

    def test_historico_so_do_usuario(self):
        from gestao.models import EnvioWhatsApp

        EnvioWhatsApp.objects.create(
            tipo=EnvioWhatsApp.Tipo.CLIMA,
            status=EnvioWhatsApp.Status.ENVIADO,
            destino_jid="120363pp@g.us",
            destino_nome="Parceiros_PP_Nio",
            mensagem="Msg diretor",
            criado_por=self.gestor,
        )
        EnvioWhatsApp.objects.create(
            tipo=EnvioWhatsApp.Tipo.CLIMA,
            status=EnvioWhatsApp.Status.ENVIADO,
            destino_jid="5531999887766",
            destino_nome="Empresário PDV",
            mensagem="Msg spec",
            criado_por=self.spec,
        )
        self.client.force_login(self.spec)
        r = self.client.get(reverse("gestao_clima"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Msg spec")
        self.assertNotContains(r, "Msg diretor")


@override_settings(
    EVOLUTION_API_URL="https://evo.test",
    EVOLUTION_API_KEY="evo.key",
    EVOLUTION_INSTANCE_NAME="nio_gc_tickets",
    N8N_OUTBOUND_WEBHOOK_URL="",
    SYNCWA_MODO_TESTE=False,
)
class MensagemLivreTests(TestCase):
    def setUp(self):
        from gestao.models import InstanciaWhatsApp

        User = get_user_model()
        self.gestor = User.objects.create_superuser("livredir", "ld@x.com", "x")
        PerfilStaff.objects.create(user=self.gestor, papel=PerfilStaff.Papel.GESTOR)
        self.spec = User.objects.create_user(
            "livrespec", "ls@x.com", "x", is_staff=True, first_name="Ricardo"
        )
        PerfilStaff.objects.create(
            user=self.spec, papel=PerfilStaff.Papel.ESPECIALISTA, gerencia="PP"
        )
        self.inst = InstanciaWhatsApp.objects.create(
            user=self.spec, nome=f"nio_u{self.spec.pk}", estado="open", numero="5531988776655"
        )
        from unittest.mock import MagicMock, patch

        vazio = MagicMock(status_code=200, content=b"[]")
        vazio.json.return_value = []
        get = patch("gestao.messaging.syncwa.requests.get", return_value=vazio)
        self.get_grupos = get.start()
        self.addCleanup(get.stop)

    def _chats(self):
        return [
            {"remoteJid": "120363pp@g.us", "name": "Parceiros PP", "updatedAt": "2026-11-19"},
            {"remoteJid": "5531999887766@s.whatsapp.net", "pushName": "Empresário"},
            {"id": "status@broadcast", "name": "Status"},
            {"remoteJid": "120363@newsletter", "name": "Canal"},
        ]

    def _post(self, url, **kwargs):
        from unittest.mock import MagicMock

        fake = MagicMock()
        fake.status_code = 200
        fake.content = b"{}"
        if "findChats" in url:
            fake.json.return_value = self._chats()
        else:
            fake.json.return_value = {"key": {"id": "ml-livre"}}
        return fake

    def _status(self, connected=True):
        return {
            "connected": connected,
            "state": "open" if connected else "close",
            "owner": "5531988776655",
        }

    def test_pagina_lista_so_conversas_abertas_do_proprio_whatsapp(self):
        from unittest.mock import patch

        self.client.force_login(self.spec)
        with (
            patch(
                "gestao.messaging.evolution_connection.EvolutionConnectionService.get_status",
                return_value=self._status(),
            ),
            patch("gestao.messaging.syncwa.requests.post", side_effect=self._post) as post,
        ):
            r = self.client.get(reverse("gestao_mensagem_livre"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Mensagem livre")
        self.assertContains(r, "+55 (31) 98877-6655")
        self.assertContains(r, "Parceiros PP")
        self.assertContains(r, "Empresário")
        self.assertContains(r, 'name="imagem"')
        self.assertContains(r, 'accept="image/png,image/jpeg')
        self.assertNotContains(r, "Status")
        self.assertNotContains(r, "Canal")
        urls = [c.args[0] for c in post.call_args_list]
        self.assertTrue(any(f"/chat/findChats/{self.inst.nome}" in u for u in urls))
        self.assertFalse(any("nio_gc_tickets" in u for u in urls))
        self.assertIn(f"/group/fetchAllGroups/{self.inst.nome}", self.get_grupos.call_args.args[0])

    def test_gestor_le_o_chip_central(self):
        from unittest.mock import patch

        self.client.force_login(self.gestor)
        with (
            patch(
                "gestao.messaging.evolution_connection.EvolutionConnectionService.get_status",
                return_value=self._status(),
            ),
            patch("gestao.messaging.syncwa.requests.post", side_effect=self._post) as post,
        ):
            r = self.client.get(reverse("gestao_mensagem_livre"))
        self.assertEqual(r.status_code, 200)
        self.assertTrue(
            any("/chat/findChats/nio_gc_tickets" in c.args[0] for c in post.call_args_list)
        )

    def _post_sem_chats(self, url, **kwargs):
        from unittest.mock import MagicMock

        fake = MagicMock(status_code=200, content=b"{}")
        if "findChats" in url:
            fake.json.return_value = []
        elif "findContacts" in url:
            fake.json.return_value = [
                {"remoteJid": "5531999887766@s.whatsapp.net", "pushName": "Empresário", "type": "contact", "isSaved": True},
                {"remoteJid": "111@lid", "pushName": "Empresário", "type": "contact", "isSaved": True},
                {"remoteJid": "222@lid", "pushName": "Contato LID", "type": "contact", "isSaved": True},
                {"remoteJid": "5531900000000@s.whatsapp.net", "pushName": "Membro Solto", "type": "group_member", "isSaved": False},
                {"remoteJid": "120363antigo@g.us", "pushName": "Grupo Antigo", "type": "group", "isSaved": True},
            ]
        else:
            fake.json.return_value = {"key": {"id": "ml-livre"}}
        return fake

    def test_sem_chats_gravados_lista_grupos_e_contatos(self):
        from unittest.mock import patch

        from gestao.models import EnvioWhatsApp

        self.get_grupos.return_value.json.return_value = [
            {"id": "120363vivo@g.us", "subject": "Grupo Atual"},
            {"id": "120363com@g.us", "subject": "Comunidade Pai", "isCommunity": True},
        ]
        self.client.force_login(self.gestor)
        with (
            patch(
                "gestao.messaging.evolution_connection.EvolutionConnectionService.get_status",
                return_value={"connected": True, "state": "open", "owner": ""},
            ),
            patch(
                "gestao.messaging.evolution_connection.EvolutionConnectionService._request",
                return_value={"data": [{"name": "nio_gc_tickets", "ownerJid": "5521979630377@s.whatsapp.net"}]},
            ),
            patch("gestao.messaging.syncwa.requests.post", side_effect=self._post_sem_chats),
        ):
            r = self.client.get(reverse("gestao_mensagem_livre"))
            self.assertContains(r, "+55 (21) 97963-0377")
            self.assertContains(r, "Grupo Atual")
            self.assertContains(r, "Empresário · +55 (31) 99988-7766")
            self.assertContains(r, "Contato LID")
            self.assertNotContains(r, "111@lid")
            self.assertNotContains(r, "Membro Solto")
            self.assertNotContains(r, "Grupo Antigo")
            self.assertNotContains(r, "Comunidade Pai")
            self.client.post(
                reverse("gestao_mensagem_livre"),
                {"conversa": "120363vivo@g.us", "mensagem": "Oi grupo"},
            )
        envio = EnvioWhatsApp.objects.get(tipo=EnvioWhatsApp.Tipo.LIVRE)
        self.assertEqual(envio.destino_nome, "Grupo Atual")

    def test_falha_nos_grupos_usa_grupos_dos_contatos(self):
        from unittest.mock import patch

        import requests

        from gestao.messaging.syncwa import listar_conversas

        self.get_grupos.side_effect = requests.Timeout("lento")
        with patch("gestao.messaging.syncwa.requests.post", side_effect=self._post_sem_chats):
            lista = listar_conversas(instance="nio_gc_tickets")
        self.assertTrue(lista["ok"])
        self.assertIn("Grupo Antigo", [c["nome"] for c in lista["conversas"]])

    def test_envia_e_aparece_nos_envios(self):
        from unittest.mock import patch

        from gestao.models import EnvioWhatsApp

        self.client.force_login(self.spec)
        with (
            patch(
                "gestao.messaging.evolution_connection.EvolutionConnectionService.get_status",
                return_value=self._status(),
            ),
            patch("gestao.messaging.syncwa.requests.post", side_effect=self._post) as post,
            patch("gestao.messaging.syncwa.requests.get") as get,
        ):
            get.return_value.status_code = 200
            get.return_value.json.return_value = {"instance": {"state": "open"}}
            r = self.client.post(
                reverse("gestao_mensagem_livre"),
                {"conversa": "5531999887766@s.whatsapp.net", "mensagem": "Bom dia, fechamos às 18h."},
            )
            self.assertEqual(r.status_code, 302)
            envio = EnvioWhatsApp.objects.get(tipo=EnvioWhatsApp.Tipo.LIVRE)
            self.assertEqual(envio.status, EnvioWhatsApp.Status.ENVIADO)
            self.assertEqual(envio.destino_nome, "Empresário")
            self.assertEqual(envio.destino_jid, "5531999887766@s.whatsapp.net")
            self.assertEqual(envio.criado_por_id, self.spec.id)
            self.assertIn("fechamos", envio.mensagem)
            send_urls = [c.args[0] for c in post.call_args_list if "sendText" in c.args[0]]
            self.assertEqual(len(send_urls), 1)
            self.assertIn(f"/message/sendText/{self.inst.nome}", send_urls[0])
            lista = self.client.get(reverse("gestao_envios"))
        self.assertContains(lista, "Mensagem livre")
        self.assertContains(lista, "Empresário")
        self.assertContains(lista, "fechamos às 18h")

    def test_recusa_destino_sem_conversa_aberta(self):
        from unittest.mock import patch

        from gestao.models import EnvioWhatsApp

        self.client.force_login(self.spec)
        with (
            patch(
                "gestao.messaging.evolution_connection.EvolutionConnectionService.get_status",
                return_value=self._status(),
            ),
            patch("gestao.messaging.syncwa.requests.post", side_effect=self._post) as post,
        ):
            r = self.client.post(
                reverse("gestao_mensagem_livre"),
                {"conversa": "5531911112222@s.whatsapp.net", "mensagem": "Oi, número novo."},
            )
        self.assertEqual(r.status_code, 302)
        self.assertEqual(EnvioWhatsApp.objects.filter(tipo=EnvioWhatsApp.Tipo.LIVRE).count(), 0)
        self.assertFalse(any("sendText" in c.args[0] for c in post.call_args_list))

    def test_mensagem_vazia_nao_envia(self):
        from unittest.mock import patch

        from gestao.models import EnvioWhatsApp

        self.client.force_login(self.spec)
        with patch("gestao.messaging.syncwa.requests.post") as post:
            r = self.client.post(
                reverse("gestao_mensagem_livre"),
                {"conversa": "120363pp@g.us", "mensagem": "   "},
            )
        self.assertEqual(r.status_code, 302)
        self.assertEqual(EnvioWhatsApp.objects.filter(tipo=EnvioWhatsApp.Tipo.LIVRE).count(), 0)
        post.assert_not_called()

    def test_envia_imagem_com_legenda(self):
        import base64
        from unittest.mock import patch

        from django.core.files.uploadedfile import SimpleUploadedFile

        from gestao.models import EnvioWhatsApp

        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
        )
        arquivo = SimpleUploadedFile("foto.png", png, content_type="image/png")
        self.client.force_login(self.spec)
        with (
            patch(
                "gestao.messaging.evolution_connection.EvolutionConnectionService.get_status",
                return_value=self._status(),
            ),
            patch("gestao.messaging.syncwa.requests.post", side_effect=self._post) as post,
            patch("gestao.messaging.syncwa.requests.get") as get,
        ):
            get.return_value.status_code = 200
            get.return_value.json.return_value = {"instance": {"state": "open"}}
            r = self.client.post(
                reverse("gestao_mensagem_livre"),
                {
                    "conversa": "5531999887766@s.whatsapp.net",
                    "mensagem": "Olha a foto",
                    "imagem": arquivo,
                },
            )
        self.assertEqual(r.status_code, 302)
        envio = EnvioWhatsApp.objects.get(tipo=EnvioWhatsApp.Tipo.LIVRE)
        self.assertEqual(envio.status, EnvioWhatsApp.Status.ENVIADO)
        self.assertIn("[imagem] foto.png", envio.mensagem)
        self.assertIn("Olha a foto", envio.mensagem)
        media_calls = [c for c in post.call_args_list if "sendMedia" in c.args[0]]
        self.assertEqual(len(media_calls), 1)
        self.assertIn(f"/message/sendMedia/{self.inst.nome}", media_calls[0].args[0])
        body = media_calls[0].kwargs.get("json") or {}
        self.assertEqual(body.get("mediatype"), "image")
        self.assertEqual(body.get("mimetype"), "image/png")

    def test_recusa_anexo_que_nao_e_imagem(self):
        from unittest.mock import patch

        from django.core.files.uploadedfile import SimpleUploadedFile

        from gestao.models import EnvioWhatsApp

        pdf = SimpleUploadedFile("doc.pdf", b"%PDF-1.4", content_type="application/pdf")
        self.client.force_login(self.spec)
        with (
            patch(
                "gestao.messaging.evolution_connection.EvolutionConnectionService.get_status",
                return_value=self._status(),
            ),
            patch("gestao.messaging.syncwa.requests.post", side_effect=self._post) as post,
        ):
            r = self.client.post(
                reverse("gestao_mensagem_livre"),
                {
                    "conversa": "5531999887766@s.whatsapp.net",
                    "mensagem": "com pdf",
                    "imagem": pdf,
                },
            )
        self.assertEqual(r.status_code, 302)
        self.assertEqual(EnvioWhatsApp.objects.filter(tipo=EnvioWhatsApp.Tipo.LIVRE).count(), 0)
        self.assertFalse(any("sendMedia" in c.args[0] or "sendText" in c.args[0] for c in post.call_args_list))

    def test_desconectado_nao_lista_conversas(self):
        from unittest.mock import patch

        self.client.force_login(self.spec)
        with (
            patch(
                "gestao.messaging.evolution_connection.EvolutionConnectionService.get_status",
                return_value=self._status(connected=False),
            ),
            patch("gestao.messaging.syncwa.requests.post") as post,
        ):
            r = self.client.get(reverse("gestao_mensagem_livre"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Conecte o WhatsApp")
        self.assertNotContains(r, "Parceiros PP")
        post.assert_not_called()



