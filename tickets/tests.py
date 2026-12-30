from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.datastructures import MultiValueDict

from .acesso import eh_gestor, qs_equipe, qs_especialistas, tickets_visiveis
from .demanda_campos import (
    LABELS_POR_TIPO,
    LABELS_SIMPLES,
    TIPOS_KIT_OPERACAO,
    campos_contexto_resposta,
    contexto_demanda_para_resposta,
    montar_abas_tratamento,
    schema_para_js,
    schema_tipo,
)
from .forms import LoginForm, MultipleFileField, ParceiroForm, TicketCreateForm, TicketTreatForm
from .models import (
    Anexo,
    BkoAvaliacaoParceiro,
    BkoCompetencia,
    Mascara,
    Mensagem,
    Parceiro,
    PerfilStaff,
    Prioridade,
    ProblemaChamadoTI,
    ProblemaMobilidade,
    Recorrencia,
    StatusTicket,
    Ticket,
    TipoDemanda,
    VariacaoSemSlot,
    formatar_duracao,
)


STORAGES_TESTE = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
    },
}


class MultipleFileFieldTests(SimpleTestCase):
    def test_aceita_lista_de_arquivos(self):
        campo = MultipleFileField(required=False)
        arquivo = SimpleUploadedFile("evidencia.jpeg", b"fake-image", content_type="image/jpeg")
        limpo = campo.clean([arquivo])
        self.assertEqual(len(limpo), 1)
        self.assertEqual(limpo[0].name, "evidencia.jpeg")

    def test_lista_vazia_quando_opcional(self):
        campo = MultipleFileField(required=False)
        self.assertEqual(campo.clean([]), [])


class TicketCreateEvidenciasTests(SimpleTestCase):
    def test_abrir_chamado_ti_aceita_anexo_via_getlist(self):
        """request.FILES.getlist devolve lista; FileField padrão acusava encoding."""
        arquivo = SimpleUploadedFile("10843955.jpeg", b"conteudo", content_type="image/jpeg")
        files = MultiValueDict({"evidencias": [arquivo]})
        form = TicketCreateForm(
            data={
                "tipo": TipoDemanda.ABRIR_CHAMADO_TI,
                "pedido": "10843955",
                "documento_cliente": "37161261600",
                "solicitante_nome": "WALTER",
                "solicitante_contato": "11999999999",
                "tt_vendedor": "TT832209",
                "tt_backoffice": "TT832207",
                "observacoes": "AGENDAMENTO REALIZADO NAO ATRIBUI",
                "descricao": "PEDIDO NAO GEROU ATRIBUICAO",
            },
            files=files,
        )
        form.is_valid()
        self.assertNotIn("evidencias", form.errors)
        erros = " ".join(str(e) for e in form.errors.get("evidencias", []))
        self.assertNotIn("codificação", erros)
        self.assertEqual(len(form.cleaned_data.get("evidencias") or []), 1)


@override_settings(STORAGES=STORAGES_TESTE)
class DemandaComAnexoNotificacaoTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.spec = User.objects.create_user(
            "spec_anexo",
            "spec.anexo@x.com",
            "x",
            is_staff=True,
            first_name="Ana Anexo",
        )
        PerfilStaff.objects.create(
            user=self.spec,
            papel=PerfilStaff.Papel.ESPECIALISTA,
            whatsapp="5531999990000",
        )
        self.pdv = Parceiro.objects.create(
            codigo_pdv="ANX1", nome="PDV Anexo", especialista=self.spec
        )
        self.ticket = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.ACESSO_APP,
            documento_cliente="12345678901",
            descricao="Erro ao abrir o app",
        )

    def _anexo(self, nome="print.jpeg"):
        return Anexo.objects.create(
            ticket=self.ticket,
            arquivo=SimpleUploadedFile(nome, b"conteudo-img", content_type="image/jpeg"),
            nome_original=nome,
        )

    def test_resumo_traz_campos_preenchidos_pelo_parceiro(self):
        from tickets.services import resumo_demanda_parceiro

        self._anexo()
        texto = resumo_demanda_parceiro(self.ticket)
        self.assertIn("Demanda com anexo", texto)
        self.assertIn(self.ticket.protocolo, texto)
        self.assertIn("PDV Anexo", texto)
        self.assertIn("12345678901", texto)
        self.assertIn("Erro ao abrir o app", texto)
        self.assertIn("print.jpeg", texto)
        self.assertNotIn("Pedido / OS", texto)

    def test_sem_anexo_nao_envia(self):
        from tickets.services import notificar_demanda_com_anexo

        self.assertEqual(notificar_demanda_com_anexo(self.ticket), 0)

    def test_envia_resumo_e_arquivo_ao_especialista(self):
        from unittest.mock import patch

        from gestao.messaging.syncwa import SyncWAResult
        from tickets.services import notificar_demanda_com_anexo

        self._anexo("evidencia.png")
        fake = SyncWAResult(ok=True)
        with patch("gestao.messaging.syncwa.syncwa_configurado", return_value=True), \
             patch("gestao.messaging.syncwa.enviar_texto", return_value=fake) as mock_txt, \
             patch("gestao.messaging.syncwa.enviar_documento", return_value=fake) as mock_doc:
            n = notificar_demanda_com_anexo(self.ticket)
        self.assertGreaterEqual(n, 2)
        mock_txt.assert_called_once()
        jid, texto = mock_txt.call_args.args
        self.assertEqual(jid, "5531999990000")
        self.assertIn(self.ticket.protocolo, texto)
        self.assertIn("12345678901", texto)
        mock_doc.assert_called_once()
        self.assertEqual(mock_doc.call_args.args[0], "5531999990000")
        self.assertEqual(mock_doc.call_args.kwargs["file_name"], "evidencia.png")
        self.assertEqual(mock_doc.call_args.kwargs["conteudo"], b"conteudo-img")
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, StatusTicket.NOVO)
        self.assertTrue(
            self.ticket.mensagens.filter(interno=True, corpo__contains="anexo").exists()
        )

    def test_especialista_conectado_recebe_do_proprio_numero(self):
        from unittest.mock import patch

        from gestao.messaging.syncwa import SyncWAResult
        from gestao.models import InstanciaWhatsApp
        from tickets.services import notificar_demanda_com_anexo

        InstanciaWhatsApp.objects.create(user=self.spec, nome=f"nio_u{self.spec.pk}")
        self._anexo("evidencia.png")
        fake = SyncWAResult(ok=True)
        with patch("gestao.messaging.syncwa.syncwa_configurado", return_value=True), \
             patch(
                 "gestao.messaging.evolution_connection.EvolutionConnectionService.get_status",
                 return_value={"state": "open", "connected": True},
             ), \
             patch("gestao.messaging.syncwa.enviar_texto", return_value=fake) as mock_txt, \
             patch("gestao.messaging.syncwa.enviar_documento", return_value=fake) as mock_doc:
            notificar_demanda_com_anexo(self.ticket)
        self.assertEqual(mock_txt.call_args.args[0], "5531999990000")
        self.assertEqual(mock_txt.call_args.kwargs["instance"], f"nio_u{self.spec.pk}")
        self.assertEqual(mock_doc.call_args.kwargs["instance"], f"nio_u{self.spec.pk}")

    def test_especialista_desconectado_recebe_do_chip_central(self):
        from unittest.mock import patch

        from gestao.messaging.syncwa import SyncWAResult
        from gestao.models import InstanciaWhatsApp
        from tickets.services import notificar_demanda_com_anexo

        InstanciaWhatsApp.objects.create(user=self.spec, nome=f"nio_u{self.spec.pk}")
        self._anexo("evidencia.png")
        fake = SyncWAResult(ok=True)
        with patch("gestao.messaging.syncwa.syncwa_configurado", return_value=True), \
             patch(
                 "gestao.messaging.evolution_connection.EvolutionConnectionService.get_status",
                 return_value={"state": "close", "connected": False},
             ), \
             patch("gestao.messaging.syncwa.enviar_texto", return_value=fake) as mock_txt, \
             patch("gestao.messaging.syncwa.enviar_documento", return_value=fake) as mock_doc:
            notificar_demanda_com_anexo(self.ticket)
        self.assertIsNone(mock_txt.call_args.kwargs["instance"])
        self.assertIsNone(mock_doc.call_args.kwargs["instance"])

    def test_instalacao_fisica_aceita_evidencias(self):
        from tickets.demanda_campos import schema_tipo

        schema = schema_tipo(TipoDemanda.INSTALACAO_FISICA)
        self.assertIn("evidencias", schema["campos"])
        for campo in ("nome_cliente", "documento_cliente"):
            self.assertIn(campo, schema["campos"])
            self.assertIn(campo, schema["obrigatorios"])

    def test_especialista_nao_recebe_quando_ele_mesmo_abre(self):
        from unittest.mock import patch

        from tickets.services import notificar_demanda_com_anexo

        self._anexo()
        with patch("gestao.messaging.syncwa.syncwa_configurado", return_value=True), \
             patch("gestao.messaging.syncwa.enviar_texto") as mock_txt:
            n = notificar_demanda_com_anexo(self.ticket, ator=self.spec)
        self.assertEqual(n, 0)
        mock_txt.assert_not_called()

    def test_portal_com_evidencia_dispara_envio(self):
        from unittest.mock import patch

        from tickets.models import ContatoParceiro
        from tickets.seguranca import garantir_conta_parceiro

        contato = ContatoParceiro.objects.create(
            parceiro=self.pdv, nome="Empresário Loja", cargo="Empresário"
        )
        user_pdv, _, _ = garantir_conta_parceiro(self.pdv, senha="token-anx", must_change=False)
        self.client.force_login(user_pdv)
        session = self.client.session
        session["contato_id"] = contato.id
        session.save()
        with patch("tickets.services.notificar_demanda_com_anexo") as mock_n, \
             patch("tickets.services.notificar_mascaras_por_email", return_value=0), \
             patch("tickets.services.notificar_mascaras_por_whatsapp", return_value=0):
            r = self.client.post(
                reverse("abrir_demanda_form"),
                {
                    "tipo": TipoDemanda.ACESSO_APP,
                    "documento_cliente": "99988877766",
                    "descricao": "Tela travou",
                    "evidencias": SimpleUploadedFile(
                        "erro.jpeg", b"img", content_type="image/jpeg"
                    ),
                },
            )
        self.assertEqual(r.status_code, 302)
        mock_n.assert_called_once()
        ticket = mock_n.call_args.kwargs.get("ticket") or mock_n.call_args.args[0]
        self.assertTrue(ticket.anexos.exists())
        self.assertEqual(ticket.documento_cliente, "99988877766")


class PrioridadeEliteDemandaTests(TestCase):
    def setUp(self):
        self.pdv = Parceiro.objects.create(codigo_pdv="1069399", nome="CONNECTX")

    def _dados(self, **extra):
        data = {
            "parceiro": str(self.pdv.pk),
            "tipo": TipoDemanda.PRIORIDADE_ELITE,
            "pedido": "11250952",
            "nome_cliente": "Joao da Silva",
            "documento_cliente": "12345678901",
            "cep": "72885095",
            "numero_fachada": "16",
            "data_desejada": "2026-09-14",
            "turno": "integral",
            "solicitante_nome": "Maria Silva",
            "solicitante_contato": "61999999999",
            "descricao": (
                "cliente contratou mas só deseja a instalação se for na segunda feira"
            ),
        }
        data.update(extra)
        return data

    def test_schema_pede_data_agendada_e_contato(self):
        cfg = schema_tipo(TipoDemanda.PRIORIDADE_ELITE)
        self.assertIn("solicitante_nome", cfg["campos"])
        self.assertIn("solicitante_contato", cfg["campos"])
        self.assertIn("documento_cliente", cfg["obrigatorios"])
        self.assertIn("solicitante_nome", cfg["obrigatorios"])
        self.assertIn("solicitante_contato", cfg["obrigatorios"])
        labels = schema_para_js()[TipoDemanda.PRIORIDADE_ELITE]["labels"]
        self.assertEqual(labels["data_desejada"], "Data agendada no sistema")
        self.assertEqual(labels["solicitante_nome"], "Nome de contato da instalação")
        self.assertEqual(
            labels["solicitante_contato"], "Telefone de contato com o cliente"
        )
        self.assertEqual(
            LABELS_POR_TIPO[TipoDemanda.AGENDAR_REAGENDAR].get("data_desejada"),
            None,
        )

    def test_formulario_exige_nome_e_telefone(self):
        form = TicketCreateForm(
            data=self._dados(solicitante_nome="", solicitante_contato="")
        )
        self.assertFalse(form.is_valid())
        self.assertIn("solicitante_nome", form.errors)
        self.assertIn("solicitante_contato", form.errors)
        self.assertIn(
            "Nome de contato da instalação", str(form.errors["solicitante_nome"])
        )
        self.assertIn(
            "Telefone de contato com o cliente",
            str(form.errors["solicitante_contato"]),
        )

    def test_formulario_valido_com_contato(self):
        form = TicketCreateForm(data=self._dados())
        self.assertTrue(form.is_valid(), form.errors)

    def test_mascara_inclui_data_agendada_e_contato(self):
        from tickets.management.commands.seed_nio import MASCARAS
        from tickets.services import render_mascara

        template = next(
            m["template"]
            for m in MASCARAS
            if m["tipos"] == TipoDemanda.PRIORIDADE_ELITE
        )
        ticket = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.PRIORIDADE_ELITE,
            pedido="11250952",
            nome_cliente="Joao da Silva",
            documento_cliente="12345678901",
            endereco_completo=(
                "Quadra 26, 16, apartamento 203, Parque Nápolis A, "
                "Cidade Ocidental - GO, 72885-095"
            ),
            data_desejada="2026-09-14",
            turno="integral",
            solicitante_nome="Maria Silva",
            solicitante_contato="61999999999",
            descricao="cliente contratou mas só deseja a instalação se for na segunda feira",
        )
        texto = render_mascara(Mascara(template=template), ticket)
        self.assertIn("DATA AGENDADA NO SISTEMA", texto)
        self.assertIn("NOME DE CONTATO DA INSTALAÇÃO", texto)
        self.assertIn("TELEFONE DE CONTATO", texto)
        self.assertIn("MARIA SILVA", texto)
        self.assertIn("61999999999", texto)
        self.assertIn("11250952", texto)
        self.assertNotIn("CPF TITULAR", texto)
        self.assertNotIn("12345678901", texto)

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            },
        }
    )
    def test_pagina_nova_demanda_traz_labels_elite(self):
        User = get_user_model()
        user = User.objects.create_superuser("elite_admin", "e@x.com", "x")
        PerfilStaff.objects.create(user=user, papel=PerfilStaff.Papel.GESTOR)
        self.client.force_login(user)
        resp = self.client.get(reverse("ticket_criar"))
        self.assertEqual(resp.status_code, 200)
        corpo = resp.content.decode("utf-8")
        self.assertIn("Data agendada no sistema", corpo)
        self.assertIn("Nome de contato da instala", corpo)
        self.assertIn("Telefone de contato com o cliente", corpo)


class MatrizOperacaoDemandaTests(TestCase):
    def setUp(self):
        self.pdv = Parceiro.objects.create(codigo_pdv="1069400", nome="MATRIZ PDV")

    def _kit(self, tipo=TipoDemanda.PENDENCIA_INDEVIDA, **extra):
        data = {
            "parceiro": str(self.pdv.pk),
            "tipo": tipo,
            "pedido": "11260001",
            "sa": "SA-9001",
            "nome_cliente": "Cliente Teste",
            "solicitante_nome": "Ana Contato",
            "solicitante_contato": "61988887777",
            "cep": "72885095",
            "numero_fachada": "10",
            "cidade": "Brasília",
            "data_desejada": "2026-09-20",
            "tipo_pendencia": "Documentação",
            "recorrencia": Recorrencia.NAO,
            "descricao": "Pendência lançada sem lastro no pedido.",
        }
        data.update(extra)
        return data

    def test_agendar_passa_a_orientacoes_de_pendencias(self):
        self.assertEqual(
            TipoDemanda.AGENDAR_REAGENDAR.label, "Orientações de pendências"
        )
        cfg = schema_tipo(TipoDemanda.AGENDAR_REAGENDAR)
        self.assertEqual(
            cfg["obrigatorios"],
            ["pedido", "documento_cliente", "data_desejada", "turno"],
        )
        self.assertIn("observacoes", cfg["campos"])

    def test_abrir_chamado_ti_exige_contato_e_documento(self):
        cfg = schema_tipo(TipoDemanda.ABRIR_CHAMADO_TI)
        self.assertIn("solicitante_contato", cfg["obrigatorios"])
        self.assertIn("documento_cliente", cfg["obrigatorios"])
        self.assertIn("problema_ti", cfg["obrigatorios"])
        self.assertNotIn("pedido", cfg["obrigatorios"])
        form = TicketCreateForm(
            data={
                "parceiro": str(self.pdv.pk),
                "tipo": TipoDemanda.ABRIR_CHAMADO_TI,
                "tt_vendedor": "TT1",
                "tt_backoffice": "TT2",
                "observacoes": "Etapa 3",
                "descricao": "Erro no cadastro",
            },
            files=MultiValueDict(
                {
                    "evidencias": [
                        SimpleUploadedFile("e.jpeg", b"x", content_type="image/jpeg")
                    ]
                }
            ),
        )
        self.assertFalse(form.is_valid())
        self.assertIn("solicitante_contato", form.errors)
        self.assertIn("documento_cliente", form.errors)
        self.assertIn("problema_ti", form.errors)

    def test_mascara_ti_sem_login_duplicado(self):
        from tickets.management.commands.seed_nio import MASCARAS
        from tickets.services import render_mascara

        template = next(
            m["template"]
            for m in MASCARAS
            if m["tipos"] == TipoDemanda.ABRIR_CHAMADO_TI
        )
        self.assertNotIn("Login BO", template)
        self.assertNotIn("Login vendedor", template)
        self.assertIn("TT do vendedor", template)
        self.assertIn("TT do backoffice de cadastro", template)
        ticket = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.ABRIR_CHAMADO_TI,
            tt_vendedor="TT837725",
            tt_backoffice="TT838203",
            documento_cliente="14507396603",
            solicitante_contato="32999952706",
            observacoes="Erro no pagamento",
            descricao="Falha ao inputar venda",
        )
        texto = render_mascara(Mascara(template=template), ticket)
        self.assertNotIn("LOGIN BO", texto)
        self.assertNotIn("LOGIN VENDEDOR", texto)
        self.assertIn("TT837725", texto)
        self.assertIn("TT838203", texto)

    def test_mobilidade_5g_exige_endereco_entrega(self):
        cfg = schema_tipo(TipoDemanda.MOBILIDADE_5G_CHIP)
        self.assertIn("endereco_completo", cfg["campos"])
        self.assertIn("cep", cfg["obrigatorios"])
        self.assertIn("numero_fachada", cfg["obrigatorios"])
        self.assertIn("problema_mobilidade", cfg["obrigatorios"])
        self.assertIn("protocolo_atendimento", cfg["obrigatorios"])
        self.assertIn("orientado_config_rede", cfg["obrigatorios"])
        self.assertIn("orientado_config_apn", cfg["obrigatorios"])
        form = TicketCreateForm(
            data={
                "parceiro": str(self.pdv.pk),
                "tipo": TipoDemanda.MOBILIDADE_5G_CHIP,
                "tt_vendedor": "TT1",
                "tt_backoffice": "TT2",
                "documento_cliente": "12345678901",
                "solicitante_contato": "61988887777",
                "observacoes": "Chip não chegou",
                "descricao": "Solicitar reenvio do chip",
            },
            files=MultiValueDict(
                {
                    "evidencias": [
                        SimpleUploadedFile("e.jpeg", b"x", content_type="image/jpeg")
                    ]
                }
            ),
        )
        self.assertFalse(form.is_valid())
        self.assertIn("cep", form.errors)
        self.assertIn("numero_fachada", form.errors)
        self.assertIn("problema_mobilidade", form.errors)
        self.assertIn("protocolo_atendimento", form.errors)
        self.assertIn("orientado_config_rede", form.errors)
        self.assertIn("orientado_config_apn", form.errors)

    def test_mascara_mobilidade_inclui_endereco_chip(self):
        from tickets.management.commands.seed_nio import MASCARAS
        from tickets.services import render_mascara

        template = next(
            m["template"]
            for m in MASCARAS
            if m["tipos"] == TipoDemanda.MOBILIDADE_5G_CHIP
        )
        self.assertIn("Endereço de entrega do chip", template)
        self.assertNotIn("Login BO", template)
        self.assertTrue(template.startswith("*{{problema_mobilidade}}*"))
        problema, _ = ProblemaMobilidade.objects.get_or_create(
            nome="Solicitação de recebimento do Chip",
            defaults={"ativo": True, "ordem": 10},
        )
        ticket = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.MOBILIDADE_5G_CHIP,
            problema_mobilidade=problema,
            protocolo_atendimento="ATD-4455",
            orientado_config_rede=Recorrencia.SIM,
            orientado_config_apn=Recorrencia.NAO,
            tt_vendedor="TT1",
            tt_backoffice="TT2",
            endereco_completo="Rua A, 10, Centro, Juiz de Fora - MG, 36000-000",
            solicitante_contato="32999952706",
            observacoes="Etapa entrega",
            descricao="Chip não recebido",
        )
        texto = render_mascara(Mascara(template=template), ticket)
        self.assertIn("RUA A, 10", texto)
        self.assertTrue(texto.startswith("*SOLICITAÇÃO DE RECEBIMENTO DO CHIP*"))
        self.assertIn("ATD-4455", texto)
        self.assertIn("SIM", texto)
        self.assertIn("NÃO", texto)

    def test_schema_js_sem_slot_tem_variacao_e_labels(self):
        js = schema_para_js()[TipoDemanda.SEM_SLOT]
        self.assertEqual(
            js["visivel_se"]["data_alternativa"]["valor"],
            VariacaoSemSlot.AGENDADO_D1,
        )
        self.assertIn("data_desejada", js["labels_se"]["variacao_sem_slot"]["sem_agenda"])
        self.assertIn("data_alternativa", js["labels_se"]["variacao_sem_slot"]["agendado_d1"])

    def test_sem_slot_sem_agenda_nao_exige_data_d1(self):
        form = TicketCreateForm(
            data={
                "parceiro": str(self.pdv.pk),
                "tipo": TipoDemanda.SEM_SLOT,
                "variacao_sem_slot": VariacaoSemSlot.SEM_AGENDA,
                "pedido": "11260002",
                "data_desejada": "2026-09-21",
                "turno": "tarde",
                "solicitante_contato": "61977776666",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        self.assertIsNone(form.cleaned_data.get("data_alternativa"))

    def test_sem_slot_d1_exige_segunda_data(self):
        base = {
            "parceiro": str(self.pdv.pk),
            "tipo": TipoDemanda.SEM_SLOT,
            "variacao_sem_slot": VariacaoSemSlot.AGENDADO_D1,
            "pedido": "11260003",
            "data_desejada": "2026-09-21",
            "turno": "manha",
            "solicitante_contato": "61977776666",
        }
        vazio = TicketCreateForm(data=base)
        self.assertFalse(vazio.is_valid())
        self.assertIn("data_alternativa", vazio.errors)
        ok = TicketCreateForm(data={**base, "data_alternativa": "2026-09-22"})
        self.assertTrue(ok.is_valid(), ok.errors)

    def test_kit_operacao_compartilha_campos(self):
        for tipo in TIPOS_KIT_OPERACAO:
            cfg = schema_tipo(tipo)
            for campo in (
                "pedido",
                "sa",
                "nome_cliente",
                "solicitante_contato",
                "tipo_pendencia",
                "recorrencia",
                "descricao",
            ):
                self.assertIn(campo, cfg["campos"], tipo)
                self.assertIn(campo, cfg["obrigatorios"], tipo)
            self.assertNotIn("evidencias", cfg["obrigatorios"], tipo)

    def test_pendencia_indevida_valida(self):
        form = TicketCreateForm(data=self._kit())
        self.assertTrue(form.is_valid(), form.errors)

    def test_pendencia_indevida_exige_sa(self):
        form = TicketCreateForm(data=self._kit(sa=""))
        self.assertFalse(form.is_valid())
        self.assertIn("sa", form.errors)

    def test_cancelamento_reemissao_exige_cpf(self):
        cfg = schema_tipo(TipoDemanda.CANCELAMENTO_REEMISSAO)
        self.assertIn("documento_cliente", cfg["campos"])
        self.assertIn("documento_cliente", cfg["obrigatorios"])
        labels = {**LABELS_SIMPLES, **LABELS_POR_TIPO.get(TipoDemanda.CANCELAMENTO_REEMISSAO, {})}
        self.assertEqual(labels.get("documento_cliente"), "CPF do cliente")
        sem_cpf = TicketCreateForm(
            data=self._kit(tipo=TipoDemanda.CANCELAMENTO_REEMISSAO)
        )
        self.assertFalse(sem_cpf.is_valid())
        self.assertIn("documento_cliente", sem_cpf.errors)
        ok = TicketCreateForm(
            data=self._kit(
                tipo=TipoDemanda.CANCELAMENTO_REEMISSAO,
                documento_cliente="12345678901",
            )
        )
        self.assertTrue(ok.is_valid(), ok.errors)

    def test_vazamento_exige_evidencia_e_data(self):
        form = TicketCreateForm(
            data={
                "parceiro": str(self.pdv.pk),
                "tipo": TipoDemanda.VAZAMENTO_DADOS,
                "documento_cliente": "12345678901",
                "descricao": "Cliente relatou exposição de dados.",
            }
        )
        self.assertFalse(form.is_valid())
        self.assertIn("data_desejada", form.errors)
        self.assertIn("evidencias", form.errors)

    def test_remover_authenticator_pede_a_mesma_tt_do_reset(self):
        reset = schema_tipo(TipoDemanda.RESET_SENHA)
        cfg = schema_tipo(TipoDemanda.REMOVER_AUTHENTICATOR)
        self.assertEqual(cfg["campos"], reset["campos"])
        self.assertEqual(cfg["obrigatorios"], reset["obrigatorios"])
        self.assertEqual(cfg["titulo"], reset["titulo"])
        self.assertEqual(
            campos_contexto_resposta(TipoDemanda.REMOVER_AUTHENTICATOR),
            campos_contexto_resposta(TipoDemanda.RESET_SENHA),
        )
        self.assertEqual(
            TipoDemanda.REMOVER_AUTHENTICATOR.label,
            "Remover Dispositivo do Authenticator",
        )
        sem_tt = TicketCreateForm(
            data={
                "parceiro": str(self.pdv.pk),
                "tipo": TipoDemanda.REMOVER_AUTHENTICATOR,
            }
        )
        self.assertFalse(sem_tt.is_valid())
        self.assertIn("tt", sem_tt.errors)
        ok = TicketCreateForm(
            data={
                "parceiro": str(self.pdv.pk),
                "tipo": TipoDemanda.REMOVER_AUTHENTICATOR,
                "tt": "TT4455",
            }
        )
        self.assertTrue(ok.is_valid(), ok.errors)
        js = schema_para_js()[TipoDemanda.REMOVER_AUTHENTICATOR]
        self.assertEqual(js["campos"], ["tt"])
        self.assertEqual(js["obrigatorios"], ["tt"])

    def test_gestao_acessos_valida(self):
        form = TicketCreateForm(
            data={
                "parceiro": str(self.pdv.pk),
                "tipo": TipoDemanda.GESTAO_ACESSOS,
                "tt": "TT9001",
                "cargo_acesso": "Vendedor",
                "solicitante_nome": "João Silva",
                "documento_cliente": "12345678901",
                "rg": "1234567",
                "email_solicitante": "joao@pdv.com",
                "descricao": "Liberar perfil de vendas.",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)

    def test_mascara_kit_inclui_sa_e_recorrencia(self):
        from tickets.management.commands.seed_nio import MASCARAS
        from tickets.services import render_mascara

        kit = next(m for m in MASCARAS if m["nome"].startswith("Kit operação"))
        self.assertIn(TipoDemanda.PENDENCIA_TECNICA, kit["tipos"])
        ticket = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.AGENDA_NAO_CUMPRIDA,
            pedido="11260001",
            sa="SA-9001",
            nome_cliente="Cliente Teste",
            solicitante_nome="Ana Contato",
            solicitante_contato="61988887777",
            cidade="Brasília",
            data_desejada="2026-09-20",
            tipo_pendencia="Documentação",
            recorrencia=Recorrencia.SIM,
            descricao="Técnico não compareceu.",
        )
        texto = render_mascara(Mascara(template=kit["template"]), ticket)
        self.assertIn("SA-9001", texto)
        self.assertIn("AGENDA NÃO CUMPRIDA", texto)
        self.assertIn("SIM", texto)

    def test_pendencia_tecnica_segue_kit_operacao(self):
        from tickets.services import render_mascara

        self.assertIn(TipoDemanda.PENDENCIA_TECNICA, TIPOS_KIT_OPERACAO)
        cfg = schema_tipo(TipoDemanda.PENDENCIA_TECNICA)
        self.assertEqual(
            cfg["titulo"],
            "OS, SA, cliente, endereço, data e detalhe da pendência técnica",
        )
        form = TicketCreateForm(data=self._kit(tipo=TipoDemanda.PENDENCIA_TECNICA))
        self.assertTrue(form.is_valid(), form.errors)
        ticket = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.PENDENCIA_TECNICA,
            pedido="11260099",
            sa="SA-77",
            nome_cliente="Cliente Técnico",
            solicitante_nome="Contato",
            solicitante_contato="61988887777",
            cidade="Brasília",
            data_desejada="2026-09-20",
            tipo_pendencia="Rede externa",
            recorrencia=Recorrencia.NAO,
            descricao="Pendência técnica na instalação.",
        )
        from tickets.management.commands.seed_nio import MASCARAS

        template = next(
            m["template"] for m in MASCARAS if m["nome"].startswith("Kit operação")
        )
        texto = render_mascara(Mascara(template=template), ticket)
        self.assertIn("PENDÊNCIA TÉCNICA", texto)
        self.assertIn("SA-77", texto)

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            },
        }
    )
    def test_pagina_nova_demanda_traz_tipos_novos(self):
        User = get_user_model()
        user = User.objects.create_superuser("matriz_admin", "m@x.com", "x")
        PerfilStaff.objects.create(user=user, papel=PerfilStaff.Papel.GESTOR)
        self.client.force_login(user)
        resp = self.client.get(reverse("ticket_criar"))
        self.assertEqual(resp.status_code, 200)
        corpo = resp.content.decode("utf-8")
        self.assertIn("Orientações de pendências", corpo)
        self.assertIn("Pendência indevida", corpo)
        self.assertIn("Pendência técnica", corpo)
        self.assertIn("Problema Mobilidade 5G", corpo)
        self.assertIn("Vazamento de dados", corpo)
        self.assertIn("Apoio gestão de acessos", corpo)
        self.assertIn("Remover Dispositivo do Authenticator", corpo)
        self.assertIn("Situação do pedido", corpo)
        self.assertIn("agendado_d1", corpo)


