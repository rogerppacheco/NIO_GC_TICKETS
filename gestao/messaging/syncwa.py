from __future__ import annotations

import base64
import mimetypes
import re
import time
from dataclasses import dataclass
from pathlib import Path

import requests
from django.conf import settings


class SyncWAError(Exception):
    """Falha ao falar com Evolution / n8n."""


@dataclass
class SyncWAResult:
    ok: bool
    message_log_id: str = ""
    status: str = ""
    error: str = ""
    destino: str = ""


def _timeout() -> float:
    return float(getattr(settings, "SYNCWA_TIMEOUT", 60))


def _rate_limit_retries() -> int:
    return max(0, int(getattr(settings, "SYNCWA_RATE_LIMIT_RETRIES", 3)))


def _rate_limit_backoff_seg() -> float:
    return max(0.1, float(getattr(settings, "SYNCWA_RATE_LIMIT_BACKOFF_SEG", 2)))


_RATE_LIMIT_MARKERS = (
    "rate-overlimit",
    "rate_overlimit",
    "rate overlimit",
    "ratelimit",
    "rate limit",
    "too many requests",
    "overlimit",
)


def eh_erro_rate_limit(status: int | None = None, body: object = None, error: str = "") -> bool:
    """Detecta rate-limit Evolution/WhatsApp (429, rate-overlimit, 400 típicos)."""
    if status == 429:
        return True
    blob = f"{error} {body}".lower()
    if any(m in blob for m in _RATE_LIMIT_MARKERS):
        return True
    # Evolution às vezes serializa o payload de rate-limit como [object Object] em HTTP 400.
    if status == 400 and "[object object]" in blob:
        return True
    return False


def _aguardar_backoff_rate_limit(tentativa: int) -> None:
    """Backoff exponencial: base, 2x, 4x… conforme o índice da tentativa (0-based)."""
    time.sleep(_rate_limit_backoff_seg() * (2**tentativa))


def _evo_url() -> str:
    return (getattr(settings, "EVOLUTION_API_URL", "") or "").strip().rstrip("/")


def _evo_key() -> str:
    return (getattr(settings, "EVOLUTION_API_KEY", "") or "").strip()


def _evo_instance(instance: str | None = None) -> str:
    escolhida = (instance or "").strip()
    if escolhida:
        return escolhida
    name = (getattr(settings, "EVOLUTION_INSTANCE_NAME", "") or "").strip()
    return name or "nio_gc_tickets"


def _n8n_url() -> str:
    return (
        getattr(settings, "N8N_OUTBOUND_WEBHOOK_URL", "")
        or getattr(settings, "N8N_WEBHOOK_URL", "")
        or ""
    ).strip()


def syncwa_configurado() -> bool:
    return bool(_evo_url() and _evo_key())


def modo_teste_ativo() -> bool:
    if bool(getattr(settings, "SYNCWA_MODO_TESTE", False)):
        return True
    from tickets.acesso import eh_gestor

    from .request_ctx import get_request

    request = get_request()
    if request and getattr(request, "session", None) and eh_gestor(getattr(request, "user", None)):
        return bool(request.session.get("whatsapp_modo_teste"))
    return False


def modo_teste_sessao(request) -> bool:
    from tickets.acesso import eh_gestor

    if not request or not getattr(request, "user", None) or not eh_gestor(request.user):
        return False
    return bool(request.session.get("whatsapp_modo_teste"))


def alternar_modo_teste_sessao(request) -> tuple[bool, str]:
    """Liga/desliga modo teste na sessão do admin. Retorna (ativo, mensagem)."""
    from tickets.acesso import eh_gestor

    if not eh_gestor(request.user):
        return False, "Somente admin."
    if request.session.get("whatsapp_modo_teste"):
        request.session.pop("whatsapp_modo_teste", None)
        return False, "Modo teste desligado — envios voltam aos destinatários reais."
    perfil = getattr(request.user, "perfil_staff", None)
    whatsapp = (getattr(perfil, "whatsapp", None) or "").strip()
    if not whatsapp:
        return False, "Cadastre seu WhatsApp em Especialistas / Meu perfil antes de ligar o modo teste."
    request.session["whatsapp_modo_teste"] = True
    return True, f"Modo teste ligado — envios vão para {whatsapp}."


