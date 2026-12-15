# -*- coding: utf-8 -*-
"""Testes do formulário Plano de Operação Dezembro v1 (01–31)."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from datetime import datetime
from zoneinfo import ZoneInfo

from django.utils import timezone

from tickets.models import (
    CampanhaFormulario,
    Comunicado,
    ComunicadoLeitura,
    ContaAcesso,
    ContatoParceiro,
    Parceiro,
    PerfilStaff,
    PlanoOperacaoResposta,
)
from tickets.plano_operacao_service import (
    SLUG_DEZ_2026,
    SITUACAO_COMPLETO,
    SITUACAO_PARCIAL,
    SITUACAO_ZERADO,
    avaliar_preenchimento,
    chave_data,
    listar_empresarios,
    mensagem_plano_whatsapp,
    montar_painel_acompanhamento,
)


class PlanoOperacaoTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.campanha = CampanhaFormulario.objects.get(slug=SLUG_DEZ_2026)
        self.campanha.ativo = True
        self.campanha.save(update_fields=["ativo"])

        self.spec = User.objects.create_user(
            "po-spec", password="senha-ok-1234", first_name="Spec"
        )
        PerfilStaff.objects.create(user=self.spec, papel=PerfilStaff.Papel.ESPECIALISTA)

        self.spec_outro = User.objects.create_user(
            "po-spec2", password="senha-ok-1234", first_name="Outro"
        )
        PerfilStaff.objects.create(
            user=self.spec_outro, papel=PerfilStaff.Papel.ESPECIALISTA
        )

        self.gestor = User.objects.create_user(
            "po-gest", password="senha-ok-1234", first_name="Gestor", is_staff=True
        )
        PerfilStaff.objects.create(user=self.gestor, papel=PerfilStaff.Papel.GESTOR)

        self.pdv = Parceiro.objects.create(
            codigo_pdv="PO100", nome="PDV Plano", especialista=self.spec
        )
        self.contato = ContatoParceiro.objects.create(
            parceiro=self.pdv, nome="Backoffice PO", cargo="Backoffice"
        )
        self.pdv_user = User.objects.create_user(
            username=self.pdv.codigo_pdv, password="senha-pdv-ok1", first_name="Pdv"
        )
        self.pdv.usuario = self.pdv_user
        self.pdv.save(update_fields=["usuario"])
        ContaAcesso.objects.get_or_create(
            user=self.pdv_user, defaults={"must_change_password": False}
        )
        for com in Comunicado.objects.filter(ativo=True):
            ComunicadoLeitura.objects.get_or_create(
                comunicado=com,
                usuario=self.pdv_user,
                defaults={"entendeu": True, "lido_em": timezone.now()},
            )

        self.pdv_fora = Parceiro.objects.create(
            codigo_pdv="PO999", nome="PDV Fora", especialista=self.spec_outro
        )

    def _login_pdv(self):
        self.client.force_login(self.pdv_user)
        session = self.client.session
        session["contato_id"] = self.contato.id
        session.save()

    def _payload_completo(self, **extra):
        data = {
            "acoes_01_20_0_acao": "Viagem BTU",
            "acoes_01_20_0_mecanica": "4 vendedores em Montes Claros, 14 e 17/12",
            "acoes_01_20_0_previsao_vendas": "32",
            "acoes_01_20_0_responsavel": "João",
            "acoes_21_31_0_acao": "Campanha presença",
            "acoes_21_31_0_mecanica": "R$100 por 100% escala e 5 vendas",
            "acoes_21_31_0_previsao_vendas": "25",
            "acoes_21_31_0_responsavel": "Maria",
            "responsavel_nome": "Maria Silva",
            "responsavel_contato": "31999990000",
            "compromisso_confirmado": "1",
            "acao": "enviar",
        }
        for dia in self.campanha.datas_operacao():
            k = chave_data(dia)
            data[f"escala_{k}"] = "3"
            data[f"meta_{k}"] = "5"
        data.update(extra)
        return data

    def test_seed_campanha_dezembro(self):
        self.assertTrue(self.campanha.ativo)
        self.assertEqual(self.campanha.data_inicio.day, 1)
        self.assertEqual(self.campanha.data_inicio.month, 12)
        self.assertEqual(self.campanha.data_fim.day, 31)
        self.assertEqual(len(self.campanha.datas_operacao()), 31)
        self.assertEqual(len(self.campanha.datas_01_20()), 20)
        self.assertEqual(len(self.campanha.datas_21_31()), 11)

    def test_card_parceiro_quando_ativa(self):
        self._login_pdv()
        r = self.client.get(reverse("portal_parceiro"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Plano de operação")
        self.assertContains(r, reverse("plano_operacao_parceiro"))

    def test_card_parceiro_some_quando_inativa(self):
        self.campanha.ativo = False
        self.campanha.save(update_fields=["ativo"])
        self._login_pdv()
        r = self.client.get(reverse("portal_parceiro"))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, reverse("plano_operacao_parceiro"))

    def test_card_equipe(self):
        self.client.force_login(self.spec)
        r = self.client.get(reverse("portal_inicio"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Planos de operação")
        self.assertContains(r, reverse("plano_operacao_painel"))

    def test_equipe_ve_previa_do_formulario(self):
        self.client.force_login(self.spec)
        lista = self.client.get(reverse("plano_operacao_equipe"))
        self.assertEqual(lista.status_code, 200)
        self.assertContains(lista, reverse("plano_operacao_preview"))
        self.assertContains(lista, "Ver formulário")
        r = self.client.get(reverse("plano_operacao_preview"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Prévia do formulário")
        self.assertContains(r, "1. Identificação")
        self.assertContains(r, "2. Escala 01–20")
        self.assertContains(r, "3. Escala 21–31")
        self.assertContains(r, "4. Ações")
        self.assertContains(r, "5. Compromisso")
        self.assertContains(r, "01–20 · Aceleração")
        self.assertContains(r, "Compromisso do parceiro")

    def test_parceiro_envia_e_reenvia_mesmo_registro(self):
        self._login_pdv()
        r = self.client.post(reverse("plano_operacao_parceiro"), self._payload_completo())
        self.assertEqual(r.status_code, 302)
        planos = PlanoOperacaoResposta.objects.filter(
            campanha=self.campanha, parceiro=self.pdv
        )
        self.assertEqual(planos.count(), 1)
        plano = planos.get()
        self.assertEqual(plano.status, PlanoOperacaoResposta.Status.ENVIADO)
        self.assertEqual(plano.responsavel_nome, "Maria Silva")
        self.assertTrue(plano.compromisso_confirmado)
        self.assertEqual(len(plano.acoes_01_20), 1)
        self.assertEqual(plano.acoes_01_20[0]["acao"], "Viagem BTU")
        self.assertEqual(plano.acoes_21_31[0]["acao"], "Campanha presença")

        r2 = self.client.post(
            reverse("plano_operacao_parceiro"),
            self._payload_completo(responsavel_nome="Maria Atualizada"),
        )
        self.assertEqual(r2.status_code, 302)
        plano.refresh_from_db()
        self.assertEqual(
            PlanoOperacaoResposta.objects.filter(
                campanha=self.campanha, parceiro=self.pdv
            ).count(),
            1,
        )
        self.assertEqual(plano.status, PlanoOperacaoResposta.Status.REENVIADO)
        self.assertEqual(plano.responsavel_nome, "Maria Atualizada")

    def test_post_incompleto_nao_apaga_escala_nem_oferta(self):
        self._login_pdv()
        self.client.post(
            reverse("plano_operacao_parceiro"),
            self._payload_completo(acao="rascunho"),
        )
        plano = PlanoOperacaoResposta.objects.get(parceiro=self.pdv)
        dia = chave_data(self.campanha.data_inicio)
        self.assertEqual(plano.escala_diaria[dia], 3)
        self.assertEqual(plano.acoes_21_31[0]["mecanica"], "R$100 por 100% escala e 5 vendas")

        r = self.client.post(
            reverse("plano_operacao_parceiro"),
            {
                "acao": "rascunho",
                "acoes_01_20_0_acao": "Oferta revisada",
                "acoes_01_20_0_mecanica": "4 vendedores em Montes Claros",
                "acoes_01_20_0_previsao_vendas": "10",
                "acoes_01_20_0_responsavel": "João",
            },
        )
        self.assertEqual(r.status_code, 302)
        plano.refresh_from_db()
        self.assertEqual(plano.acoes_01_20[0]["acao"], "Oferta revisada")
        self.assertEqual(plano.acoes_21_31[0]["acao"], "Campanha presença")
        self.assertEqual(plano.escala_diaria[dia], 3)
        self.assertEqual(plano.metas_vb_du[dia], 5)
        self.assertEqual(plano.responsavel_nome, "Maria Silva")
        self.assertTrue(plano.compromisso_confirmado)

    def test_autosave_grava_oferta_sem_recarregar(self):
        self._login_pdv()
        r = self.client.post(
            reverse("plano_operacao_parceiro"),
            {
                "autosave": "1",
                "acao": "rascunho",
                "acoes_21_31_0_acao": "Oferta 21-31",
                "acoes_21_31_0_mecanica": "R$ 100 para quem cumprir a escala",
                "acoes_21_31_0_previsao_vendas": "25",
                "acoes_21_31_0_responsavel": "Maria",
            },
            HTTP_X_PLANO_AUTOSAVE="1",
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["ok"], True)
        plano = PlanoOperacaoResposta.objects.get(parceiro=self.pdv)
        self.assertEqual(plano.status, PlanoOperacaoResposta.Status.RASCUNHO)
        self.assertEqual(plano.acoes_21_31[0]["acao"], "Oferta 21-31")
        self.assertEqual(plano.acoes_01_20, [])

    def test_campanha_inativa_bloqueia_parceiro(self):
        self.campanha.ativo = False
        self.campanha.save(update_fields=["ativo"])
        self._login_pdv()
        r = self.client.get(reverse("plano_operacao_parceiro"))
        self.assertEqual(r.status_code, 302)
        self.assertTrue(
            "/abrir/inicio/" in r["Location"] or reverse("portal_parceiro") in r["Location"]
        )

    def test_especialista_devolutiva_e_aprimorar_sem_travar(self):
        self._login_pdv()
        self.client.post(reverse("plano_operacao_parceiro"), self._payload_completo())
        plano = PlanoOperacaoResposta.objects.get(parceiro=self.pdv)

        self.client.force_login(self.spec)
        r = self.client.post(
            reverse("plano_operacao_revisar", args=[plano.pk]),
            {
                "acao": "ajustar",
                "parecer_especialista": "Detalhe a blitz com localidade.",
            },
        )
        self.assertEqual(r.status_code, 302)
        plano.refresh_from_db()
        self.assertEqual(plano.status, PlanoOperacaoResposta.Status.AJUSTAR)

        self._login_pdv()
        self.client.post(reverse("plano_operacao_parceiro"), self._payload_completo())
        plano.refresh_from_db()
        self.assertEqual(plano.status, PlanoOperacaoResposta.Status.REENVIADO)

        self.client.force_login(self.spec)
        r2 = self.client.post(
            reverse("plano_operacao_revisar", args=[plano.pk]),
            {"acao": "devolutiva", "parecer_especialista": "Plano coerente, seguir."},
        )
        self.assertEqual(r2.status_code, 302)
        plano.refresh_from_db()
        self.assertEqual(plano.status, PlanoOperacaoResposta.Status.REENVIADO)
        self.assertIn("Plano coerente", plano.parecer_especialista)

        # v1: sem trava — parceiro ainda edita após devolutiva
        self._login_pdv()
        r3 = self.client.post(
            reverse("plano_operacao_parceiro"),
            self._payload_completo(responsavel_nome="Maria Editavel"),
        )
        self.assertEqual(r3.status_code, 302)
        plano.refresh_from_db()
        self.assertEqual(plano.responsavel_nome, "Maria Editavel")

    def test_checkpoint_e_reforco_18_12(self):
        self._login_pdv()
        self.client.post(reverse("plano_operacao_parceiro"), self._payload_completo())
        plano = PlanoOperacaoResposta.objects.get(parceiro=self.pdv)

        self.client.force_login(self.spec)
        r = self.client.post(
            reverse("plano_operacao_revisar", args=[plano.pk]),
            {
                "acao": "salvar_checkpoint",
                "parecer_especialista": "Checkpoint ok",
                "checkpoint_vb_01_20_compromisso": "100",
                "checkpoint_vb_01_20_realizado": "80",
                "checkpoint_vb_01_20_gap": "20",
                "checkpoint_vb_01_20_reacao": "Blitz extra 22/12",
                "reforco_lideranca_presente": "sim",
                "reforco_escala_apresentada": "nao",
            },
        )
        self.assertEqual(r.status_code, 302)
        plano.refresh_from_db()
        self.assertEqual(plano.checkpoint["vb_01_20"]["compromisso"], "100")
        self.assertEqual(plano.checkpoint["vb_01_20"]["reacao"], "Blitz extra 22/12")
        self.assertEqual(plano.reforco_18_12["lideranca_presente"], "sim")
        self.assertEqual(plano.reforco_18_12["escala_apresentada"], "nao")

        detalhe = self.client.get(reverse("plano_operacao_detalhe", args=[plano.pk]))
        self.assertEqual(detalhe.status_code, 200)
        self.assertContains(detalhe, "Checkpoint pré-21–31")
        self.assertContains(detalhe, "Reforço com a equipe")
        self.assertContains(detalhe, "100")

    def test_especialista_nao_ve_pdv_fora_da_carteira(self):
        plano = PlanoOperacaoResposta.objects.create(
            campanha=self.campanha,
            parceiro=self.pdv_fora,
            status=PlanoOperacaoResposta.Status.ENVIADO,
            responsavel_nome="X",
        )
        self.client.force_login(self.spec)
        r = self.client.get(reverse("plano_operacao_equipe"))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "PDV Fora")
        r2 = self.client.get(reverse("plano_operacao_detalhe", args=[plano.pk]))
        self.assertEqual(r2.status_code, 404)

    def test_avaliar_preenchimento_zerado_parcial_completo(self):
        self.assertEqual(
            avaliar_preenchimento(None, self.campanha)["situacao"],
            SITUACAO_ZERADO,
        )
        plano = PlanoOperacaoResposta.objects.create(
            campanha=self.campanha,
            parceiro=self.pdv,
            status=PlanoOperacaoResposta.Status.RASCUNHO,
            escala_diaria={chave_data(self.campanha.data_inicio): 2},
            metas_vb_du={chave_data(self.campanha.data_inicio): 4},
        )
        parcial = avaliar_preenchimento(plano, self.campanha)
        self.assertEqual(parcial["situacao"], SITUACAO_PARCIAL)
        self.assertTrue(0 < parcial["pct"] < 100)

        self._login_pdv()
        self.client.post(reverse("plano_operacao_parceiro"), self._payload_completo())
        plano.refresh_from_db()
        completo = avaliar_preenchimento(plano, self.campanha)
        self.assertEqual(completo["situacao"], SITUACAO_COMPLETO)
        self.assertEqual(completo["pct"], 100)
        self.assertEqual(completo["vb_total"], 5 * 31)

    def test_painel_acompanhamento_por_especialista_e_gerencia(self):
        self.spec.perfil_staff.gerencia = "MG Interior"
        self.spec.perfil_staff.save(update_fields=["gerencia"])
        self.spec_outro.perfil_staff.gerencia = "MG Interior"
        self.spec_outro.perfil_staff.save(update_fields=["gerencia"])
        ContatoParceiro.objects.create(
            parceiro=self.pdv,
            nome="Empresário Painel",
            cargo=ContatoParceiro.Cargo.EMPRESARIO,
            telefone="31977770000",
        )
        self._login_pdv()
        self.client.post(reverse("plano_operacao_parceiro"), self._payload_completo())

        self.client.force_login(self.spec)
        r = self.client.get(reverse("plano_operacao_painel"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Painel do plano de operação")
        self.assertContains(r, "Meus parceiros")
        self.assertContains(r, "Outros especialistas")
        self.assertContains(r, "Por especialista")
        self.assertContains(r, "PO100")
        self.assertContains(r, "Completo")
        self.assertContains(r, "Empresário Painel")
        self.assertContains(r, "Agradecer no WPP")
        self.assertNotContains(r, "PDV Fora")

        painel = montar_painel_acompanhamento(self.spec, self.campanha, escopo="meus")
        self.assertEqual(painel["totais"]["pdvs"], 1)
        self.assertEqual(painel["totais"]["completos"], 1)
        self.assertEqual(painel["por_especialista"][0]["nome"], "Spec")
        self.assertEqual(painel["por_especialista"][0]["linhas"][0]["pdv"], "PO100")
        self.assertEqual(painel["por_gerencia"][0]["nome"], "MG Interior")

        outros = montar_painel_acompanhamento(self.spec, self.campanha, escopo="outros")
        self.assertEqual(outros["totais"]["pdvs"], 1)
        self.assertEqual(outros["linhas"][0]["pdv"], "PO999")
        self.assertEqual(outros["por_especialista"][0]["nome"], "Outro")

        todos = montar_painel_acompanhamento(self.spec, self.campanha, escopo="todos")
        self.assertEqual(todos["totais"]["pdvs"], 2)
        self.assertEqual({r["pdv"] for r in todos["linhas"]}, {"PO100", "PO999"})

        r_outros = self.client.get(reverse("plano_operacao_painel") + "?escopo=outros")
        self.assertEqual(r_outros.status_code, 200)
        self.assertContains(r_outros, "PDV Fora")
        self.assertContains(r_outros, "PO999")
        self.assertNotContains(r_outros, "PO100")

        r2 = self.client.get(
            reverse("plano_operacao_painel") + "?agrupar=gerencia&escopo=todos"
        )
        self.assertEqual(r2.status_code, 200)
        self.assertContains(r2, "MG Interior")
        self.assertContains(r2, "Por gerência")
        self.assertContains(r2, "Agradecer no WPP")
        self.assertContains(r2, "PO100")
        self.assertContains(r2, "PO999")

        # PDV de outra gerência não entra mesmo em "todos"
        spec_ext = get_user_model().objects.create_user(
            "po-spec-ext", password="senha-ok-1234", first_name="Externo"
        )
        PerfilStaff.objects.create(
            user=spec_ext,
            papel=PerfilStaff.Papel.ESPECIALISTA,
            gerencia="SP Capital",
        )
        Parceiro.objects.create(
            codigo_pdv="PO777", nome="PDV Outra Gerência", especialista=spec_ext
        )
        todos2 = montar_painel_acompanhamento(self.spec, self.campanha, escopo="todos")
        self.assertEqual(todos2["totais"]["pdvs"], 2)
        self.assertNotIn("PO777", {r["pdv"] for r in todos2["linhas"]})

    def test_mensagens_whatsapp_e_escolha_empresario(self):
        ContatoParceiro.objects.create(
            parceiro=self.pdv,
            nome="Dono Um",
            cargo=ContatoParceiro.Cargo.EMPRESARIO,
            telefone="31988880001",
        )
        ContatoParceiro.objects.create(
            parceiro=self.pdv,
            nome="Dono Dois",
            cargo=ContatoParceiro.Cargo.EMPRESARIO,
            telefone="31988880002",
        )
        ContatoParceiro.objects.create(
            parceiro=self.pdv,
            nome="Backoffice Sem WPP",
            cargo=ContatoParceiro.Cargo.BACKOFFICE,
            telefone="31988880003",
        )
        empresarios = listar_empresarios(self.pdv)
        self.assertEqual(len(empresarios), 2)
        self.assertEqual({e["nome"] for e in empresarios}, {"Dono Um", "Dono Dois"})

        completo = mensagem_plano_whatsapp(
            {"pdv": "PO100", "nome": "PDV Plano", "pct": 100, "situacao": SITUACAO_COMPLETO}
        )
        self.assertIn("compromisso firmado", completo["texto"])
        pendente = mensagem_plano_whatsapp(
            {"pdv": "PO100", "nome": "PDV Plano", "pct": 22, "situacao": SITUACAO_PARCIAL},
            portal_url="https://exemplo/abrir/plano-operacao/",
        )
        self.assertIn("quarta-feira", pendente["texto"])
        self.assertIn("terminar antes", pendente["texto"])
        self.assertIn("https://exemplo/abrir/plano-operacao/", pendente["texto"])

        self._login_pdv()
        self.client.post(reverse("plano_operacao_parceiro"), self._payload_completo())
        contato = ContatoParceiro.objects.get(parceiro=self.pdv, nome="Dono Um")
        self.client.force_login(self.spec)
        with patch(
            "gestao.messaging.syncwa.syncwa_configurado", return_value=True
        ), patch(
            "gestao.messaging.instancia.instancia_para_envio", return_value="inst-teste"
        ), patch(
            "gestao.messaging.syncwa.enviar_texto"
        ) as enviar:
            enviar.return_value = SimpleNamespace(ok=True, message_id="abc", error="")
            r = self.client.post(
                reverse("plano_operacao_whatsapp"),
                {
                    "parceiro_id": self.pdv.pk,
                    "contato_id": contato.pk,
                    "agrupar": "especialista",
                },
            )
        self.assertEqual(r.status_code, 302)
        self.assertIn(reverse("plano_operacao_painel"), r["Location"])
        enviar.assert_called_once()
        self.assertIn("compromisso firmado", enviar.call_args.args[1])

    def test_detalhe_mostra_plano_nio_e_gaps(self):
        from gestao.models import ConfiguracaoOSAB, VendaOSAB
        from tickets.plano_operacao_service import PESOS_VL_DEZ_2026, montar_comparativo_diario

        dia1 = self.campanha.data_inicio
        dia5 = self.campanha.data_inicio.replace(day=5)
        du = round(sum(PESOS_VL_DEZ_2026.values()), 6)
        ConfiguracaoOSAB.objects.create(
            parceiro=self.pdv,
            ano=dia1.year,
            mes=dia1.month,
            meta_vl=212,
        )
        meta_gravada = 212.0
        plano_dia1 = round(meta_gravada * PESOS_VL_DEZ_2026[1] / du, 2)
        plano_dia5 = round(meta_gravada * PESOS_VL_DEZ_2026[5] / du, 2)

        plano = PlanoOperacaoResposta.objects.create(
            campanha=self.campanha,
            parceiro=self.pdv,
            status=PlanoOperacaoResposta.Status.ENVIADO,
            responsavel_nome="Maria",
            metas_vb_du={
                chave_data(dia1): 8,
                chave_data(dia5): 3,
            },
        )
        tz = ZoneInfo("America/Sao_Paulo")
        VendaOSAB.objects.create(
            pedido="PO-REAL-1",
            pdv_nome=self.pdv.nome,
            pdv_sap=self.pdv.codigo_pdv,
            parceiro=self.pdv,
            data_abertura=datetime(dia1.year, dia1.month, dia1.day, 10, 0, tzinfo=tz),
            situacao="Concluído",
        )
        VendaOSAB.objects.create(
            pedido="PO-REAL-2",
            pdv_nome=self.pdv.nome,
            pdv_sap=self.pdv.codigo_pdv,
            parceiro=self.pdv,
            data_abertura=datetime(dia1.year, dia1.month, dia1.day, 16, 0, tzinfo=tz),
            situacao="Em andamento",
        )
        VendaOSAB.objects.create(
            pedido="PO-IGNORADA",
            pdv_nome=self.pdv.nome,
            pdv_sap=self.pdv.codigo_pdv,
            parceiro=self.pdv,
            data_abertura=datetime(dia1.year, dia1.month, dia1.day, 18, 0, tzinfo=tz),
            situacao="Draft-PAYMENT_STATUS_FAILED",
        )
        # Outro PDV no mês deixa a OSAB disponível, sem entrar no real deste parceiro.
        VendaOSAB.objects.create(
            pedido="PO-OUTRO-1",
            pdv_nome="Outro PDV",
            pdv_sap="999999",
            data_abertura=datetime(dia5.year, dia5.month, dia5.day, 11, 0, tzinfo=tz),
        )

        comparativo = montar_comparativo_diario(plano, self.campanha)
        linha1 = comparativo["por_dia"][chave_data(dia1)]
        linha5 = comparativo["por_dia"][chave_data(dia5)]
        self.assertEqual(comparativo["origem_pesos"], "base_dezembro")
        self.assertTrue(comparativo["osab_disponivel"])
        self.assertEqual(linha1["compromisso"], 8)
        self.assertEqual(linha1["plano_nio"], plano_dia1)
        self.assertEqual(linha1["real_osab"], 2)
        self.assertEqual(linha1["gap_plano"], round(2 - plano_dia1, 2))
        self.assertEqual(linha1["gap_compromisso"], round(2 - 8, 2))
        self.assertEqual(linha1["gap_promessa"], round(8 - plano_dia1, 2))
        self.assertEqual(linha5["real_osab"], 0)
        self.assertEqual(linha5["plano_nio"], plano_dia5)
        self.assertEqual(linha5["gap_plano"], round(0 - plano_dia5, 2))
        self.assertEqual(linha5["gap_compromisso"], -3)
        dia_futuro = self.campanha.data_fim
        linha_futura = comparativo["por_dia"][chave_data(dia_futuro)]
        self.assertIsNone(linha_futura["real_osab"])
        self.assertIsNone(linha_futura["gap_plano"])
        self.assertIsNone(linha_futura["gap_compromisso"])
        self.assertIsNotNone(linha_futura["plano_nio"])
        self.assertEqual(comparativo["totais"]["compromisso"], 11)
        self.assertEqual(comparativo["totais"]["real_osab"], 2)
        self.assertEqual(comparativo["corte_osab"], dia5)

        self.client.force_login(self.spec)
        r = self.client.get(reverse("plano_operacao_detalhe", args=[plano.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Plano Nio")
        self.assertContains(r, "Realizado OSAB")
        self.assertContains(r, "Gap plano")
        self.assertContains(r, "Gap compromisso")
        self.assertContains(r, "Compromisso")
        self.assertContains(r, f"{plano_dia1:.2f}".replace(".", ","))

    def test_gestor_toggle_e_export(self):
        PlanoOperacaoResposta.objects.create(
            campanha=self.campanha,
            parceiro=self.pdv,
            status=PlanoOperacaoResposta.Status.ENVIADO,
            responsavel_nome="Maria",
            escala_diaria={chave_data(self.campanha.data_inicio): 2},
            metas_vb_du={chave_data(self.campanha.data_inicio): 4},
            acoes_01_20=[{"acao": "A", "mecanica": "B", "previsao_vendas": "1", "responsavel": "R"}],
            compromisso_confirmado=True,
        )
        self.client.force_login(self.gestor)
        r = self.client.get(reverse("plano_operacao_export"))
        self.assertEqual(r.status_code, 200)
        self.assertIn(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            r["Content-Type"],
        )
        self.assertTrue(self.campanha.ativo)
        r2 = self.client.post(
            reverse("plano_operacao_toggle"),
            {"campanha_id": self.campanha.pk},
        )
        self.assertEqual(r2.status_code, 302)
        self.campanha.refresh_from_db()
        self.assertFalse(self.campanha.ativo)
