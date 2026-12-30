"""Ausência de especialista (férias/day off) com cobertura na fila de outro especialista."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .acesso import tickets_visiveis
from .forms import EspecialistaForm
from .models import CoberturaParceiro, Parceiro, PerfilStaff, Ticket, TipoDemanda
from .tests import STORAGES_TESTE


@override_settings(STORAGES=STORAGES_TESTE)
class AusenciaCoberturaTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_user(
            "admin_aus", "adm@x.com", "x", is_staff=True, first_name="Admin"
        )
        self.ana = User.objects.create_user(
            "ana_aus", "ana@x.com", "x", is_staff=True, first_name="Ana"
        )
        self.bruno = User.objects.create_user(
            "bruno_aus", "bruno@x.com", "x", is_staff=True, first_name="Bruno"
        )
        self.carla = User.objects.create_user(
            "carla_aus", "carla@x.com", "x", is_staff=True, first_name="Carla"
        )
        PerfilStaff.objects.create(user=self.admin, papel=PerfilStaff.Papel.GESTOR)
        for u in (self.ana, self.bruno, self.carla):
            PerfilStaff.objects.create(
                user=u, papel=PerfilStaff.Papel.ESPECIALISTA, gerencia="MG INTERIOR"
            )
        self.pdv_ana = Parceiro.objects.create(
            codigo_pdv="B1", nome="PDV Ana", especialista=self.ana
        )
        self.pdv_bruno = Parceiro.objects.create(
            codigo_pdv="B2", nome="PDV Bruno", especialista=self.bruno
        )
        self.pdv_carla = Parceiro.objects.create(
            codigo_pdv="B3", nome="PDV Carla", especialista=self.carla
        )
        self.t_ana = Ticket.objects.create(
            parceiro=self.pdv_ana, tipo=TipoDemanda.RESET_SENHA, tt="TA"
        )
        self.t_bruno = Ticket.objects.create(
            parceiro=self.pdv_bruno, tipo=TipoDemanda.RESET_SENHA, tt="TB"
        )
        self.t_carla = Ticket.objects.create(
            parceiro=self.pdv_carla, tipo=TipoDemanda.RESET_SENHA, tt="TC"
        )

    def _ausentar(self, user, cobertura, **extra):
        perfil = user.perfil_staff
        perfil.ausente = True
        perfil.cobertura = cobertura
        for k, v in extra.items():
            setattr(perfil, k, v)
        perfil.save()

    def _protocolos(self, response):
        return {t.protocolo for t in response.context["tickets"]}

    def test_sem_ausencia_cada_um_ve_so_os_seus(self):
        self.client.force_login(self.bruno)
        r = self.client.get(reverse("fila"))
        self.assertEqual(self._protocolos(r), {self.t_bruno.protocolo})

    def test_ausente_cai_na_fila_de_quem_cobre(self):
        self._ausentar(self.ana, self.bruno, ausencia_motivo="ferias")
        self.client.force_login(self.bruno)
        r = self.client.get(reverse("fila"))
        self.assertEqual(
            self._protocolos(r), {self.t_ana.protocolo, self.t_bruno.protocolo}
        )
        self.assertContains(r, "Cobertura · Ana")
        self.assertContains(r, "está cobrindo")
        parceiros = set(r.context["form"].fields["parceiro"].queryset.values_list("nome", flat=True))
        self.assertEqual(parceiros, {"PDV Ana", "PDV Bruno"})

    def test_ausente_continua_sendo_o_especialista(self):
        self._ausentar(self.ana, self.bruno)
        self.pdv_ana.refresh_from_db()
        self.assertEqual(self.pdv_ana.especialista_id, self.ana.pk)
        self.client.force_login(self.ana)
        r = self.client.get(reverse("fila"))
        self.assertEqual(self._protocolos(r), {self.t_ana.protocolo})

    def test_terceiro_nao_recebe_a_cobertura(self):
        self._ausentar(self.ana, self.bruno)
        self.client.force_login(self.carla)
        r = self.client.get(reverse("fila"))
        self.assertEqual(self._protocolos(r), {self.t_carla.protocolo})

    def test_cobertura_vencida_nao_vale(self):
        ontem = timezone.localdate() - timedelta(days=1)
        self._ausentar(self.ana, self.bruno, ausente_ate=ontem)
        self.client.force_login(self.bruno)
        r = self.client.get(reverse("fila"))
        self.assertEqual(self._protocolos(r), {self.t_bruno.protocolo})

    def test_cobertura_no_ultimo_dia_ainda_vale(self):
        self._ausentar(self.ana, self.bruno, ausente_ate=timezone.localdate())
        self.client.force_login(self.bruno)
        r = self.client.get(reverse("fila"))
        self.assertIn(self.t_ana.protocolo, self._protocolos(r))

    def test_desmarcar_ausente_encerra_cobertura(self):
        self._ausentar(self.ana, self.bruno)
        perfil = self.ana.perfil_staff
        perfil.ausente = False
        perfil.save()
        self.client.force_login(self.bruno)
        r = self.client.get(reverse("fila"))
        self.assertEqual(self._protocolos(r), {self.t_bruno.protocolo})

    def test_tickets_visiveis_inclui_cobertura(self):
        self._ausentar(self.ana, self.bruno)
        ids = set(tickets_visiveis(self.bruno).values_list("pk", flat=True))
        self.assertEqual(ids, {self.t_ana.pk, self.t_bruno.pk})

    def test_form_exige_cobertura_quando_ausente(self):
        form = EspecialistaForm(
            {
                "first_name": "Ana",
                "username": "ana_aus",
                "papel": PerfilStaff.Papel.ESPECIALISTA,
                "ausente": "on",
            },
            instance=self.ana,
        )
        self.assertFalse(form.is_valid())
        self.assertIn("cobertura", form.errors)

    def test_form_nao_permite_cobrir_a_si_mesmo(self):
        form = EspecialistaForm(
            {
                "first_name": "Ana",
                "username": "ana_aus",
                "papel": PerfilStaff.Papel.ESPECIALISTA,
                "ausente": "on",
                "cobertura": self.ana.pk,
            },
            instance=self.ana,
        )
        self.assertFalse(form.is_valid())
        self.assertIn("cobertura", form.errors)

    def test_admin_marca_ausencia_pelo_cadastro(self):
        self.client.force_login(self.admin)
        ate = timezone.localdate() + timedelta(days=10)
        r = self.client.post(
            reverse("especialista_editar", args=[self.ana.pk]),
            {
                "first_name": "Ana",
                "username": "ana_aus",
                "is_active": "on",
                "papel": PerfilStaff.Papel.ESPECIALISTA,
                "fte": "1.00",
                "tipo_destino_mascara": PerfilStaff.TipoDestinoMascara.PROPRIO,
                "ausente": "on",
                "ausencia_motivo": PerfilStaff.MotivoAusencia.FERIAS,
                "ausente_ate": ate.isoformat(),
                "cobertura": self.bruno.pk,
            },
        )
        self.assertEqual(r.status_code, 302)
        perfil = PerfilStaff.objects.get(user=self.ana)
        self.assertTrue(perfil.ausente)
        self.assertEqual(perfil.cobertura_id, self.bruno.pk)
        self.assertEqual(perfil.ausente_ate, ate)
        self.assertTrue(perfil.ausencia_vigente())

        lista = self.client.get(reverse("especialistas"))
        self.assertContains(lista, "Ausente")
        self.assertContains(lista, "Cobertura: Bruno")

    def test_admin_desmarca_ausencia_limpa_dados(self):
        self._ausentar(self.ana, self.bruno, ausencia_motivo="ferias")
        self.client.force_login(self.admin)
        r = self.client.post(
            reverse("especialista_editar", args=[self.ana.pk]),
            {
                "first_name": "Ana",
                "username": "ana_aus",
                "is_active": "on",
                "papel": PerfilStaff.Papel.ESPECIALISTA,
                "fte": "1.00",
                "tipo_destino_mascara": PerfilStaff.TipoDestinoMascara.PROPRIO,
            },
        )
        self.assertEqual(r.status_code, 302)
        perfil = PerfilStaff.objects.get(user=self.ana)
        self.assertFalse(perfil.ausente)
        self.assertIsNone(perfil.cobertura_id)
        self.assertEqual(perfil.ausencia_motivo, "")
        self.assertFalse(CoberturaParceiro.objects.filter(perfil=perfil).exists())

    def test_admin_divide_cobertura_entre_parceiros(self):
        pdv_ana_2 = Parceiro.objects.create(
            codigo_pdv="B4", nome="PDV Ana 2", especialista=self.ana
        )
        t_ana_2 = Ticket.objects.create(
            parceiro=pdv_ana_2, tipo=TipoDemanda.RESET_SENHA, tt="TA2"
        )
        self.client.force_login(self.admin)
        r = self.client.post(
            reverse("especialista_editar", args=[self.ana.pk]),
            {
                "first_name": "Ana",
                "username": "ana_aus",
                "is_active": "on",
                "papel": PerfilStaff.Papel.ESPECIALISTA,
                "fte": "1.00",
                "tipo_destino_mascara": PerfilStaff.TipoDestinoMascara.PROPRIO,
                "ausente": "on",
                "ausencia_motivo": PerfilStaff.MotivoAusencia.FERIAS,
                f"cobertura_parceiro_{self.pdv_ana.pk}": self.bruno.pk,
                f"cobertura_parceiro_{pdv_ana_2.pk}": self.carla.pk,
            },
        )
        self.assertEqual(r.status_code, 302)
        perfil = PerfilStaff.objects.get(user=self.ana)
        self.assertTrue(perfil.ausencia_vigente())
        self.assertEqual(
            CoberturaParceiro.objects.get(perfil=perfil, parceiro=self.pdv_ana).cobertura_id,
            self.bruno.pk,
        )
        self.assertEqual(
            CoberturaParceiro.objects.get(perfil=perfil, parceiro=pdv_ana_2).cobertura_id,
            self.carla.pk,
        )
        self.pdv_ana.refresh_from_db()
        pdv_ana_2.refresh_from_db()
        self.assertEqual(self.pdv_ana.especialista_id, self.ana.pk)
        self.assertEqual(pdv_ana_2.especialista_id, self.ana.pk)

        self.client.force_login(self.bruno)
        fila_bruno = self.client.get(reverse("fila"))
        self.assertEqual(
            self._protocolos(fila_bruno),
            {self.t_ana.protocolo, self.t_bruno.protocolo},
        )
        self.assertNotIn(t_ana_2.protocolo, self._protocolos(fila_bruno))
        self.assertContains(fila_bruno, "Cobertura · Ana")

        self.client.force_login(self.carla)
        fila_carla = self.client.get(reverse("fila"))
        self.assertEqual(
            self._protocolos(fila_carla),
            {t_ana_2.protocolo, self.t_carla.protocolo},
        )
        self.assertNotIn(self.t_ana.protocolo, self._protocolos(fila_carla))

        self.client.force_login(self.admin)
        lista = self.client.get(reverse("especialistas"))
        self.assertContains(lista, "Cobertura: Bruno, Carla")

    def test_form_exige_cobertura_de_cada_parceiro_sem_padrao(self):
        form = EspecialistaForm(
            {
                "first_name": "Ana",
                "username": "ana_aus",
                "papel": PerfilStaff.Papel.ESPECIALISTA,
                "ausente": "on",
            },
            instance=self.ana,
        )
        self.assertFalse(form.is_valid())
        self.assertTrue(form.non_field_errors() or form.errors.get("cobertura"))
