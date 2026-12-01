# -*- coding: utf-8 -*-
"""Acesso embutido à Calculadora de Wi-Fi oficial da Nio."""
from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render

WIFI_CALCULADORA_URL = "https://www.niointernet.com.br/ferramentas/calculadora-de-wifi/"


@login_required
def wifi_calculadora(request: HttpRequest) -> HttpResponse:
    return render(
        request,
        "tickets/wifi_calculadora.html",
        {"wifi_calculadora_url": WIFI_CALCULADORA_URL},
    )