def jid_teste() -> str:
    from tickets.acesso import eh_gestor

    from .request_ctx import get_request

    request = get_request()
    if request and request.session.get("whatsapp_modo_teste") and eh_gestor(getattr(request, "user", None)):
        perfil = getattr(request.user, "perfil_staff", None)
        whatsapp = (getattr(perfil, "whatsapp", None) or "").strip()
        if whatsapp:
            return normalizar_destino(whatsapp)
    return (
        getattr(settings, "WHATSAPP_TEST_JID", "")
        or getattr(settings, "SYNCWA_TEST_JID", "")
        or ""
    ).strip()


def normalizar_destino(valor: str) -> str:
    """Aceita JID completo (@g.us / @s.whatsapp.net) ou número BR com DDI."""
    bruto = (valor or "").strip()
    if not bruto:
        raise SyncWAError("Destino vazio.")
    if "@" in bruto:
        return bruto
    digitos = re.sub(r"\D", "", bruto)
    if not digitos:
        raise SyncWAError(f"Destino inválido: {valor!r}")
    if len(digitos) in (10, 11):
        digitos = f"55{digitos}"
    return f"{digitos}@s.whatsapp.net"


def numero_para_evolution(destino: str) -> str:
    """Evolution: JID de grupo @g.us ou só dígitos do número."""
    s = (destino or "").strip()
    if "@g.us" in s or "@lid" in s:
        return s
    if "@s.whatsapp.net" in s or "@c.us" in s:
        return s.split("@", 1)[0]
    if s.endswith("-group"):
        return f"{s[: -len('-group')]}@g.us"
    return re.sub(r"\D", "", s)


def destino_efetivo(jid: str) -> tuple[str, bool]:
    """Retorna (destino, foi_redirecionado_para_teste)."""
    destino = normalizar_destino(jid)
    if modo_teste_ativo():
        teste = jid_teste()
        if not teste:
            raise SyncWAError("Modo teste ativo, mas WHATSAPP_TEST_JID / SYNCWA_TEST_JID está vazio.")
        return normalizar_destino(teste), True
    return destino, False


def _evo_headers() -> dict[str, str]:
    return {"apikey": _evo_key(), "Content-Type": "application/json"}


def _message_id(data: object) -> str:
    if not isinstance(data, dict):
        return ""
    if data.get("messageId") or data.get("id"):
        return str(data.get("messageId") or data.get("id"))
    key = data.get("key")
    if isinstance(key, dict) and key.get("id"):
        return str(key["id"])
    inner = data.get("data")
    if isinstance(inner, dict):
        k = inner.get("key")
        if isinstance(k, dict) and k.get("id"):
            return str(k["id"])
        if inner.get("keyId") or inner.get("id"):
            return str(inner.get("keyId") or inner.get("id"))
    return ""


def _chunk_texto(texto: str, limite: int = 4000) -> list[str]:
    texto = (texto or "").strip()
    if not texto:
        return []
    if len(texto) <= limite:
        return [texto]
    partes: list[str] = []
    atual = ""
    for bloco in texto.split("\n\n"):
        candidato = f"{atual}\n\n{bloco}".strip() if atual else bloco
        if len(candidato) <= limite:
            atual = candidato
            continue
        if atual:
            partes.append(atual)
        if len(bloco) <= limite:
            atual = bloco
        else:
            for i in range(0, len(bloco), limite):
                partes.append(bloco[i : i + limite])
            atual = ""
    if atual:
        partes.append(atual)
    return partes


