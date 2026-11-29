"""Testes de tickets — criação, validação e concorrência (select_for_update)."""
from __future__ import annotations

import pytest
from django.db import transaction
from django.urls import reverse

from tickets.forms import TicketCreateForm
from tickets.models import Ticket, TipoDemanda


@pytest.mark.django_db
def test_criar_ticket_com_sucesso(client, user_especialista, parceiro):
    """a) Criação bem-sucedida de um ticket via view autenticada."""
    client.force_login(user_especialista)
    antes = Ticket.objects.count()
    resp = client.post(
        reverse("ticket_criar"),
        {
            "parceiro": parceiro.pk,
            "tipo": TipoDemanda.OUTROS,
            "descricao": "Abertura via pytest",
            "documento_cliente": "12345678901",
        },
    )
    assert resp.status_code == 302
    assert Ticket.objects.count() == antes + 1
    criado = Ticket.objects.latest("pk")
    assert criado.parceiro_id == parceiro.pk
    assert criado.tipo == TipoDemanda.OUTROS
    assert criado.protocolo


@pytest.mark.django_db
def test_formulario_ticket_exige_campos_obrigatorios(parceiro):
    """b) Validação de formulário: parceiro e tipo são obrigatórios."""
    form_vazio = TicketCreateForm(data={})
    form_vazio.fields["parceiro"].queryset = type(parceiro).objects.filter(pk=parceiro.pk)
    assert not form_vazio.is_valid()
    assert "parceiro" in form_vazio.errors or "tipo" in form_vazio.errors

    form_ok = TicketCreateForm(
        data={
            "parceiro": parceiro.pk,
            "tipo": TipoDemanda.OUTROS,
            "descricao": "ok",
        }
    )
    form_ok.fields["parceiro"].queryset = type(parceiro).objects.filter(pk=parceiro.pk)
    assert form_ok.is_valid(), form_ok.errors


@pytest.mark.django_db(transaction=True)
def test_iniciar_tratamento_lock_nao_sobrescreve_atendente(
    ticket, user_especialista, django_user_model
):
    """c) Concorrência: segundo especialista não rouba o atendente já atribuído."""
    outro = django_user_model.objects.create_user(
        username="esp_pytest_2",
        email="esp2@example.com",
        password="x",
    )
    from tickets.models import PerfilStaff

    PerfilStaff.objects.create(user=outro, papel=PerfilStaff.Papel.ESPECIALISTA)

    with transaction.atomic():
        locked = (
            Ticket.objects.select_for_update()
            .filter(pk=ticket.pk)
            .first()
        )
        assert locked is not None
        locked.iniciar_tratamento(user_especialista)

    ticket.refresh_from_db()
    assert ticket.atendente_id == user_especialista.pk
    assert ticket.resposta_iniciada_em is not None

    # Segunda abertura (simulando race) mantém o primeiro atendente.
    with transaction.atomic():
        locked2 = Ticket.objects.select_for_update().get(pk=ticket.pk)
        locked2.iniciar_tratamento(outro)

    ticket.refresh_from_db()
    assert ticket.atendente_id == user_especialista.pk
