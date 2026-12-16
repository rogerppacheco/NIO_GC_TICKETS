"""Sincronismo OSAB não resolve/fecha tickets de tipos pós-instalação (reparo, mobilidade…)."""
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from gestao.models import VendaOSAB

from .models import (
    ConfigRespostaTipo,
    Parceiro,
    PerfilStaff,
    StatusTicket,
    Ticket,
    TipoDemanda,
    tipos_sem_sync_osab,
)
from .services import (
    fechar_tickets_osab_cancelado,
    resolver_tickets_osab_concluido,
    sincronizar_status_tickets_osab,
)
from .tests import STORAGES_TESTE


class SyncOsabPorTipoTests(TestCase):
    def setUp(self):
        self.pdv = Parceiro.objects.create(codigo_pdv="S1", nome="PDV Sync")
        VendaOSAB.objects.create(
            pedido="111", pdv_nome="PDV", situacao="Concluído", dt_ref=timezone.now()
        )
        VendaOSAB.objects.create(
            pedido="222", pdv_nome="PDV", situacao="Cancelado", dt_ref=timezone.now()
        )

    def _ticket(self, tipo, pedido="111", **kw):
        return Ticket.objects.create(parceiro=self.pdv, tipo=tipo, pedido=pedido, **kw)

    def test_padrao_reparo_e_mobilidade_nao_sincronizam(self):
        self.assertEqual(
            tipos_sem_sync_osab(),
            {TipoDemanda.REPARO.value, TipoDemanda.MOBILIDADE_5G_CHIP.value},
        )

    def test_concluido_nao_resolve_reparo_nem_mobilidade(self):
        reparo = self._ticket(TipoDemanda.REPARO)
        mobil = self._ticket(TipoDemanda.MOBILIDADE_5G_CHIP)
        status_pedido = self._ticket(TipoDemanda.STATUS_PEDIDO)

        self.assertEqual(resolver_tickets_osab_concluido(), 1)

        reparo.refresh_from_db()
        mobil.refresh_from_db()
        status_pedido.refresh_from_db()
        self.assertEqual(reparo.status, StatusTicket.NOVO)
        self.assertEqual(mobil.status, StatusTicket.NOVO)
        self.assertEqual(status_pedido.status, StatusTicket.RESOLVIDO)

    def test_cancelado_nao_fecha_reparo(self):
        reparo = self._ticket(TipoDemanda.REPARO, pedido="222")
        outro = self._ticket(TipoDemanda.STATUS_PEDIDO, pedido="222")
        self.assertEqual(fechar_tickets_osab_cancelado(), 1)
        reparo.refresh_from_db()
        outro.refresh_from_db()
        self.assertEqual(reparo.status, StatusTicket.NOVO)
        self.assertEqual(outro.status, StatusTicket.FECHADO)

    def test_sincronizar_completo_respeita_tipos(self):
        self._ticket(TipoDemanda.REPARO)
        self._ticket(TipoDemanda.REPARO, pedido="222")
        res = sincronizar_status_tickets_osab()
        self.assertEqual(res["total"], 0)

    def test_admin_liga_o_sincronismo_de_um_tipo(self):
        ConfigRespostaTipo.objects.update_or_create(
            tipo=TipoDemanda.REPARO, defaults={"sincroniza_osab": True, "campos": []}
        )
        reparo = self._ticket(TipoDemanda.REPARO)
        self.assertNotIn(TipoDemanda.REPARO.value, tipos_sem_sync_osab())
        self.assertEqual(resolver_tickets_osab_concluido(), 1)
        reparo.refresh_from_db()
        self.assertEqual(reparo.status, StatusTicket.RESOLVIDO)

    def test_admin_desliga_o_sincronismo_de_outro_tipo(self):
        ConfigRespostaTipo.objects.update_or_create(
            tipo=TipoDemanda.STATUS_PEDIDO, defaults={"sincroniza_osab": False, "campos": []}
        )
        t = self._ticket(TipoDemanda.STATUS_PEDIDO)
        self.assertEqual(resolver_tickets_osab_concluido(), 0)
        t.refresh_from_db()
        self.assertEqual(t.status, StatusTicket.NOVO)

    def test_comando_reabre_so_os_nao_tratados(self):
        nao_tratado = self._ticket(TipoDemanda.REPARO, status=StatusTicket.RESOLVIDO)
        tratado = self._ticket(
            TipoDemanda.REPARO,
            status=StatusTicket.RESOLVIDO,
            resposta_salva_em=timezone.now(),
        )
        normal = self._ticket(TipoDemanda.STATUS_PEDIDO, status=StatusTicket.RESOLVIDO)

        # Simulação não altera nada.
        out = StringIO()
        call_command("reabrir_tickets_sync_osab_indevido", stdout=out)
        nao_tratado.refresh_from_db()
        self.assertEqual(nao_tratado.status, StatusTicket.RESOLVIDO)
        self.assertIn(nao_tratado.protocolo, out.getvalue())
        self.assertNotIn(tratado.protocolo, out.getvalue())

        call_command("reabrir_tickets_sync_osab_indevido", "--aplicar", stdout=StringIO())
        for t in (nao_tratado, tratado, normal):
            t.refresh_from_db()
        self.assertEqual(nao_tratado.status, StatusTicket.NOVO)
        self.assertIsNone(nao_tratado.resolvido_em)
        self.assertEqual(tratado.status, StatusTicket.RESOLVIDO)
        self.assertEqual(normal.status, StatusTicket.RESOLVIDO)


@override_settings(STORAGES=STORAGES_TESTE)
class ConfigSyncOsabTelaTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_user("adm_sync", "a@x.com", "x", is_staff=True)
        PerfilStaff.objects.create(user=self.admin, papel=PerfilStaff.Papel.GESTOR)
        self.client.force_login(self.admin)

    def test_lista_mostra_coluna_e_reparo_desligado(self):
        r = self.client.get(reverse("config_resposta_lista"))
        self.assertContains(r, "Resolve pela OSAB")
        itens = {i["tipo"]: i for i in r.context["itens"]}
        self.assertFalse(itens[TipoDemanda.REPARO.value]["sincroniza_osab"])
        self.assertTrue(itens[TipoDemanda.STATUS_PEDIDO.value]["sincroniza_osab"])

    def test_form_liga_e_desliga(self):
        url = reverse("config_resposta_editar", args=[TipoDemanda.STATUS_PEDIDO.value])
        r = self.client.get(url)
        self.assertContains(r, "Resolver/fechar tickets deste tipo automaticamente pela OSAB")

        self.client.post(url, {})  # checkbox ausente = desligado
        cfg = ConfigRespostaTipo.objects.get(tipo=TipoDemanda.STATUS_PEDIDO)
        self.assertFalse(cfg.sincroniza_osab)
        self.assertIn(TipoDemanda.STATUS_PEDIDO.value, tipos_sem_sync_osab())

        self.client.post(url, {"sincroniza_osab": "on"})
        cfg.refresh_from_db()
        self.assertTrue(cfg.sincroniza_osab)
