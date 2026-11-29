"""
Testes E2E (Playwright) — login e formulário condicional de demanda.

Pré-requisitos (uma vez):
  pip install -r requirements.txt
  playwright install chromium

Rodar:
  pytest tests/test_e2e.py -m e2e --browser chromium
  # ou headless explícito:
  pytest tests/test_e2e.py -m e2e --browser chromium --headed
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urljoin

import pytest
from django.urls import reverse
from playwright.sync_api import Page, expect

from tickets.models import TipoDemanda

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


# ---------------------------------------------------------------------------
# Page objects / locators
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LoginPage:
    page: Page
    base_url: str

    @property
    def url(self) -> str:
        return urljoin(self.base_url, reverse("login"))

    def open(self) -> None:
        self.page.goto(self.url, wait_until="domcontentloaded")
        expect(self.page.get_by_role("heading", name="Entrar")).to_be_visible()

    def login(self, username: str, password: str) -> None:
        self.page.locator("#id_username").fill(username)
        self.page.locator("#id_password").fill(password)
        self.page.get_by_role("button", name="Entrar").click()


@dataclass(frozen=True)
class TicketCreatePage:
    page: Page
    base_url: str

    @property
    def url(self) -> str:
        return urljoin(self.base_url, reverse("ticket_criar"))

    def open(self) -> None:
        self.page.goto(self.url, wait_until="domcontentloaded")
        expect(self.page.locator("form[data-demanda-form]")).to_be_visible()

    def select_parceiro(self, *, value: str | None = None, label: str | None = None) -> None:
        select = self.page.locator("#id_parceiro")
        expect(select).to_be_visible()
        if value:
            select.select_option(value=str(value))
            return
        if label:
            select.select_option(label=label)
            return
        # Primeira opção válida (pula o blank).
        options = select.locator("option")
        count = options.count()
        for i in range(count):
            val = options.nth(i).get_attribute("value") or ""
            if val.strip():
                select.select_option(value=val)
                return
        raise AssertionError("Nenhum parceiro disponível no select.")

    def select_tipo(self, tipo_value: str) -> None:
        tipo = self.page.locator("#id_tipo")
        tipo.select_option(value=tipo_value)
        # Garante que o listener do form (divulgação progressiva) rode.
        tipo.dispatch_event("change")
        expect(tipo).to_have_value(tipo_value)

    def field_row(self, name: str):
        return self.page.locator(f'form[data-demanda-form] [data-field="{name}"]')

    def expect_field_visible(self, name: str) -> None:
        row = self.field_row(name)
        expect(row).to_be_visible(timeout=10_000)
        control = row.locator(f'[name="{name}"]').first
        expect(control).to_be_enabled()

    def expect_field_hidden(self, name: str) -> None:
        expect(self.field_row(name)).to_be_hidden()

    def fill_abrir_chamado_ti(self, *, evidencia: str) -> None:
        self.page.locator("#id_tt_vendedor").fill("TT-E2E-VENDEDOR")
        self.page.locator("#id_tt_backoffice").fill("TT-E2E-BACK")
        self.page.locator("#id_documento_cliente").fill("12345678901")
        self.page.locator("#id_solicitante_contato").fill("5531999990000")
        self.page.locator("#id_observacoes").fill("Observação E2E Playwright")
        self.page.locator("#id_descricao").fill("Descrição do chamado TI via E2E")
        self.page.locator('#id_evidencias, input[name="evidencias"]').first.set_input_files(
            evidencia
        )

    def submit_button(self):
        return self.page.locator("[data-submit-btn]")


# ---------------------------------------------------------------------------
# Cenários
# ---------------------------------------------------------------------------


def test_e2e_login_redireciona_para_area_interna(page: Page, live_server, e2e_credentials):
    """Cenário 1 — login com usuário de teste e validação de destino pós-auth."""
    login = LoginPage(page, live_server.url)
    login.open()
    login.login(e2e_credentials["username"], e2e_credentials["password"])

    # Especialista autenticado → portal_inicio (/abrir/) ou fila/dashboard.
    expect(page).to_have_url(
        re.compile(r".*/(abrir/?|fila/?|dashboard/?).*"),
        timeout=15_000,
    )
    # Shell autenticado (não deve permanecer na tela de login).
    expect(page.get_by_role("button", name="Entrar")).to_have_count(0)
    expect(page.locator(".nav, #site-nav")).to_be_visible()


def test_e2e_formulario_divulgacao_progressiva_e_submit(
    page: Page,
    live_server,
    e2e_credentials,
    parceiro_e2e,
    evidencia_png,
):
    """
    Cenário 2 — divulgação progressiva (TT do vendedor) + submit com
    anti-duplicidade (botão desabilitado) e feedback de sucesso.
    """
    # Autentica via UI (mesmo fluxo do usuário).
    login = LoginPage(page, live_server.url)
    login.open()
    login.login(e2e_credentials["username"], e2e_credentials["password"])
    expect(page).to_have_url(re.compile(r".*/(abrir|fila|dashboard)"), timeout=15_000)

    form_page = TicketCreatePage(page, live_server.url)
    form_page.open()

    # Antes do tipo: TT do vendedor oculto.
    form_page.expect_field_hidden("tt_vendedor")

    form_page.select_parceiro(value=str(parceiro_e2e.pk))
    form_page.select_tipo(TipoDemanda.ABRIR_CHAMADO_TI)

    # Divulgação progressiva: campo específico do tipo TI aparece.
    form_page.expect_field_visible("tt_vendedor")
    expect(page.locator(".demanda-panel [data-tipo-hint]")).to_contain_text(
        re.compile(r"TT|evid", re.I),
        timeout=10_000,
    )

    form_page.fill_abrir_chamado_ti(evidencia=str(evidencia_png))

    submit = form_page.submit_button()
    expect(submit).to_be_enabled()

    # Instrumenta o submit para gravar o lock anti-duplicidade (persiste em sessionStorage).
    page.evaluate(
        """() => {
          const form = document.querySelector('form[data-demanda-form]');
          const btn = form && form.querySelector('[data-submit-btn]');
          if (!form || !btn) return;
          form.addEventListener('submit', () => {
            sessionStorage.setItem('e2e_submit_lock', JSON.stringify({
              disabled: !!btn.disabled,
              busy: btn.getAttribute('aria-busy'),
              loading: btn.classList.contains('is-loading'),
              label: (btn.querySelector('.demanda-submit-label') || {}).textContent || ''
            }));
          });
        }"""
    )

    with page.expect_navigation(url=re.compile(r".*/tickets/[^/]+/?"), timeout=20_000):
        submit.click()

    lock = page.evaluate(
        "() => JSON.parse(sessionStorage.getItem('e2e_submit_lock') || '{}')"
    )
    assert lock.get("disabled") is True, f"Botão deveria travar no submit: {lock}"
    assert lock.get("busy") == "true" or lock.get("loading") is True, lock

    sucesso = page.locator(".messages li, .toast, #toast-container .toast")
    expect(sucesso.first).to_be_visible(timeout=10_000)
    expect(sucesso.first).to_contain_text(re.compile(r"Ticket|criado|Demanda", re.I))
