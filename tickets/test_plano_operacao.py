# -*- coding: utf-8 -*-
"""Testes do formulário Plano de Operação 21–31/dez."""
from __future__ import annotations

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from tickets.models import (
    CampanhaFormulario,
    ContatoParceiro,
    Parceiro,
    PerfilStaff,
    PlanoOperacaoResposta,
)
from tickets.plano_operacao_service import SLUG_DEZ_2026, chave_data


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
            "acoes_presenca": "Campanha de assiduidade R$50/dia, pagamento 05/01.",
            "acoes_produtividade": "Blitz no Centro 22/12 com 4 vendedores; responsável João.",
            "responsavel_nome": "Maria Silva",
            "responsavel_funcao": "Empresária",
            "responsavel_contato": "31999990000",
            "responsavel_substituto": "José — 31988880000",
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
        self.assertEqual(self.campanha.data_inicio.day, 21)
        self.assertEqual(self.campanha.data_fim.day, 31)
        self.assertEqual(len(self.campanha.datas_operacao()), 11)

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
        self.assertContains(r, reverse("plano_operacao_equipe"))

    def test_equipe_ve_previa_do_formulario(self):
        self.client.force_login(self.spec)
        lista = self.client.get(reverse("plano_operacao_equipe"))
        self.assertEqual(lista.status_code, 200)
        self.assertContains(lista, reverse("plano_operacao_preview"))
        self.assertContains(lista, "Ver formulário")
        r = self.client.get(reverse("plano_operacao_preview"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Prévia do formulário")
        self.assertContains(r, "1 e 2 · Escala e meta diária")
        self.assertContains(r, "Ações de presença")
        self.assertContains(r, "Responsável pela execução")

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

    def test_campanha_inativa_bloqueia_parceiro(self):
        self.campanha.ativo = False
        self.campanha.save(update_fields=["ativo"])
        self._login_pdv()
        r = self.client.get(reverse("plano_operacao_parceiro"))
        self.assertEqual(r.status_code, 302)
        self.assertIn("/abrir/inicio/", r["Location"])

    def test_especialista_ajusta_e_aprova(self):
        self._login_pdv()
        self.client.post(reverse("plano_operacao_parceiro"), self._payload_completo())
        plano = PlanoOperacaoResposta.objects.get(parceiro=self.pdv)

        self.client.force_login(self.spec)
        r = self.client.post(
            reverse("plano_operacao_revisar", args=[plano.pk]),
            {"acao": "ajustar", "parecer_especialista": "Detalhe a blitz com localidade."},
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
            {"acao": "aprovar", "parecer_especialista": "Ok."},
        )
        self.assertEqual(r2.status_code, 302)
        plano.refresh_from_db()
        self.assertEqual(plano.status, PlanoOperacaoResposta.Status.APROVADO)

        self._login_pdv()
        r3 = self.client.post(
            reverse("plano_operacao_parceiro"),
            self._payload_completo(responsavel_nome="Hack"),
        )
        self.assertEqual(r3.status_code, 302)
        plano.refresh_from_db()
        self.assertEqual(plano.responsavel_nome, "Maria Silva")
        self.assertEqual(plano.status, PlanoOperacaoResposta.Status.APROVADO)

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

    def test_gestor_toggle_e_export(self):
        PlanoOperacaoResposta.objects.create(
            campanha=self.campanha,
            parceiro=self.pdv,
            status=PlanoOperacaoResposta.Status.ENVIADO,
            responsavel_nome="Maria",
            escala_diaria={chave_data(self.campanha.data_inicio): 2},
            metas_vb_du={chave_data(self.campanha.data_inicio): 4},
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
