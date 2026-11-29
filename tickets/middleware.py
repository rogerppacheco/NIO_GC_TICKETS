from __future__ import annotations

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


def _redir(request: HttpRequest, view_name: str, *, next_path: str | None = None) -> HttpResponse:
    """Redirect clássico; em HTMX usa HX-Redirect (evita 302 que quebra o swap)."""
    url = reverse(view_name)
    if next_path and view_name == "login":
        url = f"{url}?next={next_path}"
    if _eh_htmx(request):
        resp = HttpResponse(status=204)
        resp["HX-Redirect"] = url
        return resp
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
