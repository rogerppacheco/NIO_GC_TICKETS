# -*- coding: utf-8 -*-
"""Testes do card Projeto Vertical."""
from __future__ import annotations

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from tickets.models import Comunicado, ContatoParceiro, Parceiro, PerfilStaff, SolicitacaoVertical

STORAGES_TESTE = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


def _arquivo(nome: str, conteudo: bytes = b"x") -> SimpleUploadedFile:
    return SimpleUploadedFile(nome, conteudo, content_type="application/octet-stream")


@override_settings(STORAGES=STORAGES_TESTE)
class VerticalPortalTests(TestCase):
    def setUp(self):
        # Migration 0034 cria comunicado sob pytest (sys.argv sem "test") e bloqueia o PDV.
        Comunicado.objects.filter(ativo=True).update(ativo=False)
        User = get_user_model()
        self.gestor = User.objects.create_user("vert-admin", password="senha-ok-1234", first_name="Admin")
        PerfilStaff.objects.create(user=self.gestor, papel=PerfilStaff.Papel.GESTOR)
        self.spec = User.objects.create_user("vert-spec", password="senha-ok-1234", first_name="Spec")
        PerfilStaff.objects.create(user=self.spec, papel=PerfilStaff.Papel.ESPECIALISTA)
        self.pdv = Parceiro.objects.create(codigo_pdv="VERT1", nome="PDV Vertical")
        self.contato = ContatoParceiro.objects.create(
            parceiro=self.pdv, nome="Contato Vertical", cargo="Empresário"
        )
        self.pdv_user = User.objects.create_user(
            username=self.pdv.codigo_pdv, password="senha-pdv-ok1", first_name="Pdv"
        )
        self.pdv.usuario = self.pdv_user
        self.pdv.save(update_fields=["usuario"])

    def _login_pdv(self):
        self.client.force_login(self.pdv_user)
        session = self.client.session
        session["contato_id"] = self.contato.id
        session.save()

    def test_card_no_portal_equipe(self):
        self.client.force_login(self.spec)
        r = self.client.get(reverse("portal_inicio"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Projeto Vertical")
        self.assertContains(r, reverse("vertical_portal"))

    def test_card_no_portal_pdv(self):
        self._login_pdv()
        r = self.client.get(reverse("portal_parceiro"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Projeto Vertical")

    def test_pagina_equipe(self):
        self.client.force_login(self.spec)
        r = self.client.get(reverse("vertical_portal"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Projeto Vertical")
        self.assertContains(r, "Nova solicitação")
        self.assertContains(r, "CNPJ por cidade")
        self.assertContains(r, ">Acionamentos<")
        self.assertNotContains(r, "Meus acionamentos")
        self.assertContains(r, 'data-acionado-por="Spec"')
        self.assertContains(r, 'id="inp_acionado_por"')
        self.assertContains(r, 'id="inp_pdv"')
        self.assertContains(r, 'id="vtop_pdv"')
        self.assertNotContains(r, 'name="criado_por_id"')
        self.assertNotContains(r, "Configuração de resumo")

    def test_pagina_gestor_tem_config(self):
        self.client.force_login(self.gestor)
        r = self.client.get(reverse("vertical_portal"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Configuração de resumo")

    def test_pdv_sem_contato_redireciona(self):
        self.client.force_login(self.pdv_user)
        r = self.client.get(reverse("vertical_portal"))
        self.assertEqual(r.status_code, 302)
        self.assertIn("next=vertical", r["Location"])

    def test_pagina_pdv_acionado_pelo_contato(self):
        self._login_pdv()
        r = self.client.get(reverse("vertical_portal"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'data-acionado-por="Contato Vertical"')
        self.assertContains(r, 'value="Contato Vertical"')
        self.assertContains(r, "Meus acionamentos")
        self.assertNotContains(r, 'id="inp_pdv"')
        self.assertNotContains(r, 'name="criado_por_id"')

    def test_criar_e_dashboard(self):
        self.client.force_login(self.spec)
        r = self.client.post(
            reverse("vertical_api_solicitacoes"),
            {
                "nome_condominio": "Ed. Horizonte",
                "nome_sindico": "Maria",
                "contato": "31999998888",
                "cep": "30130100",
                "logradouro": "Rua A",
                "numero": "100",
                "bairro": "Centro",
                "cidade": "Belo Horizonte",
                "uf": "MG",
                "infraestrutura": "AEREA",
                "dados_blocos_json": '[{"nome":"A","andares":10,"aptos":4,"total":40}]',
                "arquivo_carta": _arquivo("carta.pdf"),
                "arquivo_fachada": _arquivo("fachada.jpg"),
            },
        )
        self.assertEqual(r.status_code, 201, r.content)
        body = r.json()
        self.assertTrue(body["ok"])
        item = SolicitacaoVertical.objects.get()
        self.assertEqual(item.nome_condominio, "Ed. Horizonte")
        self.assertEqual(item.total_hps, 40)
        self.assertEqual(item.pre_venda_minima, 4)
        self.assertEqual(item.blocos.count(), 1)
        self.assertIsNone(item.contato_id)
        self.assertEqual(item.criado_por_id, self.spec.id)
        self.assertIn("Projeto Vertical", body["data"]["resumo"])
        lista = self.client.get(reverse("vertical_api_solicitacoes")).json()
        self.assertEqual(lista["data"][0]["criado_por_nome"], "Spec")

        dash = self.client.get(reverse("vertical_api_dashboard")).json()
        self.assertEqual(dash["data"]["total_acionamentos"], 1)
        self.assertEqual(dash["data"]["total_hps"], 40)
        self.assertEqual(dash["data"]["total_prevenda"], 4)
        self.assertEqual(dash["data"]["vendas_realizadas"], 0)

    def test_especialista_nao_ve_de_outro(self):
        outro = get_user_model().objects.create_user("vert-spec2", password="senha-ok-1234")
        PerfilStaff.objects.create(user=outro, papel=PerfilStaff.Papel.ESPECIALISTA)
        SolicitacaoVertical.objects.create(
            nome_condominio="Outro Cond",
            nome_sindico="Joao",
            contato_sindico="31988887777",
            cep="30000000",
            numero="1",
            criado_por=outro,
        )
        self.client.force_login(self.spec)
        lista = self.client.get(reverse("vertical_api_solicitacoes")).json()
        self.assertEqual(lista["data"], [])
        dash = self.client.get(reverse("vertical_api_dashboard")).json()
        self.assertEqual(dash["data"]["total_acionamentos"], 0)

    def test_gestor_ve_todos_e_edita_status(self):
        item = SolicitacaoVertical.objects.create(
            nome_condominio="Cond Spec",
            nome_sindico="Ana",
            contato_sindico="31977776666",
            cep="30140071",
            numero="50",
            criado_por=self.spec,
        )
        self.client.force_login(self.gestor)
        lista = self.client.get(reverse("vertical_api_solicitacoes")).json()
        self.assertEqual(len(lista["data"]), 1)
        self.assertTrue(lista["data"][0]["can_edit"])
        r = self.client.patch(
            reverse("vertical_api_solicitacao", args=[item.id]),
            data='{"status":"EM_PROJETO","observacao":"ok"}',
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 200, r.content)
        item.refresh_from_db()
        self.assertEqual(item.status, SolicitacaoVertical.Status.EM_PROJETO)
        self.assertEqual(item.observacao, "ok")

    def test_gestor_vincula_pdv_na_edicao(self):
        item = SolicitacaoVertical.objects.create(
            nome_condominio="Cond sem PDV",
            nome_sindico="Ana",
            contato_sindico="31977776666",
            cep="30140071",
            numero="50",
            criado_por=self.gestor,
        )
        self.client.force_login(self.gestor)
        lista = self.client.get(reverse("vertical_api_pdvs"))
        self.assertEqual(lista.status_code, 200)
        ids = [p["id"] for p in lista.json()["data"]]
        self.assertIn(self.pdv.id, ids)
        self.assertEqual(lista.json()["data"][0]["codigo_pdv"], "VERT1")

        r = self.client.patch(
            reverse("vertical_api_solicitacao", args=[item.id]),
            data='{"parceiro_id": %d}' % self.pdv.id,
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 200, r.content)
        item.refresh_from_db()
        self.assertEqual(item.parceiro_id, self.pdv.id)
        detalhe = r.json()["data"]["item"]
        self.assertEqual(detalhe["parceiro_codigo"], "VERT1")
        self.assertEqual(detalhe["parceiro_nome"], "PDV Vertical")

    def test_especialista_so_vincula_pdv_da_carteira(self):
        self.pdv.especialista = self.spec
        self.pdv.save(update_fields=["especialista"])
        outro = Parceiro.objects.create(codigo_pdv="VERT2", nome="PDV Alheio")
        item = SolicitacaoVertical.objects.create(
            nome_condominio="Meu Cond",
            nome_sindico="Ana",
            contato_sindico="31977776666",
            cep="30140071",
            numero="50",
            criado_por=self.spec,
        )
        self.client.force_login(self.spec)
        visiveis = [p["codigo_pdv"] for p in self.client.get(reverse("vertical_api_pdvs")).json()["data"]]
        self.assertEqual(visiveis, ["VERT1"])
        negado = self.client.patch(
            reverse("vertical_api_solicitacao", args=[item.id]),
            data='{"parceiro_id": %d}' % outro.id,
            content_type="application/json",
        )
        self.assertEqual(negado.status_code, 422)
        ok = self.client.patch(
            reverse("vertical_api_solicitacao", args=[item.id]),
            data='{"parceiro_id": %d}' % self.pdv.id,
            content_type="application/json",
        )
        self.assertEqual(ok.status_code, 200, ok.content)
        item.refresh_from_db()
        self.assertEqual(item.parceiro_id, self.pdv.id)

    def test_pdv_nao_lista_nem_troca_pdv(self):
        self._login_pdv()
        self.assertEqual(self.client.get(reverse("vertical_api_pdvs")).status_code, 403)

    def test_especialista_nao_altera_status_nem_exclui(self):
        item = SolicitacaoVertical.objects.create(
            nome_condominio="Meu Cond",
            nome_sindico="Ana",
            contato_sindico="31977776666",
            cep="30140071",
            numero="50",
            criado_por=self.spec,
        )
        self.client.force_login(self.spec)
        r = self.client.patch(
            reverse("vertical_api_solicitacao", args=[item.id]),
            data='{"status":"CONCLUIDA"}',
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 403)
        r = self.client.delete(reverse("vertical_api_solicitacao", args=[item.id]))
        self.assertEqual(r.status_code, 403)
        self.assertTrue(SolicitacaoVertical.objects.filter(pk=item.id).exists())

    def test_config_so_gestao(self):
        self.client.force_login(self.spec)
        self.assertEqual(self.client.get(reverse("vertical_api_config")).status_code, 403)
        self.client.force_login(self.gestor)
        r = self.client.post(
            reverse("vertical_api_config"),
            {"destinatarios": "31999990000", "ativo": "1"},
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["data"]["destinatarios"], "31999990000")

    def test_criar_exige_anexos(self):
        self.client.force_login(self.spec)
        r = self.client.post(
            reverse("vertical_api_solicitacoes"),
            {
                "nome_condominio": "Sem arquivo",
                "nome_sindico": "Maria",
                "contato": "31999998888",
                "numero": "1",
            },
        )
        self.assertEqual(r.status_code, 422)

    def test_pdv_cria_grava_contato_logado(self):
        self._login_pdv()
        r = self.client.post(
            reverse("vertical_api_solicitacoes"),
            {
                "nome_condominio": "Ed. PDV",
                "nome_sindico": "Maria",
                "contato": "31999998888",
                "cep": "30130100",
                "logradouro": "Rua A",
                "numero": "100",
                "arquivo_carta": _arquivo("carta.pdf"),
                "arquivo_fachada": _arquivo("fachada.jpg"),
            },
        )
        self.assertEqual(r.status_code, 201, r.content)
        item = SolicitacaoVertical.objects.get()
        self.assertEqual(item.contato_id, self.contato.id)
        self.assertEqual(item.criado_por_id, self.pdv_user.id)
        self.assertEqual(item.parceiro_id, self.pdv.id)
        lista = self.client.get(reverse("vertical_api_solicitacoes")).json()
        self.assertEqual(lista["data"][0]["criado_por_nome"], "Contato Vertical")

    def test_pdv_cria_com_nome_sindico_longo_e_blocos(self):
        """Nome longo não pode derrubar o save (Ticket.solicitante_nome tem max 120)."""
        self._login_pdv()
        nome_longo = "Síndico " + ("X" * 200)
        r = self.client.post(
            reverse("vertical_api_solicitacoes"),
            {
                "nome_condominio": "Ed. FOCO Teste",
                "nome_sindico": nome_longo,
                "contato": "31988887777",
                "cep": "30130100",
                "logradouro": "Rua B",
                "numero": "50",
                "cidade": "Belo Horizonte",
                "uf": "MG",
                "dados_blocos_json": '[{"nome":"A","andares":5,"aptos":4,"total":20}]',
                "arquivo_carta": _arquivo("carta.pdf"),
                "arquivo_fachada": _arquivo("fachada.jpg"),
            },
        )
        self.assertEqual(r.status_code, 201, r.content)
        body = r.json()
        self.assertTrue(body["ok"])
        item = SolicitacaoVertical.objects.get()
        self.assertEqual(item.nome_condominio, "Ed. FOCO Teste")
        self.assertEqual(item.total_hps, 20)
        self.assertEqual(item.blocos.count(), 1)
        self.assertEqual(item.parceiro_id, self.pdv.id)

    def test_api_vertical_ajax_sem_login_retorna_401_json(self):
        """Fetch com X-Requested-With não pode receber HTML de login (falso sucesso)."""
        r = self.client.post(
            reverse("vertical_api_solicitacoes"),
            {"nome_condominio": "X"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r["Content-Type"].split(";")[0], "application/json")
        body = r.json()
        self.assertFalse(body["ok"])
        self.assertEqual(body["error"]["code"], "auth_required")

    def test_especialista_ve_pedido_do_parceiro(self):
        self.pdv.especialista = self.spec
        self.pdv.save(update_fields=["especialista"])
        outro = get_user_model().objects.create_user("vert-spec2", password="senha-ok-1234")
        PerfilStaff.objects.create(user=outro, papel=PerfilStaff.Papel.ESPECIALISTA)
        self._login_pdv()
        r = self.client.post(
            reverse("vertical_api_solicitacoes"),
            {
                "nome_condominio": "Ed. Carteira Ricardo",
                "nome_sindico": "Maria",
                "contato": "31999998888",
                "cep": "30130100",
                "logradouro": "Rua A",
                "numero": "100",
                "arquivo_carta": _arquivo("carta.pdf"),
                "arquivo_fachada": _arquivo("fachada.jpg"),
            },
        )
        self.assertEqual(r.status_code, 201, r.content)

        self.client.force_login(self.spec)
        lista = self.client.get(reverse("vertical_api_solicitacoes")).json()
        self.assertEqual(len(lista["data"]), 1)
        self.assertEqual(lista["data"][0]["nome"], "Ed. Carteira Ricardo")
        self.assertEqual(lista["data"][0]["parceiro_nome"], "PDV Vertical")
        dash = self.client.get(reverse("vertical_api_dashboard")).json()
        self.assertEqual(dash["data"]["total_acionamentos"], 1)

        self.client.force_login(outro)
        lista_outro = self.client.get(reverse("vertical_api_solicitacoes")).json()
        self.assertEqual(lista_outro["data"], [])
        dash_outro = self.client.get(reverse("vertical_api_dashboard")).json()
        self.assertEqual(dash_outro["data"]["total_acionamentos"], 0)

        self.client.force_login(self.gestor)
        lista_gestor = self.client.get(reverse("vertical_api_solicitacoes")).json()
        self.assertEqual(len(lista_gestor["data"]), 1)

    def test_especialista_ve_pedido_via_contato_sem_parceiro_fk(self):
        self.pdv.especialista = self.spec
        self.pdv.save(update_fields=["especialista"])
        SolicitacaoVertical.objects.create(
            nome_condominio="Cond sem FK parceiro",
            nome_sindico="Joao",
            contato_sindico="31988887777",
            cep="30000000",
            numero="1",
            criado_por=self.pdv_user,
            contato=self.contato,
            parceiro=None,
        )
        self.client.force_login(self.spec)
        lista = self.client.get(reverse("vertical_api_solicitacoes")).json()
        self.assertEqual(len(lista["data"]), 1)
        self.assertEqual(lista["data"][0]["nome"], "Cond sem FK parceiro")

    @patch("tickets.vertical_services.urllib.request.urlopen")
    def test_viacep(self, urlopen):
        class Fake:
            def read(self):
                return b'{"logradouro":"Rua da Bahia","bairro":"Centro","localidade":"Belo Horizonte","uf":"MG","cep":"30160-011"}'

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        urlopen.return_value = Fake()
        self.client.force_login(self.spec)
        r = self.client.get(reverse("vertical_api_viacep", args=["30160011"]))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["data"]["cidade"], "Belo Horizonte")
        self.assertEqual(r.json()["data"]["uf"], "MG")


class VerticalServicesTests(TestCase):
    def test_parse_blocos_e_prevenda(self):
        from tickets.vertical_services import parse_blocos

        blocos = parse_blocos('[{"nome":"Torre","andares":5,"aptos":2}]')
        self.assertEqual(blocos[0]["total"], 10)
        self.assertEqual(len(parse_blocos("")), 0)

    def test_nome_acionado_prefere_contato(self):
        from tickets.vertical_services import nome_acionado

        User = get_user_model()
        user = User.objects.create_user("vert-nome", password="senha-ok-1234", first_name="Usuario")
        pdv = Parceiro.objects.create(codigo_pdv="VERTN", nome="PDV Nome")
        contato = ContatoParceiro.objects.create(parceiro=pdv, nome="Contato da Sessao")
        item = SolicitacaoVertical.objects.create(
            nome_condominio="Cond",
            nome_sindico="Ana",
            contato_sindico="31977776666",
            cep="30140071",
            numero="50",
            criado_por=user,
            contato=contato,
        )
        self.assertEqual(nome_acionado(item), "Contato da Sessao")
        item.contato = None
        self.assertEqual(nome_acionado(item), "Usuario")


@override_settings(STORAGES=STORAGES_TESTE)
class VerticalSmartRiserTests(TestCase):
    def setUp(self):
        Comunicado.objects.filter(ativo=True).update(ativo=False)
        User = get_user_model()
        self.gestor = User.objects.create_user("vtop-gestor", password="senha-ok-1234", first_name="Gestor")
        PerfilStaff.objects.create(user=self.gestor, papel=PerfilStaff.Papel.GESTOR)
        self.gerencia = User.objects.create_user("vtop-ger", password="senha-ok-1234", first_name="Ger")
        PerfilStaff.objects.create(user=self.gerencia, papel=PerfilStaff.Papel.GERENCIA)
        self.spec = User.objects.create_user("vtop-spec", password="senha-ok-1234", first_name="Spec")
        PerfilStaff.objects.create(user=self.spec, papel=PerfilStaff.Papel.ESPECIALISTA)
        self.spec_outro = User.objects.create_user("vtop-spec2", password="senha-ok-1234", first_name="Outro")
        PerfilStaff.objects.create(user=self.spec_outro, papel=PerfilStaff.Papel.ESPECIALISTA)
        self.pdv = Parceiro.objects.create(codigo_pdv="1069102", nome="PDV SAP", especialista=self.spec)
        self.pdv_user = User.objects.create_user("1069102", password="senha-pdv-ok1", first_name="Pdv")
        self.pdv.usuario = self.pdv_user
        self.pdv.save(update_fields=["usuario"])
        self.contato = ContatoParceiro.objects.create(parceiro=self.pdv, nome="Jaqueline")
        self.item = SolicitacaoVertical.objects.create(
            nome_condominio="Jardim Monte Almo",
            nome_sindico="Lidiane",
            contato_sindico="(35) 98864-7235",
            cep="37704-021",
            logradouro="Rua Sidney Gandini",
            numero="234",
            bairro="Jardim Monte Almo",
            cidade="Poços de Caldas",
            uf="mg",
            criado_por=self.pdv_user,
            contato=self.contato,
            parceiro=self.pdv,
        )

    def _gravar(self, blocos):
        from tickets.vertical_services import gravar_blocos

        gravar_blocos(self.item, blocos)

    def _iniciar(self, corpo: str):
        return self.client.post(
            reverse("vertical_vtop_iniciar", args=[self.item.id]),
            data=corpo,
            content_type="application/json",
        )

    def test_botao_para_admin_gerencia_especialista(self):
        for user in (self.gestor, self.gerencia, self.spec):
            self.client.force_login(user)
            r = self.client.get(reverse("vertical_portal"))
            self.assertContains(r, "Preencher SmartRiser")

    def test_botao_oculto_para_pdv(self):
        self.client.force_login(self.pdv_user)
        session = self.client.session
        session["contato_id"] = self.contato.id
        session.save()
        r = self.client.get(reverse("vertical_portal"))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "Preencher SmartRiser")

    def test_api_nega_pdv(self):
        self.client.force_login(self.pdv_user)
        self.assertEqual(self._iniciar("{}").status_code, 403)
        r = self.client.get(reverse("vertical_vtop_status", args=[self.item.id]))
        self.assertEqual(r.status_code, 403)

    def test_especialista_fora_da_carteira_nao_acha(self):
        self.client.force_login(self.spec_outro)
        self.assertEqual(self._iniciar('{"bloco": "BLOCO 01"}').status_code, 404)

    def test_regravar_blocos_preserva_obra_vtop(self):
        self._gravar([{"nome": "BLOCO 01", "andares": 4, "aptos": 4, "total": 16}])
        self.item.blocos.update(vtop_obra_id="9416", vtop_etapa=2)
        self._gravar(
            [
                {"nome": "bloco 01", "andares": 5, "aptos": 4, "total": 20},
                {"nome": "BLOCO 02", "andares": 4, "aptos": 4, "total": 16},
            ]
        )
        b1 = self.item.blocos.get(nome_bloco="bloco 01")
        b2 = self.item.blocos.get(nome_bloco="BLOCO 02")
        self.assertEqual((b1.vtop_obra_id, b1.vtop_etapa), ("9416", 2))
        self.assertEqual(b2.vtop_obra_id, "")

    def test_payload_por_bloco_com_sap_do_pdv(self):
        from tickets.vertical_vtop_service import montar_payload_vertical, payload_para_bloco

        self._gravar([{"nome": "BLOCO 05", "andares": 4, "aptos": 4, "total": 16}])
        self.item.blocos.update(vtop_obra_id="777")
        base = montar_payload_vertical(SolicitacaoVertical.objects.get(pk=self.item.pk))
        self.assertEqual(base["codigo_sap"], "1069102")
        self.assertEqual(base["contato"], "35988647235")
        self.assertEqual(base["uf"], "MG")
        self.assertEqual(base["cdoi_id"], self.item.id)
        obra = payload_para_bloco(base, "BLOCO 5")
        self.assertEqual(obra["complemento"], "BLOCO 05")
        self.assertEqual(obra["total_hps"], 16)
        self.assertEqual(obra["pre_venda"], 3)
        self.assertEqual(obra["obra_id"], "777")

    def test_sap_cai_para_pdv_do_contato(self):
        from tickets.vertical_vtop_service import codigo_sap_do_acionamento

        self.item.parceiro = None
        self.assertEqual(codigo_sap_do_acionamento(self.item), "1069102")

    @patch("tickets.vertical_vtop_views.get_vtop_service")
    def test_iniciar_grava_pdv_e_usa_sap(self, get_svc):
        self._gravar([{"nome": "BLOCO 01", "andares": 2, "aptos": 4, "total": 8}])
        SolicitacaoVertical.objects.filter(pk=self.item.pk).update(
            parceiro=None, contato=None, criado_por=self.gestor
        )
        get_svc.return_value.iniciar.return_value = {"ok": True, "state": {"status": "starting", "extras": {}}}
        self.client.force_login(self.gestor)
        r = self._iniciar('{"bloco": "BLOCO 01", "parceiro_id": %d}' % self.pdv.id)
        self.assertEqual(r.status_code, 200, r.content)
        self.item.refresh_from_db()
        self.assertEqual(self.item.parceiro_id, self.pdv.id)
        payload = get_svc.return_value.iniciar.call_args.kwargs["payload"]
        self.assertEqual(payload["codigo_sap"], "1069102")

    def test_iniciar_sem_pdv_bloqueia(self):
        self._gravar([{"nome": "BLOCO 01", "andares": 2, "aptos": 4, "total": 8}])
        SolicitacaoVertical.objects.filter(pk=self.item.pk).update(parceiro=None, contato=None, criado_por=self.gestor)
        self.client.force_login(self.gestor)
        r = self._iniciar('{"bloco": "BLOCO 01"}')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["faltando"], ["codigo_sap"])

    def test_iniciar_bloco_inexistente(self):
        self.client.force_login(self.gestor)
        self.assertEqual(self._iniciar('{"bloco": "BLOCO 99"}').status_code, 400)

    @patch("tickets.vertical_vtop_views.get_vtop_service")
    def test_iniciar_repassa_payload_sem_expor_senha(self, get_svc):
        self._gravar([{"nome": "BLOCO 01", "andares": 2, "aptos": 4, "total": 8}])
        get_svc.return_value.iniciar.return_value = {
            "ok": True,
            "state": {"status": "starting", "extras": {"vtop_senha": "x"}},
        }
        self.client.force_login(self.spec)
        r = self._iniciar('{"bloco": "BLOCO 01", "vtop_usuario": "u", "vtop_senha": "s", "codigo_sap": "1"}')
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("vtop_senha", r.json()["state"]["extras"])
        kwargs = get_svc.return_value.iniciar.call_args.kwargs
        self.assertEqual(kwargs["cdoi_id"], self.item.id)
        self.assertEqual(kwargs["payload"]["complemento"], "BLOCO 01")
        self.assertEqual(kwargs["payload"]["codigo_sap"], "1069102")
        self.assertEqual(kwargs["payload"]["vtop_senha"], "s")

@override_settings(STORAGES=STORAGES_TESTE)
class VerticalEdicaoTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.spec = User.objects.create_user("edit-spec", password="senha-ok-1234", first_name="Spec")
        PerfilStaff.objects.create(user=self.spec, papel=PerfilStaff.Papel.ESPECIALISTA)
        self.item = SolicitacaoVertical.objects.create(
            nome_condominio="Antigo",
            nome_sindico="Ana",
            contato_sindico="31977776666",
            cep="30140071",
            numero="50",
            cidade="BH",
            uf="MG",
            criado_por=self.spec,
        )

    def test_patch_multipart_salva_todos_os_campos(self):
        from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart

        dados = {
            "nome_condominio": "Jardim Monte Almo",
            "nome_sindico": "Lidiane Elisa da Cruz",
            "contato": "35988647235",
            "cep": "37704-021",
            "cidade": "Poços de Caldas",
            "uf": "mg",
            "logradouro": "Rua Sidney Gandini",
            "numero": "234",
            "bairro": "Jardim Monte Almo",
            "latitude": "-21.78",
            "longitude": "-46.54",
            "infraestrutura": "AEREA",
            "possui_shaft": "on",
            "observacao_form": "Portaria 24h",
            "dados_blocos_json": '[{"nome":"Bloco Unico","andares":4,"aptos":8,"total":32}]',
            "arquivo_fachada": _arquivo("fachada.jpg", b"img"),
        }
        self.client.force_login(self.spec)
        r = self.client.generic(
            "PATCH",
            reverse("vertical_api_solicitacao", args=[self.item.id]),
            encode_multipart(BOUNDARY, dados),
            content_type=MULTIPART_CONTENT,
        )
        self.assertEqual(r.status_code, 200)
        item = SolicitacaoVertical.objects.get(pk=self.item.pk)
        self.assertEqual(item.nome_condominio, "Jardim Monte Almo")
        self.assertEqual(item.nome_sindico, "Lidiane Elisa da Cruz")
        self.assertEqual(item.contato_sindico, "35988647235")
        self.assertEqual((item.cidade, item.uf), ("Poços de Caldas", "MG"))
        self.assertEqual((item.logradouro, item.numero, item.bairro), ("Rua Sidney Gandini", "234", "Jardim Monte Almo"))
        self.assertEqual((item.latitude, item.longitude), ("-21.78", "-46.54"))
        self.assertEqual(item.infraestrutura_tipo, "AEREA")
        self.assertTrue(item.possui_shaft_dg)
        self.assertEqual(item.observacao, "Portaria 24h")
        self.assertIn("fachada", item.arquivo_fachada.name)
        self.assertEqual(item.total_hps, 32)
        self.assertEqual(list(item.blocos.values_list("nome_bloco", flat=True)), ["Bloco Unico"])

    def test_renomear_bloco_mantem_obra_smartriser(self):
        from tickets.vertical_services import gravar_blocos, parse_blocos

        gravar_blocos(self.item, [{"nome": "Bloco Unico", "andares": 4, "aptos": 8, "total": 32}])
        self.item.blocos.update(vtop_obra_id="9416")
        gravar_blocos(
            self.item,
            parse_blocos('[{"nome":"BLOCO A","andares":5,"aptos":6,"total":30,"vtop_obra_id":"9416"},'
                         '{"nome":"BLOCO B","andares":2,"aptos":2,"total":4,"vtop_obra_id":"123"}]'),
        )
        a = self.item.blocos.get(nome_bloco="BLOCO A")
        b = self.item.blocos.get(nome_bloco="BLOCO B")
        self.assertEqual((a.andares, a.unidades_por_andar, a.total_hps_bloco, a.vtop_obra_id), (5, 6, 30, "9416"))
        self.assertEqual(b.vtop_obra_id, "")
        self.item.refresh_from_db()
        self.assertEqual(self.item.total_hps, 34)