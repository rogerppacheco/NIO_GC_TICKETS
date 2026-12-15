"""Tarefas Celery da gestão (imports pesados fora do request web)."""
from __future__ import annotations

import logging
from pathlib import Path

from celery import shared_task
from django.core.files.storage import default_storage

logger = logging.getLogger(__name__)


@shared_task(
    bind=True,
    name="gestao.importar_osab",
    soft_time_limit=1500,
    time_limit=1800,
    max_retries=0,
)
def importar_osab_task(
    self,
    lote_id: int,
    storage_path: str,
    nome_arquivo: str,
    ano: int,
    mes: int,
    gerencia: str = "",
) -> dict:
    """Processa OSAB a partir de arquivo no storage (R2/local)."""
    from gestao.models import LoteImportacao
    from gestao.pipelines.osab import processar_osab
    from gestao.periodo import periodo_ativo

    lote = LoteImportacao.objects.filter(pk=lote_id).first()
    if lote is None:
        logger.warning("importar_osab_task: lote %s ausente", lote_id)
        return {"ok": False, "motivo": "lote_ausente"}

    if not ano or not mes:
        ano, mes = periodo_ativo()

    resumo_base = dict(lote.resumo or {})
    resumo_base["status"] = "processando"
    resumo_base["progresso"] = 1
    resumo_base["etapa"] = "Iniciando…"
    resumo_base["task_id"] = getattr(self.request, "id", "") or ""
    lote.resumo = resumo_base
    lote.ok = False
    lote.erro = ""
    lote.save(update_fields=["resumo", "ok", "erro"])

    try:
        with default_storage.open(storage_path, "rb") as fh:
            resumo = processar_osab(
                fh,
                nome_arquivo or lote.arquivo_nome,
                ano,
                mes,
                gerencia=gerencia or lote.gerencia or "",
                lote=lote,
            )
        vendas = resumo.get("vendas") or {}
        aviso = (resumo.get("aviso") or "").strip()
        lote.ok = True
        lote.erro = aviso[:2000] if aviso else ""
        lote.resumo = {
            **resumo,
            "status": "ok",
            "progresso": 100,
            "etapa": "Concluído",
            "storage_path": storage_path,
            "task_id": getattr(self.request, "id", "") or "",
        }
        lote.save(update_fields=["ok", "erro", "resumo"])
        logger.info(
            "importar_osab_task ok lote=%s inseridos=%s atualizados=%s",
            lote_id,
            vendas.get("inseridos"),
            vendas.get("atualizados"),
        )
        try:
            from tickets.bko_service import sincronizar_bko_apos_import

            bko = sincronizar_bko_apos_import()
            logger.info("importar_osab_task BKO sync=%s", bko)
        except Exception:
            logger.exception("importar_osab_task: falha ao sincronizar BKO")
        return {"ok": True, "lote_id": lote_id, "vendas": vendas}
    except Exception as exc:
        logger.exception("importar_osab_task falhou lote=%s", lote_id)
        lote.ok = False
        lote.erro = str(exc)[:2000]
        lote.resumo = {
            **(lote.resumo or {}),
            "status": "erro",
            "progresso": int((lote.resumo or {}).get("progresso") or 0),
            "etapa": "Falhou",
            "storage_path": storage_path,
            "task_id": getattr(self.request, "id", "") or "",
        }
        lote.save(update_fields=["ok", "erro", "resumo"])
        return {"ok": False, "lote_id": lote_id, "erro": str(exc)}
    finally:
        try:
            if storage_path and default_storage.exists(storage_path):
                default_storage.delete(storage_path)
        except Exception:
            logger.warning(
                "importar_osab_task: não removeu %s", storage_path, exc_info=True
            )