class FormatacaoDuracaoTests(SimpleTestCase):
    def test_formatos(self):
        self.assertEqual(formatar_duracao(None), "—")
        self.assertEqual(formatar_duracao(8), "8s")
        self.assertEqual(formatar_duracao(90), "1min 30s")
        self.assertEqual(formatar_duracao(3600), "1h 00min")


class DashboardAnalyticsApiTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.gestor = User.objects.create_superuser("dash_gestor", "dg@x.com", "x")
        self.spec = User.objects.create_user(
            "dash_ana", "da@x.com", "x", is_staff=True, first_name="Ana"
        )
        PerfilStaff.objects.create(user=self.gestor, papel=PerfilStaff.Papel.GESTOR)
        PerfilStaff.objects.create(user=self.spec, papel=PerfilStaff.Papel.ESPECIALISTA)
        self.pdv_ana = Parceiro.objects.create(
            codigo_pdv="D100", nome="PDV Ana Dash", especialista=self.spec
        )
        self.pdv_outro = Parceiro.objects.create(
            codigo_pdv="D200", nome="PDV Outro Dash"
        )
        self.t1 = Ticket.objects.create(
            parceiro=self.pdv_ana,
            tipo=TipoDemanda.RESET_SENHA,
            status=StatusTicket.NOVO,
            prioridade=Prioridade.ALTA,
            tempo_retorno_segundos=120,
        )
        self.t2 = Ticket.objects.create(
            parceiro=self.pdv_ana,
            tipo=TipoDemanda.STATUS_PEDIDO,
            status=StatusTicket.RESOLVIDO,
            prioridade=Prioridade.NORMAL,
            reincidente=True,
            tempo_retorno_segundos=60,
        )
        self.t3 = Ticket.objects.create(
            parceiro=self.pdv_outro,
            tipo=TipoDemanda.RESET_SENHA,
            status=StatusTicket.EM_ANALISE,
        )

    def test_dashboard_dados_json_basico(self):
        self.client.force_login(self.gestor)
        hoje = timezone.localdate()
        r = self.client.get(
            reverse("dashboard_dados"),
            {"de": hoje.replace(day=1).isoformat(), "ate": hoje.isoformat()},
        )
        self.assertEqual(r.status_code, 200)
        data = r.json()
        for chave in (
            "meta",
            "opcoes",
            "kpis",
            "por_status",
            "top_parceiros",
            "evolucao",
            "tipo_prioridade",
            "equipe",
        ):
            self.assertIn(chave, data)
        self.assertEqual(data["kpis"]["total"], 3)
        self.assertEqual(data["kpis"]["pendentes"], 2)
        self.assertEqual(data["kpis"]["taxa_reincidencia_pct"], 33.3)
        self.assertIn("sla_violado", data["kpis"])
        self.assertEqual(data["meta"]["escopo"], "global")
        self.assertEqual(data["meta"]["granularidade"], "dia")
        self.assertTrue(data["filas"])
        self.assertTrue(data["evolucao"])
        self.assertTrue(any(p["n"] > 0 for p in data["top_parceiros"]))
        self.assertTrue(data["tipo_prioridade"])
        self.assertTrue(data["equipe"])
        self.assertTrue(data["opcoes"]["parceiros"])
        self.assertTrue(data["opcoes"]["especialistas"])
        self.assertTrue(data["opcoes"]["status"])

    def test_dashboard_dados_filtra_status(self):
        self.client.force_login(self.gestor)
        hoje = timezone.localdate()
        r = self.client.get(
            reverse("dashboard_dados"),
            {
                "de": hoje.replace(day=1).isoformat(),
                "ate": hoje.isoformat(),
                "status": StatusTicket.NOVO,
                "escopo": "global",
            },
        )
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["kpis"]["total"], 1)
        self.assertEqual(data["meta"]["filtros"]["status"], StatusTicket.NOVO)

    def test_dashboard_dados_escopo_especialista(self):
        self.client.force_login(self.spec)
        hoje = timezone.localdate()
        r = self.client.get(
            reverse("dashboard_dados"),
            {"de": hoje.replace(day=1).isoformat(), "ate": hoje.isoformat()},
        )
        self.assertEqual(r.status_code, 200)
        data = r.json()
        # só tickets do PDV Ana (Meus Tickets)
        self.assertEqual(data["meta"]["escopo"], "meus")
        self.assertEqual(data["kpis"]["total"], 2)
        self.assertEqual(data["opcoes"]["especialistas"], [])
        ids_parceiro = {p["id"] for p in data["opcoes"]["parceiros"]}
        self.assertIn(self.pdv_ana.pk, ids_parceiro)
        self.assertNotIn(self.pdv_outro.pk, ids_parceiro)

    def test_dashboard_analise_fila_fragment(self):
        self.client.force_login(self.gestor)
        hoje = timezone.localdate()
        r = self.client.get(
            reverse("dashboard_analise"),
            {
                "de": hoje.replace(day=1).isoformat(),
                "ate": hoje.isoformat(),
                "fila": StatusTicket.NOVO,
                "escopo": "global",
            },
        )
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Top 5 gargalos")
        self.assertContains(r, "Tipificação")
        self.assertContains(r, "Envelhecimento")
        self.assertContains(r, "dash-analise-data")
        self.assertContains(r, "Fila: Novo")

    def test_dashboard_escopo_meus_gestor(self):
        self.client.force_login(self.gestor)
        hoje = timezone.localdate()
        r = self.client.get(
            reverse("dashboard_dados"),
            {
                "de": hoje.replace(day=1).isoformat(),
                "ate": hoje.isoformat(),
                "escopo": "meus",
            },
        )
        self.assertEqual(r.status_code, 200)
        # Gestor não é especialista de nenhum PDV do setUp
        self.assertEqual(r.json()["kpis"]["total"], 0)


class EspecialistaAcessoTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.gestor = User.objects.create_superuser("gestor", "g@x.com", "x")
        self.spec = User.objects.create_user("ana", "a@x.com", "x", is_staff=True, first_name="Ana")
        PerfilStaff.objects.create(user=self.spec, papel=PerfilStaff.Papel.ESPECIALISTA)
        PerfilStaff.objects.create(user=self.gestor, papel=PerfilStaff.Papel.GESTOR)
        self.pdv_ana = Parceiro.objects.create(
            codigo_pdv="100", nome="PDV Ana", especialista=self.spec
        )
        self.pdv_outro = Parceiro.objects.create(codigo_pdv="200", nome="PDV Outro")
        self.ticket_ana = Ticket.objects.create(
            parceiro=self.pdv_ana, tipo=TipoDemanda.RESET_SENHA, tt="TT1"
        )
        self.ticket_outro = Ticket.objects.create(
            parceiro=self.pdv_outro, tipo=TipoDemanda.STATUS_PEDIDO, pedido="99"
        )

    def test_lista_parceiros_sem_especialista_nao_quebra(self):
        from django.template import Context, Template

        html = Template(
            "{% if p.especialista %}"
            "{{ p.especialista.get_full_name|default:p.especialista.username }}"
            "{% else %}—{% endif %}"
        ).render(Context({"p": self.pdv_outro}))
        self.assertEqual(html, "—")
        html_ana = Template(
            "{% if p.especialista %}"
            "{{ p.especialista.get_full_name|default:p.especialista.username }}"
            "{% else %}—{% endif %}"
        ).render(Context({"p": self.pdv_ana}))
        self.assertIn("Ana", html_ana)

    def test_gestor_ve_todos(self):
        self.assertTrue(eh_gestor(self.gestor))
        self.assertEqual(tickets_visiveis(self.gestor).count(), 2)

    def test_especialista_ve_so_os_seus(self):
        self.assertFalse(eh_gestor(self.spec))
        qs = tickets_visiveis(self.spec)
        self.assertEqual(list(qs), [self.ticket_ana])

    def test_gestao_escopo_nao_altera_fila(self):
        from tickets.acesso import parceiros_gestao, parceiros_visiveis

        self.assertEqual(list(parceiros_visiveis(self.spec)), [self.pdv_ana])
        self.assertEqual(list(parceiros_gestao(self.spec, "meus")), [self.pdv_ana])
        self.assertEqual(list(parceiros_gestao(self.spec, "outros")), [])
        self.assertEqual(tickets_visiveis(self.spec).count(), 1)


    def test_especialista_consulta_ticket_de_outro_parceiro(self):
        self.client.force_login(self.spec)
        r = self.client.get(
            reverse("ticket_detalhe", args=[self.ticket_outro.protocolo])
        )
        self.assertEqual(r.status_code, 200)

    def test_criar_especialista_pelo_gestor(self):
        self.client.force_login(self.gestor)
        r = self.client.post(
            reverse("especialista_novo"),
            {
                "first_name": "Bruno",
                "username": "bruno",
                "email": "b@x.com",
                "password": "SenhaForte123",
                "is_active": "on",
            },
        )
        self.assertEqual(r.status_code, 302)
        User = get_user_model()
        u = User.objects.get(username="bruno")
        self.assertTrue(u.is_staff)
        self.assertEqual(u.perfil_staff.papel, PerfilStaff.Papel.ESPECIALISTA)
        self.assertEqual(u.perfil_staff.fte, Decimal("1.00"))

    def test_criar_especialista_com_gerencia(self):
        self.client.force_login(self.gestor)
        r = self.client.post(
            reverse("especialista_novo"),
            {
                "first_name": "Elisa",
                "username": "elisa",
                "email": "e@x.com",
                "password": "SenhaForte123",
                "is_active": "on",
                "gerencia": "MG INTERIOR",
            },
        )
        self.assertEqual(r.status_code, 302)
        User = get_user_model()
        u = User.objects.get(username="elisa")
        self.assertEqual(u.perfil_staff.gerencia, "MG INTERIOR")

    def test_form_especialista_mostra_whatsapp(self):
        from tickets.forms import EspecialistaForm

        form = EspecialistaForm()
        self.assertIn("whatsapp", form.fields)
        self.assertIn("DDI", form.fields["whatsapp"].help_text)
        self.assertIn("gerencia", form.fields)

    def test_criar_especialista_com_fte_meio_periodo(self):
        self.client.force_login(self.gestor)
        r = self.client.post(
            reverse("especialista_novo"),
            {
                "first_name": "Diego",
                "username": "diego",
                "email": "d@x.com",
                "password": "SenhaForte123",
                "is_active": "on",
                "fte": "0.50",
            },
        )
        self.assertEqual(r.status_code, 302)
        User = get_user_model()
        u = User.objects.get(username="diego")
        self.assertEqual(u.perfil_staff.fte, Decimal("0.50"))

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            },
        }
    )
    def test_dashboard_shell_v2(self):
        self.client.force_login(self.gestor)
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.context["mostrar_filtro_especialista"])
        self.assertContains(r, "dash-app")
        self.assertContains(r, "dash-v2")
        self.assertContains(r, reverse("dashboard_dados"))
        self.assertContains(r, reverse("dashboard_analise"))
        self.assertContains(r, "Total no período")
        self.assertContains(r, "SLA violado")
        self.assertContains(r, "Visão Global")
        self.assertContains(r, "Meus Tickets")
        self.assertContains(r, "analise-fila-container")
        self.assertContains(r, "Performance da equipe")
        self.assertContains(r, "dashboard.js")
        self.assertContains(r, "apexcharts")

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            },
        }
    )
    def test_dashboard_filtros_via_api(self):
        antigo = Ticket.objects.create(
            parceiro=self.pdv_ana, tipo=TipoDemanda.RESET_SENHA, tt="TT-OLD"
        )
        Ticket.objects.filter(pk=antigo.pk).update(
            criado_em=timezone.now() - timedelta(days=40)
        )
        self.client.force_login(self.gestor)
        hoje = timezone.localdate()
        mes = self.client.get(
            reverse("dashboard_dados"),
            {"de": hoje.replace(day=1).isoformat(), "ate": hoje.isoformat()},
        )
        self.assertEqual(mes.status_code, 200)
        self.assertEqual(mes.json()["kpis"]["total"], 2)

        amplo = self.client.get(
            reverse("dashboard_dados"),
            {
                "de": (hoje - timedelta(days=60)).isoformat(),
                "ate": hoje.isoformat(),
            },
        )
        self.assertEqual(amplo.json()["kpis"]["total"], 3)

        pdv = self.client.get(
            reverse("dashboard_dados"),
            {
                "de": (hoje - timedelta(days=60)).isoformat(),
                "ate": hoje.isoformat(),
                "parceiro": self.pdv_ana.pk,
            },
        )
        self.assertEqual(pdv.json()["kpis"]["total"], 2)

        spec = self.client.get(
            reverse("dashboard_dados"),
            {
                "de": (hoje - timedelta(days=60)).isoformat(),
                "ate": hoje.isoformat(),
                "especialista": self.spec.pk,
            },
        )
        self.assertEqual(spec.json()["kpis"]["total"], 2)

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            },
        }
    )
    def test_cabecalho_mostra_primeiro_nome_e_menu_sair(self):
        self.gestor.first_name = "Rogério Pereira"
        self.gestor.save(update_fields=["first_name"])
        self.client.force_login(self.gestor)
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "nav-account")
        self.assertContains(r, ">Rogério</a>")
        self.assertContains(r, "Meu perfil")
        self.assertContains(r, "Sair")

    def test_nao_permite_renomear_especialista_para_login_do_gestor(self):
        from .forms import EspecialistaForm

        form = EspecialistaForm(
            {
                "first_name": "Ana",
                "username": "gestor",
                "email": "a@x.com",
                "is_active": "on",
            },
            instance=self.spec,
        )
        self.assertFalse(form.is_valid())
        self.assertIn("username", form.errors)
        self.spec.refresh_from_db()
        self.assertEqual(self.spec.username, "ana")

    def test_dropdown_parceiro_mostra_equipe_deste_app(self):
        User = get_user_model()
        User.objects.create_user("DANIEL", "d@x.com", "x", is_staff=True)
        User.objects.create_user("VT35879", "v@x.com", "x", is_staff=True)
        nomes = set(qs_equipe().values_list("username", flat=True))
        self.assertEqual(nomes, {"ana", "gestor"})
        self.assertEqual(
            set(qs_especialistas().values_list("username", flat=True)),
            {"ana"},
        )
        form = ParceiroForm()
        self.assertEqual(
            set(form.fields["especialista"].queryset.values_list("username", flat=True)),
            {"ana", "gestor"},
        )

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            },
        }
    )
    def test_pagina_especialistas_mostra_gestor_e_especialista(self):
        self.client.force_login(self.gestor)
        r = self.client.get(reverse("especialistas"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "gestor")
        self.assertContains(r, "Ana")
        self.assertContains(r, "Admin")
        self.assertContains(r, "Editar")
        self.assertContains(r, "Excluir")
        self.assertContains(r, "wrap wrap-wide")
        self.assertContains(r, "data-tabela-busca")
        self.assertContains(r, "spec-card")
        self.assertNotContains(r, "DANIEL")

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            },
        }
    )
    def test_lista_parceiros_tem_meus_e_outros(self):
        self.client.force_login(self.gestor)
        r = self.client.get(reverse("parceiros"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Meus parceiros")
        self.assertContains(r, "Outros especialistas")
        self.assertContains(r, "Inativos")
        self.assertContains(r, "Empresários")
        self.assertContains(r, "data-tabela-busca")
        self.assertContains(r, "Buscar código")
        meus = self.client.get(reverse("parceiros"), {"escopo": "meus"})
        self.assertNotContains(meus, "PDV Ana")
        outros = self.client.get(reverse("parceiros"), {"escopo": "outros"})
        self.assertContains(outros, "PDV Ana")

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            },
        }
    )
    def test_lista_parceiros_aba_inativos(self):
        self.pdv_outro.ativo = False
        self.pdv_outro.save(update_fields=["ativo"])
        self.client.force_login(self.gestor)
        outros = self.client.get(reverse("parceiros"), {"escopo": "outros"})
        self.assertNotContains(outros, "PDV Outro")
        inativos = self.client.get(reverse("parceiros"), {"escopo": "inativos"})
        self.assertEqual(inativos.status_code, 200)
        self.assertContains(inativos, "PDV Outro")
        self.assertContains(inativos, "Reativar")
        self.assertNotContains(inativos, "PDV Ana")
        self.assertContains(inativos, 'href="?escopo=inativos"')

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            },
        }
    )
    def test_inativar_abre_aba_inativos(self):
        self.client.force_login(self.spec)
        r = self.client.post(reverse("parceiro_inativar", args=[self.pdv_ana.pk]))
        self.assertEqual(r.status_code, 302)
        self.assertIn("escopo=inativos", r["Location"])
        lista = self.client.get(reverse("parceiros"), {"escopo": "inativos"})
        self.assertContains(lista, "PDV Ana")
        self.assertContains(lista, "Reativar")
        meus = self.client.get(reverse("parceiros"), {"escopo": "meus"})
        self.assertNotContains(meus, "PDV Ana")

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            },
        }
    )
    def test_reativar_devolve_parceiro_a_lista(self):
        self.pdv_ana.ativo = False
        self.pdv_ana.save(update_fields=["ativo"])
        self.client.force_login(self.spec)
        r = self.client.post(reverse("parceiro_reativar", args=[self.pdv_ana.pk]))
        self.assertEqual(r.status_code, 302)
        self.assertIn("escopo=meus", r["Location"])
        self.pdv_ana.refresh_from_db()
        self.assertTrue(self.pdv_ana.ativo)
        meus = self.client.get(reverse("parceiros"), {"escopo": "meus"})
        self.assertContains(meus, "PDV Ana")
        inativos = self.client.get(reverse("parceiros"), {"escopo": "inativos"})
        self.assertNotContains(inativos, "PDV Ana")
        editar = self.client.get(reverse("parceiro_editar", args=[self.pdv_ana.pk]))
        self.assertContains(editar, "Inativar PDV")
        self.pdv_ana.ativo = False
        self.pdv_ana.save(update_fields=["ativo"])
        editar_inativo = self.client.get(reverse("parceiro_editar", args=[self.pdv_ana.pk]))
        self.assertContains(editar_inativo, "Reativar PDV")

    def test_staff_de_outro_sistema_nao_e_gestor_nem_loga(self):
        User = get_user_model()
        externo = User.objects.create_user("DANIEL", "d@x.com", "x", is_staff=True)
        self.assertFalse(eh_gestor(externo))
        form = LoginForm(
            data={"username": "DANIEL", "password": "x"},
        )
        self.assertFalse(form.is_valid())
        self.assertTrue(form.non_field_errors())

    def test_superuser_sem_perfil_nao_e_gestor(self):
        User = get_user_model()
        solto = User.objects.create_superuser("vt-admin", "vt@x.com", "x")
        self.assertFalse(eh_gestor(solto))

    def test_middleware_desloga_quem_nao_tem_perfil(self):
        User = get_user_model()
        externo = User.objects.create_user("VT35558", "v@x.com", "x", is_staff=True)
        self.client.force_login(externo)
        r = self.client.get(reverse("fila"))
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login/", r["Location"])

    def test_perfil_nao_renomeia_para_login_de_outra_conta(self):
        from .forms import StaffPerfilForm

        form = StaffPerfilForm(
            {
                "first_name": "Admin",
                "username": "gestor",
                "email": "a@x.com",
            },
            instance=self.spec,
        )
        self.assertFalse(form.is_valid())
        self.assertIn("username", form.errors)

    def test_promover_especialista_a_admin_ve_todos(self):
        self.client.force_login(self.gestor)
        r = self.client.post(
            reverse("especialista_editar", args=[self.spec.pk]),
            {
                "first_name": "Ana",
                "username": "ana",
                "email": "a@x.com",
                "is_active": "on",
                "eh_admin": "on",
            },
        )
        self.assertEqual(r.status_code, 302)
        self.spec.refresh_from_db()
        self.assertEqual(self.spec.perfil_staff.papel, PerfilStaff.Papel.GESTOR)
        self.assertTrue(eh_gestor(self.spec))
        self.assertEqual(tickets_visiveis(self.spec).count(), 2)

    def test_criar_especialista_como_admin(self):
        self.client.force_login(self.gestor)
        r = self.client.post(
            reverse("especialista_novo"),
            {
                "first_name": "Carla",
                "username": "carla",
                "email": "c@x.com",
                "password": "SenhaForte123",
                "is_active": "on",
                "eh_admin": "on",
            },
        )
        self.assertEqual(r.status_code, 302)
        User = get_user_model()
        u = User.objects.get(username="carla")
        self.assertEqual(u.perfil_staff.papel, PerfilStaff.Papel.GESTOR)
        self.assertTrue(eh_gestor(u))

    def test_nao_remove_ultimo_admin(self):
        from .forms import EspecialistaForm

        form = EspecialistaForm(
            {
                "first_name": "Gestor",
                "username": "gestor",
                "email": "g@x.com",
                "is_active": "on",
            },
            instance=self.gestor,
        )
        self.assertFalse(form.is_valid())
        self.assertIn("eh_admin", form.errors)
        self.gestor.refresh_from_db()
        self.assertEqual(self.gestor.perfil_staff.papel, PerfilStaff.Papel.GESTOR)

    def test_nao_edita_a_si_mesmo_nesta_tela(self):
        self.client.force_login(self.gestor)
        r = self.client.get(reverse("especialista_editar", args=[self.gestor.pk]))
        self.assertEqual(r.status_code, 302)
        self.assertIn("/perfil/", r["Location"])

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            },
        }
    )
    def test_editar_outro_admin(self):
        User = get_user_model()
        outro = User.objects.create_user(
            "bruno", "br@x.com", "x", is_staff=True, first_name="Bruno"
        )
        PerfilStaff.objects.create(user=outro, papel=PerfilStaff.Papel.GESTOR)
        self.client.force_login(self.gestor)
        r = self.client.get(reverse("especialista_editar", args=[outro.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Bruno")
        r = self.client.post(
            reverse("especialista_editar", args=[outro.pk]),
            {
                "first_name": "Bruno",
                "username": "bruno",
                "email": "br@x.com",
                "is_active": "on",
            },
        )
        self.assertEqual(r.status_code, 302)
        outro.refresh_from_db()
        outro.perfil_staff.refresh_from_db()
        self.assertEqual(outro.perfil_staff.papel, PerfilStaff.Papel.ESPECIALISTA)
        self.assertFalse(eh_gestor(outro))

    def test_excluir_especialista(self):
        User = get_user_model()
        self.client.force_login(self.gestor)
        r = self.client.post(reverse("especialista_excluir", args=[self.spec.pk]))
        self.assertEqual(r.status_code, 302)
        self.assertFalse(User.objects.filter(pk=self.spec.pk).exists())
        self.pdv_ana.refresh_from_db()
        self.assertIsNone(self.pdv_ana.especialista_id)

    def test_nao_exclui_a_si_mesmo(self):
        User = get_user_model()
        self.client.force_login(self.gestor)
        r = self.client.post(reverse("especialista_excluir", args=[self.gestor.pk]))
        self.assertEqual(r.status_code, 302)
        self.assertTrue(User.objects.filter(pk=self.gestor.pk).exists())

    def test_excluir_outro_admin_quando_ha_mais_de_um(self):
        User = get_user_model()
        outro = User.objects.create_user(
            "bruno", "br@x.com", "x", is_staff=True, first_name="Bruno"
        )
        PerfilStaff.objects.create(user=outro, papel=PerfilStaff.Papel.GESTOR)
        self.client.force_login(self.gestor)
        r = self.client.post(reverse("especialista_excluir", args=[outro.pk]))
        self.assertEqual(r.status_code, 302)
        self.assertFalse(User.objects.filter(pk=outro.pk).exists())
        self.assertTrue(User.objects.filter(pk=self.gestor.pk).exists())

    def test_especialista_nao_exclui(self):
        self.client.force_login(self.spec)
        r = self.client.post(reverse("especialista_excluir", args=[self.gestor.pk]))
        self.assertEqual(r.status_code, 404)


class TratamentoModalTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_superuser("gestor", "g@x.com", "x")
        PerfilStaff.objects.create(user=self.user, papel=PerfilStaff.Papel.GESTOR)
        self.pdv = Parceiro.objects.create(codigo_pdv="100", nome="PDV")
        self.ticket = Ticket.objects.create(
            parceiro=self.pdv, tipo=TipoDemanda.RESET_SENHA, tt="TT99"
        )

    def test_primeira_aba_e_campo_da_resposta(self):
        form = TicketTreatForm(instance=self.ticket)
        abas = montar_abas_tratamento(form)
        self.assertTrue(abas[0]["principal"])
        self.assertEqual(abas[0]["id"], "senha_resetada")
        self.assertFalse(any(aba["id"] == "status" for aba in abas))

    def test_clicar_responder_inicia_cronometro_e_salvar_registra(self):
        self.client.force_login(self.user)
        r = self.client.post(
            reverse("ticket_responder", args=[self.ticket.protocolo]),
            {"action": "abrir"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(r.status_code, 200)
        self.ticket.refresh_from_db()
        self.assertIsNotNone(self.ticket.resposta_iniciada_em)
        self.assertEqual(self.ticket.status, StatusTicket.NOVO)
        self.assertContains(r, "Selecione a situação")
        self.ticket.resposta_iniciada_em = timezone.now() - timedelta(seconds=12)
        self.ticket.save(update_fields=["resposta_iniciada_em"])

        r = self.client.post(
            reverse("ticket_responder", args=[self.ticket.protocolo]),
            {
                "action": "tratar",
                "tipo": TipoDemanda.RESET_SENHA,
                "status": StatusTicket.EM_ANALISE,
                "prioridade": self.ticket.prioridade,
                "senha_resetada": "Nio@123",
                "resultado_status": "SENHA RESETADA",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(r.status_code, 200)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, StatusTicket.EM_ANALISE)
        self.assertIsNotNone(self.ticket.tempo_retorno_segundos)
        self.assertGreaterEqual(self.ticket.tempo_retorno_segundos, 12)
        self.assertIn("Nio@123", self.ticket.resposta_publica)

    def test_salvar_resposta_preserva_filtro_da_fila(self):
        self.client.force_login(self.user)
        destino = reverse("fila") + "?situacao_osab=Em+Aprovisionamento&status=em_analise"
        r = self.client.post(
            reverse("ticket_responder", args=[self.ticket.protocolo]),
            {
                "action": "tratar",
                "tipo": TipoDemanda.RESET_SENHA,
                "status": StatusTicket.EM_ANALISE,
                "prioridade": self.ticket.prioridade,
                "senha_resetada": "Nio@123",
                "resultado_status": "SENHA RESETADA",
                "next": destino,
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["redirect"], destino)

    def test_abrir_modal_nao_muda_situacao_na_fila(self):
        self.client.force_login(self.user)
        r = self.client.post(
            reverse("ticket_responder", args=[self.ticket.protocolo]),
            {"action": "abrir"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(r.status_code, 200)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, StatusTicket.NOVO)

    def test_salvar_como_novo_e_rejeitado(self):
        self.client.force_login(self.user)
        r = self.client.post(
            reverse("ticket_responder", args=[self.ticket.protocolo]),
            {
                "action": "tratar",
                "tipo": TipoDemanda.RESET_SENHA,
                "status": StatusTicket.NOVO,
                "prioridade": self.ticket.prioridade,
                "senha_resetada": "Nio@123",
                "resultado_status": "SENHA RESETADA",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(r.status_code, 400)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, StatusTicket.NOVO)
        self.assertContains(r, "não pode permanecer como Novo", status_code=400)
        self.assertContains(r, "Situação na fila", status_code=400)

    def test_salvar_sem_situacao_retorna_json_claro_para_ajax(self):
        self.client.force_login(self.user)
        r = self.client.post(
            reverse("ticket_responder", args=[self.ticket.protocolo]),
            {
                "action": "tratar",
                "tipo": TipoDemanda.RESET_SENHA,
                "status": "",
                "prioridade": self.ticket.prioridade,
                "senha_resetada": "Nio@123",
                "resultado_status": "SENHA RESETADA",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(r.status_code, 400)
        data = r.json()
        self.assertFalse(data["ok"])
        self.assertIn("Situação", data["error"])
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, StatusTicket.NOVO)

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            },
        }
    )
    def test_modal_mostra_anexo_e_permite_copiar_mascara(self):
        from .models import Mascara

        Anexo.objects.create(
            ticket=self.ticket,
            arquivo=SimpleUploadedFile("print.jpeg", b"fake-image", content_type="image/jpeg"),
            nome_original="print.jpeg",
        )
        Mascara.objects.create(
            nome="Reset",
            destino="GC",
            tipos=TipoDemanda.RESET_SENHA,
            template="*TT:* {{tt}}",
            ativo=True,
        )
        self.client.force_login(self.user)
        r = self.client.post(
            reverse("ticket_responder", args=[self.ticket.protocolo]),
            {"action": "abrir"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "print.jpeg")
        self.assertContains(r, "modal-anexo-img")
        self.assertContains(r, 'data-tab="mascaras"')
        self.assertContains(r, "Copiar")
        self.assertContains(r, "*TT:* TT99")

    def test_modal_mostra_historico_de_respostas(self):
        Mensagem.objects.create(
            ticket=self.ticket,
            autor=self.user,
            autor_nome="gestor",
            corpo="Chamado 998877 aberto na TI",
            interno=False,
        )
        self.ticket.resposta_publica = "Chamado 998877 aberto na TI"
        self.ticket.resultado_status = "CHAMADO ABERTO"
        self.ticket.save(update_fields=["resposta_publica", "resultado_status"])
        self.client.force_login(self.user)
        r = self.client.post(
            reverse("ticket_responder", args=[self.ticket.protocolo]),
            {"action": "abrir"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'data-tab="historico"')
        self.assertContains(r, "Chamado 998877 aberto na TI")
        self.assertContains(r, "CHAMADO ABERTO")

    def test_salvar_sem_campo_obrigatorio_mostra_erro_no_modal(self):
        self.client.force_login(self.user)
        r = self.client.post(
            reverse("ticket_responder", args=[self.ticket.protocolo]),
            {
                "action": "tratar",
                "tipo": TipoDemanda.RESET_SENHA,
                "status": StatusTicket.EM_ANALISE,
                "prioridade": self.ticket.prioridade,
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(r.status_code, 400)
        self.assertContains(r, "Não foi possível salvar", status_code=400)
        self.assertContains(r, "Senha resetada", status_code=400)

    def test_modal_permite_alterar_tipo_da_demanda(self):
        self.client.force_login(self.user)
        r = self.client.post(
            reverse("ticket_responder", args=[self.ticket.protocolo]),
            {"action": "abrir"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertContains(r, "Aplicar tipo")
        self.assertContains(r, "id_tipo_tratamento")
        self.assertContains(r, "Situação na fila")
        self.assertNotContains(r, 'data-tab="status"')

        r = self.client.post(
            reverse("ticket_responder", args=[self.ticket.protocolo]),
            {
                "action": "atualizar_tipo",
                "tipo": TipoDemanda.ABRIR_CHAMADO_TI,
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(r.status_code, 200)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.tipo, TipoDemanda.ABRIR_CHAMADO_TI)
        self.assertContains(r, "Nº do chamado TI")
        self.assertContains(r, "Tipo alterado")
        self.assertContains(r, "CNPJ/CPF do cliente")

    def test_abrir_chamado_ti_mostra_cpf_no_contexto(self):
        self.ticket.tipo = TipoDemanda.ABRIR_CHAMADO_TI
        self.ticket.documento_cliente = "37161261600"
        self.ticket.tt_vendedor = "Tr832209"
        self.ticket.tt_backoffice = "Tr832215"
        self.ticket.pedido = "10958838"
        self.ticket.save()
        itens = contexto_demanda_para_resposta(self.ticket)
        nomes = [i["name"] for i in itens]
        self.assertIn("documento_cliente", nomes)
        cpf = next(i for i in itens if i["name"] == "documento_cliente")
        self.assertEqual(cpf["valor"], "37161261600")
        self.assertIn("CPF", cpf["label"])


class IsolamentoAuthTests(SimpleTestCase):
    def test_schema_padrao_valido(self):
        from tickets.isolamento_auth import nome_schema

        self.assertEqual(nome_schema(), "nio_gc_tickets")

    def test_isolamento_e_noop_fora_do_postgres(self):
        from django.db import connection

        from tickets.isolamento_auth import isolar_auth_schema

        resultado = isolar_auth_schema(connection)
        self.assertTrue(resultado["ok"])
        self.assertEqual(resultado.get("motivo"), "nao_postgres")


class FilaOsabTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.gestor = User.objects.create_superuser("gestor", "g@x.com", "x")
        PerfilStaff.objects.create(user=self.gestor, papel=PerfilStaff.Papel.GESTOR)
        self.pdv = Parceiro.objects.create(
            codigo_pdv="100", nome="PDV", especialista=self.gestor
        )
        self.ticket = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.STATUS_PEDIDO,
            pedido="10721324",
        )
        self.storages = {
            "STORAGES": {
                "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
                "staticfiles": {
                    "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
                },
            }
        }

    def test_fila_mostra_situacao_e_atualizacao_osab(self):
        from gestao.models import VendaOSAB

        dt_ref = timezone.now().replace(year=2026, month=8, day=21, hour=14, minute=30)
        VendaOSAB.objects.create(
            pedido="10721324",
            pdv_nome="PDV",
            situacao="Concluído",
            dt_ref=dt_ref,
        )
        self.client.force_login(self.gestor)
        with override_settings(**self.storages):
            r = self.client.get(reverse("fila"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Situação OSAB")
        self.assertNotContains(r, "Atualiz. OSAB")
        self.assertContains(r, "fila-action-group")
        self.assertContains(r, "Responder")
        self.assertContains(r, "Concluído")
        self.assertContains(r, "21/08/26")
        ticket = r.context["tickets"][0]
        self.assertEqual(ticket.osab_situacao, "Concluído")
        self.assertEqual(ticket.osab_atualizacao, dt_ref)

    def test_fila_sem_osab_fica_em_branco(self):
        self.client.force_login(self.gestor)
        with override_settings(**self.storages):
            r = self.client.get(reverse("fila"))
        self.assertEqual(r.status_code, 200)
        ticket = r.context["tickets"][0]
        self.assertEqual(ticket.osab_situacao, "")
        self.assertIsNone(ticket.osab_atualizacao)

    def test_filtro_situacao_osab(self):
        from gestao.models import VendaOSAB

        Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.RESET_SENHA,
            pedido="99999999",
        )
        VendaOSAB.objects.create(
            pedido="10721324",
            pdv_nome="PDV",
            situacao="Em Aprovisionamento",
        )
        self.client.force_login(self.gestor)
        with override_settings(**self.storages):
            r = self.client.get(reverse("fila"), {"situacao_osab": "Em Aprovisionamento"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.context["tickets"]), 1)
        self.assertEqual(r.context["tickets"][0].pedido, "10721324")
        self.assertContains(r, "Todas situações OSAB")
        with override_settings(**self.storages):
            r = self.client.get(reverse("fila"), {"situacao_osab": "__sem__"})
        self.assertEqual(len(r.context["tickets"]), 1)
        self.assertEqual(r.context["tickets"][0].pedido, "99999999")

    def test_fila_inclui_modal_evolucao_mensal(self):
        self.client.force_login(self.gestor)
        with override_settings(**self.storages):
            r = self.client.get(reverse("fila"))
        self.assertEqual(r.status_code, 200)
        # HTML inicial leve: botão + URL, sem montar o relatório pesado.
        self.assertTrue(r.context.get("pode_evolucao"))
        self.assertIsNone(r.context.get("evolucao"))
        self.assertContains(r, "Evolução")
        self.assertContains(r, reverse("fila_evolucao"))
        self.assertNotContains(r, 'id="modal-evolucao"')
        self.assertNotContains(r, "evolucao-v2")
        # ApexCharts só entra no DOM após clicar em Evolução (lazy).

        with override_settings(**self.storages):
            frag = self.client.get(reverse("fila_evolucao"))
        self.assertEqual(frag.status_code, 200)
        self.assertContains(frag, "modal-evolucao")
        self.assertContains(frag, "evolucao-v2")
        self.assertContains(frag, "Entendi, fechar")
        self.assertContains(frag, "Tipo de demanda")
        self.assertContains(frag, "Gráfico e análise")
        self.assertContains(frag, "evolucao-subtab")
        self.assertContains(frag, "Excel 6 meses")

    def test_evolucao_excel_download(self):
        import openpyxl
        from io import BytesIO

        self.client.force_login(self.gestor)
        with override_settings(**self.storages):
            r = self.client.get(reverse("evolucao_excel"))
        self.assertEqual(r.status_code, 200)
        self.assertIn(
            "spreadsheetml.sheet",
            r["Content-Type"],
        )
        self.assertIn("evolucao_dashboard_", r["Content-Disposition"])
        wb = openpyxl.load_workbook(BytesIO(r.content))
        self.assertIn("Dashboard", wb.sheetnames)
        self.assertIn("Base de Dados", wb.sheetnames)
        self.assertIn("tblBaseTickets", wb["Base de Dados"].tables)
        self.assertTrue(
            any(
                (c.value and "Dashboard Analítico" in str(c.value))
                for row in wb["Dashboard"].iter_rows(min_row=1, max_row=4)
                for c in row
            )
        )
        with override_settings(**self.storages):
            frag = self.client.get(reverse("fila_evolucao"))
        self.assertContains(frag, "Excel 6 meses")
        self.assertContains(frag, "Excel 12 meses")
        self.assertContains(frag, reverse("evolucao_excel"))
        with override_settings(**self.storages):
            r12 = self.client.get(reverse("evolucao_excel"), {"meses": "12"})
        self.assertEqual(r12.status_code, 200)
        self.assertIn("12m_", r12["Content-Disposition"])

    def test_evolucao_ignora_cancelados_duplicados(self):
        from tickets.evolucao import montar_relatorio_evolucao

        Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.RESET_SENHA,
            pedido="dup-1",
            status=StatusTicket.CANCELADO,
            resultado_status="DUPLICADO",
        )
        Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.RESET_SENHA,
            pedido="ok-1",
            status=StatusTicket.NOVO,
        )
        rel = montar_relatorio_evolucao(self.gestor)
        total = rel["visoes"]["geral"]["dados"]["kpis"]["total_periodo"]
        # self.ticket + ok-1 (duplicado fora)
        self.assertGreaterEqual(total, 2)
        self.assertEqual(
            rel["visoes"]["geral"]["dados"]["kpis"]["total_periodo"],
            Ticket.objects.exclude(
                status=StatusTicket.CANCELADO, resultado_status__iexact="DUPLICADO"
            ).count(),
        )
        detalhe = rel["visoes"]["geral"]["dados"]["tipos_detalhe"]
        self.assertTrue(detalhe)
        self.assertIn("insights", detalhe[0])
        self.assertIn("serie", detalhe[0])

    def test_fila_abre_em_a_tratar_e_separa_os_outros_status(self):
        self.ticket.status = StatusTicket.EM_ANALISE
        self.ticket.save(update_fields=["status"])
        novo = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.RESET_SENHA,
            pedido="111",
        )
        self.client.force_login(self.gestor)
        with override_settings(**self.storages):
            r = self.client.get(reverse("fila"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["aba_ativa"]["id"], StatusTicket.NOVO)
        self.assertEqual([t.protocolo for t in r.context["tickets"]], [novo.protocolo])
        self.assertContains(r, "A tratar")
        self.assertContains(r, "Nova demanda", count=1)
        self.assertNotContains(r, "Todos status")
        self.assertContains(r, "status=em_analise")
        self.assertContains(r, "has-items")
        with override_settings(**self.storages):
            em_analise = self.client.get(reverse("fila"), {"status": "em_analise"})
        self.assertEqual(
            [t.protocolo for t in em_analise.context["tickets"]],
            [self.ticket.protocolo],
        )
        self.assertContains(em_analise, "is-tratar")
        self.assertContains(em_analise, "has-items")

    def test_aba_todos_junta_os_status_da_fila(self):
        self.ticket.status = StatusTicket.RESOLVIDO
        self.ticket.save(update_fields=["status"])
        novo = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.RESET_SENHA,
            pedido="222",
        )
        self.client.force_login(self.gestor)
        with override_settings(**self.storages):
            todos = self.client.get(reverse("fila"), {"status": "todos"})
        self.assertEqual(todos.status_code, 200)
        self.assertEqual(todos.context["aba_ativa"]["id"], "todos")
        self.assertEqual(todos.context["aba_ativa"]["rotulo"], "Todos")
        self.assertEqual(todos.context["aba_ativa"]["n"], 2)
        self.assertEqual(
            {t.protocolo for t in todos.context["tickets"]},
            {self.ticket.protocolo, novo.protocolo},
        )
        self.assertContains(todos, "status=todos")

    def test_botao_responder_leva_filtros_no_next(self):
        self.client.force_login(self.gestor)
        with override_settings(**self.storages):
            r = self.client.get(
                reverse("fila"),
                {"tipo": TipoDemanda.STATUS_PEDIDO, "situacao_osab": "__sem__"},
            )
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "data-next=")
        self.assertContains(r, "tipo=status_pedido")
        self.assertContains(r, "situacao_osab=__sem__")

    def test_resolver_tickets_osab_concluido_atualiza_todos_status(self):
        from django.core.management import call_command

        from gestao.models import VendaOSAB
        from tickets.services import resolver_tickets_osab_concluido

        VendaOSAB.objects.create(
            pedido="10721324",
            pdv_nome="PDV",
            situacao="Concluído",
            dt_ref=timezone.now(),
        )
        VendaOSAB.objects.create(
            pedido="20000001",
            pdv_nome="PDV",
            situacao="concluido",
            dt_ref=timezone.now(),
        )
        VendaOSAB.objects.create(
            pedido="30000001",
            pdv_nome="PDV",
            situacao="Em Aprovisionamento",
            dt_ref=timezone.now(),
        )
        self.ticket.status = StatusTicket.EM_ANALISE
        self.ticket.save(update_fields=["status"])

        t_encaminhado = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.AGENDAR_REAGENDAR,
            pedido="10721324.0",
            status=StatusTicket.ENCAMINHADO,
        )
        t_fechado = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.STATUS_PEDIDO,
            pedido="20000001",
            status=StatusTicket.FECHADO,
        )
        t_cancelado = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.PENDENCIA_INDEVIDA,
            pedido=" 20000001 ",
            status=StatusTicket.CANCELADO,
        )
        t_aprov = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.SEM_SLOT,
            pedido="30000001",
            status=StatusTicket.EM_ANALISE,
        )

        atualizados = resolver_tickets_osab_concluido()
        self.assertEqual(atualizados, 4)

        for t in (self.ticket, t_encaminhado, t_fechado, t_cancelado):
            t.refresh_from_db()
            self.assertEqual(t.status, StatusTicket.RESOLVIDO)
            self.assertIsNotNone(t.resolvido_em)

        t_aprov.refresh_from_db()
        self.assertEqual(t_aprov.status, StatusTicket.EM_ANALISE)

        # Segunda execução é idempotente
        call_command("resolver_tickets_osab_concluido")
        self.assertEqual(resolver_tickets_osab_concluido(), 0)

    def test_fechar_tickets_osab_cancelado_atualiza_todos_status(self):
        from gestao.models import VendaOSAB
        from tickets.services import fechar_tickets_osab_cancelado

        VendaOSAB.objects.create(
            pedido="10721324",
            pdv_nome="PDV",
            situacao="Cancelado",
            dt_ref=timezone.now(),
        )
        VendaOSAB.objects.create(
            pedido="40000001",
            pdv_nome="PDV",
            situacao="CANCELADO",
            dt_ref=timezone.now(),
        )
        VendaOSAB.objects.create(
            pedido="50000001",
            pdv_nome="PDV",
            situacao="Em Cancelamento",
            dt_ref=timezone.now(),
        )
        self.ticket.status = StatusTicket.EM_ANALISE
        self.ticket.save(update_fields=["status"])

        t_cancelado = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.AGENDAR_REAGENDAR,
            pedido="40000001.0",
            status=StatusTicket.CANCELADO,
        )
        t_em_cancelamento = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.SEM_SLOT,
            pedido="50000001",
            status=StatusTicket.EM_ANALISE,
        )

        atualizados = fechar_tickets_osab_cancelado()
        self.assertEqual(atualizados, 2)

        for t in (self.ticket, t_cancelado):
            t.refresh_from_db()
            self.assertEqual(t.status, StatusTicket.FECHADO)
            self.assertIsNotNone(t.resolvido_em)

        t_em_cancelamento.refresh_from_db()
        self.assertEqual(t_em_cancelamento.status, StatusTicket.EM_ANALISE)
        self.assertEqual(fechar_tickets_osab_cancelado(), 0)

    def test_botao_sincronizar_osab_na_fila(self):
        from gestao.models import VendaOSAB

        VendaOSAB.objects.create(
            pedido="10721324",
            pdv_nome="PDV",
            situacao="Concluído",
            dt_ref=timezone.now(),
        )
        VendaOSAB.objects.create(
            pedido="90000001",
            pdv_nome="PDV",
            situacao="Cancelado",
            dt_ref=timezone.now(),
        )
        t_canc = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.SEM_SLOT,
            pedido="90000001",
            status=StatusTicket.EM_ANALISE,
        )
        self.client.force_login(self.gestor)
        with override_settings(**self.storages):
            r_fila = self.client.get(reverse("fila"))
            self.assertContains(r_fila, "Sincronizar OSAB")
            destino = reverse("fila") + "?status=todos"
            r = self.client.post(
                reverse("fila_sincronizar_osab"),
                {"next": destino},
            )
        self.assertRedirects(r, destino)
        self.ticket.refresh_from_db()
        t_canc.refresh_from_db()
        self.assertEqual(self.ticket.status, StatusTicket.RESOLVIDO)
        self.assertEqual(t_canc.status, StatusTicket.FECHADO)

    def test_tipos_demanda_em_ordem_alfabetica_na_fila_e_nova_demanda(self):
        from tickets.forms import (
            FilaFiltroForm,
            TicketCreateForm,
            TicketPublicCreateForm,
            TicketTreatForm,
        )
        from tickets.models import tipos_demanda_ordenados

        esperados = [rotulo for _, rotulo in tipos_demanda_ordenados()]
        self.assertEqual(esperados[0], "Abrir chamado com TI")
        self.assertEqual(esperados[-1], "Vazamento de dados")

        for form in (TicketCreateForm(), TicketPublicCreateForm(), FilaFiltroForm()):
            rotulos = [rotulo for valor, rotulo in form.fields["tipo"].choices if valor]
            self.assertEqual(rotulos, esperados)

        treat = TicketTreatForm(instance=self.ticket)
        self.assertEqual([r for _, r in treat.fields["tipo"].choices], esperados)






@override_settings(STORAGES=STORAGES_TESTE)
class FilaCoberturaTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_user(
            "admin_fila", "adm@x.com", "x", is_staff=True, first_name="Admin"
        )
        self.ana = User.objects.create_user(
            "ana_fila", "ana@x.com", "x", is_staff=True, first_name="Ana"
        )
        self.bruno = User.objects.create_user(
            "bruno_fila", "bruno@x.com", "x", is_staff=True, first_name="Bruno"
        )
        self.carla = User.objects.create_user(
            "carla_fila", "carla@x.com", "x", is_staff=True, first_name="Carla"
        )
        self.ger = User.objects.create_user(
            "ger_fila", "ger@x.com", "x", is_staff=True, first_name="Gerencia"
        )
        PerfilStaff.objects.create(user=self.admin, papel=PerfilStaff.Papel.GESTOR)
        PerfilStaff.objects.create(
            user=self.ana, papel=PerfilStaff.Papel.ESPECIALISTA, gerencia="MG INTERIOR"
        )
        PerfilStaff.objects.create(
            user=self.bruno, papel=PerfilStaff.Papel.ESPECIALISTA, gerencia="MG INTERIOR"
        )
        PerfilStaff.objects.create(
            user=self.carla, papel=PerfilStaff.Papel.ESPECIALISTA, gerencia="SP METRO"
        )
        PerfilStaff.objects.create(
            user=self.ger, papel=PerfilStaff.Papel.GERENCIA, gerencia="MG INTERIOR"
        )
        self.pdv_admin = Parceiro.objects.create(
            codigo_pdv="A1", nome="PDV Admin", especialista=self.admin
        )
        self.pdv_ana = Parceiro.objects.create(
            codigo_pdv="A2", nome="PDV Ana", especialista=self.ana
        )
        self.pdv_bruno = Parceiro.objects.create(
            codigo_pdv="A3", nome="PDV Bruno", especialista=self.bruno
        )
        self.pdv_carla = Parceiro.objects.create(
            codigo_pdv="A4", nome="PDV Carla", especialista=self.carla
        )
        self.ticket_admin = Ticket.objects.create(
            parceiro=self.pdv_admin, tipo=TipoDemanda.RESET_SENHA, tt="TTA"
        )
        self.ticket_ana = Ticket.objects.create(
            parceiro=self.pdv_ana, tipo=TipoDemanda.RESET_SENHA, tt="TTN"
        )
        self.ticket_bruno = Ticket.objects.create(
            parceiro=self.pdv_bruno, tipo=TipoDemanda.STATUS_PEDIDO, pedido="88"
        )
        self.ticket_carla = Ticket.objects.create(
            parceiro=self.pdv_carla, tipo=TipoDemanda.RESET_SENHA, tt="TTC"
        )

    def _protocolos(self, response):
        return [t.protocolo for t in response.context["tickets"]]

    def test_admin_fila_padrao_so_os_seus(self):
        self.client.force_login(self.admin)
        r = self.client.get(reverse("fila"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self._protocolos(r), [self.ticket_admin.protocolo])
        self.assertContains(r, "Meus parceiros")
        self.assertContains(r, "Ana")
        self.assertContains(r, "Bruno")
        self.assertContains(r, "Carla")

    def test_admin_escolhe_especialista_da_gerencia(self):
        self.client.force_login(self.admin)
        session = self.client.session
        session["gestao_gerencia"] = "MG INTERIOR"
        session.save()
        r = self.client.get(reverse("fila"), {"especialista": self.ana.pk})
        self.assertEqual(self._protocolos(r), [self.ticket_ana.protocolo])
        html = r.content.decode()
        self.assertIn(f'value="{self.ana.pk}"', html)
        self.assertIn(f'value="{self.bruno.pk}"', html)
        self.assertNotIn(f'value="{self.carla.pk}"', html)

    def test_especialista_ve_filtro_e_so_os_seus_por_padrao(self):
        self.client.force_login(self.ana)
        r = self.client.get(reverse("fila"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self._protocolos(r), [self.ticket_ana.protocolo])
        self.assertContains(r, "Meus parceiros")
        self.assertContains(r, "Bruno")
        self.assertNotContains(r, "Carla")
        parceiros = list(r.context["form"].fields["parceiro"].queryset.values_list("nome", flat=True))
        self.assertEqual(parceiros, ["PDV Ana"])

    def test_especialista_cobre_colega_da_mesma_gerencia(self):
        self.client.force_login(self.ana)
        r = self.client.get(reverse("fila"), {"especialista": self.bruno.pk})
        self.assertEqual(self._protocolos(r), [self.ticket_bruno.protocolo])
        parceiros = list(r.context["form"].fields["parceiro"].queryset.values_list("nome", flat=True))
        self.assertEqual(parceiros, ["PDV Bruno"])
        r2 = self.client.get(
            reverse("fila"),
            {"especialista": self.bruno.pk, "parceiro": self.pdv_ana.pk},
        )
        self.assertEqual(self._protocolos(r2), [self.ticket_bruno.protocolo])

    def test_especialista_nao_cobre_outra_gerencia_pelo_filtro(self):
        self.client.force_login(self.ana)
        r = self.client.get(reverse("fila"), {"especialista": self.carla.pk})
        self.assertEqual(self._protocolos(r), [self.ticket_ana.protocolo])

    def test_especialista_responde_na_ausencia_do_colega(self):
        self.client.force_login(self.ana)
        detalhe = self.client.get(
            reverse("ticket_detalhe", args=[self.ticket_bruno.protocolo])
        )
        self.assertEqual(detalhe.status_code, 200)
        abrir = self.client.post(
            reverse("ticket_responder", args=[self.ticket_bruno.protocolo]),
            {"action": "abrir"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(abrir.status_code, 200)
        self.assertContains(abrir, "Selecione a situação")

    def test_especialista_abre_ticket_de_outra_gerencia(self):
        self.client.force_login(self.ana)
        r = self.client.get(reverse("ticket_detalhe", args=[self.ticket_carla.protocolo]))
        self.assertEqual(r.status_code, 200)

    def test_todos_os_parceiros_fica_na_propria_gerencia(self):
        self.client.force_login(self.ana)
        r = self.client.get(reverse("fila"), {"especialista": "__todos__"})
        self.assertEqual(
            set(self._protocolos(r)),
            {self.ticket_ana.protocolo, self.ticket_bruno.protocolo},
        )
        self.assertContains(r, "Todos os parceiros")
        self.assertNotContains(r, self.ticket_carla.protocolo)

    def test_todas_as_gerencias_lista_todos_os_especialistas(self):
        self.client.force_login(self.ana)
        r = self.client.get(
            reverse("fila"),
            {"gerencia": "__todas__", "especialista": "__todos__"},
        )
        self.assertEqual(
            set(self._protocolos(r)),
            {
                self.ticket_admin.protocolo,
                self.ticket_ana.protocolo,
                self.ticket_bruno.protocolo,
                self.ticket_carla.protocolo,
            },
        )
        self.assertContains(r, "Todas as gerências")
        self.assertContains(r, f'value="{self.carla.pk}"')

    def test_gerencia_especifica_mostra_o_especialista_de_la(self):
        self.client.force_login(self.ana)
        r = self.client.get(
            reverse("fila"),
            {"gerencia": "SP METRO", "especialista": self.carla.pk},
        )
        self.assertEqual(self._protocolos(r), [self.ticket_carla.protocolo])

    def test_todas_as_gerencias_sem_trocar_carteira_continua_nos_meus(self):
        self.client.force_login(self.ana)
        r = self.client.get(reverse("fila"), {"gerencia": "__todas__"})
        self.assertEqual(self._protocolos(r), [self.ticket_ana.protocolo])
        self.assertContains(r, f'value="{self.carla.pk}"')

    def test_excel_padrao_so_os_meus(self):
        from io import BytesIO

        import openpyxl

        self.client.force_login(self.ana)
        r = self.client.get(reverse("fila"), {"export": "excel"})
        self.assertEqual(r.status_code, 200)
        wb = openpyxl.load_workbook(BytesIO(r.content))
        textos = [c for row in wb.active.iter_rows(values_only=True) for c in row]
        self.assertIn(self.ticket_ana.protocolo, textos)
        self.assertNotIn(self.ticket_carla.protocolo, textos)

    def test_excel_todos_traz_todas_as_gerencias(self):
        from io import BytesIO

        import openpyxl

        self.client.force_login(self.ana)
        r = self.client.get(reverse("fila"), {"export": "excel_todos"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("tickets_todos_", r["Content-Disposition"])
        wb = openpyxl.load_workbook(BytesIO(r.content))
        textos = [c for row in wb.active.iter_rows(values_only=True) for c in row]
        self.assertIn("Especialista", textos)
        self.assertIn("Gerência", textos)
        self.assertIn("ANOMES_CRIACAO", textos)
        self.assertIn("ANOMES_ATUALIZADO", textos)
        self.assertIn(self.ticket_ana.protocolo, textos)
        self.assertIn(self.ticket_bruno.protocolo, textos)
        self.assertIn(self.ticket_carla.protocolo, textos)
        self.assertIn("SP METRO", textos)

    def test_gerencia_fila_padrao_so_os_seus(self):
        self.client.force_login(self.ger)
        r = self.client.get(reverse("fila"))
        self.assertEqual(self._protocolos(r), [])
        r = self.client.get(reverse("fila"), {"especialista": self.ana.pk})
        self.assertEqual(self._protocolos(r), [self.ticket_ana.protocolo])


class SeedNioParceirosTests(TestCase):
    def test_primeira_carga_cria_parceiros_iniciais(self):
        from django.core.management import call_command

        from tickets.management.commands.seed_nio import PARCEIROS

        call_command("seed_nio")
        self.assertEqual(Parceiro.objects.count(), len(PARCEIROS))
        self.assertTrue(Parceiro.objects.filter(codigo_pdv="1068279", nome="APOLO").exists())

    def test_seed_nao_recria_parceiro_excluido(self):
        from django.core.management import call_command

        call_command("seed_nio")
        Parceiro.objects.filter(codigo_pdv="1068279").delete()
        call_command("seed_nio")
        self.assertFalse(Parceiro.objects.filter(codigo_pdv="1068279").exists())
        self.assertTrue(Parceiro.objects.filter(codigo_pdv="1068432").exists())

    def test_seed_nao_reativa_parceiro_inativo(self):
        from django.core.management import call_command

        call_command("seed_nio")
        p = Parceiro.objects.get(codigo_pdv="1068279")
        p.ativo = False
        p.save(update_fields=["ativo"])
        call_command("seed_nio")
        p.refresh_from_db()
        self.assertFalse(p.ativo)


class MascaraEmailTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.spec = User.objects.create_user(
            "specmail", "spec@x.com", "x", is_staff=True
        )
        PerfilStaff.objects.create(user=self.spec, papel=PerfilStaff.Papel.ESPECIALISTA)
        self.pdv = Parceiro.objects.create(
            codigo_pdv="m1",
            nome="PDV Mail",
            especialista=self.spec,
            email="pdv@x.com",
        )

    @override_settings(SMTP_HOST="smtp.test", SMTP_FROM="from@test.com")
    def test_envia_mascara_marcada(self):
        from unittest.mock import patch

        from tickets.models import Mascara
        from tickets.services import notificar_mascaras_por_email

        Mascara.objects.create(
            nome="Elite",
            destino="Grupo Elite",
            tipos=TipoDemanda.PRIORIDADE_ELITE,
            template="Pedido {{pedido}}",
            enviar_email=True,
            ativo=True,
        )
        ticket = Ticket.objects.create(
            parceiro=self.pdv, tipo=TipoDemanda.PRIORIDADE_ELITE, pedido="123"
        )
        with patch(
            "gestao.messaging.email_smtp.enviar_email_com_anexos",
            return_value=(True, ""),
        ) as send:
            n = notificar_mascaras_por_email(ticket)
        self.assertEqual(n, 1)
        destinos = send.call_args.args[0]
        self.assertIn("spec@x.com", destinos)
        self.assertIn("pdv@x.com", destinos)
        self.assertIn("123", send.call_args.kwargs["corpo_texto"])

    @override_settings(SMTP_HOST="smtp.test", SMTP_FROM="from@test.com")
    def test_ignora_mascara_de_outro_tipo(self):
        from unittest.mock import patch

        from tickets.models import Mascara
        from tickets.services import notificar_mascaras_por_email

        Mascara.objects.create(
            nome="Reset",
            destino="GC",
            tipos=TipoDemanda.RESET_SENHA,
            template="TT {{tt}}",
            enviar_email=True,
            ativo=True,
        )
        ticket = Ticket.objects.create(
            parceiro=self.pdv, tipo=TipoDemanda.PRIORIDADE_ELITE, pedido="9"
        )
        with patch(
            "gestao.messaging.email_smtp.enviar_email_com_anexos",
            return_value=(True, ""),
        ) as send:
            n = notificar_mascaras_por_email(ticket)
        self.assertEqual(n, 0)
        send.assert_not_called()


@override_settings(STORAGES=STORAGES_TESTE)
class MascaraWhatsAppTests(TestCase):
    def setUp(self):
        from unittest.mock import patch
        from tickets.models import Mascara
        User = get_user_model()
        self.spec = User.objects.create_user(
            "specricardo", "ricardo@test.com", "x", is_staff=True, first_name="Ricardo Santos"
        )
        self.perfil_spec = PerfilStaff.objects.create(
            user=self.spec, papel=PerfilStaff.Papel.ESPECIALISTA, whatsapp="5521999575120"
        )
        self.admin_user = User.objects.create_superuser("admin", "admin@test.com", "x")
        PerfilStaff.objects.create(user=self.admin_user, papel=PerfilStaff.Papel.GESTOR)
        self.pdv_spec = Parceiro.objects.create(
            codigo_pdv="pdv_spec",
            nome="PDV Ricardo",
            especialista=self.spec,
        )
        self.pdv_admin = Parceiro.objects.create(
            codigo_pdv="pdv_admin",
            nome="PDV Admin",
            especialista=self.admin_user,
        )
        self.mascara_slot = Mascara.objects.create(
            nome="Sinalização — Sem slot / liberação de agenda",
            destino="GC / Diretoria",
            tipos=TipoDemanda.SEM_SLOT,
            template="Sem SLOT em {{uf}}\nPedido: {{pedido}}\nContato: {{contato}}",
            enviar_whatsapp=True,
            ativo=True,
        )

    def test_enviar_mascara_whatsapp_especialista_nao_admin(self):
        from unittest.mock import patch
        from tickets.services import enviar_mascara_whatsapp
        from gestao.messaging.syncwa import SyncWAResult

        ticket = Ticket.objects.create(
            parceiro=self.pdv_spec,
            tipo=TipoDemanda.SEM_SLOT,
            pedido="PED-100",
            solicitante_contato="21999999999",
            uf="RJ",
        )
        fake_resp = SyncWAResult(ok=True)
        with patch("gestao.messaging.syncwa.syncwa_configurado", return_value=True), \
             patch("gestao.messaging.syncwa.enviar_texto", return_value=fake_resp) as mock_send:
            ok, msg = enviar_mascara_whatsapp(ticket, self.mascara_slot)
            self.assertTrue(ok)
            self.assertIn("Ricardo Santos", msg)
            mock_send.assert_called_once()
            jid, texto = mock_send.call_args.args
            self.assertEqual(jid, "5521999575120")
            self.assertIn("Sem SLOT em RJ", texto)
            self.assertIn("Pedido: PED-100", texto)

        ticket.refresh_from_db()
        self.assertEqual(ticket.status, StatusTicket.ENCAMINHADO)
        self.assertTrue(ticket.encaminhamentos.filter(destino__contains="5521999575120").exists())

    def test_enviar_mascara_whatsapp_especialista_admin_com_destino_escolhido(self):
        from unittest.mock import patch
        from tickets.services import enviar_mascara_whatsapp
        from gestao.messaging.syncwa import SyncWAResult

        ticket = Ticket.objects.create(
            parceiro=self.pdv_admin,
            tipo=TipoDemanda.SEM_SLOT,
            pedido="PED-200",
            uf="SP",
        )
        fake_resp = SyncWAResult(ok=True)
        with patch("gestao.messaging.syncwa.syncwa_configurado", return_value=True), \
             patch("gestao.messaging.syncwa.enviar_texto", return_value=fake_resp) as mock_send:
            ok, msg = enviar_mascara_whatsapp(
                ticket,
                self.mascara_slot,
                destino_jid="120363000000000@g.us",
                destino_nome="Grupo Elite",
            )
            self.assertTrue(ok)
            self.assertIn("Grupo Elite", msg)
            mock_send.assert_called_once()
            jid, texto = mock_send.call_args.args
            self.assertEqual(jid, "120363000000000@g.us")
            self.assertIn("Sem SLOT em SP", texto)

    def test_enviar_mascara_whatsapp_admin_sem_destino_falha(self):
        from unittest.mock import patch
        from tickets.services import enviar_mascara_whatsapp

        ticket = Ticket.objects.create(
            parceiro=self.pdv_admin,
            tipo=TipoDemanda.SEM_SLOT,
            pedido="PED-300",
        )
        with patch("gestao.messaging.syncwa.syncwa_configurado", return_value=True):
            ok, msg = enviar_mascara_whatsapp(ticket, self.mascara_slot)
            self.assertFalse(ok)
            self.assertIn("admin", msg.lower())

    def test_notificar_mascaras_por_whatsapp_ao_criar_ticket(self):
        from unittest.mock import patch
        from tickets.services import notificar_mascaras_por_whatsapp
        from gestao.messaging.syncwa import SyncWAResult

        ticket = Ticket.objects.create(
            parceiro=self.pdv_spec,
            tipo=TipoDemanda.SEM_SLOT,
            pedido="PED-AUTO",
            uf="RJ",
        )
        fake_resp = SyncWAResult(ok=True)
        with patch("gestao.messaging.syncwa.syncwa_configurado", return_value=True), \
             patch("gestao.messaging.syncwa.enviar_texto", return_value=fake_resp) as mock_send:
            n = notificar_mascaras_por_whatsapp(ticket)
            self.assertEqual(n, 1)
            mock_send.assert_called_once()
            jid, texto = mock_send.call_args.args
            self.assertEqual(jid, "5521999575120")
            self.assertIsNone(mock_send.call_args.kwargs["instance"])

    def test_notificar_mascaras_sai_do_numero_do_especialista_conectado(self):
        from unittest.mock import patch
        from gestao.messaging.syncwa import SyncWAResult
        from gestao.models import InstanciaWhatsApp
        from tickets.services import notificar_mascaras_por_whatsapp

        InstanciaWhatsApp.objects.create(user=self.spec, nome=f"nio_u{self.spec.pk}")
        ticket = Ticket.objects.create(
            parceiro=self.pdv_spec,
            tipo=TipoDemanda.SEM_SLOT,
            pedido="PED-CONN",
            uf="RJ",
        )
        with patch("gestao.messaging.syncwa.syncwa_configurado", return_value=True), \
             patch(
                 "gestao.messaging.evolution_connection.EvolutionConnectionService.get_status",
                 return_value={"state": "open", "connected": True},
             ), \
             patch(
                 "gestao.messaging.syncwa.enviar_texto", return_value=SyncWAResult(ok=True)
             ) as mock_send:
            notificar_mascaras_por_whatsapp(ticket)
        self.assertEqual(mock_send.call_args.args[0], "5521999575120")
        self.assertEqual(mock_send.call_args.kwargs["instance"], f"nio_u{self.spec.pk}")

    def test_mascara_para_grupo_escolhido_nao_usa_instancia_do_especialista(self):
        from unittest.mock import patch
        from gestao.messaging.syncwa import SyncWAResult
        from gestao.models import InstanciaWhatsApp
        from tickets.services import enviar_mascara_whatsapp

        InstanciaWhatsApp.objects.create(user=self.spec, nome=f"nio_u{self.spec.pk}")
        ticket = Ticket.objects.create(
            parceiro=self.pdv_spec, tipo=TipoDemanda.SEM_SLOT, pedido="PED-G", uf="RJ"
        )
        with patch("gestao.messaging.syncwa.syncwa_configurado", return_value=True), \
             patch(
                 "gestao.messaging.evolution_connection.EvolutionConnectionService.get_status",
                 return_value={"state": "open", "connected": True},
             ), \
             patch(
                 "gestao.messaging.syncwa.enviar_texto", return_value=SyncWAResult(ok=True)
             ) as mock_send:
            enviar_mascara_whatsapp(
                ticket, self.mascara_slot, destino_jid="120363000000000@g.us", destino_nome="Grupo"
            )
        self.assertIsNone(mock_send.call_args.kwargs["instance"])

    def test_view_enviar_mascara_wpp(self):
        from unittest.mock import patch
        from gestao.messaging.syncwa import SyncWAResult

        ticket = Ticket.objects.create(
            parceiro=self.pdv_spec,
            tipo=TipoDemanda.SEM_SLOT,
            pedido="PED-VIEW",
            uf="RJ",
        )
        self.client.force_login(self.admin_user)
        fake_resp = SyncWAResult(ok=True)
        with patch("gestao.messaging.syncwa.syncwa_configurado", return_value=True), \
             patch("gestao.messaging.syncwa.enviar_texto", return_value=fake_resp):
            resp = self.client.post(
                f"/tickets/{ticket.protocolo}/",
                {"action": "enviar_mascara_wpp", "mascara_id": self.mascara_slot.id},
                follow=True,
            )
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, "enviada com sucesso")


class ContatoCargoTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.gestor = User.objects.create_superuser("gestor", "g@x.com", "x")
        PerfilStaff.objects.create(user=self.gestor, papel=PerfilStaff.Papel.GESTOR)
        self.pdv = Parceiro.objects.create(codigo_pdv="100", nome="PDV")
        self.client.force_login(self.gestor)
        self.storages = override_settings(
            STORAGES={
                "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
                "staticfiles": {
                    "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
                },
            }
        )

    def test_novo_contato_cargo_e_lista_empresario_backoffice(self):
        from .models import ContatoParceiro

        with self.storages:
            r = self.client.get(reverse("parceiro_editar", args=[self.pdv.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Novo contato")
        self.assertContains(r, "Empresário")
        self.assertContains(r, "Backoffice")
        form = r.context["contato_form"]
        valores = {c[0] for c in form.fields["cargo"].choices}
        self.assertIn(ContatoParceiro.Cargo.EMPRESARIO, valores)
        self.assertIn(ContatoParceiro.Cargo.BACKOFFICE, valores)

    def test_adiciona_contato_empresario(self):
        from .models import ContatoParceiro

        with self.storages:
            r = self.client.post(
                reverse("parceiro_editar", args=[self.pdv.pk]),
                {
                    "action": "add_contato",
                    "nome": "João Dono",
                    "email": "joao@x.com",
                    "telefone": "21988887777",
                    "cargo": ContatoParceiro.Cargo.EMPRESARIO,
                    "ativo": "on",
                },
            )
        self.assertEqual(r.status_code, 302)
        contato = ContatoParceiro.objects.get(parceiro=self.pdv, nome="João Dono")
        self.assertEqual(contato.cargo, "Empresário")
        self.assertTrue(contato.eh_empresario())


class DfvRegioesBrasilTests(SimpleTestCase):
    def test_cobre_todas_as_ufs_e_roteia_co_e_nne(self):
        from tickets.consultas.dfv_powerbi_service import (
            CDOE_UFS,
            listar_regioes_dfv,
            regiao_por_uf,
        )

        ufs_brasil = {
            "AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA",
            "MG", "MS", "MT", "PA", "PB", "PE", "PI", "PR", "RJ", "RN",
            "RO", "RR", "RS", "SC", "SE", "SP", "TO",
        }
        self.assertEqual(set(CDOE_UFS), ufs_brasil)
        self.assertEqual({r.code for r in listar_regioes_dfv()}, {"SUDESTE", "SP", "SUL", "CO", "NNE"})
        self.assertEqual(regiao_por_uf("GO").code, "CO")
        self.assertEqual(regiao_por_uf("BA").code, "NNE")
        self.assertEqual(regiao_por_uf("AC").code, "CO")
        self.assertEqual(regiao_por_uf("AM").code, "NNE")
        self.assertEqual(regiao_por_uf("SP").code, "SP")


class VtalPortalCardTests(SimpleTestCase):
    def test_contexto_traz_url_do_forms(self):
        from django.test import override_settings

        from tickets.consultas.vtal_service import contexto_portal_vtal

        url = "https://docs.google.com/forms/d/e/exemplo/viewform"
        with override_settings(VIABILIDADE_FORMS_URL=url):
            ctx = contexto_portal_vtal()
        self.assertEqual(ctx["vtal_forms_url"], url)
        self.assertIn("vtal_ultima_importacao", ctx)


@override_settings(STORAGES=STORAGES_TESTE)
class EspecialistaDestinoMascaraTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.spec_user = User.objects.create_user(
            username="lucas_spec",
            password="123",
            first_name="Lucas Especialista",
            email="lucas@example.com",
            is_staff=True,
        )
        self.perfil = PerfilStaff.objects.create(
            user=self.spec_user,
            papel=PerfilStaff.Papel.ESPECIALISTA,
            whatsapp="5531988880000",
        )
        self.pdv = Parceiro.objects.create(
            codigo_pdv="PDV-LUCAS",
            nome="Parceiro Lucas",
            especialista=self.spec_user,
        )
        from gestao.models import Destinatario
        self.grupo = Destinatario.objects.create(
            nome="Grupo Suporte Central",
            jid="120363999999999@g.us",
            tipo=Destinatario.TipoDestino.GRUPO,
            ativo=True,
        )
        self.mascara = Mascara.objects.create(
            nome="Máscara Genérica",
            tipos="",  # todos
            destino="Central Suporte",
            template="Protocolo: {{protocolo}} - Parceiro: {{parceiro}}",
            ativo=True,
        )
        self.ticket = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.OUTROS,
            pedido="PED-999",
            descricao="Demanda de teste",
        )

    def test_obter_destino_mascara_proprio(self):
        self.perfil.tipo_destino_mascara = PerfilStaff.TipoDestinoMascara.PROPRIO
        dest = self.perfil.obter_destino_mascara()
        self.assertEqual(dest["tipo"], "proprio")
        self.assertEqual(dest["jid"], "5531988880000")
        self.assertIn("Lucas Especialista", dest["nome"])
        self.assertTrue(dest["configurado"])

    def test_obter_destino_mascara_grupo(self):
        self.perfil.tipo_destino_mascara = PerfilStaff.TipoDestinoMascara.GRUPO
        self.perfil.mascara_grupo = self.grupo
        dest = self.perfil.obter_destino_mascara()
        self.assertEqual(dest["tipo"], "grupo")
        self.assertEqual(dest["jid"], "120363999999999@g.us")
        self.assertEqual(dest["nome"], "Grupo Suporte Central")
        self.assertTrue(dest["configurado"])

    def test_obter_destino_mascara_individual(self):
        self.perfil.tipo_destino_mascara = PerfilStaff.TipoDestinoMascara.INDIVIDUAL
        self.perfil.mascara_numero = "5511977776666"
        self.perfil.mascara_numero_nome = "Backoffice SP"
        dest = self.perfil.obter_destino_mascara()
        self.assertEqual(dest["tipo"], "individual")
        self.assertEqual(dest["jid"], "5511977776666")
        self.assertEqual(dest["nome"], "Backoffice SP")
        self.assertTrue(dest["configurado"])

    def test_form_salva_destino_grupo(self):
        from tickets.forms import EspecialistaForm

        form = EspecialistaForm(
            data={
                "first_name": "Lucas Atualizado",
                "username": "lucas_spec",
                "email": "lucas@example.com",
                "password": "",
                "fte": "1.00",
                "is_active": True,
                "eh_admin": False,
                "whatsapp": "5531988880000",
                "gerencia": "MG",
                "tipo_destino_mascara": PerfilStaff.TipoDestinoMascara.GRUPO,
                "mascara_grupo": self.grupo.pk,
                "mascara_grupo_custom": "",
                "mascara_numero": "",
                "mascara_numero_nome": "",
            },
            instance=self.spec_user,
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()

        self.perfil.refresh_from_db()
        self.assertEqual(self.perfil.tipo_destino_mascara, PerfilStaff.TipoDestinoMascara.GRUPO)
        self.assertEqual(self.perfil.mascara_grupo, self.grupo)

    def test_enviar_mascara_whatsapp_destino_grupo_do_especialista(self):
        from unittest.mock import patch
        from gestao.messaging.syncwa import SyncWAResult
        from tickets.services import enviar_mascara_whatsapp

        self.perfil.tipo_destino_mascara = PerfilStaff.TipoDestinoMascara.GRUPO
        self.perfil.mascara_grupo = self.grupo
        self.perfil.save()

        fake_resp = SyncWAResult(ok=True)
        with patch("gestao.messaging.syncwa.syncwa_configurado", return_value=True), \
             patch("gestao.messaging.syncwa.enviar_texto", return_value=fake_resp) as mock_send:
            ok, msg = enviar_mascara_whatsapp(self.ticket, self.mascara, user=self.spec_user)
            self.assertTrue(ok)
            self.assertIn("Grupo Suporte Central", msg)
            mock_send.assert_called_once()
            jid, texto = mock_send.call_args.args
            self.assertEqual(jid, "120363999999999@g.us")
            self.assertIn("Parceiro: Parceiro Lucas", texto)

    def test_ticket_mascaras_json_traz_destino_especialista(self):
        self.client.force_login(self.spec_user)
        self.perfil.tipo_destino_mascara = PerfilStaff.TipoDestinoMascara.GRUPO
        self.perfil.mascara_grupo = self.grupo
        self.perfil.save()

        url = reverse("ticket_mascaras_json", args=[self.ticket.protocolo])
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("especialista", data)
        self.assertEqual(data["especialista"]["destino_tipo"], "grupo")
        self.assertEqual(data["especialista"]["destino_jid"], "120363999999999@g.us")
        self.assertTrue(data["especialista"]["configurado"])
        self.assertIn("destinos_disponiveis", data)

    def test_ticket_enviar_mascara_api(self):
        from unittest.mock import patch
        from gestao.messaging.syncwa import SyncWAResult

        self.client.force_login(self.spec_user)
        self.perfil.tipo_destino_mascara = PerfilStaff.TipoDestinoMascara.INDIVIDUAL
        self.perfil.mascara_numero = "5531999991234"
        self.perfil.mascara_numero_nome = "WhatsApp Central"
        self.perfil.save()

        url = reverse("ticket_enviar_mascara_api", args=[self.ticket.protocolo])
        fake_resp = SyncWAResult(ok=True)
        with patch("gestao.messaging.syncwa.syncwa_configurado", return_value=True), \
             patch("gestao.messaging.syncwa.enviar_texto", return_value=fake_resp):
            resp = self.client.post(url, {"mascara_id": self.mascara.id})
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertTrue(data["ok"])
            self.assertIn("sucesso", data["mensagem"])

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            },
        }
    )
    def test_fila_renderiza_botao_enviar_mascara(self):
        self.client.force_login(self.spec_user)
        url = reverse("fila")
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, f'data-send-maska="{self.ticket.protocolo}"')
        self.assertContains(resp, "fila-action-group")
        self.assertContains(resp, "Responder")
        self.assertContains(resp, 'id="modal-enviar-mascara"')

    def test_especialista_form_renderiza_com_destinatario_sem_parceiro(self):
        from gestao.models import Destinatario
        User = get_user_model()
        gestor = User.objects.create_user(
            username="gestor_test",
            password="123",
            first_name="Admin Test",
            is_staff=True,
        )
        PerfilStaff.objects.create(
            user=gestor,
            papel=PerfilStaff.Papel.GESTOR,
        )
        # Cria grupo de WhatsApp sem parceiro vinculado (ex: grupo geral da gerência)
        Destinatario.objects.create(
            nome="Grupo Geral Operação",
            jid="120363000111222@g.us",
            tipo=Destinatario.TipoDestino.GRUPO,
            parceiro=None,
            ativo=True,
        )
        self.client.force_login(gestor)
        # GET /especialistas/<id>/ não deve dar 500
        url = reverse("especialista_editar", args=[self.spec_user.pk])
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Destino das Máscaras (WhatsApp)")
        self.assertContains(resp, "Grupo Geral Operação")

        # GET /perfil/ também deve renderizar normalmente
        self.client.force_login(self.spec_user)
        resp_perfil = self.client.get(reverse("meu_perfil"))
        self.assertEqual(resp_perfil.status_code, 200)
        self.assertContains(resp_perfil, "Destino das Máscaras (WhatsApp)")


@override_settings(STORAGES=STORAGES_TESTE)
class LoginUnificadoTests(TestCase):
    def setUp(self):
        from django.core.cache import cache

        from .models import ContaAcesso, ContatoParceiro, RegistroAcesso
        from .seguranca import garantir_conta_parceiro

        cache.clear()
        User = get_user_model()
        self.admin = User.objects.create_user(
            "admin_nio", "a@x.com", "senha-admin-ok", first_name="Admin", is_staff=True
        )
        self.spec = User.objects.create_user(
            "spec_nio", "s@x.com", "senha-spec-ok1", first_name="Spec", is_staff=True
        )
        self.ger = User.objects.create_user(
            "ger_nio", "g@x.com", "senha-ger-ok01", first_name="Ger", is_staff=True
        )
        PerfilStaff.objects.create(user=self.admin, papel=PerfilStaff.Papel.GESTOR)
        PerfilStaff.objects.create(
            user=self.spec, papel=PerfilStaff.Papel.ESPECIALISTA, gerencia="MG INTERIOR"
        )
        PerfilStaff.objects.create(
            user=self.ger, papel=PerfilStaff.Papel.GERENCIA, gerencia="MG INTERIOR"
        )
        self.pdv = Parceiro.objects.create(
            codigo_pdv="9001",
            nome="PDV Login",
            especialista=self.spec,
            token_acesso="token-legado",
        )
        self.pdv_outro = Parceiro.objects.create(
            codigo_pdv="9002", nome="PDV Alheio", token_acesso="outro-token"
        )
        self.contato = ContatoParceiro.objects.create(
            parceiro=self.pdv, nome="Empresário Loja", cargo="Empresário"
        )
        self.user_pdv, _, _ = garantir_conta_parceiro(
            self.pdv, senha="token-legado", must_change=False
        )
        self.user_outro, _, _ = garantir_conta_parceiro(
            self.pdv_outro, senha="outro-token", must_change=False
        )
        self.ticket_pdv = Ticket.objects.create(
            parceiro=self.pdv, tipo=TipoDemanda.RESET_SENHA, tt="TT9"
        )
        self.ticket_outro = Ticket.objects.create(
            parceiro=self.pdv_outro, tipo=TipoDemanda.STATUS_PEDIDO, pedido="1"
        )
        self.RegistroAcesso = RegistroAcesso
        self.ContaAcesso = ContaAcesso

    def test_visitante_nao_ve_lista_de_pdvs(self):
        r = self.client.get(reverse("abrir_demanda"))
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login/", r["Location"])
        login = self.client.get(reverse("login"))
        self.assertEqual(login.status_code, 200)
        self.assertNotContains(login, "PDV Login")
        self.assertNotContains(login, "token-legado")
        self.assertContains(login, "Código PDV ou usuário")

    def test_dfv_e_consulta_exigem_login(self):
        for nome in ("consulta_busca", "repositorio_lista", "tradehub"):
            r = self.client.get(reverse(nome))
            self.assertEqual(r.status_code, 302, nome)
            self.assertIn("/login/", r["Location"])

    def test_parceiro_loga_com_codigo_e_token(self):
        r = self.client.post(
            reverse("login"),
            {"username": "9001", "password": "token-legado"},
        )
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r["Location"].endswith("/abrir/inicio/") or "/abrir/" in r["Location"])

    def test_login_invalido_e_generico(self):
        r = self.client.post(
            reverse("login"),
            {"username": "9001", "password": "errada-demais"},
        )
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Usuário ou senha inválidos")
        self.assertNotContains(r, "9001 não existe")

    def test_pdv_inativo_nao_loga(self):
        self.pdv.ativo = False
        self.pdv.save(update_fields=["ativo"])
        self.user_pdv.is_active = False
        self.user_pdv.save(update_fields=["is_active"])
        r = self.client.post(
            reverse("login"),
            {"username": "9001", "password": "token-legado"},
        )
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Usuário ou senha inválidos")

    def test_troca_obrigatoria_prende_na_senha(self):
        self.ContaAcesso.objects.update_or_create(
            user=self.user_pdv, defaults={"must_change_password": True}
        )
        self.client.force_login(self.user_pdv)
        r = self.client.get(reverse("portal_parceiro"))
        self.assertEqual(r.status_code, 302)
        self.assertIn("/senha/trocar/", r["Location"])

    def test_protocolo_so_do_proprio_pdv(self):
        self.client.force_login(self.user_pdv)
        ok = self.client.get(reverse("consulta_protocolo", args=[self.ticket_pdv.protocolo]))
        self.assertEqual(ok.status_code, 200)
        outro = self.client.get(
            reverse("consulta_protocolo", args=[self.ticket_outro.protocolo])
        )
        self.assertEqual(outro.status_code, 404)

    def test_parceiro_nao_entra_na_fila(self):
        self.client.force_login(self.user_pdv)
        r = self.client.get(reverse("fila"))
        self.assertEqual(r.status_code, 302)
        self.assertIn("/abrir/", r["Location"])

    def test_gerencia_ve_pdv_da_gerencia(self):
        from .acesso import tickets_visiveis

        visiveis = list(tickets_visiveis(self.ger).values_list("id", flat=True))
        self.assertIn(self.ticket_pdv.id, visiveis)
        self.assertNotIn(self.ticket_outro.id, visiveis)

    def test_reset_hierarquico(self):
        from .acesso import pode_resetar_senha

        self.assertTrue(pode_resetar_senha(self.admin, self.user_pdv))
        self.assertTrue(pode_resetar_senha(self.admin, self.spec))
        self.assertTrue(pode_resetar_senha(self.ger, self.spec))
        self.assertTrue(pode_resetar_senha(self.ger, self.user_pdv))
        self.assertFalse(pode_resetar_senha(self.ger, self.admin))
        self.assertFalse(pode_resetar_senha(self.spec, self.ger))
        self.assertTrue(pode_resetar_senha(self.spec, self.user_pdv))
        self.assertFalse(pode_resetar_senha(self.spec, self.user_outro))

    def test_especialista_reseta_pdv_e_inativa(self):
        self.client.force_login(self.spec)
        r = self.client.post(reverse("acesso_resetar", args=[self.user_pdv.pk]))
        self.assertEqual(r.status_code, 302)
        self.user_pdv.refresh_from_db()
        self.assertTrue(self.ContaAcesso.objects.get(user=self.user_pdv).must_change_password)
        negado = self.client.post(reverse("acesso_resetar", args=[self.user_outro.pk]))
        self.assertEqual(negado.status_code, 404)
        ina = self.client.post(reverse("parceiro_inativar", args=[self.pdv.pk]))
        self.assertEqual(ina.status_code, 302)
        self.assertIn("escopo=inativos", ina["Location"])
        self.pdv.refresh_from_db()
        self.user_pdv.refresh_from_db()
        self.assertFalse(self.pdv.ativo)
        self.assertFalse(self.user_pdv.is_active)

    def test_lockout_apos_falhas(self):
        from .seguranca import FALHAS_LIMITE

        for _ in range(FALHAS_LIMITE):
            self.client.post(
                reverse("login"),
                {"username": "9001", "password": "nao-e-essa"},
            )
        r = self.client.post(
            reverse("login"),
            {"username": "9001", "password": "token-legado"},
        )
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Usuário ou senha inválidos")

    def test_especialista_ve_portal_com_cards(self):
        self.client.force_login(self.spec)
        r = self.client.get(reverse("portal_inicio"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Kit de marca")
        self.assertContains(r, "Central de processos")
        self.assertContains(r, "Consulta DFV")
        self.assertContains(r, "Viabilidade VTAL")
        self.assertContains(r, "Calculadora Wi-Fi")
        self.assertContains(r, reverse("wifi_calculadora"))
        self.assertContains(r, reverse("fila"))
        self.assertContains(r, reverse("ticket_criar"))
        self.assertContains(r, reverse("rota_portal"))
        self.assertContains(r, "Rota")
        self.assertContains(r, reverse("vertical_portal"))
        self.assertContains(r, "Projeto Vertical")
        self.assertNotContains(r, "Quem está operando")

    def test_wifi_calculadora_embute_url_oficial(self):
        from tickets.wifi_views import WIFI_CALCULADORA_URL

        anon = self.client.get(reverse("wifi_calculadora"))
        self.assertEqual(anon.status_code, 302)
        self.assertIn("/login/", anon["Location"])

        self.client.force_login(self.spec)
        r = self.client.get(reverse("wifi_calculadora"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Calculadora Wi-Fi")
        self.assertContains(r, WIFI_CALCULADORA_URL)
        self.assertContains(r, "Abrir no site da Nio")
        login = self.client.post(
            reverse("login"),
            {"username": "spec_nio", "password": "senha-spec-ok1"},
        )
        self.assertEqual(login.status_code, 302)
        self.assertIn("/abrir/", login["Location"])
        self.assertNotIn("/fila/", login["Location"])

    def test_gerencia_acessa_fila_e_acessos(self):
        self.client.force_login(self.ger)
        self.assertEqual(self.client.get(reverse("fila")).status_code, 200)
        self.assertEqual(self.client.get(reverse("acessos")).status_code, 200)
        self.assertEqual(self.client.get(reverse("mascaras")).status_code, 404)
        self.assertEqual(self.client.get(reverse("especialistas")).status_code, 404)

    def test_contato_escolhe_uma_vez_e_abre_formulario(self):
        from .models import ContatoParceiro

        ContatoParceiro.objects.create(
            parceiro=self.pdv, nome="Backoffice Loja", cargo="Backoffice"
        )
        self.client.force_login(self.user_pdv)
        picker = self.client.get(reverse("abrir_demanda_form"))
        self.assertEqual(picker.status_code, 302)
        self.assertIn("/abrir/contato/", picker["Location"])
        self.assertIn("next=formulario", picker["Location"])
        escolha = self.client.post(
            reverse("portal_contato") + "?next=formulario",
            {"contato": str(self.contato.pk), "next": "formulario"},
        )
        self.assertEqual(escolha.status_code, 302)
        self.assertIn("/abrir/formulario/", escolha["Location"])
        form = self.client.get(reverse("abrir_demanda_form"))
        self.assertEqual(form.status_code, 200)
        self.assertContains(form, "Nova demanda")
        self.assertContains(form, "Empresário Loja")
        self.assertNotContains(form, "Quem está operando")
        lista = self.client.get(reverse("minhas_demandas"))
        self.assertEqual(lista.status_code, 200)
        de_novo = self.client.get(reverse("abrir_demanda"))
        self.assertEqual(de_novo.status_code, 302)
        self.assertIn("/abrir/formulario/", de_novo["Location"])
        picker_de_novo = self.client.get(reverse("portal_contato"))
        self.assertEqual(picker_de_novo.status_code, 302)
        self.assertIn("/abrir/inicio/", picker_de_novo["Location"])

    def test_command_migra_token(self):
        from django.core.management import call_command

        pdv = Parceiro.objects.create(
            codigo_pdv="9099", nome="Migrar", token_acesso="segredo-tok"
        )
        call_command("migrar_acessos_parceiro")
        pdv.refresh_from_db()
        self.assertIsNotNone(pdv.usuario_id)
        self.assertTrue(pdv.usuario.check_password("segredo-tok"))
        self.assertFalse(
            self.ContaAcesso.objects.get(user=pdv.usuario).must_change_password
        )


@override_settings(STORAGES=STORAGES_TESTE)
class ComunicadoTests(TestCase):
    def setUp(self):
        from .seguranca import garantir_conta_parceiro

        User = get_user_model()
        self.spec = User.objects.create_user(
            "spec_aviso", "spec@x.com", "senha-spec-ok1", first_name="Spec", is_staff=True
        )
        PerfilStaff.objects.create(
            user=self.spec, papel=PerfilStaff.Papel.ESPECIALISTA, gerencia="P"
        )
        self.pdv = Parceiro.objects.create(
            codigo_pdv="8801",
            nome="PDV Aviso",
            especialista=self.spec,
        )
        self.user_pdv, _, _ = garantir_conta_parceiro(
            self.pdv, senha="token-aviso", must_change=False
        )
        from .models import Comunicado

        self.aviso = Comunicado.objects.create(
            titulo="Régua de bloqueio do serviço Nio Fibra",
            corpo="Pré-pago: bloqueio 5 dias após o vencimento.\nHíbrido: vencimento 25 dias após a instalação.",
            ativo=True,
            publico="parceiros",
        )

    def test_seed_da_migration_nao_roda_nos_testes(self):
        from .models import Comunicado

        self.assertEqual(
            Comunicado.objects.filter(
                titulo="Régua de bloqueio do serviço Nio Fibra"
            ).count(),
            1,
        )

    def test_pdv_e_redirecionado_ao_comunicado_pendente(self):
        self.client.force_login(self.user_pdv)
        r = self.client.get(reverse("portal_parceiro"))
        self.assertEqual(r.status_code, 302)
        self.assertIn("/comunicados/pendente/", r["Location"])
        tela = self.client.get(reverse("comunicado_pendente"))
        self.assertEqual(tela.status_code, 200)
        self.assertContains(tela, "Régua de bloqueio do serviço Nio Fibra")
        self.assertContains(tela, "Li o comunicado/aviso e entendi")
        self.assertContains(tela, "Li o comunicado e não entendi")
        self.assertContains(tela, 'class="nav-bell"', html=False)

    def test_especialista_nao_e_preso_por_aviso_de_parceiro(self):
        self.client.force_login(self.spec)
        r = self.client.get(reverse("portal_inicio"))
        self.assertEqual(r.status_code, 200)

    def test_login_do_pdv_cai_no_pendente(self):
        r = self.client.post(
            reverse("login"),
            {"username": "8801", "password": "token-aviso"},
        )
        self.assertEqual(r.status_code, 302)
        self.assertIn("/comunicados/pendente/", r["Location"])

    def test_entendi_libera_o_sistema_sem_demanda(self):
        self.client.force_login(self.user_pdv)
        r = self.client.post(
            reverse("comunicado_pendente"),
            {"comunicado_id": str(self.aviso.pk), "acao": "entendi"},
        )
        self.assertEqual(r.status_code, 302)
        self.assertIn("/abrir/inicio/", r["Location"])
        self.assertEqual(Ticket.objects.filter(parceiro=self.pdv).count(), 0)
        portal = self.client.get(reverse("portal_parceiro"))
        self.assertEqual(portal.status_code, 302)
        self.assertIn("/abrir/contato/", portal["Location"])
        lista = self.client.get(reverse("comunicados_lista"))
        self.assertEqual(lista.status_code, 200)
        self.assertContains(lista, "Régua de bloqueio do serviço Nio Fibra")
        self.assertContains(lista, "Lido")

    def test_nao_entendi_abre_demanda_e_libera(self):
        self.client.force_login(self.user_pdv)
        r = self.client.post(
            reverse("comunicado_pendente"),
            {"comunicado_id": str(self.aviso.pk), "acao": "nao_entendi"},
        )
        self.assertEqual(r.status_code, 302)
        self.assertIn("/abrir/inicio/", r["Location"])
        ticket = Ticket.objects.get(parceiro=self.pdv)
        self.assertEqual(ticket.tipo, TipoDemanda.OUTROS)
        self.assertIn(
            "Não entendi o comunicado/aviso [Régua de bloqueio do serviço Nio Fibra].",
            ticket.descricao,
        )
        self.assertTrue(ticket.mensagens.exists())
        portal = self.client.get(reverse("portal_parceiro"))
        self.assertEqual(portal.status_code, 302)
        self.assertIn("/abrir/contato/", portal["Location"])
        self.client.post(
            reverse("comunicado_pendente"),
            {"comunicado_id": str(self.aviso.pk), "acao": "nao_entendi"},
        )
        self.assertEqual(Ticket.objects.filter(parceiro=self.pdv).count(), 1)

    def test_troca_de_senha_vem_antes_do_comunicado(self):
        from .models import ContaAcesso

        ContaAcesso.objects.update_or_create(
            user=self.user_pdv, defaults={"must_change_password": True}
        )
        self.client.force_login(self.user_pdv)
        r = self.client.get(reverse("portal_parceiro"))
        self.assertEqual(r.status_code, 302)
        self.assertIn("/senha/trocar/", r["Location"])
        pendente = self.client.get(reverse("comunicado_pendente"))
        self.assertEqual(pendente.status_code, 302)
        self.assertIn("/senha/trocar/", pendente["Location"])

    def test_dois_comunicados_em_sequencia(self):
        from .models import Comunicado

        Comunicado.objects.create(
            titulo="Segundo aviso",
            corpo="Outro texto",
            ativo=True,
            publico="parceiros",
        )
        self.client.force_login(self.user_pdv)
        primeiro = self.client.post(
            reverse("comunicado_pendente"),
            {"comunicado_id": str(self.aviso.pk), "acao": "entendi"},
        )
        self.assertEqual(primeiro.status_code, 302)
        self.assertIn("/comunicados/pendente/", primeiro["Location"])
        tela = self.client.get(reverse("comunicado_pendente"))
        self.assertContains(tela, "Segundo aviso")
        segundo = self.client.post(
            reverse("comunicado_pendente"),
            {
                "comunicado_id": str(Comunicado.objects.get(titulo="Segundo aviso").pk),
                "acao": "entendi",
            },
        )
        self.assertIn("/abrir/inicio/", segundo["Location"])

    def test_equipe_cria_comunicado_e_pdv_nao_gerencia(self):
        self.client.force_login(self.spec)
        form = self.client.get(reverse("comunicado_novo"))
        self.assertEqual(form.status_code, 200)
        criado = self.client.post(
            reverse("comunicado_novo"),
            {
                "titulo": "Aviso interno",
                "corpo": "Texto da equipe",
                "publico": "equipe",
                "ativo": "on",
            },
        )
        self.assertEqual(criado.status_code, 302)
        self.assertIn("/comunicados/gerir/", criado["Location"])
        from .models import Comunicado

        self.assertTrue(Comunicado.objects.filter(titulo="Aviso interno").exists())
        self.client.force_login(self.user_pdv)
        self.client.post(
            reverse("comunicado_pendente"),
            {"comunicado_id": str(self.aviso.pk), "acao": "entendi"},
        )
        gerir = self.client.get(reverse("comunicados_gerir"))
        self.assertEqual(gerir.status_code, 302)
        self.assertIn("/abrir/inicio/", gerir["Location"])

    def test_equipe_precisa_confirmar_aviso_interno(self):
        from .models import Comunicado

        Comunicado.objects.create(
            titulo="Mudança interna",
            corpo="Só equipe",
            ativo=True,
            publico="equipe",
        )
        self.client.force_login(self.spec)
        r = self.client.get(reverse("fila"))
        self.assertEqual(r.status_code, 302)
        self.assertIn("/comunicados/pendente/", r["Location"])
        self.client.post(
            reverse("comunicado_pendente"),
            {
                "comunicado_id": str(Comunicado.objects.get(titulo="Mudança interna").pk),
                "acao": "entendi",
            },
        )
        self.assertEqual(self.client.get(reverse("fila")).status_code, 200)
        self.assertEqual(Ticket.objects.count(), 0)

    def test_anexa_arquivos_e_usuario_baixa(self):
        from .models import Comunicado, ComunicadoAnexo

        pdf = SimpleUploadedFile(
            "regua.pdf", b"%PDF-1.4 teste", content_type="application/pdf"
        )
        imagem = SimpleUploadedFile(
            "fachada.png", b"\x89PNG\r\n", content_type="image/png"
        )
        self.client.force_login(self.spec)
        criado = self.client.post(
            reverse("comunicado_novo"),
            {
                "titulo": "Com anexo",
                "corpo": "Veja os arquivos.",
                "publico": "parceiros",
                "ativo": "on",
                "anexos": [pdf, imagem],
            },
        )
        self.assertEqual(criado.status_code, 302)
        aviso = Comunicado.objects.get(titulo="Com anexo")
        self.assertEqual(aviso.anexos.count(), 2)
        nomes = set(aviso.anexos.values_list("nome_original", flat=True))
        self.assertEqual(nomes, {"regua.pdf", "fachada.png"})

        self.client.force_login(self.user_pdv)
        pdf_anexo = aviso.anexos.get(nome_original="regua.pdf")
        baixa = self.client.get(reverse("comunicado_anexo_baixar", args=[pdf_anexo.pk]))
        self.assertEqual(baixa.status_code, 200)
        self.assertIn("regua.pdf", baixa["Content-Disposition"])
        self.assertIn(b"%PDF-1.4", b"".join(baixa.streaming_content))

        self.client.post(
            reverse("comunicado_pendente"),
            {"comunicado_id": str(self.aviso.pk), "acao": "entendi"},
        )
        tela = self.client.get(reverse("comunicado_pendente"))
        self.assertContains(tela, "Baixar regua.pdf")
        self.assertContains(tela, "aviso-anexo-img")
        self.client.post(
            reverse("comunicado_pendente"),
            {"comunicado_id": str(aviso.pk), "acao": "entendi"},
        )
        detalhe = self.client.get(reverse("comunicado_detalhe", args=[aviso.pk]))
        self.assertContains(detalhe, "Baixar fachada.png")

    def test_recusa_formato_e_arquivo_grande(self):
        from .models import Comunicado

        self.client.force_login(self.spec)
        exe = SimpleUploadedFile("virus.exe", b"MZ", content_type="application/octet-stream")
        recusado = self.client.post(
            reverse("comunicado_novo"),
            {
                "titulo": "Arquivo ruim",
                "corpo": "Nao deve salvar.",
                "publico": "parceiros",
                "ativo": "on",
                "anexos": exe,
            },
        )
        self.assertEqual(recusado.status_code, 200)
        self.assertContains(recusado, "Formato não aceito")
        self.assertFalse(Comunicado.objects.filter(titulo="Arquivo ruim").exists())

        from .comunicados_forms import ComunicadoForm

        grande = SimpleUploadedFile("grande.pdf", b"%PDF", content_type="application/pdf")
        grande.size = 21 * 1024 * 1024
        form = ComunicadoForm(
            data={
                "titulo": "Arquivo pesado",
                "corpo": "Nao deve salvar.",
                "publico": "parceiros",
                "ativo": "on",
            },
            files={"anexos": [grande]},
        )
        self.assertFalse(form.is_valid())
        self.assertIn("passa de 20 MB", form.errors["anexos"][0])

    def test_remove_anexo_na_edicao_e_bloqueia_download_de_outro_publico(self):
        from .models import Comunicado, ComunicadoAnexo

        pdf = SimpleUploadedFile("interno.pdf", b"%PDF interno", content_type="application/pdf")
        self.client.force_login(self.spec)
        self.client.post(
            reverse("comunicado_novo"),
            {
                "titulo": "So equipe",
                "corpo": "Documento interno.",
                "publico": "equipe",
                "ativo": "on",
                "anexos": pdf,
            },
        )
        aviso = Comunicado.objects.get(titulo="So equipe")
        anexo = aviso.anexos.get()
        self.client.force_login(self.user_pdv)
        negado = self.client.get(reverse("comunicado_anexo_baixar", args=[anexo.pk]))
        self.assertEqual(negado.status_code, 404)

        self.client.force_login(self.spec)
        self.client.post(
            reverse("comunicado_pendente"),
            {"comunicado_id": str(aviso.pk), "acao": "entendi"},
        )
        editado = self.client.post(
            reverse("comunicado_editar", args=[aviso.pk]),
            {
                "titulo": "So equipe",
                "corpo": "Documento interno.",
                "publico": "equipe",
                "ativo": "on",
                "remover_anexo": str(anexo.pk),
            },
        )
        self.assertEqual(editado.status_code, 302)
        self.assertIn("/comunicados/gerir/", editado["Location"])
        self.assertFalse(ComunicadoAnexo.objects.filter(pk=anexo.pk).exists())

    def test_envia_comunicado_para_grupo_ou_numero(self):
        from unittest.mock import patch

        from gestao.models import Destinatario

        grupo = Destinatario.objects.create(
            owner=self.spec,
            nome="Grupo PDVs",
            jid="120363012345@g.us",
            tipo=Destinatario.TipoDestino.GRUPO,
            ativo=True,
        )
        self.client.force_login(self.spec)
        with patch(
            "tickets.comunicados_views.enviar_comunicado_whatsapp",
            return_value=(True, "Enviado para Grupo PDVs."),
        ) as envio:
            salvo = self.client.post(
                reverse("comunicado_novo"),
                {
                    "titulo": "Aviso no grupo",
                    "corpo": "Texto do aviso.",
                    "publico": "parceiros",
                    "ativo": "on",
                    "enviar_whatsapp": "on",
                    "whatsapp_destino": f"dest:{grupo.pk}",
                },
                follow=True,
            )
        self.assertEqual(envio.call_count, 1)
        self.assertEqual(envio.call_args.kwargs["jid"], "120363012345@g.us")
        self.assertContains(salvo, "Enviado para Grupo PDVs.")

        recusado = self.client.post(
            reverse("comunicado_novo"),
            {
                "titulo": "Numero ruim",
                "corpo": "Nao salva.",
                "publico": "parceiros",
                "ativo": "on",
                "enviar_whatsapp": "on",
                "whatsapp_destino": "numero",
                "whatsapp_numero": "123",
            },
        )
        self.assertEqual(recusado.status_code, 200)
        self.assertContains(recusado, "Informe o número")
        from .models import Comunicado

        self.assertFalse(Comunicado.objects.filter(titulo="Numero ruim").exists())

    def test_lista_grupo_do_whatsapp_e_envia_texto_com_anexo(self):
        from unittest.mock import patch

        from gestao.messaging.syncwa import SyncWAResult
        from .comunicados import enviar_comunicado_whatsapp
        from .models import Comunicado, ComunicadoAnexo

        self.client.force_login(self.spec)
        with patch("gestao.messaging.syncwa.syncwa_configurado", return_value=True), patch(
            "gestao.messaging.instancia.instancia_para_envio", return_value="inst-teste"
        ), patch(
            "gestao.messaging.syncwa.listar_grupos",
            return_value={
                "ok": True,
                "groups": [{"jid": "120363999@g.us", "name": "Parceiros Nio"}],
            },
        ):
            tela = self.client.get(reverse("comunicado_novo") + "?grupos=1")
        self.assertContains(tela, "Parceiros Nio")
        self.assertContains(tela, "Enviar por WhatsApp ao salvar")

        aviso = Comunicado.objects.create(
            titulo="Com arquivo",
            corpo="Segue o PDF.",
            ativo=True,
            publico="parceiros",
        )
        ComunicadoAnexo.objects.create(
            comunicado=aviso,
            arquivo=SimpleUploadedFile("aviso.pdf", b"%PDF-1.4", content_type="application/pdf"),
            nome_original="aviso.pdf",
        )
        with patch("gestao.messaging.syncwa.syncwa_configurado", return_value=True), patch(
            "gestao.messaging.instancia.instancia_para_envio", return_value="inst-teste"
        ), patch("gestao.messaging.syncwa.enviar_texto") as texto, patch(
            "gestao.messaging.syncwa.enviar_documento"
        ) as documento:
            texto.return_value = SyncWAResult(ok=True, destino="120363999@g.us")
            documento.return_value = SyncWAResult(ok=True, destino="120363999@g.us")
            ok, msg = enviar_comunicado_whatsapp(
                aviso,
                jid="120363999@g.us",
                nome="Parceiros Nio",
                user=self.spec,
            )
        self.assertTrue(ok)
        self.assertIn("Parceiros Nio", msg)
        texto.assert_not_called()
        self.assertEqual(documento.call_count, 1)
        self.assertEqual(documento.call_args.kwargs["file_name"], "aviso.pdf")
        self.assertIn("*Com arquivo*", documento.call_args.kwargs["caption"])
        self.assertIn("Segue o PDF.", documento.call_args.kwargs["caption"])

    def test_comunicado_sem_anexo_envia_texto(self):
        from unittest.mock import patch

        from gestao.messaging.syncwa import SyncWAResult
        from .comunicados import enviar_comunicado_whatsapp
        from .models import Comunicado

        aviso = Comunicado.objects.create(
            titulo="Só texto",
            corpo="Sem arquivo.",
            ativo=True,
            publico="parceiros",
        )
        with patch("gestao.messaging.syncwa.syncwa_configurado", return_value=True), patch(
            "gestao.messaging.instancia.instancia_para_envio", return_value="inst-teste"
        ), patch("gestao.messaging.syncwa.enviar_texto") as texto, patch(
            "gestao.messaging.syncwa.enviar_documento"
        ) as documento:
            texto.return_value = SyncWAResult(ok=True, destino="120363999@g.us")
            ok, msg = enviar_comunicado_whatsapp(
                aviso,
                jid="120363999@g.us",
                nome="Parceiros Nio",
                user=self.spec,
            )
        self.assertTrue(ok)
        documento.assert_not_called()
        self.assertIn("*Só texto*", texto.call_args.args[1])

    def test_comunicado_varios_anexos_legenda_so_no_primeiro(self):
        from unittest.mock import patch

        from gestao.messaging.syncwa import SyncWAResult
        from .comunicados import enviar_comunicado_whatsapp
        from .models import Comunicado, ComunicadoAnexo

        aviso = Comunicado.objects.create(
            titulo="Dois arquivos",
            corpo="Legenda única.",
            ativo=True,
            publico="parceiros",
        )
        ComunicadoAnexo.objects.create(
            comunicado=aviso,
            arquivo=SimpleUploadedFile("a.pdf", b"%PDF-a", content_type="application/pdf"),
            nome_original="a.pdf",
        )
        ComunicadoAnexo.objects.create(
            comunicado=aviso,
            arquivo=SimpleUploadedFile("b.png", b"\x89PNG", content_type="image/png"),
            nome_original="b.png",
        )
        with patch("gestao.messaging.syncwa.syncwa_configurado", return_value=True), patch(
            "gestao.messaging.instancia.instancia_para_envio", return_value="inst-teste"
        ), patch("gestao.messaging.syncwa.enviar_texto") as texto, patch(
            "gestao.messaging.syncwa.enviar_documento"
        ) as documento:
            documento.return_value = SyncWAResult(ok=True, destino="120363999@g.us")
            ok, _ = enviar_comunicado_whatsapp(
                aviso,
                jid="120363999@g.us",
                nome="Parceiros Nio",
                user=self.spec,
            )
        self.assertTrue(ok)
        texto.assert_not_called()
        self.assertEqual(documento.call_count, 2)
        self.assertIn("*Dois arquivos*", documento.call_args_list[0].kwargs["caption"])
        self.assertEqual(documento.call_args_list[1].kwargs["caption"], "")


class ReparoDemandaTests(TestCase):
    def setUp(self):
        self.pdv = Parceiro.objects.create(codigo_pdv="1068919", nome="MULTI TELECOM")

    def _dados(self, **extra):
        data = {
            "parceiro": str(self.pdv.pk),
            "tipo": TipoDemanda.REPARO,
            "pedido": "12034212",
            "nome_cliente": "Amanda Silva Ferreira",
            "documento_cliente": "12345678901",
            "cep": "39402637",
            "numero_fachada": "2478",
            "solicitante_contato": "38997356575",
            "data_instalacao": "2026-11-10",
            "data_desejada": "2026-11-12",
            "turno": "manha",
            "data_alternativa": "2026-11-12",
            "turno_alternativo": "tarde",
            "motivo_reparo": "Internet não funciona (total)",
            "sa": "SA-50941778",
        }
        data.update(extra)
        return data

    def test_schema_reparo_exige_cpf_do_cliente(self):
        cfg = schema_tipo(TipoDemanda.REPARO)
        self.assertIn("documento_cliente", cfg["campos"])
        self.assertIn("documento_cliente", cfg["obrigatorios"])
        labels = schema_para_js()[TipoDemanda.REPARO]["labels"]
        self.assertEqual(labels["documento_cliente"], "CPF do cliente")

    def test_formulario_reparo_exige_cpf(self):
        form = TicketCreateForm(data=self._dados(documento_cliente=""))
        self.assertFalse(form.is_valid())
        self.assertIn("documento_cliente", form.errors)
        self.assertIn("CPF do cliente", str(form.errors["documento_cliente"]))

        form_ok = TicketCreateForm(data=self._dados())
        self.assertTrue(form_ok.is_valid(), form_ok.errors)

    def test_mascara_reparo_inclui_cpf_do_cliente(self):
        from tickets.management.commands.seed_nio import MASCARAS
        from tickets.services import render_mascara

        template = next(
            m["template"] for m in MASCARAS if m["tipos"] == TipoDemanda.REPARO
        )
        ticket = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.REPARO,
            pedido="12034212",
            nome_cliente="Amanda Silva Ferreira",
            documento_cliente="12345678901",
            endereco_completo=(
                "AVENIDA LEONEL BEIRÃO DE JESUS, 2478, JOÃO ALVES, "
                "MONTES CLAROS - MG, 39402-637"
            ),
            solicitante_contato="(38) 99735-6575",
            data_instalacao="2026-11-10",
            data_desejada="2026-11-12",
            turno="manha",
            data_alternativa="2026-11-12",
            turno_alternativo="tarde",
            descricao="INTERNET DA CLIENTE FOI INSTALADA NORMALMENTE",
        )
        ticket.refresh_from_db()
        texto = render_mascara(Mascara(template=template), ticket)
        self.assertIn("- *NOME DO CLIENTE:* AMANDA SILVA FERREIRA", texto)
        self.assertIn("- *CPF DO CLIENTE:* 12345678901", texto)
        itens = contexto_demanda_para_resposta(ticket)
        nomes = [i["name"] for i in itens]
        self.assertIn("documento_cliente", nomes)

    def test_reparo_preenche_sa_pela_osab_e_mostra_ao_lado_da_os(self):
        from gestao.models import VendaOSAB
        from tickets.services import render_mascara, ticket_context

        VendaOSAB.objects.create(
            pedido="10843955",
            pdv_nome=self.pdv.nome,
            parceiro=self.pdv,
            numero_ba="SA-50941778",
        )
        form = TicketCreateForm(data=self._dados(pedido="10843955", sa=""))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["sa"], "SA-50941778")

        sem_osab = TicketCreateForm(data=self._dados(pedido="999", sa=""))
        self.assertFalse(sem_osab.is_valid())
        self.assertIn("consulta O.S.", str(sem_osab.errors["sa"]))

        ticket = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.REPARO,
            pedido="10843955",
            sa="SA-50941778",
        )
        self.assertEqual(ticket_context(ticket)["os"], "10843955 - SA-50941778")
        from tickets.management.commands.seed_nio import MASCARAS

        template = next(m["template"] for m in MASCARAS if m["tipos"] == TipoDemanda.REPARO)
        texto = render_mascara(Mascara(template=template), ticket)
        self.assertIn("- *OS:* 10843955 - SA-50941778", texto)

    def test_consulta_sa_da_osab_respeita_o_pdv(self):
        from gestao.models import VendaOSAB
        from tickets.seguranca import garantir_conta_parceiro

        outro = Parceiro.objects.create(codigo_pdv="1068000", nome="OUTRO PDV")
        VendaOSAB.objects.create(
            pedido="10843955",
            pdv_nome=self.pdv.nome,
            parceiro=self.pdv,
            numero_ba="SA-50941778",
        )
        user, _, _ = garantir_conta_parceiro(self.pdv, senha="tok-reparo", must_change=False)
        self.client.force_login(user)
        ok = self.client.get(reverse("sa_osab_parceiro_json"), {"pedido": "10843955"})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["sa"], "SA-50941778")

        user_outro, _, _ = garantir_conta_parceiro(outro, senha="tok-outro", must_change=False)
        self.client.force_login(user_outro)
        bloqueado = self.client.get(reverse("sa_osab_parceiro_json"), {"pedido": "10843955"})
        self.assertEqual(bloqueado.status_code, 200)
        self.assertFalse(bloqueado.json()["encontrado"])


@override_settings(STORAGES=STORAGES_TESTE)
class AvaliacaoReincidenteTests(TestCase):
    def setUp(self):
        from .models import ContatoParceiro
        from .seguranca import garantir_conta_parceiro

        User = get_user_model()
        self.spec = User.objects.create_user(
            "spec_csat", "sc@x.com", "senha-spec-ok1", first_name="Spec", is_staff=True
        )
        PerfilStaff.objects.create(
            user=self.spec, papel=PerfilStaff.Papel.ESPECIALISTA, gerencia="PP"
        )
        self.pdv = Parceiro.objects.create(
            codigo_pdv="9101", nome="PDV CSAT", especialista=self.spec, token_acesso="tok-csat"
        )
        self.pdv_outro = Parceiro.objects.create(
            codigo_pdv="9102", nome="PDV Outro", token_acesso="tok-outro"
        )
        ContatoParceiro.objects.create(parceiro=self.pdv, nome="Contato", cargo="Empresário")
        self.user_pdv, _, _ = garantir_conta_parceiro(
            self.pdv, senha="tok-csat", must_change=False
        )
        self.user_outro, _, _ = garantir_conta_parceiro(
            self.pdv_outro, senha="tok-outro", must_change=False
        )
        self.ticket = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.RESET_SENHA,
            tt="TT-CSAT",
            status=StatusTicket.RESOLVIDO,
            resultado_status="SENHA RESETADA",
            resposta_publica="Senha enviada ao cliente.",
            resolvido_em=timezone.now(),
        )
        self.ticket_sem_retorno = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.STATUS_PEDIDO,
            pedido="99",
            status=StatusTicket.RESOLVIDO,
            resolvido_em=timezone.now(),
        )

    def test_avaliar_retorno_1_a_5(self):
        from django.core.exceptions import ValidationError
        from .services import avaliar_retorno

        avaliar_retorno(self.ticket, 4)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.avaliacao_retorno, 4)
        self.assertIsNotNone(self.ticket.avaliacao_retorno_em)

        with self.assertRaises(ValidationError):
            avaliar_retorno(self.ticket, 0)
        with self.assertRaises(ValidationError):
            avaliar_retorno(self.ticket, 6)
        with self.assertRaises(ValidationError):
            avaliar_retorno(self.ticket_sem_retorno, 5)

        aberto = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.RESET_SENHA,
            status=StatusTicket.EM_ANALISE,
            resposta_publica="x",
        )
        with self.assertRaises(ValidationError):
            avaliar_retorno(aberto, 3)

    def test_reabrir_como_reincidente(self):
        from django.core.exceptions import ValidationError
        from .services import reabrir_como_reincidente

        with self.assertRaises(ValidationError):
            reabrir_como_reincidente(self.ticket, motivo="")

        reabrir_como_reincidente(
            self.ticket, motivo="Cliente ainda sem acesso", autor=self.user_pdv
        )
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, StatusTicket.NOVO)
        self.assertTrue(self.ticket.reincidente)
        self.assertIsNone(self.ticket.resolvido_em)
        self.assertIsNotNone(self.ticket.reaberto_em)
        msg = self.ticket.mensagens.filter(interno=False).latest("criado_em")
        self.assertIn("reincidente", msg.corpo.lower())
        self.assertIn("Cliente ainda sem acesso", msg.corpo)

        cancelado = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.RESET_SENHA,
            status=StatusTicket.CANCELADO,
            resposta_publica="x",
        )
        with self.assertRaises(ValidationError):
            reabrir_como_reincidente(cancelado, motivo="tentar")

    def test_consulta_post_avaliar_e_reabrir(self):
        self.client.force_login(self.user_pdv)
        url = reverse("consulta_protocolo", args=[self.ticket.protocolo])
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Reabrir como reincidente")
        self.assertContains(r, 'name="nota"')

        r = self.client.post(url, {"action": "avaliar", "nota": "5"})
        self.assertEqual(r.status_code, 302)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.avaliacao_retorno, 5)

        r = self.client.post(url, {"action": "reabrir", "motivo": "Problema voltou"})
        self.assertEqual(r.status_code, 302)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, StatusTicket.NOVO)
        self.assertTrue(self.ticket.reincidente)

        self.client.force_login(self.spec)
        fila = self.client.get(reverse("fila"), {"status": StatusTicket.NOVO})
        self.assertEqual(fila.status_code, 200)
        self.assertContains(fila, self.ticket.protocolo)
        self.assertContains(fila, "Reincidente")

    def test_mensagem_em_qualquer_status_volta_para_a_tratar_sem_ficar_novo(self):
        self.client.force_login(self.user_pdv)
        casos = [
            StatusTicket.EM_ANALISE,
            StatusTicket.AGUARDANDO_PARCEIRO,
            StatusTicket.ENCAMINHADO,
            StatusTicket.RESOLVIDO,
            StatusTicket.FECHADO,
            StatusTicket.CANCELADO,
        ]
        protocolos = []
        for status in casos:
            ticket = Ticket.objects.create(
                parceiro=self.pdv,
                tipo=TipoDemanda.STATUS_PEDIDO,
                pedido=f"msg-{status}",
                status=status,
                resolvido_em=timezone.now() if status in {StatusTicket.RESOLVIDO, StatusTicket.FECHADO} else None,
                alerta_sla_enviado=True,
            )
            url = reverse("consulta_protocolo", args=[ticket.protocolo])
            pagina = self.client.get(url)
            self.assertEqual(pagina.status_code, 200)
            self.assertContains(pagina, "Enviar mensagem")
            resposta = self.client.post(
                url,
                {"action": "mensagem", "corpo": f"Preciso de retorno sobre {status}"},
            )
            self.assertEqual(resposta.status_code, 302)
            ticket.refresh_from_db()
            self.assertEqual(ticket.status, StatusTicket.RETORNO_PARCEIRO)
            self.assertNotEqual(ticket.status, StatusTicket.NOVO)
            self.assertIsNotNone(ticket.retorno_parceiro_em)
            self.assertIsNone(ticket.resolvido_em)
            self.assertFalse(ticket.alerta_sla_enviado)
            self.assertFalse(ticket.reincidente)
            self.assertTrue(
                ticket.mensagens.filter(
                    interno=False, corpo=f"Preciso de retorno sobre {status}"
                ).exists()
            )
            protocolos.append(ticket.protocolo)

        novo = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.STATUS_PEDIDO,
            pedido="msg-novo",
            status=StatusTicket.NOVO,
        )
        self.client.post(
            reverse("consulta_protocolo", args=[novo.protocolo]),
            {"action": "mensagem", "corpo": "Complemento enquanto ainda é novo"},
        )
        novo.refresh_from_db()
        self.assertEqual(novo.status, StatusTicket.NOVO)

        retorno = Ticket.objects.get(protocolo=protocolos[0])
        marcado = retorno.retorno_parceiro_em
        self.client.post(
            reverse("consulta_protocolo", args=[retorno.protocolo]),
            {"action": "mensagem", "corpo": "Segunda mensagem do parceiro"},
        )
        retorno.refresh_from_db()
        self.assertEqual(retorno.status, StatusTicket.RETORNO_PARCEIRO)
        self.assertEqual(retorno.retorno_parceiro_em, marcado)

        self.client.force_login(self.spec)
        fila = self.client.get(reverse("fila"), {"status": StatusTicket.NOVO})
        self.assertEqual(fila.status_code, 200)
        for protocolo in protocolos:
            self.assertContains(fila, protocolo)
        self.assertContains(fila, "Retorno do parceiro")
        self.assertContains(fila, novo.protocolo)

        detalhe = self.client.get(reverse("ticket_detalhe", args=[protocolos[0]]))
        self.assertEqual(detalhe.status_code, 200)
        abrir = self.client.post(
            reverse("ticket_responder", args=[protocolos[0]]),
            {"action": "abrir"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(abrir.status_code, 200)
        self.assertContains(abrir, "Selecione a situação")
        self.assertNotContains(abrir, "Retorno do parceiro")

        recusa = self.client.post(
            reverse("ticket_responder", args=[protocolos[0]]),
            {
                "action": "tratar",
                "tipo": TipoDemanda.STATUS_PEDIDO,
                "status": StatusTicket.RETORNO_PARCEIRO,
                "prioridade": "normal",
                "status_agendamento": "Aguardando retorno",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(recusa.status_code, 400)
        retorno.refresh_from_db()
        self.assertEqual(retorno.status, StatusTicket.RETORNO_PARCEIRO)

        salvar = self.client.post(
            reverse("ticket_responder", args=[protocolos[0]]),
            {
                "action": "tratar",
                "tipo": TipoDemanda.STATUS_PEDIDO,
                "status": StatusTicket.EM_ANALISE,
                "prioridade": "normal",
                "status_agendamento": "Em acompanhamento",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(salvar.status_code, 200)
        retorno.refresh_from_db()
        self.assertEqual(retorno.status, StatusTicket.EM_ANALISE)

        self.client.force_login(self.user_pdv)
        anterior = retorno.retorno_parceiro_em
        self.client.post(
            reverse("consulta_protocolo", args=[retorno.protocolo]),
            {"action": "mensagem", "corpo": "Voltou a precisar de retorno"},
        )
        retorno.refresh_from_db()
        self.assertEqual(retorno.status, StatusTicket.RETORNO_PARCEIRO)
        self.assertIsNotNone(retorno.retorno_parceiro_em)
        self.assertNotEqual(retorno.retorno_parceiro_em, anterior)

    def test_mensagem_interna_nao_devolve_ticket_para_a_tratar(self):
        ticket = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.STATUS_PEDIDO,
            pedido="msg-interna",
            status=StatusTicket.EM_ANALISE,
        )
        self.client.force_login(self.spec)
        resposta = self.client.post(
            reverse("ticket_detalhe", args=[ticket.protocolo]),
            {"action": "mensagem", "corpo": "Nota da equipe", "interno": "on"},
        )
        self.assertEqual(resposta.status_code, 302)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, StatusTicket.EM_ANALISE)

        publica = self.client.post(
            reverse("ticket_detalhe", args=[ticket.protocolo]),
            {"action": "mensagem", "corpo": "Resposta pública da equipe"},
        )
        self.assertEqual(publica.status_code, 302)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, StatusTicket.EM_ANALISE)

    def test_sla_do_retorno_conta_a_partir_da_mensagem(self):
        from datetime import timedelta

        ticket = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.STATUS_PEDIDO,
            pedido="msg-sla",
            status=StatusTicket.RETORNO_PARCEIRO,
            prioridade=Prioridade.NORMAL,
            retorno_parceiro_em=timezone.now() - timedelta(minutes=10),
        )
        Ticket.objects.filter(pk=ticket.pk).update(
            criado_em=timezone.now() - timedelta(days=3)
        )
        ticket.refresh_from_db()
        self.assertFalse(ticket.is_sla_violado)
        ticket.retorno_parceiro_em = timezone.now() - timedelta(hours=3)
        ticket.save(update_fields=["retorno_parceiro_em"])
        self.assertTrue(ticket.is_sla_violado)

    def test_outro_pdv_nao_avalia_nem_reabre(self):
        self.client.force_login(self.user_outro)
        url = reverse("consulta_protocolo", args=[self.ticket.protocolo])
        r = self.client.get(url)
        self.assertEqual(r.status_code, 404)
        r = self.client.post(url, {"action": "avaliar", "nota": "1"})
        self.assertEqual(r.status_code, 404)
        self.ticket.refresh_from_db()
        self.assertIsNone(self.ticket.avaliacao_retorno)


@override_settings(STORAGES=STORAGES_TESTE)
class TicketCriacaoAntiDuplicataTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_superuser("dup_admin", "dup@x.com", "x")
        PerfilStaff.objects.create(user=self.user, papel=PerfilStaff.Papel.GESTOR)
        self.pdv = Parceiro.objects.create(codigo_pdv="DUP01", nome="PDV Duplicata")
        self.client.force_login(self.user)

    def _payload(self, **extra):
        data = {
            "parceiro": str(self.pdv.pk),
            "tipo": TipoDemanda.OUTROS,
            "documento_cliente": "12345678901",
            "descricao": "Suporte geral de teste",
        }
        data.update(extra)
        return data

    def test_helper_detecta_ticket_recente(self):
        from tickets.views import _ticket_duplicado_recente

        Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.OUTROS,
            documento_cliente="12345678901",
            descricao="primeiro",
            atendente=self.user,
        )
        dup = _ticket_duplicado_recente(
            user=self.user,
            tipo=TipoDemanda.OUTROS,
            parceiro_id=self.pdv.pk,
            documento="12345678901",
        )
        self.assertIsNotNone(dup)

    def test_helper_ignora_fora_da_janela(self):
        from tickets.views import _ticket_duplicado_recente

        antigo = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.OUTROS,
            documento_cliente="12345678901",
            descricao="antigo",
            atendente=self.user,
        )
        Ticket.objects.filter(pk=antigo.pk).update(
            criado_em=timezone.now() - timedelta(seconds=120)
        )
        dup = _ticket_duplicado_recente(
            user=self.user,
            tipo=TipoDemanda.OUTROS,
            parceiro_id=self.pdv.pk,
            documento="12345678901",
        )
        self.assertIsNone(dup)

    def test_post_duplicado_redireciona_para_ticket_existente(self):
        from unittest.mock import patch

        existente = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.OUTROS,
            documento_cliente="12345678901",
            descricao="já criado",
            atendente=self.user,
        )
        antes = Ticket.objects.count()
        # Duplicata redireciona antes de enfileirar notificações Celery.
        r = self.client.post(reverse("ticket_criar"), self._payload())
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r.url, reverse("ticket_detalhe", args=[existente.protocolo]))
        self.assertEqual(Ticket.objects.count(), antes)

    def test_formulario_traz_dropzone_e_botao_enterprise(self):
        r = self.client.get(reverse("ticket_criar"))
        self.assertEqual(r.status_code, 200)
        corpo = r.content.decode("utf-8")
        self.assertIn("data-dropzone", corpo)
        self.assertIn("data-submit-btn", corpo)
        self.assertIn("demanda-form-enterprise", corpo)
        self.assertIn("demanda-form-ultra", corpo)
        self.assertIn("col-span-6", corpo)
        self.assertIn("nio_demanda_draft_v1", corpo)


