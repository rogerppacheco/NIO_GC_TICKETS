"""Versionamento e auditoria de arquivos (cópia segura + registro de histórico)."""
from __future__ import annotations

import logging
import uuid
from pathlib import Path

from django.contrib.contenttypes.models import ContentType
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import models
from django.utils import timezone

logger = logging.getLogger(__name__)


def usuario_atual():
    try:
        from gestao.messaging.request_ctx import get_request

        request = get_request()
        user = getattr(request, "user", None) if request else None
        if user is not None and getattr(user, "is_authenticated", False):
            return user
    except Exception:  # noqa: BLE001
        pass
    return None


def _basename(path: str) -> str:
    return Path((path or "").replace("\\", "/")).name


def arquivar_copia(caminho_storage: str, *, prefixo: str = "historico_arquivos") -> str:
    """
    Copia o arquivo no storage para um caminho estável de histórico.
    Não remove o original — soft archive para downloads futuros.
    """
    caminho = (caminho_storage or "").replace("\\", "/").lstrip("/")
    if not caminho:
        return ""
    try:
        if not default_storage.exists(caminho):
            return caminho
    except Exception:  # noqa: BLE001
        return caminho

    agora = timezone.localtime()
    destino = f"{prefixo}/{agora:%Y/%m}/{uuid.uuid4().hex[:12]}_{_basename(caminho)}"
    try:
        with default_storage.open(caminho, "rb") as origem:
            dados = origem.read()
        salvo = default_storage.save(destino, ContentFile(dados))
        return salvo
    except Exception as exc:  # noqa: BLE001
        logger.warning("Falha ao arquivar %s: %s", caminho, exc)
        return caminho


def registrar_historico(
    *,
    acao: str,
    nome_arquivo: str,
    url_ou_caminho: str,
    origem: str,
    usuario=None,
    content_object=None,
    ticket=None,
    referencia_externa: str = "",
    nome_arquivo_novo: str = "",
) -> models.Model:
    from .models import HistoricoArquivo

    ct = None
    oid = None
    if content_object is not None and getattr(content_object, "pk", None):
        ct = ContentType.objects.get_for_model(content_object.__class__, for_concrete_model=False)
        oid = content_object.pk

    return HistoricoArquivo.objects.create(
        content_type=ct,
        object_id=oid,
        ticket=ticket,
        origem=origem,
        referencia_externa=(referencia_externa or "")[:500],
        acao=acao,
        nome_arquivo=(nome_arquivo or "")[:255] or "arquivo",
        nome_arquivo_novo=(nome_arquivo_novo or "")[:255],
        url_ou_caminho=(url_ou_caminho or "")[:500],
        usuario=usuario if usuario is not None else usuario_atual(),
    )


def registrar_tradehub_criados(paths: list[str], *, usuario=None) -> int:
    from .models import HistoricoArquivo

    n = 0
    for rel in paths or []:
        rel = (rel or "").replace("\\", "/").lstrip("/")
        if not rel:
            continue
        registrar_historico(
            acao=HistoricoArquivo.Acao.CRIADO,
            nome_arquivo=_basename(rel),
            url_ou_caminho=rel,
            origem=HistoricoArquivo.Origem.TRADEHUB,
            referencia_externa=rel,
            usuario=usuario,
        )
        n += 1
    return n
