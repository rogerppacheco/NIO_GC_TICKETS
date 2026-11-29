"""Serviços de IA (Google Gemini) — revisão de texto livre dos tickets."""
from __future__ import annotations

import logging

import google.generativeai as genai
from django.conf import settings

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "Você é um revisor de textos técnicos. O usuário fornecerá um relato confuso "
    "com erros ortográficos. Sua missão é corrigir a gramática, inserir pontuação "
    "adequada e organizar as ideias em parágrafos claros. "
    "REGRA CRÍTICA: Não altere o sentido original, não adicione informações que "
    "não existam no texto original e mantenha termos técnicos de telecom intactos."
)


def gemini_configurado() -> bool:
    return bool((getattr(settings, "GEMINI_API_KEY", "") or "").strip())


def corrigir_texto_ticket(texto_original: str) -> str | None:
    """
    Revisa gramática/pontuação/organização do relato do parceiro via Gemini.

    Retorna o texto limpo ou None se a API estiver indisponível / falhar
    (a descrição original permanece intacta no banco).
    """
    texto = (texto_original or "").strip()
    if not texto:
        return None
    if not gemini_configurado():
        logger.info("corrigir_texto_ticket: GEMINI_API_KEY ausente — skip")
        return None

    model_name = (getattr(settings, "GEMINI_MODEL", "") or "gemini-flash-latest").strip()
    prompt = f"{SYSTEM_PROMPT}\n\nTexto original:\n{texto}"

    try:
        genai.configure(api_key=settings.GEMINI_API_KEY.strip())
        model = genai.GenerativeModel(model_name)
        response = model.generate_content(
            prompt,
            generation_config={"temperature": 0.2},
        )
        content = (getattr(response, "text", None) or "").strip()
        return content or None
    except Exception as exc:
        # response.text pode levantar se o conteúdo for bloqueado / sem candidatos
        logger.warning("corrigir_texto_ticket: falha Gemini (%s)", exc)
        return None