@shared_task(
    bind=True,
    name="gestao.importar_fpd",
    soft_time_limit=1500,
    time_limit=1800,
    max_retries=0,
)
def importar_fpd_task(
    self,
    lote_id: int,
    storage_path: str,
    nome_arquivo: str,
) -> dict:
    """Processa FPD/SPD/TPD a partir de arquivo no storage."""
    from gestao.models import LoteImportacao
    from gestao.pipelines.fpd import processar_fpd

    lote = LoteImportacao.objects.filter(pk=lote_id).first()
    if lote is None:
        logger.warning("importar_fpd_task: lote %s ausente", lote_id)
        return {"ok": False, "motivo": "lote_ausente"}

    resumo_base = dict(lote.resumo or {})
    resumo_base["status"] = "processando"
    resumo_base["progresso"] = 1
    resumo_base["etapa"] = "Iniciando…"
    resumo_base["task_id"] = getattr(self.request, "id", "") or ""
    lote.resumo = resumo_base
    lote.ok = False
    lote.erro = ""
    lote.save(update_fields=["resumo", "ok", "erro"])

    try:
        with default_storage.open(storage_path, "rb") as fh:
            resumo = processar_fpd(fh, nome_arquivo or lote.arquivo_nome, lote)
        aviso = (resumo.get("aviso") or "").strip()
        lote.ok = True
        lote.erro = aviso[:2000] if aviso else ""
        lote.resumo = {
            **resumo,
            "status": "ok",
            "progresso": 100,
            "etapa": "Concluído",
            "storage_path": storage_path,
            "task_id": getattr(self.request, "id", "") or "",
        }
        lote.save(update_fields=["ok", "erro", "resumo"])
        logger.info(
            "importar_fpd_task ok lote=%s pdvs=%s relatorios=%s linhas_janela=%s/%s",
            lote_id,
            resumo.get("pdvs"),
            resumo.get("relatorios"),
            resumo.get("linhas_janela"),
            resumo.get("linhas_arquivo"),
        )
        try:
            from tickets.bko_service import sincronizar_bko_apos_import

            bko = sincronizar_bko_apos_import()
            logger.info("importar_fpd_task BKO sync=%s", bko)
        except Exception:
            logger.exception("importar_fpd_task: falha ao sincronizar BKO")
        return {"ok": True, "lote_id": lote_id, "resumo": resumo}
    except Exception as exc:
        logger.exception("importar_fpd_task falhou lote=%s", lote_id)
        lote.ok = False
        lote.erro = str(exc)[:2000]
        lote.resumo = {
            **(lote.resumo or {}),
            "status": "erro",
            "progresso": int((lote.resumo or {}).get("progresso") or 0),
            "etapa": "Falhou",
            "storage_path": storage_path,
            "task_id": getattr(self.request, "id", "") or "",
        }
        lote.save(update_fields=["ok", "erro", "resumo"])
        return {"ok": False, "lote_id": lote_id, "erro": str(exc)}
    finally:
        try:
            if storage_path and default_storage.exists(storage_path):
                default_storage.delete(storage_path)
        except Exception:
            logger.warning(
                "importar_fpd_task: não removeu %s", storage_path, exc_info=True
            )


def enfileirar_importacao_fpd(*, arquivo, nome_arquivo: str, user, gerencia: str):
    """Salva arquivo, cria lote pendente e dispara Celery."""
    import uuid

    from django.core.files.base import ContentFile

    from gestao.models import LoteImportacao

    nome = Path(nome_arquivo or getattr(arquivo, "name", "fpd.xlsx")).name
    storage_path = f"imports/fpd/{uuid.uuid4().hex}_{nome}"
    if hasattr(arquivo, "seek"):
        try:
            arquivo.seek(0)
        except Exception:
            pass
    conteudo = arquivo.read() if hasattr(arquivo, "read") else bytes(arquivo)
    default_storage.save(storage_path, ContentFile(conteudo))

    lote = LoteImportacao.objects.create(
        tipo=LoteImportacao.Tipo.FPD,
        arquivo_nome=nome,
        ok=False,
        erro="",
        resumo={
            "status": "enfileirado",
            "progresso": 0,
            "etapa": "Na fila…",
            "storage_path": storage_path,
        },
        criado_por=user if getattr(user, "is_authenticated", False) else None,
        gerencia=(gerencia or "")[:120],
    )
    async_result = importar_fpd_task.delay(lote.id, storage_path, nome)
    lote.resumo = {
        **(lote.resumo or {}),
        "task_id": async_result.id,
        "status": "enfileirado",
        "progresso": 0,
        "etapa": "Na fila…",
    }
    lote.save(update_fields=["resumo"])
    return lote