@override_settings(STORAGES=STORAGES_TESTE)
class HistoricoArquivoAuditoriaTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user("aud_user", "aud@x.com", "x", first_name="Joao")
        PerfilStaff.objects.create(user=self.user, papel=PerfilStaff.Papel.ESPECIALISTA)
        self.pdv = Parceiro.objects.create(codigo_pdv="AUD1", nome="PDV Auditoria")
        self.ticket = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.OUTROS,
            descricao="teste auditoria",
            atendente=self.user,
        )
        self.client.force_login(self.user)

    def test_cria_anexo_registra_historico(self):
        from tickets.models import HistoricoArquivo

        anexo = Anexo.objects.create(
            ticket=self.ticket,
            arquivo=SimpleUploadedFile("print.png", b"img", content_type="image/png"),
            nome_original="print.png",
            enviado_por=self.user,
        )
        h = HistoricoArquivo.objects.filter(ticket=self.ticket, acao=HistoricoArquivo.Acao.CRIADO).first()
        self.assertIsNotNone(h)
        self.assertEqual(h.nome_arquivo, "print.png")
        self.assertEqual(h.content_object, anexo)

    def test_deleta_anexo_arquiva_e_permite_baixar(self):
        from django.core.files.storage import default_storage

        from tickets.models import HistoricoArquivo

        anexo = Anexo.objects.create(
            ticket=self.ticket,
            arquivo=SimpleUploadedFile("velho.pdf", b"%PDF-1.4", content_type="application/pdf"),
            nome_original="velho.pdf",
            enviado_por=self.user,
        )
        anexo.delete()
        h = HistoricoArquivo.objects.filter(
            ticket=self.ticket, acao=HistoricoArquivo.Acao.DELETADO
        ).first()
        self.assertIsNotNone(h)
        self.assertTrue(h.url_ou_caminho)
        self.assertTrue(default_storage.exists(h.url_ou_caminho))
        r = self.client.get(reverse("historico_arquivo_baixar", args=[h.pk]))
        self.assertEqual(r.status_code, 200)

    def test_timeline_no_detalhe_do_ticket(self):
        Anexo.objects.create(
            ticket=self.ticket,
            arquivo=SimpleUploadedFile("evidencia.jpg", b"xxx", content_type="image/jpeg"),
            nome_original="evidencia.jpg",
            enviado_por=self.user,
        )
        r = self.client.get(reverse("ticket_detalhe", args=[self.ticket.protocolo]))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Histórico de arquivos")
        self.assertContains(r, "evidencia.jpg")
        self.assertContains(r, "Baixar versão antiga")


