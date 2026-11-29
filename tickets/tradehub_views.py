from __future__ import annotations

import logging
import mimetypes
import threading
from pathlib import Path

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import tradehub_catalogo as catalogo
from .acesso import eh_admin, eh_gerencia

logger = logging.getLogger(__name__)
_SYNC_LOCK = threading.Lock()


def _prefixo_categoria(slug: str) -> str:
    return f"materiais/{slug}/"


def pode_sincronizar_tradehub(user) -> bool:
    """Admin (gestor), gerência ou superuser."""
    if not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_superuser", False):
        return True
    return eh_admin(user) or eh_gerencia(user)


def _enviar_novos_r2(rel_paths: list[str]) -> dict:
    """Envia só arquivos novos ao R2 (quando configurado)."""
    if not rel_paths or not getattr(settings, "USE_R2", False):
        return {"enviados": 0, "erros": 0, "pulado": True}
    try:
        import boto3
        from botocore.config import Config
    except ImportError:
        return {"enviados": 0, "erros": 0, "pulado": True, "motivo": "boto3 ausente"}

    cliente = boto3.client(
        "s3",
        endpoint_url=settings.AWS_S3_ENDPOINT_URL,
        aws_access_key_id=settings.R2_ACCESS_KEY_ID,
        aws_secret_access_key=settings.R2_SECRET_ACCESS_KEY,
        region_name="auto",
        config=Config(signature_version="s3v4"),
    )
    bucket = settings.R2_BUCKET_NAME
    raiz = Path(settings.TRADEHUB_DIR)
    enviados = 0
    erros = 0
    for rel in rel_paths:
        local = raiz / rel
        if not local.is_file():
            continue
        key = catalogo.chave_r2(rel)
        ctype = mimetypes.guess_type(local.name)[0] or "application/octet-stream"
        try:
            cliente.upload_file(
                str(local),
                bucket,
                key,
                ExtraArgs={
                    "ContentType": ctype,
                    "CacheControl": "public, max-age=86400",
                },
            )
            enviados += 1
        except Exception as exc:  # noqa: BLE001 — reporta e segue
            erros += 1
            logger.warning("Tradehub R2 falhou %s: %s", rel, exc)
    return {"enviados": enviados, "erros": erros, "pulado": False}


@login_required
@require_GET
def tradehub_inicio(request: HttpRequest) -> HttpResponse:
    dados = catalogo.conteudo()
    q = (request.GET.get("q") or "").strip()
    grupos = catalogo.filtrar_grupos(catalogo.categorias_agrupadas(request.user), q)
    return render(
        request,
        "tickets/tradehub/inicio.html",
        {
            "nome": catalogo.NOME,
            "home": dados.get("home") or {},
            "faq": dados.get("faq") or [],
            "grupos": grupos,
            "q": q,
            "pode_sync_tradehub": pode_sincronizar_tradehub(request.user),
        },
    )


@login_required
@require_POST
def tradehub_sync(request: HttpRequest) -> JsonResponse:
    if not pode_sincronizar_tradehub(request.user):
        return JsonResponse(
            {"status": "error", "message": "Sem permissão para sincronizar o catálogo."},
            status=403,
        )
    if not _SYNC_LOCK.acquire(blocking=False):
        return JsonResponse(
            {
                "status": "error",
                "message": "Já existe uma sincronização em andamento. Aguarde e tente de novo.",
            },
            status=409,
        )
    try:
        from tradehub._mirror import sincronizar

        resultado = sincronizar(root=Path(settings.TRADEHUB_DIR))
        r2 = _enviar_novos_r2(resultado.get("novos_paths") or [])
        catalogo.invalidar_caches()
        try:
            from .arquivo_auditoria import registrar_tradehub_criados

            registrar_tradehub_criados(
                resultado.get("novos_paths") or [], usuario=request.user
            )
        except Exception:  # noqa: BLE001
            logger.exception("Falha ao registrar histórico Tradehub")
        msg = (
            f"Catálogo atualizado: {resultado.get('n_files', 0)} arquivo(s), "
            f"{resultado.get('n_novos', 0)} novo(s), "
            f"{resultado.get('n_errors', 0)} erro(s)."
        )
        if not r2.get("pulado"):
            msg += f" R2: {r2.get('enviados', 0)} enviado(s)."
        return JsonResponse(
            {
                "status": "success",
                "message": msg,
                "resultado": resultado,
                "r2": r2,
            }
        )
    except Exception as exc:  # noqa: BLE001 — responde JSON amigável
        logger.exception("Falha ao sincronizar Tradehub")
        return JsonResponse(
            {
                "status": "error",
                "message": f"Falha ao sincronizar o catálogo: {exc}",
            },
            status=500,
        )
    finally:
        _SYNC_LOCK.release()