def healthcheck(timeout: float = 5.0, *, instance: str | None = None) -> dict:
    if not syncwa_configurado():
        return {"ok": False, "error": "EVOLUTION_API_URL / EVOLUTION_API_KEY não configurados."}
    try:
        r = requests.get(
            f"{_evo_url()}/instance/connectionState/{_evo_instance(instance)}",
            headers=_evo_headers(),
            timeout=timeout,
        )
        body: dict = {}
        try:
            body = r.json() if r.content else {}
        except Exception:
            body = {"raw": r.text[:200]}
        state = ""
        if isinstance(body, dict):
            inst = body.get("instance") if isinstance(body.get("instance"), dict) else body
            state = str(inst.get("state") or inst.get("status") or body.get("state") or "")
        ok = r.status_code < 500 and state.lower() in {"open", "connected", "online"}
        return {"ok": ok, "status_code": r.status_code, "state": state, "body": body}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def listar_grupos(timeout: float | None = None, *, instance: str | None = None) -> dict:
    """GET /group/fetchAllGroups — grupos da instância Evolution pareada."""
    if not syncwa_configurado():
        return {"ok": False, "error": "Evolution não configurada.", "groups": []}
    timeout = timeout if timeout is not None else _timeout()
    try:
        r = requests.get(
            f"{_evo_url()}/group/fetchAllGroups/{_evo_instance(instance)}?getParticipants=true",
            headers=_evo_headers(),
            timeout=timeout,
        )
    except requests.RequestException as exc:
        return {"ok": False, "error": f"Falha de rede: {exc}", "groups": []}
    if r.status_code >= 400:
        try:
            detail = r.json()
            msg = detail.get("message") or detail.get("error") or detail
        except Exception:
            msg = r.text[:300]
        return {"ok": False, "error": f"HTTP {r.status_code}: {msg}", "groups": []}
    try:
        data = r.json()
    except Exception:
        return {"ok": False, "error": "Resposta inválida da Evolution.", "groups": []}

    raw: list = []
    if isinstance(data, list):
        raw = data
    elif isinstance(data, dict):
        inner = data.get("groups") or data.get("response") or data.get("data") or []
        raw = list(inner.values()) if isinstance(inner, dict) else list(inner)

    groups: list[dict] = []
    seen: set[str] = set()
    for g in raw:
        if not isinstance(g, dict):
            continue
        gid = str(g.get("id") or g.get("jid") or g.get("groupId") or "").strip()
        if not gid:
            continue
        if "@g.us" not in gid:
            gid = f"{re.sub(r'\D', '', gid)}@g.us"
        if gid in seen:
            continue
        seen.add(gid)
        parts = g.get("participants") or g.get("size") or []
        size = len(parts) if isinstance(parts, list) else (int(parts) if str(parts).isdigit() else "")
        groups.append(
            {
                "jid": gid,
                "name": str(g.get("subject") or g.get("name") or "Sem nome"),
                "size": size,
            }
        )
    return {"ok": True, "count": len(groups), "groups": groups}


def chave_conversa(jid: str) -> str:
    """Identidade estável de um chat já aberto (grupo, contato ou LID)."""
    bruto = (jid or "").strip()
    if not bruto:
        return ""
    if any(marca in bruto for marca in ("@g.us", "@lid", "@broadcast", "@newsletter")):
        return bruto
    if "@" in bruto:
        return bruto.split("@", 1)[0]
    return re.sub(r"\D", "", bruto)


def _jid_conversa(item: dict) -> str:
    for chave in ("remoteJid", "jid", "id"):
        valor = item.get(chave)
        if isinstance(valor, dict):
            valor = valor.get("_serialized") or valor.get("remoteJid") or ""
        if isinstance(valor, str) and "@" in valor:
            return valor.strip()
    return ""


def _nome_conversa(item: dict, jid: str, grupo: bool) -> str:
    for chave in ("name", "pushName", "subject", "verifiedName", "notify"):
        valor = item.get(chave)
        if isinstance(valor, str) and valor.strip():
            return valor.strip()[:150]
    if grupo:
        return "Grupo"
    digitos = re.sub(r"\D", "", jid.split("@", 1)[0])
    return digitos or jid


def _conversa_aberta(jid: str) -> bool:
    if not jid or "@" not in jid:
        return False
    baixo = jid.lower()
    if "broadcast" in baixo or "@newsletter" in baixo or baixo.startswith("status@"):
        return False
    return "@g.us" in baixo or "@s.whatsapp.net" in baixo or "@c.us" in baixo or "@lid" in baixo


def _lista_bruta(data: object) -> list:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for chave in ("chats", "data", "response", "messages"):
            inner = data.get(chave)
            if isinstance(inner, list):
                return inner
            if isinstance(inner, dict):
                return list(inner.values())
    return []