@override_settings(
    STORAGES=STORAGES_TESTE,
    ELITE_ZERO_TOUCH_ENABLED=True,
    NIO_INTERNAL_TOKEN="nio-test-token-secreto-32chars!!",
    N8N_ELITE_WEBHOOK_URL="https://n8n.test/webhook/elite",
)
class ZeroTouchEliteTests(TestCase):
    def setUp(self):
        from unittest.mock import patch

        self._patch_delay = patch("tickets.tasks.iniciar_automacao_telegram_elite.delay")
        self.mock_delay = self._patch_delay.start()
        self.addCleanup(self._patch_delay.stop)
        self.pdv = Parceiro.objects.create(codigo_pdv="ELITE1", nome="PDV Elite CO")

    def test_cria_elite_co_encaminha_e_dispara_task(self):
        ticket = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.PRIORIDADE_ELITE,
            uf="GO",
            pedido="OS-1",
            nome_cliente="Cliente",
            solicitante_contato="61999999999",
            descricao="obs",
        )
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, StatusTicket.ENCAMINHADO)
        self.assertIn("AUTOMAÇÃO TELEGRAM", ticket.resultado_status)
        self.mock_delay.assert_called_once_with(ticket.pk)

    @override_settings(ELITE_ZERO_TOUCH_ENABLED=False)
    def test_zero_touch_desligado_elite_nasce_novo(self):
        ticket = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.PRIORIDADE_ELITE,
            uf="GO",
            pedido="OS-1b",
            nome_cliente="Cliente",
            solicitante_contato="61999999999",
        )
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, StatusTicket.NOVO)
        self.mock_delay.assert_not_called()

    def test_elite_fora_co_permanece_novo(self):
        ticket = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.PRIORIDADE_ELITE,
            uf="SP",
            pedido="OS-2",
        )
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, StatusTicket.NOVO)
        self.mock_delay.assert_not_called()

    def test_task_posta_com_header_token(self):
        from unittest.mock import MagicMock, patch

        from tickets.tasks import iniciar_automacao_telegram_elite

        ticket = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.PRIORIDADE_ELITE,
            uf="DF",
            pedido="OS-3",
            solicitante_nome="Maria",
            solicitante_contato="61988887777",
            descricao="quero prioridade",
        )
        fake = MagicMock()
        fake.raise_for_status = MagicMock()
        fake.status_code = 200
        with patch("requests.post", return_value=fake) as post:
            out = iniciar_automacao_telegram_elite.run(ticket.pk)
        self.assertTrue(out["ok"])
        self.assertTrue(post.called)
        headers = post.call_args.kwargs["headers"]
        self.assertEqual(headers["X-Nio-Token"], "nio-test-token-secreto-32chars!!")
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["os"], "OS-3")
        self.assertEqual(body["telefone"], "61988887777")
        self.assertEqual(body["uf"], "DF")

    def test_webhook_exige_token(self):
        ticket = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.PRIORIDADE_ELITE,
            uf="MT",
            pedido="OS-4",
        )
        r = self.client.post(
            reverse("webhook_atualiza_telegram"),
            data='{"ticket_id": %d, "novo_status": "resolvido", "mensagem_bot": "OK"}'
            % ticket.pk,
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 403)

    def test_webhook_atualiza_status_com_token(self):
        ticket = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.PRIORIDADE_ELITE,
            uf="MS",
            pedido="OS-5",
        )
        r = self.client.post(
            reverse("webhook_atualiza_telegram"),
            data=(
                '{"ticket_id": %d, "novo_status": "aguardando", '
                '"mensagem_bot": "Solicitação aberta 998877"}'
            )
            % ticket.pk,
            content_type="application/json",
            HTTP_X_NIO_TOKEN="nio-test-token-secreto-32chars!!",
        )
        self.assertEqual(r.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, StatusTicket.AGUARDANDO_PARCEIRO)
        self.assertIn("Solicitação aberta 998877", ticket.nota_interna)


