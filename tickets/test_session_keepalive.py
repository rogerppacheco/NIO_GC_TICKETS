# -*- coding: utf-8 -*-
"""Keep-alive da sessão não deve virar destino pós-login."""
from __future__ import annotations

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from tickets.middleware import next_seguro_pos_login
from tickets.models import ContaAcesso, PerfilStaff


class SessionKeepAliveTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.spec = User.objects.create_user(
            "ka-spec", password="senha-ok-1234", first_name="Spec"
        )
        PerfilStaff.objects.create(user=self.spec, papel=PerfilStaff.Papel.ESPECIALISTA)
        ContaAcesso.objects.get_or_create(
            user=self.spec, defaults={"must_change_password": False}
        )

    def test_next_seguro_ignora_keep_alive(self):
        self.assertIsNone(next_seguro_pos_login("/session/keep-alive/"))
        self.assertIsNone(next_seguro_pos_login("/session/keep-alive/?x=1"))
        self.assertEqual(next_seguro_pos_login("/abrir/inicio/"), "/abrir/inicio/")
        self.assertEqual(
            next_seguro_pos_login("/plano-operacao/painel/?escopo=todos"),
            "/plano-operacao/painel/?escopo=todos",
        )

    def test_keep_alive_anonimo_retorna_401_sem_next(self):
        r = self.client.get(
            reverse("session_keep_alive"),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(r.status_code, 401)
        self.assertNotIn("HX-Redirect", r)

        r2 = self.client.get(reverse("session_keep_alive"))
        self.assertEqual(r2.status_code, 302)
        self.assertEqual(r2["Location"], reverse("login"))
        self.assertNotIn("next=", r2["Location"])

    def test_ajax_anonimo_em_api_portal_retorna_401_json(self):
        r = self.client.get(
            reverse("vertical_api_dashboard"),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(r.status_code, 401)
        self.assertIn("application/json", r["Content-Type"])
        self.assertFalse(r.json()["ok"])

    def test_login_com_next_keep_alive_vai_ao_portal(self):
        r = self.client.post(
            reverse("login") + "?next=/session/keep-alive/",
            {"username": "ka-spec", "password": "senha-ok-1234"},
        )
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], reverse("portal_inicio"))
        self.assertNotIn("keep-alive", r["Location"])
