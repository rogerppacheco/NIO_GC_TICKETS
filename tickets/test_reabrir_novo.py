"""Admin pode devolver um ticket para Novo pela tela de detalhe."""
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Parceiro, PerfilStaff, StatusTicket, Ticket, TipoDemanda
from .tests import STORAGES_TESTE


@override_settings(STORAGES=STORAGES_TESTE)
class ReabrirComoNovoTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_user("adm_novo", "a@x.com", "x", is_staff=True)
        self.spec = User.objects.create_user("spec_novo", "s@x.com", "x", is_staff=True)
        PerfilStaff.objects.create(user=self.admin, papel=PerfilStaff.Papel.GESTOR)
        PerfilStaff.objects.create(user=self.spec, papel=PerfilStaff.Papel.ESPECIALISTA)
        pdv = Parceiro.objects.create(codigo_pdv="N1", nome="PDV N", especialista=self.spec)
        self.ticket = Ticket.objects.create(
            parceiro=pdv,
            tipo=TipoDemanda.REPARO,
            status=StatusTicket.RESOLVIDO,
            resolvido_em=timezone.now(),
        )
        self.url = reverse("ticket_detalhe", args=[self.ticket.protocolo])

    def test_admin_ve_botao_e_volta_para_novo(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(self.url), "Voltar para Novo")
        r = self.client.post(self.url, {"action": "reabrir_novo"})
        self.assertEqual(r.status_code, 302)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, StatusTicket.NOVO)
        self.assertIsNone(self.ticket.resolvido_em)
        msg = self.ticket.mensagens.get()
        self.assertTrue(msg.interno)
        self.assertIn("Resolvido para Novo", msg.corpo)

    def test_ticket_novo_nao_mostra_botao(self):
        Ticket.objects.filter(pk=self.ticket.pk).update(status=StatusTicket.NOVO)
        self.client.force_login(self.admin)
        self.assertNotContains(self.client.get(self.url), "Voltar para Novo")

    def test_especialista_nao_ve_nem_executa(self):
        self.client.force_login(self.spec)
        self.assertNotContains(self.client.get(self.url), "Voltar para Novo")
        r = self.client.post(self.url, {"action": "reabrir_novo"})
        self.assertEqual(r.status_code, 404)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, StatusTicket.RESOLVIDO)