@override_settings(
    STORAGES=STORAGES_TESTE,
    GEMINI_API_KEY="test-gemini-key",
    GEMINI_MODEL="gemini-flash-latest",
)
class RevisaoDescricaoIATests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user("ia_user", "ia@x.com", "x", first_name="Ana")
        PerfilStaff.objects.create(user=self.user, papel=PerfilStaff.Papel.ESPECIALISTA)
        self.pdv = Parceiro.objects.create(codigo_pdv="IA1", nome="PDV IA")
        self.ticket = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.OUTROS,
            descricao="cliente sem sinal oltu e onu vermelha preciso prioridade",
            atendente=self.user,
        )
        self.client.force_login(self.user)

    def test_descricao_para_exibicao_prefere_limpa(self):
        self.assertEqual(
            self.ticket.descricao_para_exibicao,
            "cliente sem sinal oltu e onu vermelha preciso prioridade",
        )
        self.assertFalse(self.ticket.tem_descricao_revisada)
        self.ticket.descricao_limpa = "Cliente sem sinal OLT/ONU vermelha. Preciso de prioridade."
        self.ticket.save(update_fields=["descricao_limpa"])
        self.ticket.refresh_from_db()
        self.assertTrue(self.ticket.tem_descricao_revisada)
        self.assertIn("OLT", self.ticket.descricao_para_exibicao)
        self.assertEqual(
            self.ticket.descricao,
            "cliente sem sinal oltu e onu vermelha preciso prioridade",
        )

    def test_corrigir_texto_ticket_chama_gemini(self):
        from unittest.mock import MagicMock, patch

        from tickets.ai_service import corrigir_texto_ticket

        fake_response = MagicMock()
        fake_response.text = "Cliente sem sinal. ONU vermelha. Solicito prioridade."
        fake_model = MagicMock()
        fake_model.generate_content.return_value = fake_response

        with (
            patch("tickets.ai_service.genai.configure") as configure,
            patch("tickets.ai_service.genai.GenerativeModel", return_value=fake_model) as model_cls,
        ):
            out = corrigir_texto_ticket(self.ticket.descricao)

        self.assertEqual(out, "Cliente sem sinal. ONU vermelha. Solicito prioridade.")
        configure.assert_called_once_with(api_key="test-gemini-key")
        model_cls.assert_called_once_with("gemini-flash-latest")
        prompt = fake_model.generate_content.call_args.args[0]
        self.assertIn("revisor de textos técnicos", prompt)
        self.assertIn(self.ticket.descricao, prompt)

    def test_revisar_descricao_ticket_grava_limpa(self):
        from unittest.mock import patch

        from tickets.tasks import revisar_descricao_ticket

        with patch(
            "tickets.ai_service.corrigir_texto_ticket",
            return_value="Cliente sem sinal. ONU vermelha. Preciso de prioridade.",
        ):
            resultado = revisar_descricao_ticket.run(self.ticket.pk)
        self.assertTrue(resultado["ok"])
        self.ticket.refresh_from_db()
        self.assertEqual(
            self.ticket.descricao_limpa,
            "Cliente sem sinal. ONU vermelha. Preciso de prioridade.",
        )
        self.assertEqual(
            self.ticket.descricao,
            "cliente sem sinal oltu e onu vermelha preciso prioridade",
        )

    def test_detalhe_exibe_badge_e_toggle(self):
        self.ticket.descricao_limpa = "Cliente sem sinal. ONU vermelha. Preciso de prioridade."
        self.ticket.save(update_fields=["descricao_limpa"])
        r = self.client.get(reverse("ticket_detalhe", args=[self.ticket.protocolo]))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Texto revisado por IA")
        self.assertContains(r, "Ver texto original")
        self.assertContains(r, "data-descricao-toggle")
        self.assertContains(r, "Cliente sem sinal. ONU vermelha")

    def test_backfill_enfileira_apenas_sem_limpa(self):
        from unittest.mock import patch

        from tickets.tasks import backfill_revisao_descricoes

        revisado = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.OUTROS,
            descricao="ja revisado",
            descricao_limpa="Já revisado.",
            atendente=self.user,
        )
        dry = backfill_revisao_descricoes.run(dry_run=True)
        self.assertTrue(dry["ok"])
        self.assertGreaterEqual(dry["pendentes"], 1)

        with patch("tickets.tasks.revisar_descricao_ticket.apply_async") as apply_async:
            resultado = backfill_revisao_descricoes.run(delay_seconds=15.0, limit=10)
        self.assertTrue(resultado["ok"])
        self.assertGreaterEqual(resultado["enfileirados"], 1)
        ids_enfileirados = [c.kwargs["args"][0] for c in apply_async.call_args_list]
        self.assertIn(self.ticket.pk, ids_enfileirados)
        self.assertNotIn(revisado.pk, ids_enfileirados)
        self.assertEqual(apply_async.call_args_list[0].kwargs.get("countdown"), 0)


