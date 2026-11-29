"""Fixtures compartilhadas (pytest-django)."""
from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model

from tickets.models import Parceiro, PerfilStaff, Ticket, TipoDemanda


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
    return user


@pytest.fixture
def parceiro(db, user_especialista):
    return Parceiro.objects.create(
        codigo_pdv="9001",
        nome="PDV Pytest",
        especialista=user_especialista,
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
