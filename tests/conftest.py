"""Fixtures compartilhadas (pytest-django + Playwright E2E)."""
from __future__ import annotations

import os
from pathlib import Path

# Playwright pode acionar o loop asyncio no setup; Django precisa liberar ORM sync.
os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")

import pytest
from django.contrib.auth import get_user_model
from PIL import Image

from tickets.models import ContaAcesso, Parceiro, PerfilStaff, Ticket, TipoDemanda


@pytest.fixture
def user_especialista(db):
    User = get_user_model()
    user = User.objects.create_user(
        username="esp_pytest",
        email="esp_pytest@example.com",
        password="x",
        first_name="Esp",
    )
    PerfilStaff.objects.create(user=user, papel=PerfilStaff.Papel.ESPECIALISTA)
    ContaAcesso.objects.get_or_create(user=user, defaults={"must_change_password": False})
    return user


@pytest.fixture
def e2e_credentials(db):
    """Usuário dedicado aos E2E (senha conhecida, sem troca obrigatória)."""
    User = get_user_model()
    password = "E2eTest#2026"
    user = User.objects.create_user(
        username="e2e_especialista",
        email="e2e@example.com",
        password=password,
        first_name="E2E",
    )
    PerfilStaff.objects.create(user=user, papel=PerfilStaff.Papel.ESPECIALISTA)
    ContaAcesso.objects.get_or_create(user=user, defaults={"must_change_password": False})
    return {"user": user, "username": user.username, "password": password}


@pytest.fixture
def parceiro(db, user_especialista):
    return Parceiro.objects.create(
        codigo_pdv="9001",
        nome="PDV Pytest",
        especialista=user_especialista,
        ativo=True,
    )


@pytest.fixture
def parceiro_e2e(db, e2e_credentials):
    return Parceiro.objects.create(
        codigo_pdv="9002",
        nome="PDV E2E Playwright",
        especialista=e2e_credentials["user"],
        ativo=True,
    )


@pytest.fixture
def ticket(db, parceiro, user_especialista):
    return Ticket.objects.create(
        parceiro=parceiro,
        tipo=TipoDemanda.OUTROS,
        descricao="Ticket fixture",
        atendente=None,
    )


@pytest.fixture(scope="session")
def evidencia_png(tmp_path_factory) -> Path:
    """Arquivo PNG real para o campo obrigatório de evidências."""
    path = tmp_path_factory.mktemp("e2e") / "evidencia.png"
    img = Image.new("RGB", (32, 32), color=(16, 120, 90))
    img.save(path, format="PNG")
    return path


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args):
    """Locale/viewport estáveis para asserts de UI."""
    return {
        **browser_context_args,
        "locale": "pt-BR",
        "viewport": {"width": 1280, "height": 800},
    }