@override_settings(STORAGES=STORAGES_TESTE)
class ProblemaChamadoTITests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.spec = User.objects.create_user(
            "spec_ti", "spec.ti@x.com", "x", is_staff=True, first_name="Spec"
        )
        PerfilStaff.objects.create(user=self.spec, papel=PerfilStaff.Papel.ESPECIALISTA)
        self.pdv = Parceiro.objects.create(codigo_pdv="TI1", nome="PDV TI")
        self.problema, _ = ProblemaChamadoTI.objects.get_or_create(
            nome="Pedido com BA OCO",
            defaults={"ativo": True, "ordem": 10, "criado_por": self.spec},
        )
        if not self.problema.ativo:
            self.problema.ativo = True
            self.problema.save(update_fields=["ativo"])
        self.inativo, _ = ProblemaChamadoTI.objects.get_or_create(
            nome="Problema antigo (teste)",
            defaults={"ativo": False, "ordem": 99},
        )
        if self.inativo.ativo:
            self.inativo.ativo = False
            self.inativo.save(update_fields=["ativo"])

    def test_schema_exige_problema_ti(self):
        cfg = schema_tipo(TipoDemanda.ABRIR_CHAMADO_TI)
        self.assertIn("problema_ti", cfg["campos"])
        self.assertIn("problema_ti", cfg["obrigatorios"])
        self.assertEqual(
            LABELS_POR_TIPO[TipoDemanda.ABRIR_CHAMADO_TI]["problema_ti"],
            "Tipo de problema",
        )

    def test_create_salva_fk_e_ignora_inativo_no_select(self):
        form = TicketCreateForm(
            data={
                "parceiro": str(self.pdv.pk),
                "tipo": TipoDemanda.ABRIR_CHAMADO_TI,
                "tt_vendedor": "TT1",
                "tt_backoffice": "TT2",
                "documento_cliente": "12345678901",
                "solicitante_contato": "61999999999",
                "problema_ti": str(self.problema.pk),
                "observacoes": "Etapa pagamento",
                "descricao": "Erro ao inputar",
            },
            files=MultiValueDict(
                {
                    "evidencias": [
                        SimpleUploadedFile("e.jpeg", b"x", content_type="image/jpeg")
                    ]
                }
            ),
        )
        self.assertTrue(form.is_valid(), form.errors)
        ticket = form.save()
        self.assertEqual(ticket.problema_ti_id, self.problema.pk)
        qs_ids = list(
            form.fields["problema_ti"].queryset.values_list("pk", flat=True)
        )
        self.assertIn(self.problema.pk, qs_ids)
        self.assertNotIn(self.inativo.pk, qs_ids)

    def test_especialista_cria_e_desativa_problema(self):
        self.client.force_login(self.spec)
        r = self.client.post(
            reverse("problema_ti_novo"),
            {"nome": "Falha no app de vendas", "ordem": "30", "ativo": "on"},
        )
        self.assertEqual(r.status_code, 302)
        criado = ProblemaChamadoTI.objects.get(nome="Falha no app de vendas")
        self.assertTrue(criado.ativo)
        self.assertEqual(criado.criado_por_id, self.spec.pk)

        r = self.client.post(reverse("problema_ti_toggle", args=[criado.pk]))
        self.assertEqual(r.status_code, 302)
        criado.refresh_from_db()
        self.assertFalse(criado.ativo)

    def test_mascara_inclui_tipo_problema(self):
        from tickets.services import render_mascara

        ticket = Ticket.objects.create(
            parceiro=self.pdv,
            tipo=TipoDemanda.ABRIR_CHAMADO_TI,
            problema_ti=self.problema,
            observacoes="Etapa X",
            descricao="Cenário Y",
        )
        texto = render_mascara(
            Mascara(template="Problema: {{tipo_problema}} / {{problema_ti}}"),
            ticket,
        )
        self.assertIn("PEDIDO COM BA OCO", texto)


