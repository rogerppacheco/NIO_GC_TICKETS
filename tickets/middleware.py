from __future__ import annotations

from urllib.parse import quote

from django.contrib.auth import logout
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.urls import reverse

from .acesso import aplicar_gerencia_sessao, eh_parceiro, parceiro_de, tem_acesso_interno
from .comunicados import deve_confirmar_comunicado
from .seguranca import deve_trocar_senha, sessao_ociosa, tocar_atividade

LIVRE_PREFIXOS = (
    "/login/",
    "/logout/",
    "/senha/",
    "/static/",
    "/media/",
    "/consultas/",
    "/webhooks/",  # n8n / integrações (auth por token próprio)
)

# Endpoints técnicos: não devem virar ?next= após o login (ex.: ping da sessão).
SEM_NEXT_PREFIXOS = (
    "/session/keep-alive",
    "/static/",
    "/media/",
    "/webhooks/",
)

PORTAL_PREFIXOS = (
    "/abrir/",
    "/consulta/",
    "/consultas/",
    "/repositorio/",
    "/tradehub/",
    "/senha/",
    "/perfil/",
    "/comunicados/",
)


def _livre(path: str) -> bool:
    return any(path.startswith(p) for p in LIVRE_PREFIXOS)


def _portal(path: str) -> bool:
    return any(path.startswith(p) for p in PORTAL_PREFIXOS)


def _eh_htmx(request: HttpRequest) -> bool:
    return (request.headers.get("HX-Request") or "").lower() in {"true", "1"}


def _eh_ajax(request: HttpRequest) -> bool:
    if _eh_htmx(request):
        return True
    xrw = (request.headers.get("X-Requested-With") or "").lower()
    return xrw in {"xmlhttprequest", "htmx"}


def next_seguro_pos_login(path: str | None) -> str | None:
    """Só devolve paths de página real; ignora keep-alive e lixo de ping/AJAX."""
    bruto = (path or "").strip()
    if not bruto or bruto in {"/", ""}:
        return None
    if "://" in bruto or bruto.startswith("//"):
        return None
    caminho = bruto.split("?", 1)[0].split("#", 1)[0]
    if not caminho.startswith("/"):
        return None
    if any(caminho.startswith(p) for p in SEM_NEXT_PREFIXOS):
        return None
    if caminho.startswith("/login"):
        return None
    return bruto


def _redir(request: HttpRequest, view_name: str, *, next_path: str | None = None) -> HttpResponse:
    """Redirect clássico; em HTMX usa HX-Redirect (evita 302 que quebra o swap)."""
    url = reverse(view_name)
    seguro = next_seguro_pos_login(next_path) if view_name == "login" else None
    if seguro:
        url = f"{url}?next={quote(seguro, safe='/?=&')}"
    if _eh_htmx(request):
        resp = HttpResponse(status=204)
        resp["HX-Redirect"] = url
        return resp
    # Fetch/XHR: JSON em vez de 302 — senão o JS segue o redirect, lê HTML com
    # status 200 e trata como sucesso (ex.: formulário Vertical some sem gravar).
    if _eh_ajax(request):
        if view_name == "login":
            return HttpResponse(
                '{"ok":false,"error":{"code":"auth_required","message":"Sessão expirada. Faça login novamente."}}',
                status=401,
                content_type="application/json; charset=utf-8",
            )
        if view_name in {"senha_trocar", "comunicado_pendente"}:
            msgs = {
                "senha_trocar": "É necessário trocar a senha antes de continuar.",
                "comunicado_pendente": "Há um comunicado pendente de confirmação.",
            }
            payload = (
                '{"ok":false,"error":{"code":"%s","message":"%s"}}'
                % (view_name, msgs[view_name])
            )
            return HttpResponse(
                payload,
                status=403,
                content_type="application/json; charset=utf-8",
            )
    return redirect(url)


class AcessoInternoMiddleware:
    """Login obrigatório. Equipe na área interna; PDV só no portal.

    O auth_user é do schema deste app; sem PerfilStaff a pessoa não entra na fila.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        path = request.path
        autenticado = bool(user and user.is_authenticated)

        if not autenticado:
            if _livre(path) or path in {"/", ""}:
                return self.get_response(request)
            # Ping da sessão: 401 sem ?next= (evita cair na tela "ok" após relogar).
            if path.startswith("/session/keep-alive"):
                if _eh_ajax(request):
                    return HttpResponse(status=401, content=b"expired")
                return _redir(request, "login")
            login_url = reverse("login")
            if path != login_url:
                return _redir(request, "login", next_path=path)
            return self.get_response(request)

        if sessao_ociosa(request):
            logout(request)
            return _redir(request, "login")
        tocar_atividade(request)

        if deve_trocar_senha(user) and not _livre(path):
            return _redir(request, "senha_trocar")

        if deve_confirmar_comunicado(user) and not _livre(path) and not path.startswith(
            ("/comunicados/pendente", "/comunicados/anexos/")
        ):
            return _redir(request, "comunicado_pendente")

        if tem_acesso_interno(user):
            aplicar_gerencia_sessao(request)
            return self.get_response(request)

        if eh_parceiro(user) or parceiro_de(user):
            pdv = parceiro_de(user)
            if pdv and not pdv.ativo:
                logout(request)
                return _redir(request, "login")
            if _portal(path) or _livre(path):
                return self.get_response(request)
            return _redir(request, "portal_parceiro")

        logout(request)
        return _redir(request, "login")