def listar_conversas(timeout: float | None = None, *, instance: str | None = None) -> dict:
    """Conversas já abertas no WhatsApp pareado. Não inclui número sem chat."""
    if not syncwa_configurado():
        return {"ok": False, "error": "Evolution não configurada.", "conversas": []}
    timeout = timeout if timeout is not None else _timeout()
    url = f"{_evo_url()}/chat/findChats/{_evo_instance(instance)}"
    try:
        status, body = _post_json(url, {}, _evo_headers(), timeout)
    except requests.RequestException as exc:
        return {"ok": False, "error": f"Falha de rede: {exc}", "conversas": []}
    if status >= 400:
        return {"ok": False, "error": f"HTTP {status}: {body}", "conversas": []}

    conversas: list[dict] = []
    vistos: set[str] = set()
    for item in _lista_bruta(body):
        if not isinstance(item, dict):
            continue
        jid = _jid_conversa(item)
        if not _conversa_aberta(jid):
            continue
        chave = chave_conversa(jid)
        if not chave or chave in vistos:
            continue
        vistos.add(chave)
        grupo = "@g.us" in jid
        conversas.append(
            {
                "jid": jid,
                "nome": _nome_conversa(item, jid, grupo),
                "grupo": grupo,
            }
        )
    conversas.sort(key=lambda c: (not c["grupo"], c["nome"].casefold()))
    return {"ok": True, "count": len(conversas), "conversas": conversas}


def _post_json(url: str, payload: dict, headers: dict[str, str], timeout: float) -> tuple[int, object]:
    r = requests.post(url, headers=headers, json=payload, timeout=timeout)
    try:
        body = r.json() if r.content else {}
    except Exception:
        body = r.text[:400]
    return r.status_code, body


def _enviar_texto_n8n(
    number: str,
    text: str,
    destino: str,
    timeout: float,
    *,
    instance: str,
) -> SyncWAResult | None:
    webhook = _n8n_url()
    if not webhook:
        return None
    if instance != _evo_instance():
        return None
    try:
        status, body = _post_json(
            webhook,
            {
                "phone_number": number,
                "message_body": text,
                "source": "nio-gc-tickets",
                "evolution_instance": instance,
            },
            {"Content-Type": "application/json", "Accept": "application/json"},
            timeout,
        )
    except requests.RequestException:
        return None
    if status not in (200, 201, 202, 204):
        return None
    mid = _message_id(body) if isinstance(body, dict) else ""
    return SyncWAResult(ok=True, message_log_id=mid, status="SENT", destino=destino)


def _enviar_texto_evolution(
    number: str,
    text: str,
    destino: str,
    timeout: float,
    *,
    instance: str,
) -> SyncWAResult:
    tentativas = _rate_limit_retries() + 1
    ultimo = SyncWAResult(ok=False, destino=destino)
    for tentativa in range(tentativas):
        try:
            status, body = _post_json(
                f"{_evo_url()}/message/sendText/{instance}",
                {"number": number, "text": text},
                _evo_headers(),
                timeout,
            )
        except requests.RequestException as exc:
            return SyncWAResult(ok=False, error=f"Falha de rede: {exc}", destino=destino)
        if status >= 400:
            ultimo = SyncWAResult(ok=False, error=f"HTTP {status}: {body}", destino=destino)
            if eh_erro_rate_limit(status, body, ultimo.error) and tentativa + 1 < tentativas:
                _aguardar_backoff_rate_limit(tentativa)
                continue
            return ultimo
        if isinstance(body, dict) and body.get("error"):
            ultimo = SyncWAResult(ok=False, error=str(body.get("error")), destino=destino)
            if eh_erro_rate_limit(status, body, ultimo.error) and tentativa + 1 < tentativas:
                _aguardar_backoff_rate_limit(tentativa)
                continue
            return ultimo
        return SyncWAResult(
            ok=True,
            message_log_id=_message_id(body),
            status="SENT",
            destino=destino,
        )
    return ultimo