@override_settings(STORAGES=STORAGES_TESTE)
class ProblemaMobilidadeTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.spec = User.objects.create_user(
            "spec_mob", "spec.mob@x.com", "x", is_staff=True, first_name="Spec"
        )
        PerfilStaff.objects.create(user=self.spec, papel=PerfilStaff.Papel.ESPECIALISTA)
        self.pdv = Parceiro.objects.create(codigo_pdv="MOB1", nome="PDV MOB")
        self.problema, _ = ProblemaMobilidade.objects.get_or_create(
            nome="Solicitação de recebimento do Chip",
            defaults={"ativo": True, "ordem": 10, "criado_por": self.spec},
        )
        if not self.problema.ativo:
            self.problema.ativo = True
            self.problema.save(update_fields=["ativo"])
        self.inativo, _ = ProblemaMobilidade.objects.get_or_create(
            nome="Problema antigo de mobilidade",
            defaults={"ativo": False, "ordem": 99},
        )
        if self.inativo.ativo:
            self.inativo.ativo = False
            self.inativo.save(update_fields=["ativo"])

    def _dados(self, **extra):
        data = {
            "parceiro": str(self.pdv.pk),
            "tipo": TipoDemanda.MOBILIDADE_5G_CHIP,
            "problema_mobilidade": str(self.problema.pk),
            "protocolo_atendimento": "0800-7788",
            "tt_vendedor": "TT1",
            "tt_backoffice": "TT2",
            "documento_cliente": "12345678901",
            "solicitante_contato": "61988887777",
            "cep": "36000000",
            "numero_fachada": "10",
            "endereco_completo": "Rua A, 10",
            "orientado_config_rede": Recorrencia.SIM,
            "orientado_config_apn": Recorrencia.NAO,
            "observacoes": "Chip não chegou",
            "descricao": "Solicitar reenvio do chip",
        }
        data.update(extra)
        return data

    def test_create_salva_problema_protocolo_e_orientacoes(self):
        form = TicketCreateForm(
            data=self._dados(),
            files=MultiValueDict(
                {
                    "evidencias": [
                        SimpleUploadedFile("e.jpeg", b"x", content_type="image/jpeg")
                    ]
                }
            ),
        )
        self.assertTrue(form.is_valid(), form.errors)
        ticket = form.save()
        self.assertEqual(ticket.problema_mobilidade_id, self.problema.pk)
        self.assertEqual(ticket.protocolo_atendimento, "0800-7788")
        self.assertEqual(ticket.orientado_config_rede, Recorrencia.SIM)
        self.assertEqual(ticket.orientado_config_apn, Recorrencia.NAO)
        qs_ids = list(
            form.fields["problema_mobilidade"].queryset.values_list("pk", flat=True)
        )
        self.assertIn(self.problema.pk, qs_ids)
        self.assertNotIn(self.inativo.pk, qs_ids)

    def test_especialista_cria_e_desativa_problema(self):
        self.client.force_login(self.spec)
        r = self.client.get(reverse("problemas_mobilidade"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Problemas com Mobilidade")
        r = self.client.post(
            reverse("problema_mobilidade_novo"),
            {"nome": "Sem registro na rede", "ordem": "70", "ativo": "on"},
        )
        self.assertEqual(r.status_code, 302)
        criado = ProblemaMobilidade.objects.get(nome="Sem registro na rede")
        self.assertTrue(criado.ativo)
        self.assertEqual(criado.criado_por_id, self.spec.pk)

        r = self.client.post(reverse("problema_mobilidade_toggle", args=[criado.pk]))
        self.assertEqual(r.status_code, 302)
        criado.refresh_from_db()
        self.assertFalse(criado.ativo)

    def test_formulario_mostra_imagens_de_orientacao(self):
        self.client.force_login(self.spec)
        resp = self.client.get(reverse("ticket_criar"))
        self.assertEqual(resp.status_code, 200)
        corpo = resp.content.decode("utf-8")
        self.assertIn("configuracao-rede.png", corpo)
        self.assertIn("configuracao-apn.png", corpo)
        self.assertIn("O cliente foi orientado sobre configurações de rede?", corpo)
        self.assertIn("O cliente foi orientado sobre configurações de APN?", corpo)
        self.assertIn("0800 001 1000", corpo)
        self.assertIn("Problemas com Mobilidade", corpo)


@override_settings(STORAGES=STORAGES_TESTE)
class ProjetoBkoTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.spec = User.objects.create_user(
            "spec_bko", "spec.bko@x.com", "x", is_staff=True, first_name="Bko"
        )
        PerfilStaff.objects.create(user=self.spec, papel=PerfilStaff.Papel.ESPECIALISTA)
        self.pdv = Parceiro.objects.create(
            codigo_pdv="BKO1", nome="PDV BKO", especialista=self.spec, bko_ativo=True
        )
        self.competencia = BkoCompetencia.objects.create(
            anomes=202611,
            canal_spd=19.6,
            canal_fpd=12.7,
            canal_match=51.3,
            canal_aproveitamento=77.8,
            canal_churn=3.3,
            estatisticas_z={
                "spd": {"media": 19.6, "desvio": 7.6, "n": 140},
                "fpd": {"media": 12.7, "desvio": 5.3, "n": 140},
                "match": {"media": 51.3, "desvio": 13.2, "n": 140},
                "aproveitamento": {"media": 77.8, "desvio": 9.3, "n": 140},
                "churn": {"media": 3.3, "desvio": 1.9, "n": 140},
                "score_g": {"media": 0.0, "desvio": 0.5, "n": 140},
            },
        )

    def test_faixa_por_z_cortes_matriz(self):
        from tickets.bko_service import faixa_por_z

        self.assertEqual(faixa_por_z(-0.8), BkoAvaliacaoParceiro.Faixa.EXCELENTE)
        self.assertEqual(faixa_por_z(0.0), BkoAvaliacaoParceiro.Faixa.ADEQUADO)
        self.assertEqual(faixa_por_z(1.0), BkoAvaliacaoParceiro.Faixa.ATENCAO)
        self.assertEqual(faixa_por_z(1.7), BkoAvaliacaoParceiro.Faixa.CRITICO)
        self.assertEqual(faixa_por_z(2.5), BkoAvaliacaoParceiro.Faixa.GRAVE)
        # Match/Aproveitamento: inverte o eixo.
        self.assertEqual(
            faixa_por_z(0.8, inverter=True), BkoAvaliacaoParceiro.Faixa.EXCELENTE
        )

    def test_motor_zscore_excelente_quando_melhor_que_rede(self):
        from tickets.bko_service import aplicar_pontos, score_composto_g, z_score

        # PDV bem abaixo da média em SPD/FPD/Churn e acima em Match/Aprov.
        av = BkoAvaliacaoParceiro(
            competencia=self.competencia,
            parceiro=self.pdv,
            spd_pct=8.0,
            fpd_pct=6.0,
            match_pct=70.0,
            aproveitamento_pct=90.0,
            churn_m3_vol_pct=1.5,
        )
        stats = self.competencia.estatisticas_z
        zs = {
            "spd": z_score(av.spd_pct, stats["spd"]["media"], stats["spd"]["desvio"]),
            "fpd": z_score(av.fpd_pct, stats["fpd"]["media"], stats["fpd"]["desvio"]),
            "match": z_score(av.match_pct, stats["match"]["media"], stats["match"]["desvio"]),
            "aproveitamento": z_score(
                av.aproveitamento_pct,
                stats["aproveitamento"]["media"],
                stats["aproveitamento"]["desvio"],
            ),
            "churn": z_score(av.churn_m3_vol_pct, stats["churn"]["media"], stats["churn"]["desvio"]),
        }
        g = score_composto_g(zs)
        self.assertIsNotNone(g)
        self.assertLess(g, 0)  # score composto negativo = melhor na Matriz
        aplicar_pontos(
            av,
            self.competencia,
            score_g=g,
            media_g=0.0,
            desvio_g=0.5,
            vb_media=50.0,
        )
        self.assertTrue(av.completo)
        self.assertIn(
            av.faixa,
            {
                BkoAvaliacaoParceiro.Faixa.EXCELENTE,
                BkoAvaliacaoParceiro.Faixa.ADEQUADO,
            },
        )
        self.assertGreater(av.pts_spd, 0)
        self.assertGreater(av.aderencia_pct, 70)

    def test_motor_rebaixa_quando_indicador_grave(self):
        from tickets.bko_service import aplicar_pontos

        # SPD péssimo (z alto) força Critico/Grave no indicador → rebaixa a faixa final.
        av = BkoAvaliacaoParceiro(
            competencia=self.competencia,
            parceiro=self.pdv,
            spd_pct=40.0,  # muito acima da μ 19.6
            fpd_pct=10.0,
            match_pct=55.0,
            aproveitamento_pct=78.0,
            churn_m3_vol_pct=3.0,
        )
        aplicar_pontos(
            av,
            self.competencia,
            score_g=-0.3,
            media_g=0.0,
            desvio_g=0.5,
            vb_media=50.0,
        )
        # Sem rebaixamento, z_G=-0.6 → Adequado; com SPD Grave deve cair.
        self.assertIn(
            av.faixa,
            {
                BkoAvaliacaoParceiro.Faixa.ATENCAO,
                BkoAvaliacaoParceiro.Faixa.CRITICO,
                BkoAvaliacaoParceiro.Faixa.GRAVE,
            },
        )

    def test_gate_vb_baixa_fica_pendente(self):
        from tickets.bko_service import aplicar_pontos, VB_MEDIA_MINIMA

        av = BkoAvaliacaoParceiro(
            competencia=self.competencia,
            parceiro=self.pdv,
            spd_pct=10.0,
            fpd_pct=10.0,
            match_pct=55.0,
            aproveitamento_pct=80.0,
            churn_m3_vol_pct=2.0,
        )
        aplicar_pontos(
            av,
            self.competencia,
            score_g=-0.5,
            media_g=0.0,
            desvio_g=0.5,
            vb_media=VB_MEDIA_MINIMA - 1,
        )
        self.assertEqual(av.faixa, BkoAvaliacaoParceiro.Faixa.PENDENTE)
        self.assertFalse(av.completo)

    def test_fpd_ponderado_3m_pesos_matriz(self):
        from gestao.models import LoteImportacao, RelatorioFPD
        from tickets.bko_service import _fpd_ponderado_3m

        lote = LoteImportacao.objects.create(tipo="fpd", arquivo_nome="f.xlsx", ok=True)
        # Competência 202611 → safra 202609; meses 202607, 202608, 202609
        RelatorioFPD.objects.create(
            lote=lote,
            parceiro=self.pdv,
            pdv_nome=self.pdv.nome,
            indicador="FPD",
            segmento="todos",
            percentual=0,
            total_faturas=0,
            total_abertas=0,
            detalhes={
                "meses": [
                    {"mes_yyyymm": "202607", "total": 100, "abertas": 20},  # 20%
                    {"mes_yyyymm": "202608", "total": 100, "abertas": 10},  # 10%
                    {"mes_yyyymm": "202609", "total": 100, "abertas": 10},  # 10%
                ]
            },
        )
        # (100*0.2*0.2 + 100*0.1*0.3 + 100*0.1*0.5) / (100*0.2+100*0.3+100*0.5) * 100
        # = (4 + 3 + 5) / 100 * 100 = 12
        pct = _fpd_ponderado_3m(self.pdv.pk, "FPD", 202611)
        self.assertEqual(pct, 12.0)

    def test_score_composto_e_estatisticas_z(self):
        from tickets.bko_service import montar_estatisticas_z, score_composto_g

        g = score_composto_g(
            {
                "fpd": -1.0,
                "spd": -1.0,
                "churn": -1.0,
                "match": 1.0,
                "aproveitamento": 1.0,
            }
        )
        # (-1*20 + -1*35 + -1*10 - 1*20 - 1*15) / 100 = -100/100
        self.assertAlmostEqual(g, -1.0)
        stats = montar_estatisticas_z(
            {"fpd": [10.0, 12.0, 14.0]},
            scores_g=[-0.5, 0.0, 0.5],
        )
        self.assertEqual(stats["fpd"]["n"], 3)
        self.assertAlmostEqual(stats["fpd"]["media"], 12.0)
        self.assertIn("score_g", stats)

    def test_mensagem_whatsapp_bko_contem_canal_pdv_e_situacao(self):
        from unittest.mock import patch

        from tickets.bko_service import aplicar_pontos, montar_mensagem_whatsapp_bko
        from tickets.models import ContatoParceiro

        ContatoParceiro.objects.create(
            parceiro=self.pdv,
            nome="Empresário Teste",
            telefone="31999990000",
            cargo=ContatoParceiro.Cargo.EMPRESARIO,
        )
        av = BkoAvaliacaoParceiro.objects.create(
            competencia=self.competencia,
            parceiro=self.pdv,
            spd_pct=5.0,
            fpd_pct=8.0,
            match_pct=90.0,
            aproveitamento_pct=80.0,
            churn_m3_vol_pct=3.0,
        )
        aplicar_pontos(
            av,
            self.competencia,
            score_g=-0.5,
            media_g=0.0,
            desvio_g=0.5,
            vb_media=50.0,
        )
        av.save()
        msg = montar_mensagem_whatsapp_bko(av, self.competencia)
        self.assertIn("Régua da rede", msg)
        self.assertIn("Z-score", msg)
        self.assertIn(self.pdv.nome, msg)
        self.assertIn("Participa", msg)
        self.assertIn("SPD", msg)
        self.assertIn("🏆", msg)

        self.client.force_login(self.spec)
        with patch(
            "gestao.messaging.envio.preparar_mensagem_livre",
            return_value={"sessao": {"connected": False, "erro": ""}, "grupos": [], "individuais": []},
        ):
            r = self.client.get(reverse("bko_portal") + "?anomes=202611&situacao=participa")
        self.assertContains(r, "WhatsApp")
        self.assertContains(r, "Ver msg")
        self.assertContains(r, "Copiar")
        self.assertContains(r, 'name="action" value="enviar_whatsapp"')
        self.assertContains(r, "Ranking da carteira")
        self.assertContains(r, f'id="bko-msg-{av.pk}"')

    def test_mensagem_ranking_carteira(self):
        from tickets.bko_service import montar_mensagem_ranking_carteira

        av = BkoAvaliacaoParceiro.objects.create(
            competencia=self.competencia,
            parceiro=self.pdv,
            aderencia_pct=75,
            faixa=BkoAvaliacaoParceiro.Faixa.ATENCAO,
            completo=True,
        )
        msg = montar_mensagem_ranking_carteira([av], self.competencia)
        self.assertIn("Ranking BKO", msg)
        self.assertIn(self.pdv.nome, msg)
        self.assertIn("Régua da rede", msg)

    def test_enviar_whatsapp_bko_via_evolution(self):
        from unittest.mock import patch

        from gestao.messaging.syncwa import SyncWAResult
        from gestao.models import InstanciaWhatsApp
        from tickets.bko_service import aplicar_pontos
        from tickets.models import ContatoParceiro

        InstanciaWhatsApp.objects.create(user=self.spec, nome=f"nio_u{self.spec.pk}")
        ContatoParceiro.objects.create(
            parceiro=self.pdv,
            nome="Empresário Teste",
            telefone="31999990000",
            cargo=ContatoParceiro.Cargo.EMPRESARIO,
        )
        av = BkoAvaliacaoParceiro.objects.create(
            competencia=self.competencia,
            parceiro=self.pdv,
            spd_pct=5.0,
            fpd_pct=8.0,
            match_pct=90.0,
            aproveitamento_pct=80.0,
            churn_m3_vol_pct=3.0,
        )
        aplicar_pontos(
            av,
            self.competencia,
            score_g=-0.5,
            media_g=0.0,
            desvio_g=0.5,
            vb_media=50.0,
        )
        av.save()

        fake = SyncWAResult(
            ok=True, message_log_id="bko-1", destino="5531999990000"
        )
        self.client.force_login(self.spec)
        with patch(
            "gestao.messaging.envio.instancia_para_envio", return_value="nio_test"
        ), patch(
            "gestao.messaging.envio.enviar_texto", return_value=fake
        ) as mock_send, patch(
            "gestao.messaging.envio.syncwa_configurado", return_value=True
        ):
            r = self.client.post(
                reverse("bko_portal") + "?anomes=202611",
                {
                    "action": "enviar_whatsapp",
                    "avaliacao_id": av.pk,
                    "situacao": "participa",
                    "escopo": "meus",
                },
            )
        self.assertEqual(r.status_code, 302)
        mock_send.assert_called_once()
        jid, texto = mock_send.call_args.args[:2]
        self.assertEqual(jid, "5531999990000")
        self.assertIn("Régua da rede", texto)
        self.assertIn(self.pdv.nome, texto)

    def test_sync_puxa_fpd_spd_aproveitamento(self):
        from gestao.models import HistoricoOSAB, LoteImportacao, RelatorioFPD
        from tickets.bko_service import sincronizar_avaliacoes

        lote = LoteImportacao.objects.create(tipo=LoteImportacao.Tipo.FPD, arquivo_nome="f.xlsx")
        RelatorioFPD.objects.create(
            lote=lote,
            parceiro=self.pdv,
            pdv_nome=self.pdv.nome,
            indicador=RelatorioFPD.Indicador.SPD,
            segmento=RelatorioFPD.Segmento.TODOS,
            percentual=6.5,
            total_faturas=100,
            total_abertas=7,
            detalhes={
                "meses": [
                    {
                        "mes": "Set/2026",
                        "mes_yyyymm": "202609",
                        "total": 100,
                        "abertas": 7,
                        "pagas": 93,
                        "perc_aberto": 6.5,
                        "faixas": {},
                    }
                ]
            },
        )
        RelatorioFPD.objects.create(
            lote=lote,
            parceiro=self.pdv,
            pdv_nome=self.pdv.nome,
            indicador=RelatorioFPD.Indicador.FPD,
            segmento=RelatorioFPD.Segmento.TODOS,
            percentual=9.0,
            total_faturas=100,
            total_abertas=9,
            detalhes={
                "meses": [
                    {
                        "mes": "Set/2026",
                        "mes_yyyymm": "202609",
                        "total": 100,
                        "abertas": 9,
                        "pagas": 91,
                        "perc_aberto": 9.0,
                        "faixas": {},
                    }
                ]
            },
        )
        HistoricoOSAB.objects.create(
            parceiro=self.pdv,
            descricao_pdv=self.pdv.nome,
            realizado_vl=100,
            realizado_gross=75,
        )
        sincronizar_avaliacoes(self.competencia)
        av = BkoAvaliacaoParceiro.objects.get(
            competencia=self.competencia, parceiro=self.pdv
        )
        # Safra set/2026: abertas/total (7/100 e 9/100), não o % consolidado do lote
        self.assertEqual(av.spd_pct, 7.0)
        self.assertEqual(av.fpd_pct, 9.0)
        self.assertEqual(av.aproveitamento_pct, 75.0)
        self.assertEqual(av.origem_spd, BkoAvaliacaoParceiro.Origem.AUTO)

    def test_sync_preenche_canal_local_spd_fpd_aproveitamento(self):
        from gestao.models import HistoricoOSAB, LoteImportacao, RelatorioFPD
        from tickets.bko_service import sincronizar_avaliacoes

        self.competencia.canal_spd = None
        self.competencia.canal_fpd = None
        self.competencia.canal_aproveitamento = None
        self.competencia.save(
            update_fields=["canal_spd", "canal_fpd", "canal_aproveitamento"]
        )
        outro = Parceiro.objects.create(
            codigo_pdv="BKO2", nome="PDV BKO 2", especialista=self.spec, bko_ativo=True
        )
        # Lote antigo do mesmo PDV: o canal usa o relatório mais recente por PDV
        lote_velho = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.FPD, arquivo_nome="old.xlsx", ok=True
        )
        RelatorioFPD.objects.create(
            lote=lote_velho,
            parceiro=self.pdv,
            pdv_nome=self.pdv.nome,
            indicador=RelatorioFPD.Indicador.SPD,
            segmento=RelatorioFPD.Segmento.TODOS,
            percentual=99,
            total_faturas=1000,
            total_abertas=990,
            detalhes={
                "meses": [
                    {
                        "mes": "Set/2026",
                        "mes_yyyymm": "202609",
                        "total": 1000,
                        "abertas": 990,
                        "pagas": 10,
                        "perc_aberto": 99.0,
                        "faixas": {},
                    }
                ]
            },
        )
        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.FPD, arquivo_nome="c.xlsx", ok=True
        )
        # Competência 202611 → safra que fecha = 202609 (set/2026)
        RelatorioFPD.objects.create(
            lote=lote,
            parceiro=self.pdv,
            pdv_nome=self.pdv.nome,
            indicador=RelatorioFPD.Indicador.SPD,
            segmento=RelatorioFPD.Segmento.TODOS,
            percentual=10,
            total_faturas=100,
            total_abertas=10,
            detalhes={
                "meses": [
                    {
                        "mes": "Set/2026",
                        "mes_yyyymm": "202609",
                        "total": 100,
                        "abertas": 10,
                        "pagas": 90,
                        "perc_aberto": 10.0,
                        "faixas": {},
                    },
                    {
                        "mes": "Nov/2026",
                        "mes_yyyymm": "202611",
                        "total": 50,
                        "abertas": 40,
                        "pagas": 10,
                        "perc_aberto": 80.0,
                        "faixas": {},
                    },
                ]
            },
        )
        RelatorioFPD.objects.create(
            lote=lote,
            parceiro=outro,
            pdv_nome=outro.nome,
            indicador=RelatorioFPD.Indicador.SPD,
            segmento=RelatorioFPD.Segmento.TODOS,
            percentual=20,
            total_faturas=100,
            total_abertas=20,
            detalhes={
                "meses": [
                    {
                        "mes": "Set/2026",
                        "mes_yyyymm": "202609",
                        "total": 100,
                        "abertas": 20,
                        "pagas": 80,
                        "perc_aberto": 20.0,
                        "faixas": {},
                    }
                ]
            },
        )
        RelatorioFPD.objects.create(
            lote=lote,
            parceiro=self.pdv,
            pdv_nome=self.pdv.nome,
            indicador=RelatorioFPD.Indicador.FPD,
            segmento=RelatorioFPD.Segmento.TODOS,
            percentual=5,
            total_faturas=200,
            total_abertas=10,
            detalhes={
                "meses": [
                    {
                        "mes": "Set/2026",
                        "mes_yyyymm": "202609",
                        "total": 200,
                        "abertas": 10,
                        "pagas": 190,
                        "perc_aberto": 5.0,
                        "faixas": {},
                    }
                ]
            },
        )
        from datetime import datetime, timezone as dt_tz

        from gestao.models import VendaOSAB

        # VL = abertura nov; Gross = fechamento nov + Concluído (regra da msg OSAB)
        for i in range(10):
            VendaOSAB.objects.create(
                pedido=f"VL{i}",
                pdv_nome=self.pdv.nome,
                parceiro=self.pdv,
                data_abertura=datetime(2026, 11, 5, tzinfo=dt_tz.utc),
                situacao="Em andamento",
            )
        for i in range(7):
            VendaOSAB.objects.create(
                pedido=f"GR{i}",
                pdv_nome=self.pdv.nome,
                parceiro=self.pdv,
                data_abertura=datetime(2026, 10, 1, tzinfo=dt_tz.utc),
                data_fechamento=datetime(2026, 11, 10, tzinfo=dt_tz.utc),
                situacao="Concluído",
            )
        out = sincronizar_avaliacoes(self.competencia)
        self.competencia.refresh_from_db()
        # SPD safra set/26 = (10+20)/200=15%; FPD=10/200=5%; Aprov=7/10=70%
        self.assertEqual(self.competencia.canal_spd, 15.0)
        self.assertEqual(self.competencia.canal_fpd, 5.0)
        self.assertEqual(self.competencia.canal_aproveitamento, 70.0)
        self.assertTrue(out["canal"]["atualizado"])

    def test_match_manual_e_portal_equipe(self):
        from tickets.bko_service import aplicar_pontos, sincronizar_avaliacoes

        sincronizar_avaliacoes(self.competencia)
        av = BkoAvaliacaoParceiro.objects.get(
            competencia=self.competencia, parceiro=self.pdv
        )
        av.match_pct = 88.0
        av.origem_match = BkoAvaliacaoParceiro.Origem.MANUAL
        av.churn_m3_vol_pct = 4.0
        av.origem_churn = BkoAvaliacaoParceiro.Origem.MANUAL
        aplicar_pontos(av, self.competencia)
        av.save()

        self.client.force_login(self.spec)
        r = self.client.get(reverse("bko_portal") + "?anomes=202611")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Projeto BKO")
        self.assertContains(r, self.pdv.nome)

    def test_pdv_ve_somente_proprio_scorecard(self):
        from unittest.mock import patch

        from tickets.models import ContaAcesso

        User = get_user_model()
        user_pdv = User.objects.create_user("pdv_bko", "pdv@x.com", "x")
        ContaAcesso.objects.update_or_create(
            user=user_pdv, defaults={"must_change_password": False}
        )
        self.pdv.usuario = user_pdv
        self.pdv.save(update_fields=["usuario"])
        BkoAvaliacaoParceiro.objects.create(
            competencia=self.competencia,
            parceiro=self.pdv,
            spd_pct=5,
            fpd_pct=8,
            match_pct=90,
            aproveitamento_pct=80,
            churn_m3_vol_pct=3,
            aderencia_pct=100,
            faixa=BkoAvaliacaoParceiro.Faixa.EXCELENTE,
            completo=True,
        )
        self.competencia.status = BkoCompetencia.Status.FECHADA
        self.competencia.save(update_fields=["status"])
        self.client.force_login(user_pdv)
        with patch("tickets.middleware.deve_confirmar_comunicado", return_value=False):
            r = self.client.get(reverse("bko_portal"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Aderência")
        self.assertContains(r, "100")
        self.assertNotContains(r, "Ranking PDVs")

    def test_import_match_serasa(self):
        from tickets.bko_service import importar_match_serasa, sincronizar_avaliacoes

        sincronizar_avaliacoes(self.competencia)
        out = importar_match_serasa(
            self.competencia,
            [{"codigo_pdv": "BKO1", "match_pct": "91.5"}],
        )
        self.assertEqual(out["ok"], 1)
        av = BkoAvaliacaoParceiro.objects.get(
            competencia=self.competencia, parceiro=self.pdv
        )
        self.assertEqual(av.match_pct, 91.5)
        self.assertEqual(av.origem_match, BkoAvaliacaoParceiro.Origem.MANUAL)

    def test_portal_inicio_mostra_card_bko(self):
        self.client.force_login(self.spec)
        r = self.client.get(reverse("portal_inicio"))
        self.assertContains(r, reverse("bko_portal"))
        self.assertContains(r, "Projeto BKO")

    def test_situacao_bko_entrar_sair_participa(self):
        from tickets.bko_service import (
            SITUACAO_ENTRAR,
            SITUACAO_FORA,
            SITUACAO_PARTICIPA,
            SITUACAO_SAIR,
            situacao_bko,
        )
        from tickets.models import BkoAvaliacaoParceiro

        F = BkoAvaliacaoParceiro.Faixa
        self.assertEqual(situacao_bko(False, F.EXCELENTE), SITUACAO_ENTRAR)
        self.assertEqual(situacao_bko(False, F.ADEQUADO), SITUACAO_ENTRAR)
        self.assertEqual(situacao_bko(False, F.ATENCAO), SITUACAO_FORA)
        self.assertEqual(situacao_bko(True, F.ADEQUADO), SITUACAO_PARTICIPA)
        self.assertEqual(situacao_bko(True, F.GRAVE), SITUACAO_SAIR)
        self.assertEqual(situacao_bko(True, F.CRITICO), SITUACAO_SAIR)
        self.assertEqual(situacao_bko(True, F.PENDENTE), SITUACAO_PARTICIPA)

    def test_sync_cria_avaliacao_para_pdv_sem_flag_bko(self):
        from tickets.bko_service import sincronizar_avaliacoes

        candidato = Parceiro.objects.create(
            codigo_pdv="BKO_CAND",
            nome="PDV Candidato",
            especialista=self.spec,
            bko_ativo=False,
        )
        sincronizar_avaliacoes(self.competencia)
        self.assertTrue(
            BkoAvaliacaoParceiro.objects.filter(
                competencia=self.competencia, parceiro=candidato
            ).exists()
        )

    def test_especialista_so_ve_propria_carteira(self):
        User = get_user_model()
        outro_spec = User.objects.create_user(
            "spec_bko_outro", "spec.outro@x.com", "x", is_staff=True, first_name="Outro"
        )
        PerfilStaff.objects.create(user=outro_spec, papel=PerfilStaff.Papel.ESPECIALISTA)
        pdv_outro = Parceiro.objects.create(
            codigo_pdv="BKO_OUTRO",
            nome="PDV De Outro Spec",
            especialista=outro_spec,
            bko_ativo=True,
        )
        BkoAvaliacaoParceiro.objects.create(
            competencia=self.competencia,
            parceiro=self.pdv,
            aderencia_pct=90,
            faixa=BkoAvaliacaoParceiro.Faixa.EXCELENTE,
            completo=True,
        )
        BkoAvaliacaoParceiro.objects.create(
            competencia=self.competencia,
            parceiro=pdv_outro,
            aderencia_pct=95,
            faixa=BkoAvaliacaoParceiro.Faixa.EXCELENTE,
            completo=True,
        )

        self.client.force_login(self.spec)
        r = self.client.get(
            reverse("bko_portal") + "?anomes=202611&situacao=todos"
        )
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, self.pdv.nome)
        self.assertContains(r, "sua carteira")
        self.assertNotContains(r, pdv_outro.nome)
        # Especialista não pode forçar visão ampla
        r_ampla = self.client.get(
            reverse("bko_portal") + "?anomes=202611&situacao=todos&escopo=ampla"
        )
        self.assertNotContains(r_ampla, pdv_outro.nome)

        self.client.force_login(outro_spec)
        r2 = self.client.get(
            reverse("bko_portal") + "?anomes=202611&situacao=todos"
        )
        self.assertEqual(r2.status_code, 200)
        self.assertContains(r2, pdv_outro.nome)
        self.assertNotContains(r2, self.pdv.nome)

    def test_gestor_default_meus_e_pode_ampla(self):
        User = get_user_model()
        gestor = User.objects.create_user(
            "gestor_bko", "gestor.bko@x.com", "x", is_staff=True, first_name="Gestor"
        )
        PerfilStaff.objects.create(user=gestor, papel=PerfilStaff.Papel.GESTOR)
        pdv_gestor = Parceiro.objects.create(
            codigo_pdv="BKO_GES",
            nome="PDV Do Gestor",
            especialista=gestor,
            bko_ativo=True,
        )
        BkoAvaliacaoParceiro.objects.create(
            competencia=self.competencia,
            parceiro=self.pdv,
            aderencia_pct=90,
            faixa=BkoAvaliacaoParceiro.Faixa.EXCELENTE,
            completo=True,
        )
        BkoAvaliacaoParceiro.objects.create(
            competencia=self.competencia,
            parceiro=pdv_gestor,
            aderencia_pct=80,
            faixa=BkoAvaliacaoParceiro.Faixa.ADEQUADO,
            completo=True,
        )

        self.client.force_login(gestor)
        r_meus = self.client.get(
            reverse("bko_portal") + "?anomes=202611&situacao=todos"
        )
        self.assertContains(r_meus, pdv_gestor.nome)
        self.assertContains(r_meus, "sua carteira")
        self.assertNotContains(r_meus, self.pdv.nome)

        r_ampla = self.client.get(
            reverse("bko_portal") + "?anomes=202611&situacao=todos&escopo=ampla"
        )
        self.assertContains(r_ampla, pdv_gestor.nome)
        self.assertContains(r_ampla, self.pdv.nome)
        self.assertContains(r_ampla, "visão ampla")

    def test_ranking_filtro_entrar_lista_elegivel(self):
        from tickets.bko_service import aplicar_pontos, sincronizar_avaliacoes

        candidato = Parceiro.objects.create(
            codigo_pdv="BKO_ENT",
            nome="PDV Qualifica Entrar",
            especialista=self.spec,
            bko_ativo=False,
        )
        sincronizar_avaliacoes(self.competencia)
        # Sync sobrescreve μ/σ; restaura a régua da Matriz para o teste de faixa.
        self.competencia.estatisticas_z = {
            "spd": {"media": 19.6, "desvio": 7.6, "n": 140},
            "fpd": {"media": 12.7, "desvio": 5.3, "n": 140},
            "match": {"media": 51.3, "desvio": 13.2, "n": 140},
            "aproveitamento": {"media": 77.8, "desvio": 9.3, "n": 140},
            "churn": {"media": 3.3, "desvio": 1.9, "n": 140},
            "score_g": {"media": 0.0, "desvio": 0.5, "n": 140},
        }
        self.competencia.save(update_fields=["estatisticas_z"])
        self.competencia.refresh_from_db()

        av_cand = BkoAvaliacaoParceiro.objects.get(
            competencia=self.competencia, parceiro=candidato
        )
        av_cand.spd_pct = 5.0
        av_cand.fpd_pct = 8.0
        av_cand.match_pct = 90.0
        av_cand.aproveitamento_pct = 80.0
        av_cand.churn_m3_vol_pct = 3.0
        aplicar_pontos(
            av_cand,
            self.competencia,
            score_g=-0.8,
            media_g=0.0,
            desvio_g=0.5,
            vb_media=50.0,
        )
        av_cand.save()
        self.assertEqual(av_cand.faixa, BkoAvaliacaoParceiro.Faixa.EXCELENTE)

        av_part = BkoAvaliacaoParceiro.objects.get(
            competencia=self.competencia, parceiro=self.pdv
        )
        av_part.spd_pct = 5.0
        av_part.fpd_pct = 8.0
        av_part.match_pct = 90.0
        av_part.aproveitamento_pct = 80.0
        av_part.churn_m3_vol_pct = 3.0
        aplicar_pontos(
            av_part,
            self.competencia,
            score_g=-0.8,
            media_g=0.0,
            desvio_g=0.5,
            vb_media=50.0,
        )
        av_part.save()

        self.client.force_login(self.spec)
        r_default = self.client.get(reverse("bko_portal") + "?anomes=202611")
        self.assertEqual(r_default.status_code, 200)
        self.assertContains(r_default, self.pdv.nome)
        # Default = participa: candidato elegível a entrar não está como participante.
        self.assertContains(r_default, "Participa")

        r_entrar = self.client.get(
            reverse("bko_portal") + "?anomes=202611&situacao=entrar"
        )
        self.assertEqual(r_entrar.status_code, 200)
        self.assertContains(r_entrar, candidato.nome)
        self.assertContains(r_entrar, "Qualifica para entrar")
        self.assertContains(r_entrar, "Incluir no BKO")
        # Participante (PDV BKO) não aparece na tabela filtrada "entrar"
        # (pode constar só na msg ranking da carteira).
        self.assertNotContains(r_entrar, 'data-bko-ver-titulo="PDV BKO"')