@shared_task(
    bind=True,
    name="gestao.importar_comissionamento",
    soft_time_limit=1500,
    time_limit=1800,
    max_retries=0,
)
def importar_comissionamento_task(
    self,
    lote_id: int,
    storage_path: str,
    nome_arquivo: str,
) -> dict:
    """Processa ciclo de comissionamento fora do request web (evita OOM no Gunicorn)."""
    from gestao.models import LoteImportacao
    from gestao.pipelines.comissionamento import processar_comissionamento

    lote = LoteImportacao.objects.filter(pk=lote_id).first()
    if lote is None:
        logger.warning("importar_comissionamento_task: lote %s ausente", lote_id)
        return {"ok": False, "motivo": "lote_ausente"}

    resumo_base = dict(lote.resumo or {})
    resumo_base["status"] = "processando"
    resumo_base["progresso"] = 1
    resumo_base["etapa"] = "Iniciando…"
    resumo_base["task_id"] = getattr(self.request, "id", "") or ""
    lote.resumo = resumo_base
    lote.ok = False
    lote.erro = ""
    lote.save(update_fields=["resumo", "ok", "erro"])

    try:
        with default_storage.open(storage_path, "rb") as fh:
            resumo = processar_comissionamento(
                fh, nome_arquivo or lote.arquivo_nome, lote
            )
        lote.ok = True
        lote.erro = ""
        lote.resumo = {
            **resumo,
            "status": "ok",
            "progresso": 100,
            "etapa": "Concluído",
            "storage_path": storage_path,
            "task_id": getattr(self.request, "id", "") or "",
        }
        lote.save(update_fields=["ok", "erro", "resumo"])
        logger.info(
            "importar_comissionamento_task ok lote=%s pdvs=%s",
            lote_id,
            resumo.get("pdvs"),
        )
        return {"ok": True, "lote_id": lote_id, "resumo": resumo}
    except Exception as exc:
        logger.exception("importar_comissionamento_task falhou lote=%s", lote_id)
        lote.ok = False
        lote.erro = str(exc)[:2000]
        lote.resumo = {
            **(lote.resumo or {}),
            "status": "erro",
            "progresso": int((lote.resumo or {}).get("progresso") or 0),
            "etapa": "Falhou",
            "storage_path": storage_path,
            "task_id": getattr(self.request, "id", "") or "",
        }
        lote.save(update_fields=["ok", "erro", "resumo"])
        return {"ok": False, "lote_id": lote_id, "erro": str(exc)}
    finally:
        try:
            if storage_path and default_storage.exists(storage_path):
                default_storage.delete(storage_path)
        except Exception:
            logger.warning(
                "importar_comissionamento_task: não removeu %s",
                storage_path,
                exc_info=True,
            )