def enviar_texto(
    to: str,
    text: str,
    timeout: float | None = None,
    *,
    instance: str | None = None,
) -> SyncWAResult:
    if not syncwa_configurado():
        return SyncWAResult(ok=False, error="Evolution não configurada (EVOLUTION_API_URL / EVOLUTION_API_KEY).")
    try:
        destino, _ = destino_efetivo(to)
    except SyncWAError as exc:
        return SyncWAResult(ok=False, error=str(exc), destino=to)

    timeout = timeout if timeout is not None else _timeout()
    chunks = _chunk_texto(text)
    if not chunks:
        return SyncWAResult(ok=False, error="Mensagem vazia.", destino=destino)

    inst = _evo_instance(instance)
    number = numero_para_evolution(destino)
    last = SyncWAResult(ok=False, destino=destino)
    for idx, chunk in enumerate(chunks):
        corpo = chunk if len(chunks) == 1 else f"({idx + 1}/{len(chunks)})\n{chunk}"
        via_n8n = _enviar_texto_n8n(number, corpo, destino, timeout, instance=inst)
        last = (
            via_n8n
            if via_n8n and via_n8n.ok
            else _enviar_texto_evolution(number, corpo, destino, timeout, instance=inst)
        )
        if not last.ok:
            return last
    return last


_MIME_POR_EXT = {
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
    ".xlsb": "application/vnd.ms-excel.sheet.binary.macroEnabled.12",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


def _mime_arquivo(nome: str, mime_type: str | None) -> str:
    if mime_type:
        return mime_type
    ext = Path(nome).suffix.lower()
    if ext in _MIME_POR_EXT:
        return _MIME_POR_EXT[ext]
    return mimetypes.guess_type(nome)[0] or "application/octet-stream"


def _nome_envio(file_name: str) -> str:
    base = Path(file_name or "anexo.xlsx").name
    limpo = re.sub(r"[^\w.\-]+", "_", base, flags=re.ASCII).strip("._")
    if not Path(limpo).suffix:
        limpo = f"{limpo or 'anexo'}.xlsx"
    return limpo[:80]


def _media_formato_rejeitado(body: object) -> bool:
    texto = str(body).lower()
    return "url or base64" in texto or "owned media" in texto


def enviar_documento(
    to: str,
    *,
    conteudo: bytes,
    file_name: str,
    caption: str = "",
    mime_type: str | None = None,
    timeout: float | None = None,
    instance: str | None = None,
) -> SyncWAResult:
    if not syncwa_configurado():
        return SyncWAResult(ok=False, error="Evolution não configurada (EVOLUTION_API_URL / EVOLUTION_API_KEY).")
    if not conteudo:
        return SyncWAResult(ok=False, error="Arquivo vazio.")
    try:
        destino, _ = destino_efetivo(to)
    except SyncWAError as exc:
        return SyncWAResult(ok=False, error=str(exc), destino=to)

    timeout = timeout if timeout is not None else _timeout()
    nome = _nome_envio(file_name)
    mime = _mime_arquivo(nome, mime_type)
    b64 = base64.b64encode(conteudo).decode("ascii")
    # Evolution 2.2+ valida IsUrl/IsBase64 e rejeita o prefixo data:...;base64,
    number = numero_para_evolution(destino)
    mediatype = "image" if mime.startswith("image/") else "document"
    url = f"{_evo_url()}/message/sendMedia/{_evo_instance(instance)}"
    formatos = (b64, f"data:{mime};base64,{b64}")
    ultimo = SyncWAResult(ok=False, destino=destino)
    tentativas = _rate_limit_retries() + 1
    for tentativa in range(tentativas):
        rate_limit = False
        for media in formatos:
            payload = {
                "number": number,
                "mediatype": mediatype,
                "mimetype": mime,
                "media": media,
                "fileName": nome,
                "caption": (caption or "")[:1024],
            }
            try:
                status, body = _post_json(url, payload, _evo_headers(), max(timeout, 60.0))
            except requests.RequestException as exc:
                return SyncWAResult(ok=False, error=f"Falha de rede: {exc}", destino=destino)
            if status < 400 and not (isinstance(body, dict) and body.get("error")):
                return SyncWAResult(
                    ok=True, message_log_id=_message_id(body), status="SENT", destino=destino
                )
            ultimo = SyncWAResult(ok=False, error=f"HTTP {status}: {body}", destino=destino)
            if _media_formato_rejeitado(body):
                continue
            if eh_erro_rate_limit(status, body, ultimo.error) and tentativa + 1 < tentativas:
                rate_limit = True
                _aguardar_backoff_rate_limit(tentativa)
                break
            return ultimo
        if rate_limit:
            continue
        return ultimo
    return ultimo