@login_required
@require_GET
def tradehub_secao(request: HttpRequest, slug: str, pasta: str = "") -> HttpResponse:
    cat = catalogo.categoria(slug, request.user)
    if not cat:
        raise Http404("Categoria não encontrada.")
    pasta = catalogo._norm(pasta).strip("/")
    prefixo = _prefixo_categoria(slug)
    if pasta:
        if ".." in pasta.split("/"):
            raise Http404("Pasta inválida.")
        prefixo = f"{prefixo}{pasta}/"
    q = (request.GET.get("q") or "").strip()
    pastas, arquivos = catalogo.listar_pasta(prefixo)
    pastas, arquivos = catalogo.filtrar(q, pastas, arquivos)
    destaques = [] if pasta or q else catalogo.destaques(cat, slug)
    if destaques:
        arquivos_destaque = {d["path"] for d in destaques if d.get("tipo") == "arquivo" and d.get("path")}
        pastas_destaque = {d.get("rel") for d in destaques if d.get("tipo") == "pasta" and d.get("rel")}
        arquivos = [a for a in arquivos if a["path"] not in arquivos_destaque]
        pastas = [p for p in pastas if p["rel"] not in pastas_destaque]
    for item in pastas:
        rel = f"{pasta}/{item['rel']}".strip("/") if pasta else item["rel"]
        item["url"] = catalogo._url_pasta(slug, rel)
    crumbs = [{"titulo": catalogo.NOME, "url": "tradehub"}]
    crumbs.append({"titulo": cat["titulo"], "url": None if not pasta else "secao", "slug": slug})
    if pasta:
        acumulado = []
        for parte in pasta.split("/"):
            acumulado.append(parte)
            crumbs.append(
                {
                    "titulo": catalogo.humanizar(parte),
                    "url": "pasta",
                    "slug": slug,
                    "pasta": "/".join(acumulado),
                }
            )
        crumbs[-1]["url"] = None
    return render(
        request,
        "tickets/tradehub/secao.html",
        {
            "nome": catalogo.NOME,
            "categoria": cat,
            "pasta": pasta,
            "titulo": catalogo.humanizar(pasta.split("/")[-1]) if pasta else cat["titulo"],
            "intro": "" if pasta else cat.get("intro") or "",
            "destaques": destaques,
            "pastas": pastas,
            "arquivos": arquivos,
            "q": q,
            "crumbs": crumbs,
            "app": None if pasta else cat.get("app"),
        },
    )


@login_required
@require_http_methods(["GET", "HEAD"])
def tradehub_arquivo(request: HttpRequest, rel: str) -> HttpResponse:
    rel = catalogo._norm(rel)
    if not catalogo.pode_ver_material(request.user, rel):
        raise Http404("Arquivo não encontrado.")
    local = catalogo.caminho_local(rel)
    if local and local.is_file():
        ctype = mimetypes.guess_type(local.name)[0] or "application/octet-stream"
        return FileResponse(local.open("rb"), as_attachment=True, filename=local.name, content_type=ctype)
    if catalogo.media_publico():
        return redirect(catalogo.url_publica_r2(rel))
    if getattr(settings, "USE_R2", False):
        try:
            import boto3
            from botocore.config import Config
        except ImportError as exc:
            raise Http404("Arquivo indisponível.") from exc
        cliente = boto3.client(
            "s3",
            endpoint_url=settings.AWS_S3_ENDPOINT_URL,
            aws_access_key_id=settings.R2_ACCESS_KEY_ID,
            aws_secret_access_key=settings.R2_SECRET_ACCESS_KEY,
            region_name="auto",
            config=Config(signature_version="s3v4"),
        )
        url = cliente.generate_presigned_url(
            "get_object",
            Params={"Bucket": settings.R2_BUCKET_NAME, "Key": catalogo.chave_r2(rel)},
            ExpiresIn=300,
        )
        return redirect(url)
    raise Http404("Arquivo não encontrado.")