def enfileirar_importacao_comissionamento(*, arquivo, nome_arquivo: str, user):
    """Salva arquivo, cria lote global pendente e dispara Celery.

    Raises:
        RuntimeError: se já houver importação enfileirada/processando.
    """
    import uuid

    from django.core.files.base import ContentFile
    from django.db import transaction

    from datetime import timedelta

    from django.utils import timezone

    from gestao.models import LoteImportacao

    nome = Path(nome_arquivo or getattr(arquivo, "name", "ciclo.xlsx")).name
    if hasattr(arquivo, "seek"):
        try:
            arquivo.seek(0)
        except Exception:
            pass
    conteudo = arquivo.read() if hasattr(arquivo, "read") else bytes(arquivo)

    with transaction.atomic():
        # Libera travas órfãs (mesmo critério da view: 30 min).
        limite = timezone.now() - timedelta(minutes=30)
        for antigo in LoteImportacao.objects.filter(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            ok=False,
            resumo__status__in=["enfileirado", "processando"],
            criado_em__lt=limite,
        ):
            resumo_ant = dict(antigo.resumo or {})
            resumo_ant["status"] = "erro"
            resumo_ant["etapa"] = "Travado por timeout"
            antigo.ok = False
            antigo.erro = "Importação expirada após 30 min (trava liberada)."
            antigo.resumo = resumo_ant
            antigo.save(update_fields=["ok", "erro", "resumo"])

        pendente = (
            LoteImportacao.objects.select_for_update()
            .filter(
                tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
                ok=False,
                resumo__status__in=["enfileirado", "processando"],
            )
            .order_by("-criado_em", "-id")
            .first()
        )
        if pendente is not None:
            raise RuntimeError(
                f"Já há importação em andamento: {pendente.arquivo_nome}"
            )

        storage_path = f"imports/comissionamento/{uuid.uuid4().hex}_{nome}"
        default_storage.save(storage_path, ContentFile(conteudo))

        lote = LoteImportacao.objects.create(
            tipo=LoteImportacao.Tipo.COMISSIONAMENTO,
            arquivo_nome=nome,
            ok=False,
            erro="",
            gerencia="",
            resumo={
                "status": "enfileirado",
                "progresso": 0,
                "etapa": "Na fila…",
                "storage_path": storage_path,
            },
            criado_por=user if getattr(user, "is_authenticated", False) else None,
        )

    async_result = importar_comissionamento_task.delay(lote.id, storage_path, nome)
    # Em CELERY_ALWAYS_EAGER a task já terminou; não sobrescrever status ok/erro.
    lote.refresh_from_db()
    resumo = dict(lote.resumo or {})
    resumo["task_id"] = async_result.id
    if resumo.get("status") not in {"ok", "erro"}:
        resumo["status"] = "enfileirado"
        resumo["progresso"] = int(resumo.get("progresso") or 0)
        resumo["etapa"] = resumo.get("etapa") or "Na fila…"
    lote.resumo = resumo
    lote.save(update_fields=["resumo"])
    return lote


def enfileirar_importacao_osab(
    *,
    arquivo,
    nome_arquivo: str,
    user,
    gerencia: str,
    ano: int,
    mes: int,
) -> object:
    """Salva o arquivo no storage, cria lote 'processando' e dispara a task."""
    import uuid

    from django.core.files.base import ContentFile

    from gestao.models import LoteImportacao

    nome = Path(nome_arquivo or getattr(arquivo, "name", "osab.xlsx")).name
    storage_path = f"imports/osab/{uuid.uuid4().hex}_{nome}"
    if hasattr(arquivo, "seek"):
        try:
            arquivo.seek(0)
        except Exception:
            pass
    conteudo = arquivo.read() if hasattr(arquivo, "read") else bytes(arquivo)
    default_storage.save(storage_path, ContentFile(conteudo))

    lote = LoteImportacao.objects.create(
        tipo=LoteImportacao.Tipo.OSAB,
        arquivo_nome=nome,
        ok=False,
        erro="",
        resumo={
            "status": "enfileirado",
            "progresso": 0,
            "etapa": "Na fila…",
            "storage_path": storage_path,
            "ano": ano,
            "mes": mes,
        },
        criado_por=user if getattr(user, "is_authenticated", False) else None,
        gerencia=(gerencia or "")[:120],
    )
    async_result = importar_osab_task.delay(
        lote.id,
        storage_path,
        nome,
        ano,
        mes,
        gerencia or "",
    )
    lote.resumo = {
        **(lote.resumo or {}),
        "task_id": async_result.id,
        "status": "enfileirado",
        "progresso": 0,
        "etapa": "Na fila…",
    }
    lote.save(update_fields=["resumo"])
    return lote
