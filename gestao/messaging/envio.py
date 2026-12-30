from __future__ import annotations

import mimetypes
import re
from dataclasses import dataclass
from pathlib import Path

from django.contrib.auth.models import AbstractBaseUser
from django.db.models import Q, QuerySet

from tickets.acesso import eh_gestor, gerencia_de
from tickets.models import Parceiro

from ..models import (
    Destinatario,
    EnvioWhatsApp,
    HistoricoChurn,
    HistoricoOSAB,
    RelatorioComissionamento,
    RelatorioFPD,
    RelatorioRecompra,
    RelatorioTarefa,
    RelatorioVendaIndevida,
)
from ..periodo import periodo_ativo
from ..planilhas import (
    bytes_arquivo_field,
    planilha_acumulado,
    planilha_churn,
    planilha_fpd,
    planilha_osab,
    planilha_ranking,
)
from ..relatorios import montar_mascara_pdv, resumo_geral
from .email_smtp import enviar_email_com_anexos, smtp_configurado
from .instancia import instancia_da_sessao, instancia_para_envio
from .syncwa import (
    SyncWAError,
    SyncWAResult,
    chave_conversa,
    enviar_documento,
    enviar_texto,
    listar_conversas,
    modo_teste_ativo,
    syncwa_configurado,
)

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
FLAG_EMAIL = {
    "envio_osab": "email_osab",
    "envio_capilaridade": "email_capilaridade",
    "envio_fpd": "email_fpd",
    "envio_fpd_critico": "email_fpd_critico",
    "envio_churn": "email_churn",
    "envio_comissionamento": "email_comissionamento",
    "envio_tarefas": "email_tarefas",
    "envio_venda_indevida": "email_venda_indevida",
    "envio_recompra": "email_recompra",
    "envio_resultados": "email_resultados",
}


def _filtrar_lote_escopo(qs, user, parceiros=None, incluir_sem_pdv=None):
    if parceiros is None:
        return qs
    ids = [getattr(p, "pk", p) for p in parceiros]
    filtro = Q(parceiro_id__in=ids)
    if incluir_sem_pdv is None:
        incluir_sem_pdv = bool(user and eh_gestor(user) and not gerencia_de(user))
    if incluir_sem_pdv:
        filtro |= Q(parceiro__isnull=True)
    return qs.filter(filtro)


@dataclass
class ResumoEnvio:
    enviados: int = 0
    erros: int = 0
    ignorados: int = 0
    detalhes: list[str] | None = None

    def __post_init__(self):
        if self.detalhes is None:
            self.detalhes = []


@dataclass
class DestinoEnvio:
    jid: str
    nome: str
    parceiro: Parceiro | None = None
    destinatario: Destinatario | None = None


def whatsapp_do_usuario(user) -> str:
    perfil = getattr(user, "perfil_staff", None) if user else None
    return (getattr(perfil, "whatsapp", "") or "").strip()


def destinos_para_envio(
    user: AbstractBaseUser | None,
    flag: str,
    parceiro: Parceiro | None = None,
    *,
    somente_grupos: bool = False,
) -> list[DestinoEnvio]:
    """Gestor usa a lista da gestão. Especialista/gerência usam a lista pessoal; sem cadastro, o WhatsApp do perfil."""
    pessoal = user is not None and not eh_gestor(user)
    if pessoal:
        lista = _destinos_da_lista(user, flag, parceiro, somente_grupos)
        if lista:
            return lista
        if somente_grupos:
            return []
        if flag == "envio_osab" and parceiro is not None:
            return destinos_osab(user, parceiro)
        if flag == "envio_comissionamento" and parceiro is not None:
            return destinos_comissionamento(user, parceiro)
        jid = whatsapp_do_usuario(user)
        if not jid:
            return []
        nome = (user.get_full_name() or user.get_username() or "Especialista").strip()
        return [DestinoEnvio(jid=jid, nome=nome, parceiro=parceiro)]
    if flag == "envio_osab" and parceiro is not None and not somente_grupos:
        return destinos_osab(user, parceiro)
    if flag == "envio_comissionamento" and parceiro is not None and not somente_grupos:
        return destinos_comissionamento(user, parceiro)
    return _destinos_da_lista(user, flag, parceiro, somente_grupos)


def _destinos_da_lista(
    user: AbstractBaseUser | None,
    flag: str,
    parceiro: Parceiro | None,
    somente_grupos: bool,
) -> list[DestinoEnvio]:
    owner = None if user is None or eh_gestor(user) else user
    return [
        DestinoEnvio(jid=d.jid, nome=d.nome, parceiro=d.parceiro, destinatario=d)
        for d in destinatarios_para(flag, parceiro, somente_grupos=somente_grupos, owner=owner)
    ]


def destinos_comissionamento(
    user: AbstractBaseUser | None, parceiro: Parceiro
) -> list[DestinoEnvio]:
    """Comissionamento: empresário(s) cadastrado(s) no parceiro.
    Sem empresário cadastrado, aplica fallback para o telefone do parceiro ou Destinatários configurados.
    """
    from ..destinatarios_especialista import jid_individual

    destinos: list[DestinoEnvio] = []
    vistos: set[str] = set()

    def add(
        jid: str,
        nome: str,
        *,
        grupo: bool = False,
        destinatario: Destinatario | None = None,
    ) -> None:
        chave = (jid or "").strip() if grupo else jid_individual(jid)
        if not chave or chave in vistos:
            return
        vistos.add(chave)
        destinos.append(
            DestinoEnvio(
                jid=chave, nome=nome, parceiro=parceiro, destinatario=destinatario
            )
        )

    spec = parceiro.especialista
    eh_admin_spec = not spec or spec.username.lower() == "admin"

    # Se o especialista NÃO for o admin, envia para o WhatsApp do especialista
    if not eh_admin_spec:
        wpp_spec = whatsapp_do_usuario(spec)
        if wpp_spec:
            nome_esp = (spec.get_full_name() or spec.get_username() or "Especialista").strip()
            add(wpp_spec, f"Especialista {nome_esp}")
        return destinos

    n_empresario = 0
    for contato in parceiro.contatos.filter(ativo=True):
        if contato.eh_empresario() and contato.telefone:
            antes = len(destinos)
            add(contato.telefone, contato.nome or "Empresário")
            if len(destinos) > antes:
                n_empresario += 1

    if n_empresario == 0 and parceiro.telefone:
        add(parceiro.telefone, parceiro.contato_nome or parceiro.nome or "Empresário")

    if not destinos:
        for dest in Destinatario.objects.filter(
            parceiro=parceiro,
            owner__isnull=True,
            ativo=True,
            envio_comissionamento=True,
        ):
            add(
                dest.jid,
                dest.nome,
                grupo=(dest.tipo == Destinatario.TipoDestino.GRUPO),
                destinatario=dest,
            )

    if not destinos:
        for dest in Destinatario.objects.filter(
            parceiro=parceiro,
            owner__isnull=True,
            ativo=True,
            tipo=Destinatario.TipoDestino.GRUPO,
        ):
            add(dest.jid, dest.nome, grupo=True, destinatario=dest)

    return destinos


def destinos_osab(user: AbstractBaseUser | None, parceiro: Parceiro) -> list[DestinoEnvio]:
    """OSAB: empresário e especialista. Sem empresário, usa o grupo cadastrado em Destinatários."""
    from ..destinatarios_especialista import jid_individual

    destinos: list[DestinoEnvio] = []
    vistos: set[str] = set()

    def add(jid: str, nome: str, *, grupo: bool = False) -> None:
        chave = (jid or "").strip() if grupo else jid_individual(jid)
        if not chave or chave in vistos:
            return
        vistos.add(chave)
        destinos.append(DestinoEnvio(jid=chave, nome=nome, parceiro=parceiro))

    n_empresario = 0
    for contato in parceiro.contatos.filter(ativo=True):
        if contato.eh_empresario():
            antes = len(destinos)
            add(contato.telefone, contato.nome or "Empresário")
            if len(destinos) > antes:
                n_empresario += 1

    if n_empresario == 0:
        for dest in Destinatario.objects.filter(
            parceiro=parceiro,
            owner__isnull=True,
            ativo=True,
            tipo=Destinatario.TipoDestino.GRUPO,
            envio_osab=True,
        ):
            add(dest.jid, dest.nome, grupo=True)

    spec = parceiro.especialista
    if spec and not (user is not None and spec.id == user.id):
        add(
            whatsapp_do_usuario(spec),
            (spec.get_full_name() or spec.get_username() or "Especialista").strip(),
        )
    return destinos


def emails_para_envio(
    user: AbstractBaseUser | None,
    flag: str,
    parceiro: Parceiro | None = None,
) -> list[str]:
    """Gestor: e-mails marcados no Destinatário. Especialista não dispara e-mail de Gestão."""
    if user is not None and not eh_gestor(user):
        return []
    flag_email = FLAG_EMAIL.get(flag)
    if not flag_email:
        return []
    qs = Destinatario.objects.filter(
        ativo=True, owner__isnull=True, **{flag_email: True}
    ).exclude(email="")
    if parceiro is not None:
        qs = qs.filter(parceiro=parceiro)
    vistos: list[str] = []
    for raw in qs.values_list("email", flat=True):
        mail = (raw or "").strip()
        if mail and mail.lower() not in {v.lower() for v in vistos}:
            vistos.append(mail)
    return vistos


def emails_fpd_especialista(parceiro: Parceiro | None) -> list[str]:
    """FPD: e-mail vai para o especialista NIO vinculado ao PDV."""
    if parceiro is None:
        return []
    spec = parceiro.especialista
    if not spec:
        return []
    mail = (spec.email or "").strip()
    if mail and "@" in mail:
        return [mail]
    return []


def _talvez_email(
    *,
    flag: str,
    tipo: str,
    mensagem: str,
    parceiro: Parceiro | None,
    user: AbstractBaseUser | None,
    arquivo_bytes: bytes = b"",
    nome_arquivo: str = "",
    resumo: ResumoEnvio,
    assunto: str = "",
    corpo_texto: str = "",
    corpo_html: str = "",
    destinos_email: list[str] | None = None,
) -> None:
    if destinos_email is None:
        destinos = emails_para_envio(user, flag, parceiro)
    else:
        destinos = destinos_email
    if not destinos:
        return
    if not smtp_configurado():
        resumo.detalhes.append("E-mail: SMTP não configurado.")
        return
    anexos = []
    if arquivo_bytes and nome_arquivo:
        mime = mimetypes.guess_type(nome_arquivo)[0] or XLSX_MIME
        anexos.append((nome_arquivo, arquivo_bytes, mime))
    titulo = dict(EnvioWhatsApp.Tipo.choices).get(tipo, tipo)
    pdv = parceiro.nome if parceiro else "Gestão"
    ok, erro = enviar_email_com_anexos(
        destinos,
        assunto=assunto or f"[NIO ESPECIALISTA] {titulo} — {pdv}",
        corpo_texto=corpo_texto or (mensagem or "").replace("*", ""),
        corpo_html=corpo_html,
        anexos=anexos,
    )
    if ok:
        resumo.enviados += 1
        resumo.detalhes.append(f"OK e-mail → {', '.join(destinos)}")
    else:
        resumo.erros += 1
        resumo.detalhes.append(f"ERRO e-mail: {erro}")


def _msg_sem_destino(user: AbstractBaseUser | None) -> str:
    if user is not None and not eh_gestor(user):
        return (
            "Cadastre destinatários em Comunicação → Destinatários "
            "ou o WhatsApp em Meu perfil."
        )
    return "Nenhum destinatário ativo para este envio."


def destinatarios_para(
    flag: str,
    parceiro: Parceiro | None = None,
    *,
    somente_grupos: bool = False,
    owner=None,
) -> QuerySet[Destinatario]:
    qs = Destinatario.objects.filter(ativo=True).select_related("parceiro")
    if owner is None:
        qs = qs.filter(owner__isnull=True)
    else:
        qs = qs.filter(owner=owner)
    if parceiro is not None:
        qs = qs.filter(parceiro=parceiro)
    qs = qs.filter(**{flag: True})
    if somente_grupos:
        qs = qs.filter(tipo=Destinatario.TipoDestino.GRUPO)
    return qs.order_by("prioridade", "id")


def _registrar(
    *,
    tipo: str,
    mensagem: str,
    destinatario: Destinatario | None,
    parceiro: Parceiro | None,
    user: AbstractBaseUser | None,
    result: SyncWAResult,
    modo_teste: bool,
    destino_nome: str = "",
) -> EnvioWhatsApp:
    if result.ok:
        status = EnvioWhatsApp.Status.ENVIADO
        erro = ""
    else:
        status = EnvioWhatsApp.Status.ERRO
        erro = result.error
    nome = destino_nome or (destinatario.nome if destinatario else "") or ""
    return EnvioWhatsApp.objects.create(
        tipo=tipo,
        status=status,
        parceiro=parceiro,
        destinatario=destinatario,
        destino_jid=result.destino or (destinatario.jid if destinatario else ""),
        destino_nome=nome,
        mensagem=mensagem,
        modo_teste=modo_teste,
        syncwa_message_id=result.message_log_id,
        syncwa_status=result.status,
        erro=erro,
        criado_por=user,
    )


def _enviar_para_lista(
    *,
    tipo: str,
    mensagem: str,
    destinos: list[DestinoEnvio] | list[Destinatario],
    parceiro: Parceiro | None,
    user: AbstractBaseUser | None,
    flag: str = "",
    arquivo_bytes: bytes = b"",
    nome_arquivo: str = "",
) -> ResumoEnvio:
    resumo = ResumoEnvio()
    if not mensagem.strip():
        resumo.ignorados += 1
        resumo.detalhes.append("Mensagem vazia — nada enviado.")
        return resumo
    if not syncwa_configurado():
        resumo.erros += 1
        resumo.detalhes.append("WhatsApp (Evolution) não configurado.")
        return resumo
    try:
        inst = instancia_para_envio(user)
    except SyncWAError as exc:
        resumo.erros += 1
        resumo.detalhes.append(str(exc))
        return resumo
    lista = [
        dest
        if isinstance(dest, DestinoEnvio)
        else DestinoEnvio(jid=dest.jid, nome=dest.nome, parceiro=dest.parceiro, destinatario=dest)
        for dest in destinos
    ]
    if not lista:
        resumo.ignorados += 1
        resumo.detalhes.append(_msg_sem_destino(user))
        return resumo

    teste = modo_teste_ativo()
    for dest in lista:
        result = enviar_texto(dest.jid, mensagem, instance=inst)
        _registrar(
            tipo=tipo,
            mensagem=mensagem,
            destinatario=dest.destinatario,
            parceiro=parceiro or dest.parceiro,
            user=user,
            result=result,
            modo_teste=teste,
            destino_nome=dest.nome,
        )
        if result.ok:
            resumo.enviados += 1
            resumo.detalhes.append(f"OK → {dest.nome}")
        else:
            resumo.erros += 1
            resumo.detalhes.append(f"ERRO → {dest.nome}: {result.error}")
    if flag:
        _talvez_email(
            flag=flag,
            tipo=tipo,
            mensagem=mensagem,
            parceiro=parceiro,
            user=user,
            arquivo_bytes=arquivo_bytes,
            nome_arquivo=nome_arquivo,
            resumo=resumo,
        )
    return resumo


def enviar_teste(user: AbstractBaseUser | None = None) -> ResumoEnvio:
    texto = (
        "✅ *NIO ESPECIALISTA Tickets — teste WhatsApp*\n\n"
        "Se você recebeu esta mensagem, a integração está ok."
    )
    from django.conf import settings

    jid = (getattr(settings, "SYNCWA_TEST_JID", "") or "").strip()
    if user is not None and not eh_gestor(user):
        return _enviar_para_lista(
            tipo=EnvioWhatsApp.Tipo.TESTE,
            mensagem=texto,
            destinos=destinos_para_envio(user, "envio_capilaridade"),
            parceiro=None,
            user=user,
        )
    if not jid and not modo_teste_ativo():
        # Sem JID de teste e sem modo teste: tenta o primeiro destinatário ativo
        dest = Destinatario.objects.filter(ativo=True, owner__isnull=True).order_by("prioridade").first()
        if not dest:
            return ResumoEnvio(erros=1, detalhes=["Cadastre um destinatário ou defina SYNCWA_TEST_JID."])
        return _enviar_para_lista(
            tipo=EnvioWhatsApp.Tipo.TESTE,
            mensagem=texto,
            destinos=[dest],
            parceiro=dest.parceiro,
            user=user,
        )
    # Força envio direto ao JID de teste (mesmo sem Destinatario)
    resumo = ResumoEnvio()
    if not syncwa_configurado():
        return ResumoEnvio(erros=1, detalhes=["WhatsApp (Evolution) não configurado."])
    try:
        inst = instancia_para_envio(user)
    except SyncWAError as exc:
        return ResumoEnvio(erros=1, detalhes=[str(exc)])
    result = enviar_texto(jid or settings.SYNCWA_TEST_JID, texto, instance=inst)
    _registrar(
        tipo=EnvioWhatsApp.Tipo.TESTE,
        mensagem=texto,
        destinatario=None,
        parceiro=None,
        user=user,
        result=result,
        modo_teste=modo_teste_ativo(),
    )
    if result.ok:
        resumo.enviados = 1
        resumo.detalhes.append(f"OK → {result.destino}")
    else:
        resumo.erros = 1
        resumo.detalhes.append(result.error)
    return resumo


def enviar_capilaridade_pdv(
    parceiro: Parceiro,
    user: AbstractBaseUser | None = None,
    filtros: dict | None = None,
    *,
    enviar_motivacional: bool = True,
    pausa_apos_motivacional: float | None = None,
) -> ResumoEnvio:
    import time

    from ..motivacional import montar_mensagem_motivacional_pdv

    ano, mes = periodo_ativo()
    destinos = destinos_para_envio(user, "envio_capilaridade", parceiro)
    if not destinos:
        return ResumoEnvio(ignorados=1, detalhes=[_msg_sem_destino(user)])

    resumo_total = ResumoEnvio()
    if pausa_apos_motivacional is None:
        pausa_apos_motivacional = 1.0

    # 1. Envia a saudação do horário com frase motivacional antes do relatório
    if enviar_motivacional:
        msg_motivacional = montar_mensagem_motivacional_pdv(parceiro)
        resumo_mot = _enviar_para_lista(
            tipo=EnvioWhatsApp.Tipo.CAPILARIDADE,
            mensagem=msg_motivacional,
            destinos=destinos,
            parceiro=parceiro,
            user=user,
            flag="",
        )
        resumo_total.enviados += resumo_mot.enviados
        resumo_total.erros += resumo_mot.erros
        resumo_total.ignorados += resumo_mot.ignorados
        resumo_total.detalhes.extend(resumo_mot.detalhes)
        # Breve pausa para ordem no WhatsApp e aliviar rate-limit entre motivacional e planilha
        if pausa_apos_motivacional > 0:
            time.sleep(pausa_apos_motivacional)

    # 2. Máscara de capilaridade + Excel OSAB completo só deste parceiro (formato do upload)
    mensagem = montar_mascara_pdv(parceiro, ano, mes, filtros)
    arquivo_bytes, nome_arquivo = planilha_osab(parceiro)
    resumo_anexo = _enviar_com_anexo(
        tipo=EnvioWhatsApp.Tipo.CAPILARIDADE,
        mensagem=mensagem,
        caption=f"📁 *OSAB* — {parceiro.nome}",
        destinos=destinos,
        parceiro=parceiro,
        user=user,
        arquivo_bytes=arquivo_bytes,
        nome_arquivo=nome_arquivo,
        flag="envio_capilaridade",
    )
    resumo_total.enviados += resumo_anexo.enviados
    resumo_total.erros += resumo_anexo.erros
    resumo_total.ignorados += resumo_anexo.ignorados
    resumo_total.detalhes.extend(resumo_anexo.detalhes)
    return resumo_total


def enviar_resumo_capilaridade(
    parceiros: list[Parceiro],
    user: AbstractBaseUser | None = None,
    filtros: dict | None = None,
) -> ResumoEnvio:
    """Envia o resumo geral para grupos com flag capilaridade (JID único)."""
    ano, mes = periodo_ativo()
    msg = resumo_geral(parceiros, ano, mes, filtros)
    destinos = destinos_para_envio(
        user, "envio_capilaridade", somente_grupos=True
    )
    vistos: set[str] = set()
    unicos: list[DestinoEnvio] = []
    for d in destinos:
        chave = d.jid.strip().lower()
        if chave in vistos:
            continue
        vistos.add(chave)
        unicos.append(d)
    return _enviar_para_lista(
        tipo=EnvioWhatsApp.Tipo.RESUMO,
        mensagem=msg,
        destinos=unicos,
        parceiro=None,
        user=user,
        flag="envio_capilaridade",
    )


def enviar_capilaridade_todos(
    parceiros: list[Parceiro],
    user: AbstractBaseUser | None = None,
    *,
    incluir_resumo: bool = False,
    filtros: dict | None = None,
    enviar_motivacional: bool = True,
) -> ResumoEnvio:
    import time

    from django.conf import settings

    total = ResumoEnvio()
    delay_pdv = max(0.0, float(getattr(settings, "CAPILARIDADE_LOTE_DELAY_SEG", 2.5)))
    # No lote, pausa um pouco maior entre motivacional e planilha do mesmo PDV.
    pausa_mot = max(1.0, delay_pdv * 0.6)

    if incluir_resumo:
        parte = enviar_resumo_capilaridade(parceiros, user, filtros)
        total.enviados += parte.enviados
        total.erros += parte.erros
        total.ignorados += parte.ignorados
        total.detalhes.extend(parte.detalhes)
        if parceiros and delay_pdv > 0:
            time.sleep(delay_pdv)

    for idx, p in enumerate(parceiros):
        if idx > 0 and delay_pdv > 0:
            time.sleep(delay_pdv)
        try:
            parte = enviar_capilaridade_pdv(
                p,
                user,
                filtros,
                enviar_motivacional=enviar_motivacional,
                pausa_apos_motivacional=pausa_mot if enviar_motivacional else 0.0,
            )
        except Exception as exc:
            parte = ResumoEnvio(erros=1, detalhes=[f"{p.nome}: {exc}"])
        total.enviados += parte.enviados
        total.erros += parte.erros
        total.ignorados += parte.ignorados
        total.detalhes.append(f"— {p.nome}: {parte.enviados} ok / {parte.erros} erro")
    return total


def enviar_osab_pdv(parceiro: Parceiro, user: AbstractBaseUser | None = None) -> ResumoEnvio:
    hist = (
        HistoricoOSAB.objects.filter(parceiro=parceiro)
        .exclude(mensagem="")
        .order_by("-data_processamento")
        .first()
    )
    if not hist or not hist.mensagem.strip():
        return ResumoEnvio(ignorados=1, detalhes=[f"{parceiro.nome}: sem relatório OSAB."])
    destinos = destinos_para_envio(user, "envio_osab", parceiro)
    arquivo_bytes, nome_arquivo = planilha_osab(parceiro)
    return _enviar_com_anexo(
        tipo=EnvioWhatsApp.Tipo.OSAB,
        mensagem=hist.mensagem,
        caption=f"📁 *OSAB* — {parceiro.nome}",
        destinos=destinos,
        parceiro=parceiro,
        user=user,
        arquivo_bytes=arquivo_bytes,
        nome_arquivo=nome_arquivo,
        flag="envio_osab",
    )


def enviar_fpd_pdv(
    parceiro: Parceiro,
    user: AbstractBaseUser | None = None,
    *,
    indicador: str = "FPD",
    segmento: str = "todos",
    canal: str = "ambos",
    mes_venc: str | None = None,
) -> ResumoEnvio:
    from ..fpd_format import (
        assunto_email_fpd,
        corpo_texto_email_fpd,
        html_email_fpd,
        visao_fpd,
    )

    canal = (canal or "ambos").strip().lower()
    if canal not in {"whatsapp", "email", "ambos"}:
        canal = "ambos"
    rel = (
        RelatorioFPD.objects.filter(
            parceiro=parceiro, indicador=indicador, segmento=segmento
        )
        .order_by("-criado_em")
        .first()
    )
    visao = visao_fpd(rel, mes_venc) if rel else None
    if not rel or not visao:
        recorte = indicador if segmento == "todos" else f"{indicador} · {segmento}"
        if mes_venc:
            recorte = f"{recorte} · {mes_venc}"
        return ResumoEnvio(
            ignorados=1,
            detalhes=[f"{parceiro.nome}: sem relatório {recorte}."],
        )
    mensagem = visao["mensagem"]
    arquivo_bytes, nome_arquivo = planilha_fpd(rel, mes_venc=mes_venc)
    email_destinos = emails_fpd_especialista(parceiro)
    caption_seg = "" if rel.segmento == "todos" else f" · {rel.get_segmento_display()}"
    if mes_venc:
        caption_seg += f" · {mes_venc}"
    resumo = ResumoEnvio()
    if canal in {"whatsapp", "ambos"}:
        destinos = destinos_para_envio(user, "envio_fpd", parceiro)
        wa = _enviar_com_anexo(
            tipo=EnvioWhatsApp.Tipo.FPD,
            mensagem=mensagem,
            caption=f"📁 *{rel.indicador}{caption_seg}* — {rel.pdv_nome}",
            destinos=destinos,
            parceiro=parceiro,
            user=user,
            arquivo_bytes=arquivo_bytes,
            nome_arquivo=nome_arquivo,
            flag="",
        )
        resumo.enviados += wa.enviados
        resumo.erros += wa.erros
        resumo.ignorados += wa.ignorados
        resumo.detalhes.extend(wa.detalhes)
    if canal in {"email", "ambos"}:
        _talvez_email(
            flag="envio_fpd",
            tipo=EnvioWhatsApp.Tipo.FPD,
            mensagem=mensagem,
            parceiro=parceiro,
            user=user,
            arquivo_bytes=arquivo_bytes,
            nome_arquivo=nome_arquivo,
            resumo=resumo,
            assunto=assunto_email_fpd(rel, mes_venc),
            corpo_texto=corpo_texto_email_fpd(rel, mes_venc),
            corpo_html=html_email_fpd(rel, mes_venc),
            destinos_email=email_destinos,
        )
        if not email_destinos:
            resumo.detalhes.append(
                f"E-mail {rel.indicador} não enviado: PDV {parceiro.nome} "
                "sem especialista com e-mail cadastrado."
            )
    if canal in {"whatsapp", "ambos"}:
        from django.conf import settings

        limite = float(getattr(settings, "FPD_PERCENTUAL_CRITICO", 30))
        if (
            eh_gestor(user)
            and rel.indicador == "FPD"
            and rel.segmento == "todos"
            and visao["percentual"] >= limite
        ):
            criticos = destinos_para_envio(user, "envio_fpd_critico")
            if criticos:
                alerta = (
                    f"🚨 *Alerta FPD crítico — {rel.pdv_nome}*\n"
                    f"Percentual FPD: *{visao['percentual']:.2f}%* (limite {limite:.2f}%)\n\n"
                    f"{mensagem}"
                )
                parte = _enviar_para_lista(
                    tipo=EnvioWhatsApp.Tipo.FPD_CRITICO,
                    mensagem=alerta,
                    destinos=criticos,
                    parceiro=parceiro,
                    user=user,
                    flag="envio_fpd_critico",
                )
                resumo.enviados += parte.enviados
                resumo.erros += parte.erros
                resumo.detalhes.extend(parte.detalhes)
    return resumo


PUBLICO_CHURN_EMPRESARIO = "empresario"
PUBLICO_CHURN_GRUPOS = "grupos"


def destinos_churn_empresarios(parceiro: Parceiro) -> list[DestinoEnvio]:
    """WhatsApp dos empresários ativos do PDV."""
    from ..destinatarios_especialista import jid_individual

    destinos: list[DestinoEnvio] = []
    vistos: set[str] = set()
    for contato in parceiro.contatos.filter(ativo=True):
        if not contato.eh_empresario() or not (contato.telefone or "").strip():
            continue
        jid = jid_individual(contato.telefone)
        if not jid or jid in vistos:
            continue
        vistos.add(jid)
        destinos.append(
            DestinoEnvio(
                jid=jid,
                nome=(contato.nome or "Empresário").strip(),
                parceiro=parceiro,
            )
        )
    return destinos


def destinos_churn_grupos(
    user: AbstractBaseUser | None, parceiro: Parceiro
) -> list[DestinoEnvio]:
    """Somente grupos marcados para Churn nos destinatários."""
    return destinos_para_envio(user, "envio_churn", parceiro, somente_grupos=True)


def enviar_churn_pdv(
    parceiro: Parceiro,
    user: AbstractBaseUser | None = None,
    publico: str = "",
) -> ResumoEnvio:
    from ..pipelines.churn import mensagem_churn_sem_simulador

    publico = (publico or "").strip().lower()
    if publico not in {PUBLICO_CHURN_EMPRESARIO, PUBLICO_CHURN_GRUPOS}:
        return ResumoEnvio(
            erros=1,
            detalhes=["Escolha enviar o Churn para os empresários ou para os grupos."],
        )
    row = (
        HistoricoChurn.objects.filter(parceiro=parceiro)
        .exclude(mensagem="")
        .order_by("-data_analise", "-id")
        .first()
    )
    if not row or not row.mensagem.strip():
        return ResumoEnvio(ignorados=1, detalhes=[f"{parceiro.nome}: sem relatório Churn."])
    para_grupos = publico == PUBLICO_CHURN_GRUPOS
    if para_grupos:
        destinos = destinos_churn_grupos(user, parceiro)
        mensagem = mensagem_churn_sem_simulador(row.mensagem)
        vazio = f"{parceiro.nome}: sem grupo de Churn nos destinatários."
    else:
        destinos = destinos_churn_empresarios(parceiro)
        mensagem = row.mensagem
        vazio = f"{parceiro.nome}: sem WhatsApp de empresário cadastrado."
    if not destinos:
        return ResumoEnvio(ignorados=1, detalhes=[vazio])
    arquivo_bytes, nome_arquivo = planilha_churn(parceiro, incluir_bonus=not para_grupos)
    return _enviar_com_anexo(
        tipo=EnvioWhatsApp.Tipo.CHURN,
        mensagem=mensagem,
        caption=f"📁 *Churn* — {parceiro.nome} (resumo mês a mês + base VOL/NÃO VOL)",
        destinos=destinos,
        parceiro=parceiro,
        user=user,
        arquivo_bytes=arquivo_bytes,
        nome_arquivo=nome_arquivo,
        flag="envio_churn",
    )


def _unicos_jid(destinos: list[DestinoEnvio]) -> list[DestinoEnvio]:
    vistos: set[str] = set()
    unicos: list[DestinoEnvio] = []
    for d in destinos:
        chave = d.jid.strip().lower()
        if chave in vistos:
            continue
        vistos.add(chave)
        unicos.append(d)
    return unicos


def _enviar_com_anexo(
    *,
    tipo: str,
    mensagem: str,
    caption: str,
    destinos: list[DestinoEnvio] | list[Destinatario],
    parceiro: Parceiro | None,
    user: AbstractBaseUser | None,
    arquivo_bytes: bytes,
    nome_arquivo: str,
    flag: str = "",
    email_assunto: str = "",
    email_corpo_texto: str = "",
    email_corpo_html: str = "",
    email_destinos: list[str] | None = None,
) -> ResumoEnvio:
    """Envia documento + texto. Legenda do WhatsApp limita ~1024 chars; o restante vai em mensagem de texto."""
    resumo = ResumoEnvio()
    if not syncwa_configurado():
        return ResumoEnvio(erros=1, detalhes=["WhatsApp (Evolution) não configurado."])
    try:
        inst = instancia_para_envio(user)
    except SyncWAError as exc:
        return ResumoEnvio(erros=1, detalhes=[str(exc)])
    lista = [
        dest
        if isinstance(dest, DestinoEnvio)
        else DestinoEnvio(jid=dest.jid, nome=dest.nome, parceiro=dest.parceiro, destinatario=dest)
        for dest in destinos
    ]
    if not lista:
        return ResumoEnvio(ignorados=1, detalhes=[_msg_sem_destino(user)])

    teste = modo_teste_ativo()
    msg = (mensagem or "").strip()
    caption_curta = (caption or "").strip()
    if not msg:
        msg = caption_curta

    for dest in lista:
        if arquivo_bytes:
            # Preferir caption curta na mídia; mensagem longa completa vai em sendText.
            if caption_curta:
                legenda = caption_curta[:1024]
            elif len(msg) <= 1024:
                legenda = msg
            else:
                legenda = (msg[:200].rstrip() + "…") if msg else ""
            result_doc = enviar_documento(
                dest.jid,
                conteudo=arquivo_bytes,
                file_name=nome_arquivo,
                caption=legenda,
                instance=inst,
            )
            _registrar(
                tipo=tipo,
                mensagem=f"[anexo] {nome_arquivo}\n{legenda}",
                destinatario=dest.destinatario,
                parceiro=parceiro or dest.parceiro,
                user=user,
                result=result_doc,
                modo_teste=teste,
                destino_nome=dest.nome,
            )
            if result_doc.ok:
                resumo.enviados += 1
                resumo.detalhes.append(f"OK anexo → {dest.nome}")
            else:
                resumo.erros += 1
                resumo.detalhes.append(f"ERRO anexo → {dest.nome}: {result_doc.error}")
                continue

            texto_extra = msg if msg and msg != legenda else ""
            if not texto_extra:
                continue
            result_txt = enviar_texto(dest.jid, texto_extra, instance=inst)
            _registrar(
                tipo=tipo,
                mensagem=texto_extra,
                destinatario=dest.destinatario,
                parceiro=parceiro or dest.parceiro,
                user=user,
                result=result_txt,
                modo_teste=teste,
                destino_nome=dest.nome,
            )
            if result_txt.ok:
                resumo.detalhes.append(f"OK texto → {dest.nome}")
            else:
                resumo.erros += 1
                resumo.detalhes.append(f"ERRO texto → {dest.nome}: {result_txt.error}")
            continue

        result_txt = enviar_texto(dest.jid, msg, instance=inst)
        _registrar(
            tipo=tipo,
            mensagem=msg,
            destinatario=dest.destinatario,
            parceiro=parceiro or dest.parceiro,
            user=user,
            result=result_txt,
            modo_teste=teste,
            destino_nome=dest.nome,
        )
        if result_txt.ok:
            resumo.enviados += 1
            resumo.detalhes.append(f"OK texto → {dest.nome}")
        else:
            resumo.erros += 1
            resumo.detalhes.append(f"ERRO texto → {dest.nome}: {result_txt.error}")
    if flag:
        _talvez_email(
            flag=flag,
            tipo=tipo,
            mensagem=msg,
            parceiro=parceiro,
            user=user,
            arquivo_bytes=arquivo_bytes,
            nome_arquivo=nome_arquivo,
            resumo=resumo,
            assunto=email_assunto,
            corpo_texto=email_corpo_texto,
            corpo_html=email_corpo_html,
            destinos_email=email_destinos,
        )
    return resumo


def _ler_arquivo_relatorio(arquivo_field, nome_fallback: str) -> tuple[bytes, str]:
    if not arquivo_field:
        return b"", nome_fallback
    try:
        with arquivo_field.open("rb") as fh:
            return fh.read(), Path(arquivo_field.name).name
    except Exception as exc:
        raise RuntimeError(f"Falha ao ler anexo: {exc}") from exc


def _caption_curta(rel: RelatorioComissionamento) -> str:
    return (
        f"📁 *Comissionamento* — {rel.pdv_nome}\n"
        f"Pedidos: {rel.qtd_pedido} · Linhas: {rel.qtd_linha}"
    )


def _empresa_ciclo_comissionamento(msg: str, rel: RelatorioComissionamento) -> tuple[str, str]:
    m_razao = re.search(r"RAZ[ÃA]O SOCIAL:\s*(.+)", msg, flags=re.IGNORECASE)
    empresa = m_razao.group(1).strip() if m_razao else ""
    if not empresa or empresa == "-":
        empresa = (rel.pdv_nome or (rel.parceiro.nome if rel.parceiro else "")).strip()

    m_ciclo = re.search(r"REFER[ÊE]NCIA:\s*(?:COMISSAO\s*)?([^\n\r]+)", msg, flags=re.IGNORECASE)
    ciclo = m_ciclo.group(1).strip() if m_ciclo else ""
    ciclo = re.sub(r"^COMISS[ÃA]O\s*", "", ciclo, flags=re.IGNORECASE).strip()
    if ciclo == "-":
        ciclo = ""
    return empresa, ciclo


def formatar_mensagem_comissionamento(rel: RelatorioComissionamento) -> str:
    from gestao.pipelines.comissionamento import bloco_orientacao_nf, sem_bloco_orientacao_nf

    msg = (rel.mensagem or "").strip()
    if not msg:
        return ""

    email_esp = ""
    if rel.parceiro and rel.parceiro.especialista and rel.parceiro.especialista.email:
        email_esp = rel.parceiro.especialista.email.strip()

    base = sem_bloco_orientacao_nf(msg)
    empresa, ciclo = _empresa_ciclo_comissionamento(base or msg, rel)
    bloco = bloco_orientacao_nf(empresa, ciclo, email_esp)
    if not base:
        return bloco
    return f"{base}\n\n{bloco}"


def enviar_comissionamento_pdv(
    parceiro: Parceiro,
    user: AbstractBaseUser | None = None,
    *,
    relatorio: RelatorioComissionamento | None = None,
) -> ResumoEnvio:
    rel = relatorio or (
        RelatorioComissionamento.objects.filter(parceiro=parceiro)
        .order_by("-criado_em")
        .first()
    )
    if not rel:
        return ResumoEnvio(ignorados=1, detalhes=["Nenhum relatório encontrado para o parceiro."])
    destinos = destinos_para_envio(user, "envio_comissionamento", parceiro)
    if not destinos:
        spec = parceiro.especialista
        if spec and spec.username.lower() != "admin" and not whatsapp_do_usuario(spec):
            nome_esp = (spec.get_full_name() or spec.username).strip()
            return ResumoEnvio(
                erros=1,
                detalhes=[f"{parceiro.nome}: Especialista {nome_esp} não possui WhatsApp cadastrado em Meu perfil."],
            )
        return ResumoEnvio(ignorados=1, detalhes=[_msg_sem_destino(user)])
    try:
        arquivo_bytes, nome_arquivo = _ler_arquivo_relatorio(
            rel.arquivo, f"comissionamento_{parceiro.nome}.xlsx"
        )
        stem = Path(nome_arquivo).stem
        stem_limpo = re.sub(r"(_[a-zA-Z0-9]{7})+$", "", stem)
        if stem_limpo:
            nome_arquivo = f"{stem_limpo}.xlsx"
    except RuntimeError as exc:
        return ResumoEnvio(erros=1, detalhes=[str(exc)])

    mensagem_final = formatar_mensagem_comissionamento(rel)
    if mensagem_final and mensagem_final != rel.mensagem:
        rel.mensagem = mensagem_final
        rel.save(update_fields=["mensagem"])

    return _enviar_com_anexo(
        tipo=EnvioWhatsApp.Tipo.COMISSIONAMENTO,
        mensagem=mensagem_final or rel.mensagem,
        caption=_caption_curta(rel),
        destinos=destinos,
        parceiro=parceiro,
        user=user,
        arquivo_bytes=arquivo_bytes,
        nome_arquivo=nome_arquivo,
        flag="envio_comissionamento",
    )


def enviar_comissionamento_lote(
    lote_id: int,
    user: AbstractBaseUser | None = None,
    parceiros=None,
) -> ResumoEnvio:
    total = ResumoEnvio()
    qs = RelatorioComissionamento.objects.filter(lote_id=lote_id).select_related("parceiro")
    qs = _filtrar_lote_escopo(qs, user, parceiros, incluir_sem_pdv=False)
    if not qs.exists():
        return ResumoEnvio(ignorados=1, detalhes=["Lote sem relatórios de comissionamento."])
    for rel in qs:
        parte = enviar_comissionamento_pdv(rel.parceiro, user, relatorio=rel)
        total.enviados += parte.enviados
        total.erros += parte.erros
        total.ignorados += parte.ignorados
        total.detalhes.append(
            f"— {rel.pdv_nome}: {parte.enviados} ok / {parte.erros} erro / {parte.ignorados} ign"
        )
    return total


def enviar_comissionamento_email_especialista(
    relatorio: RelatorioComissionamento,
    user: AbstractBaseUser | None = None,
) -> tuple[bool, str]:
    """Envia por e-mail a planilha e o texto de comissionamento para o especialista do parceiro."""
    if not smtp_configurado():
        return False, "Serviço de e-mail (SMTP) não configurado no servidor."

    especialista = relatorio.parceiro.especialista if relatorio.parceiro else None
    email_dest = (especialista.email if especialista else "").strip()
    if not email_dest or "@" not in email_dest:
        nome_esp = (especialista.get_full_name() or especialista.username) if especialista else "Nenhum especialista vinculado"
        return False, f"O parceiro {relatorio.pdv_nome} não possui especialista com e-mail cadastrado ({nome_esp})."

    anexos: list[tuple[str, bytes, str]] = []
    if relatorio.arquivo:
        try:
            dados_arquivo, nome_bruto = _ler_arquivo_relatorio(
                relatorio.arquivo, f"comissionamento_{relatorio.pdv_nome}.xlsx"
            )
            stem = Path(nome_bruto).stem
            stem_limpo = re.sub(r"(_[a-zA-Z0-9]{7})+$", "", stem)
            nome_arquivo = f"{stem_limpo}.xlsx" if stem_limpo else f"comissionamento_{relatorio.pdv_nome}.xlsx"
            mime = mimetypes.guess_type(nome_arquivo)[0] or XLSX_MIME
            anexos.append((nome_arquivo, dados_arquivo, mime))
        except Exception as exc:
            return False, f"Não foi possível ler a planilha de comissionamento: {exc}"

    mensagem_final = formatar_mensagem_comissionamento(relatorio)
    msg = (mensagem_final or relatorio.mensagem or "").strip()

    m_razao = re.search(r"RAZ[ÃA]O SOCIAL:\s*(.+)", msg, flags=re.IGNORECASE)
    empresa = m_razao.group(1).strip() if m_razao else ""
    if not empresa or empresa == "-":
        empresa = (relatorio.pdv_nome or (relatorio.parceiro.nome if relatorio.parceiro else "")).strip()

    m_ciclo = re.search(r"REFER[ÊE]NCIA:\s*(?:COMISSAO\s*)?([^\n\r]+)", msg, flags=re.IGNORECASE)
    ciclo = m_ciclo.group(1).strip() if m_ciclo else ""
    ciclo = re.sub(r"^COMISS[ÃA]O\s*", "", ciclo, flags=re.IGNORECASE).strip()

    if ciclo and ciclo != "-":
        assunto = f"Comissionamento — {empresa}_{ciclo}"
    else:
        assunto = f"Comissionamento — {empresa}"

    nome_esp_display = (especialista.get_full_name() or especialista.username or "Especialista").strip()
    corpo_texto = (mensagem_final or relatorio.mensagem or "").replace("\r\n", "\n").replace("\n", "\r\n").replace("*", "")
    corpo_html = formatar_html_email_comissionamento(relatorio, nome_esp_display)

    ok, erro = enviar_email_com_anexos(
        [email_dest],
        assunto=assunto,
        corpo_texto=corpo_texto,
        corpo_html=corpo_html,
        anexos=anexos,
    )
    if ok:
        return True, f"Planilha e texto de comissionamento enviados para {email_dest} com sucesso!"
    return False, f"Falha ao enviar e-mail para {email_dest}: {erro}"


def formatar_html_email_comissionamento(rel: RelatorioComissionamento, nome_esp: str) -> str:
    """Gera HTML com divs e estilos inline compatíveis com o Outlook/Word e outros clientes de e-mail."""
    import html

    msg = formatar_mensagem_comissionamento(rel) or rel.mensagem or ""

    partes = re.split(
        r"(?i)\n*(?=\*EMISSÃO DE NOTA FISCAL\*|EMISSÃO DE NOTA FISCAL|Orienta[çc][ãa][oõ] para envio do email:?)",
        msg,
        maxsplit=1,
    )
    corpo_dados = partes[0].strip()
    corpo_orientacao = partes[1].strip() if len(partes) > 1 else ""

    def processar_linhas(texto: str) -> str:
        linhas_out = []
        for raw in texto.splitlines():
            linha = raw.strip()
            if not linha:
                linhas_out.append('<div style="height: 8px; line-height: 8px;">&nbsp;</div>')
                continue
            escaped = html.escape(linha)
            formatado = re.sub(r"\*([^*\n\r]+)\*", r"<strong>\1</strong>", escaped)
            if "TOTAL " in linha or "Conferência total" in linha:
                formatado = f'<span style="color: #047857; font-weight: bold;">{formatado}</span>'
            linhas_out.append(f'<div style="margin: 0; padding: 2px 0; line-height: 1.5;">{formatado}</div>')
        return "\n".join(linhas_out)

    dados_html = processar_linhas(corpo_dados)
    orientacao_html = processar_linhas(corpo_orientacao) if corpo_orientacao else ""

    orientacao_box = ""
    if orientacao_html:
        orientacao_box = f"""
        <table width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-top: 16px; background-color: #fefce8; border: 1px solid #fef08a; border-left: 4px solid #eab308; border-radius: 6px;">
          <tr>
            <td style="padding: 14px 16px; font-family: Arial, Helvetica, sans-serif; font-size: 13px; color: #713f12; line-height: 1.5;">
              {orientacao_html}
            </td>
          </tr>
        </table>
        """

    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
</head>
<body style="margin: 0; padding: 10px; background-color: #ffffff; font-family: Arial, Helvetica, sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" border="0" style="font-family: Arial, Helvetica, sans-serif; font-size: 14px; color: #1e293b; line-height: 1.6; max-width: 650px;">
    <tr>
      <td style="padding: 0 0 14px 0;">
        <p style="margin: 0 0 6px 0; font-size: 15px;">Olá, <strong>{html.escape(nome_esp)}</strong>!</p>
        <p style="margin: 0; color: #475569;">Segue em anexo a planilha e abaixo os dados da apuração de comissionamento do parceiro <strong>{html.escape(rel.pdv_nome)}</strong>:</p>
      </td>
    </tr>
    <tr>
      <td style="background-color: #f8fafc; border: 1px solid #cbd5e1; border-radius: 8px; padding: 18px 20px; font-family: Arial, Helvetica, sans-serif; font-size: 13px; color: #1e293b;">
        {dados_html}
      </td>
    </tr>
    {f"<tr><td>{orientacao_box}</td></tr>" if orientacao_box else ""}
    <tr>
      <td style="padding-top: 20px; font-size: 12px; color: #94a3b8; border-top: 1px solid #f1f5f9;">
        NIO ESPECIALISTA Tickets · Gestão de Parceiros
      </td>
    </tr>
  </table>
</body>
</html>"""


def enviar_comissionamento_lote_email(
    lote_id: int,
    user: AbstractBaseUser | None = None,
    parceiros=None,
) -> ResumoEnvio:
    """Envia em lote as planilhas e mensagens de comissionamento para os especialistas de cada PDV."""
    total = ResumoEnvio()
    qs = RelatorioComissionamento.objects.filter(lote_id=lote_id).select_related(
        "parceiro__especialista"
    )
    qs = _filtrar_lote_escopo(qs, user, parceiros, incluir_sem_pdv=False)
    if not qs.exists():
        return ResumoEnvio(ignorados=1, detalhes=["Lote sem relatórios de comissionamento."])

    for rel in qs:
        ok, msg_retorno = enviar_comissionamento_email_especialista(rel, user)
        if ok:
            total.enviados += 1
            total.detalhes.append(f"OK → {rel.pdv_nome}: {msg_retorno}")
        else:
            total.erros += 1
            total.detalhes.append(f"ERRO → {rel.pdv_nome}: {msg_retorno}")

    return total


def enviar_tarefa(rel: RelatorioTarefa, user: AbstractBaseUser | None = None) -> ResumoEnvio:
    destinos = destinos_para_envio(
        user, "envio_tarefas", rel.parceiro, somente_grupos=not rel.parceiro_id
    )
    if not rel.parceiro_id:
        destinos = _unicos_jid(destinos)

    try:
        arquivo_bytes, nome_arquivo = _ler_arquivo_relatorio(
            rel.arquivo, f"tarefas_{rel.tipo_relatorio}.xlsx"
        )
    except RuntimeError as exc:
        return ResumoEnvio(erros=1, detalhes=[str(exc)])

    caption = (
        f"📋 *Tarefas* — {rel.get_tipo_relatorio_display()}\n"
        f"{rel.pdv_nome or 'MG'} · total {rel.total}"
    )
    return _enviar_com_anexo(
        tipo=EnvioWhatsApp.Tipo.TAREFAS,
        mensagem=rel.mensagem,
        caption=caption,
        destinos=destinos,
        parceiro=rel.parceiro,
        user=user,
        arquivo_bytes=arquivo_bytes,
        nome_arquivo=nome_arquivo,
        flag="envio_tarefas",
    )


def enviar_tarefas_todos(
    parceiros,
    user: AbstractBaseUser | None = None,
) -> ResumoEnvio:
    """Último relatório de cada PDV do escopo (+ fechadas/futuros, se gestor)."""
    total = ResumoEnvio()
    vistos: set[int] = set()
    rels: list[RelatorioTarefa] = []
    for p in parceiros:
        rel = RelatorioTarefa.objects.filter(parceiro=p).order_by("-criado_em").first()
        if rel and rel.id not in vistos:
            vistos.add(rel.id)
            rels.append(rel)
    if user is None or (eh_gestor(user) and not gerencia_de(user)):
        for tipo in (
            RelatorioTarefa.TipoRelatorio.FECHADAS,
            RelatorioTarefa.TipoRelatorio.FUTUROS,
        ):
            rel = (
                RelatorioTarefa.objects.filter(parceiro__isnull=True, tipo_relatorio=tipo)
                .order_by("-criado_em")
                .first()
            )
            if rel and rel.id not in vistos:
                vistos.add(rel.id)
                rels.append(rel)
    if not rels:
        return ResumoEnvio(ignorados=1, detalhes=["Nenhum relatório de tarefas no escopo."])
    for rel in rels:
        parte = enviar_tarefa(rel, user)
        total.enviados += parte.enviados
        total.erros += parte.erros
        total.ignorados += parte.ignorados
        rotulo = rel.pdv_nome or rel.get_tipo_relatorio_display()
        total.detalhes.append(f"— {rotulo}: {parte.enviados} ok / {parte.erros} erro")
    return total


def enviar_tarefas_lote(
    lote_id: int,
    user: AbstractBaseUser | None = None,
    parceiros=None,
) -> ResumoEnvio:
    total = ResumoEnvio()
    qs = RelatorioTarefa.objects.filter(lote_id=lote_id).select_related("parceiro")
    qs = _filtrar_lote_escopo(qs, user, parceiros)
    if not qs.exists():
        return ResumoEnvio(ignorados=1, detalhes=["Lote sem relatórios de tarefas."])
    for rel in qs:
        parte = enviar_tarefa(rel, user)
        total.enviados += parte.enviados
        total.erros += parte.erros
        total.ignorados += parte.ignorados
        rotulo = rel.pdv_nome or rel.get_tipo_relatorio_display()
        total.detalhes.append(f"— {rotulo}: {parte.enviados} ok / {parte.erros} erro")
    return total


def enviar_venda_indevida(rel: RelatorioVendaIndevida, user: AbstractBaseUser | None = None) -> ResumoEnvio:
    destinos = destinos_para_envio(
        user,
        "envio_venda_indevida",
        None if rel.consolidado or not rel.parceiro_id else rel.parceiro,
        somente_grupos=bool(rel.consolidado or not rel.parceiro_id),
    )
    if rel.consolidado or not rel.parceiro_id:
        destinos = _unicos_jid(destinos)

    try:
        arquivo_bytes, nome_arquivo = _ler_arquivo_relatorio(rel.arquivo, "vi.xlsx")
    except RuntimeError as exc:
        return ResumoEnvio(erros=1, detalhes=[str(exc)])

    caption = (
        f"🚨 *VI* — {'consolidado' if rel.consolidado else rel.pdv_nome}\n"
        f"Total: {rel.total}"
    )
    return _enviar_com_anexo(
        tipo=EnvioWhatsApp.Tipo.VENDA_INDEVIDA,
        mensagem=rel.mensagem,
        caption=caption,
        destinos=destinos,
        parceiro=rel.parceiro,
        user=user,
        arquivo_bytes=arquivo_bytes,
        nome_arquivo=nome_arquivo,
        flag="envio_venda_indevida",
    )


def enviar_venda_indevida_lote(
    lote_id: int,
    user: AbstractBaseUser | None = None,
    *,
    incluir_consolidado: bool = True,
    parceiros=None,
) -> ResumoEnvio:
    total = ResumoEnvio()
    qs = RelatorioVendaIndevida.objects.filter(lote_id=lote_id).select_related("parceiro")
    if not incluir_consolidado:
        qs = qs.filter(consolidado=False)
    qs = _filtrar_lote_escopo(qs, user, parceiros)
    if not qs.exists():
        return ResumoEnvio(ignorados=1, detalhes=["Lote sem relatórios de venda indevida."])
    for rel in qs:
        parte = enviar_venda_indevida(rel, user)
        total.enviados += parte.enviados
        total.erros += parte.erros
        total.ignorados += parte.ignorados
        rotulo = "consolidado" if rel.consolidado else rel.pdv_nome
        total.detalhes.append(f"— {rotulo}: {parte.enviados} ok / {parte.erros} erro")
    return total


def enviar_recompra(rel: RelatorioRecompra, user: AbstractBaseUser | None = None) -> ResumoEnvio:
    destinos = destinos_para_envio(
        user,
        "envio_recompra",
        None if rel.consolidado or not rel.parceiro_id else rel.parceiro,
        somente_grupos=bool(rel.consolidado or not rel.parceiro_id),
    )
    if rel.consolidado or not rel.parceiro_id:
        destinos = _unicos_jid(destinos)

    try:
        arquivo_bytes, nome_arquivo = _ler_arquivo_relatorio(rel.arquivo, "recompra.xlsx")
    except RuntimeError as exc:
        return ResumoEnvio(erros=1, detalhes=[str(exc)])

    caption = (
        f"🔁 *Recompra* — {'consolidado' if rel.consolidado else rel.pdv_nome}\n"
        f"Total: {rel.total}"
    )
    return _enviar_com_anexo(
        tipo=EnvioWhatsApp.Tipo.RECOMPRA,
        mensagem=rel.mensagem,
        caption=caption,
        destinos=destinos,
        parceiro=rel.parceiro,
        user=user,
        arquivo_bytes=arquivo_bytes,
        nome_arquivo=nome_arquivo,
        flag="envio_recompra",
    )


def enviar_recompra_lote(
    lote_id: int,
    user: AbstractBaseUser | None = None,
    *,
    incluir_consolidado: bool = True,
    parceiros=None,
) -> ResumoEnvio:
    total = ResumoEnvio()
    qs = RelatorioRecompra.objects.filter(lote_id=lote_id).select_related("parceiro")
    if not incluir_consolidado:
        qs = qs.filter(consolidado=False)
    qs = _filtrar_lote_escopo(qs, user, parceiros)
    if not qs.exists():
        return ResumoEnvio(ignorados=1, detalhes=["Lote sem relatórios de recompra."])
    for rel in qs:
        parte = enviar_recompra(rel, user)
        total.enviados += parte.enviados
        total.erros += parte.erros
        total.ignorados += parte.ignorados
        rotulo = "consolidado" if rel.consolidado else rel.pdv_nome
        total.detalhes.append(f"— {rotulo}: {parte.enviados} ok / {parte.erros} erro")
    return total


def enviar_parcial(
    parceiro: Parceiro,
    user: AbstractBaseUser | None,
    *,
    arquivo_bytes: bytes,
    nome_arquivo: str,
    caption: str = "",
) -> ResumoEnvio:
    if not arquivo_bytes:
        return ResumoEnvio(erros=1, detalhes=["Anexe uma imagem para o parcial."])
    from ..pipelines.resultados import caption_parcial_envio

    texto = caption_parcial_envio(caption, parceiro)
    destinos = destinos_para_envio(user, "envio_resultados", parceiro)
    return _enviar_com_anexo(
        tipo=EnvioWhatsApp.Tipo.PARCIAL,
        mensagem=texto,
        caption=texto,
        destinos=destinos,
        parceiro=parceiro,
        user=user,
        arquivo_bytes=arquivo_bytes,
        nome_arquivo=nome_arquivo,
        flag="envio_resultados",
    )


def enviar_parcial_todos(
    parceiros: list[Parceiro],
    user: AbstractBaseUser | None,
    *,
    arquivo_bytes: bytes,
    nome_arquivo: str,
    caption: str = "",
) -> ResumoEnvio:
    total = ResumoEnvio()
    if not arquivo_bytes:
        return ResumoEnvio(erros=1, detalhes=["Anexe uma imagem para o parcial."])
    for p in parceiros:
        parte = enviar_parcial(
            p,
            user,
            arquivo_bytes=arquivo_bytes,
            nome_arquivo=nome_arquivo,
            caption=caption,
        )
        total.enviados += parte.enviados
        total.erros += parte.erros
        total.ignorados += parte.ignorados
        total.detalhes.append(f"— {p.nome}: {parte.enviados} ok / {parte.erros} erro")
    if not parceiros:
        total.ignorados += 1
        total.detalhes.append("Nenhum PDV no escopo.")
    return total


def enviar_acumulado_pdv(
    parceiro: Parceiro,
    user: AbstractBaseUser | None = None,
    *,
    ano: int | None = None,
    mes: int | None = None,
) -> ResumoEnvio:
    from ..pipelines.resultados import linhas_acumulado, mensagem_acumulado_pdv

    if ano is None or mes is None:
        ano, mes = periodo_ativo()
    resumo = linhas_acumulado([parceiro], ano, mes)
    linhas = resumo.get("linhas") or []
    if not linhas:
        return ResumoEnvio(ignorados=1, detalhes=[f"{parceiro.nome}: sem dados de acumulado."])
    mensagem = mensagem_acumulado_pdv(
        linhas[0], d0=resumo.get("d0"), d1=resumo.get("d1"), ano=ano, mes=mes
    )
    destinos = destinos_para_envio(user, "envio_resultados", parceiro)
    arquivo_bytes, nome_arquivo = planilha_acumulado(resumo)
    return _enviar_com_anexo(
        tipo=EnvioWhatsApp.Tipo.ACUMULADO,
        mensagem=mensagem,
        caption=f"📊 *Acumulado {mes:02d}/{ano}* — {parceiro.nome}",
        destinos=destinos,
        parceiro=parceiro,
        user=user,
        arquivo_bytes=arquivo_bytes,
        nome_arquivo=nome_arquivo,
        flag="envio_resultados",
    )


def enviar_acumulado_todos(
    parceiros: list[Parceiro],
    user: AbstractBaseUser | None = None,
    *,
    ano: int | None = None,
    mes: int | None = None,
) -> ResumoEnvio:
    total = ResumoEnvio()
    for p in parceiros:
        parte = enviar_acumulado_pdv(p, user, ano=ano, mes=mes)
        total.enviados += parte.enviados
        total.erros += parte.erros
        total.ignorados += parte.ignorados
        total.detalhes.append(f"— {p.nome}: {parte.enviados} ok / {parte.erros} erro")
    if not parceiros:
        total.ignorados += 1
        total.detalhes.append("Nenhum PDV no escopo.")
    return total


def enviar_ranking(
    parceiros: list[Parceiro],
    user: AbstractBaseUser | None = None,
    *,
    destinatario_id: int | None = None,
) -> ResumoEnvio:
    from ..ranking_imagem import imagem_ranking
    from ..pipelines.resultados import montar_ranking

    ranking = montar_ranking(parceiros)
    periodo = ranking.get("periodo") or {}
    fim = periodo.get("fim")
    periodo_txt = fim.strftime("%m/%Y") if fim else ""
    caption = f"🏆 *Ranking VB*{f' · {periodo_txt}' if periodo_txt else ''}"

    if destinatario_id:
        from django.db.models import Q

        dest = (
            Destinatario.objects.filter(
                pk=destinatario_id,
                ativo=True,
                owner__isnull=True,
                tipo=Destinatario.TipoDestino.GRUPO,
                envio_resultados=True,
            )
            .filter(Q(ranking_consolidado=True) | Q(parceiro__in=parceiros))
            .select_related("parceiro")
            .first()
        )
        if not dest:
            return ResumoEnvio(
                erros=1,
                detalhes=["Grupo inválido ou sem flag Resultados no escopo."],
            )
        destinos = [
            DestinoEnvio(
                jid=dest.jid,
                nome=dest.nome,
                parceiro=dest.parceiro,
                destinatario=dest,
            )
        ]
    else:
        return ResumoEnvio(erros=1, detalhes=["Escolha o grupo WhatsApp para enviar o ranking."])

    arquivo_bytes, nome_arquivo = imagem_ranking(ranking)
    return _enviar_com_anexo(
        tipo=EnvioWhatsApp.Tipo.RANKING,
        mensagem=caption,
        caption=caption,
        destinos=destinos,
        parceiro=None,
        user=user,
        arquivo_bytes=arquivo_bytes,
        nome_arquivo=nome_arquivo,
        flag="envio_resultados",
    )


def _destino_grupo(destinatario_id: int, parceiros: list[Parceiro] | None = None, user=None) -> list[DestinoEnvio]:
    from django.db.models import Q
    from tickets.acesso import eh_gestor

    qs = Destinatario.objects.filter(
        pk=destinatario_id,
        ativo=True,
        tipo=Destinatario.TipoDestino.GRUPO,
        envio_resultados=True,
    )
    if user and not eh_gestor(user):
        qs = qs.filter(Q(owner__isnull=True) | Q(owner=user))
    else:
        qs = qs.filter(owner__isnull=True)
    if parceiros is not None:
        qs = qs.filter(Q(ranking_consolidado=True) | Q(parceiro__in=parceiros))
    dest = qs.select_related("parceiro").first()
    if not dest:
        return []
    return [
        DestinoEnvio(
            jid=dest.jid,
            nome=dest.nome,
            parceiro=dest.parceiro,
            destinatario=dest,
        )
    ]


def _enviar_parcial_imagem(
    *,
    png: bytes,
    nome: str,
    caption: str,
    destinos: list[DestinoEnvio],
    parceiro: Parceiro | None,
    user: AbstractBaseUser | None,
) -> ResumoEnvio:
    return _enviar_com_anexo(
        tipo=EnvioWhatsApp.Tipo.PARCIAL,
        mensagem=caption,
        caption=caption,
        destinos=destinos,
        parceiro=parceiro,
        user=user,
        arquivo_bytes=png,
        nome_arquivo=nome,
        flag="envio_resultados",
    )


def _destino_especialista(especialista_id: int) -> list[DestinoEnvio]:
    from django.contrib.auth import get_user_model

    user = get_user_model().objects.filter(pk=especialista_id).first()
    if not user:
        return []
    jid = whatsapp_do_usuario(user)
    if not jid:
        return []
    nome = (user.get_full_name() or user.username or "Especialista").strip()
    return [DestinoEnvio(jid=jid, nome=nome)]


def enviar_parcial_gerencia(
    dados: dict,
    user: AbstractBaseUser | None,
    *,
    destinatario_id: int | None = None,
    parceiros: list[Parceiro] | None = None,
    nota: str = "",
) -> ResumoEnvio:
    from ..parcial_imagem import imagem_parcial_gerencia
    from ..pipelines.parcial_vendas import caption_imagem_parcial

    if not dados or not dados.get("linhas"):
        return ResumoEnvio(erros=1, detalhes=["Importe a base Excel antes de enviar."])
    if not destinatario_id:
        return ResumoEnvio(erros=1, detalhes=["Escolha o grupo de gerência."])
    destinos = _destino_grupo(destinatario_id, parceiros, user)
    if not destinos:
        return ResumoEnvio(erros=1, detalhes=["Grupo inválido ou sem flag Resultados."])
    from tickets.acesso import gerencia_de
    gerencia = gerencia_de(user) or "PP"
    png, nome = imagem_parcial_gerencia(dados, titulo=f"Parceiros {gerencia}")
    caption = caption_imagem_parcial(dados, sufixo=f"Parceiros {gerencia}", nota=nota)
    return _enviar_parcial_imagem(
        png=png,
        nome=nome,
        caption=caption,
        destinos=destinos,
        parceiro=None,
        user=user,
    )


def enviar_parcial_consolidado(
    dados: dict,
    user: AbstractBaseUser | None,
    *,
    destinatario_id: int | None = None,
    parceiros: list[Parceiro] | None = None,
    nota: str = "",
    titulo: str = "Carteira PP",
) -> ResumoEnvio:
    """Envia a imagem Carteira PP (todos os PDVs) para o grupo Parceiros_PP_Nio."""
    from ..parcial_imagem import imagem_parcial_especialistas
    from ..pipelines.parcial_vendas import caption_imagem_parcial

    if not dados or not dados.get("linhas"):
        return ResumoEnvio(erros=1, detalhes=["Importe a base Excel antes de enviar."])
    if not destinatario_id:
        return ResumoEnvio(erros=1, detalhes=["Grupo consolidado não encontrado nos Destinatários."])
    destinos = _destino_grupo(destinatario_id, parceiros, user)
    if not destinos:
        return ResumoEnvio(erros=1, detalhes=["Grupo inválido ou sem flag Resultados."])
    png, nome = imagem_parcial_especialistas(dados, titulo=titulo)
    caption = caption_imagem_parcial(dados, sufixo=titulo, nota=nota)
    return _enviar_parcial_imagem(
        png=png,
        nome=nome,
        caption=caption,
        destinos=destinos,
        parceiro=None,
        user=user,
    )


def enviar_parcial_especialista(
    dados: dict,
    user: AbstractBaseUser | None,
    *,
    especialista_id: int,
    nota: str = "",
) -> ResumoEnvio:
    from ..parcial_imagem import imagem_parcial_especialista
    from ..pipelines.parcial_vendas import agrupar_por_especialista, caption_imagem_parcial

    if not dados or not dados.get("linhas"):
        return ResumoEnvio(erros=1, detalhes=["Importe a base Excel antes de enviar."])
    grupo = next(
        (g for g in agrupar_por_especialista(dados["linhas"]) if g.get("especialista_id") == especialista_id),
        None,
    )
    if not grupo:
        return ResumoEnvio(erros=1, detalhes=["Especialista sem PDVs na base importada."])
    destinos = _destino_especialista(especialista_id)
    if not destinos:
        return ResumoEnvio(erros=1, detalhes=["WhatsApp do especialista não cadastrado."])
    png, nome = imagem_parcial_especialista(grupo, dados)
    caption = caption_imagem_parcial(dados, sufixo=grupo["especialista"], nota=nota)
    return _enviar_parcial_imagem(
        png=png,
        nome=nome,
        caption=caption,
        destinos=destinos,
        parceiro=None,
        user=user,
    )


def enviar_parcial_carteira(
    parceiros: list[Parceiro],
    user: AbstractBaseUser | None,
    dados: dict,
    *,
    nota: str = "",
) -> ResumoEnvio:
    """Envia a carteira do usuário logado (especialista)."""
    if user is None:
        return ResumoEnvio(erros=1, detalhes=["Usuário inválido."])
    return enviar_parcial_especialista(
        dados,
        user,
        especialista_id=user.id,
        nota=nota,
    )


def enviar_parcial_grupos(
    parceiros: list[Parceiro],
    user: AbstractBaseUser | None,
    dados: dict,
    *,
    nota: str = "",
) -> ResumoEnvio:
    """Envia imagem individual para o grupo de cada PDV no escopo."""
    from ..parcial_imagem import imagem_parcial_pdv
    from ..pipelines.parcial_vendas import caption_imagem_parcial, linha_pdv

    if not dados or not dados.get("linhas"):
        return ResumoEnvio(erros=1, detalhes=["Importe a base Excel antes de enviar."])
    total = ResumoEnvio()
    for parceiro in parceiros:
        linha = linha_pdv(dados, parceiro.pk)
        if not linha:
            total.ignorados += 1
            total.detalhes.append(f"— {parceiro.nome}: fora da base importada.")
            continue
        png, nome = imagem_parcial_pdv(linha, dados)
        caption = caption_imagem_parcial(dados, sufixo=parceiro.nome, nota=nota)
        parte = _enviar_parcial_imagem(
            png=png,
            nome=nome,
            caption=caption,
            destinos=destinos_para_envio(user, "envio_resultados", parceiro),
            parceiro=parceiro,
            user=user,
        )
        total.enviados += parte.enviados
        total.erros += parte.erros
        total.ignorados += parte.ignorados
        total.detalhes.append(f"— {parceiro.nome}: {parte.enviados} ok / {parte.erros} erro")
    if not parceiros:
        total.ignorados += 1
        total.detalhes.append("Nenhum PDV no escopo.")
    return total


def enviar_parcial_pdv(
    parceiro: Parceiro,
    user: AbstractBaseUser | None,
    dados: dict,
    *,
    nota: str = "",
) -> ResumoEnvio:
    from ..parcial_imagem import imagem_parcial_pdv
    from ..pipelines.parcial_vendas import caption_imagem_parcial, linha_pdv

    linha = linha_pdv(dados, parceiro.pk)
    if not linha:
        return ResumoEnvio(ignorados=1, detalhes=[f"{parceiro.nome}: fora da base importada."])
    png, nome = imagem_parcial_pdv(linha, dados)
    caption = caption_imagem_parcial(dados, sufixo=parceiro.nome, nota=nota)
    return _enviar_parcial_imagem(
        png=png,
        nome=nome,
        caption=caption,
        destinos=destinos_para_envio(user, "envio_resultados", parceiro),
        parceiro=parceiro,
        user=user,
    )


def enviar_clima_operacional_grupo(
    user: AbstractBaseUser | None,
    *,
    mensagem: str,
    destinatario_id: int | None = None,
    parceiros: list[Parceiro] | None = None,
) -> ResumoEnvio:
    """Texto livre para o mesmo grupo usado na parcial (envio_resultados)."""
    texto = (mensagem or "").strip()
    if not texto:
        return ResumoEnvio(ignorados=1, detalhes=["Informe a mensagem."])
    if not destinatario_id:
        return ResumoEnvio(erros=1, detalhes=["Escolha o grupo."])
    destinos = _destino_grupo(destinatario_id, parceiros, user)
    if not destinos:
        return ResumoEnvio(erros=1, detalhes=["Grupo inválido ou sem flag Resultados."])
    return _enviar_para_lista(
        tipo=EnvioWhatsApp.Tipo.CLIMA,
        mensagem=texto,
        destinos=destinos,
        parceiro=None,
        user=user,
    )


def enviar_clima_operacional_destinatarios(
    user: AbstractBaseUser | None,
    *,
    mensagem: str,
    destinatario_ids: list[int] | None = None,
) -> ResumoEnvio:
    """Texto livre só para Destinatários do owner logado (grupo + individual)."""
    texto = (mensagem or "").strip()
    if not texto:
        return ResumoEnvio(ignorados=1, detalhes=["Informe a mensagem."])
    if user is None or not getattr(user, "pk", None):
        return ResumoEnvio(erros=1, detalhes=["Usuário sem permissão para este envio."])
    ids = [int(x) for x in (destinatario_ids or []) if str(x).isdigit() or isinstance(x, int)]
    if not ids:
        return ResumoEnvio(erros=1, detalhes=["Selecione ao menos um destinatário."])
    destinos = list(
        Destinatario.objects.filter(
            pk__in=ids,
            owner=user,
            ativo=True,
        )
        .select_related("parceiro")
        .order_by("tipo", "nome")
    )
    if not destinos:
        return ResumoEnvio(
            erros=1,
            detalhes=["Nenhum destinatário válido na sua lista (individual/grupo)."],
        )
    if len(destinos) < len(set(ids)):
        # IDs de outro owner ou inexistentes foram filtrados
        pass
    return _enviar_para_lista(
        tipo=EnvioWhatsApp.Tipo.CLIMA,
        mensagem=texto,
        destinos=destinos,
        parceiro=None,
        user=user,
    )


def _numero_exibicao(numero: str) -> str:
    digitos = "".join(ch for ch in (numero or "") if ch.isdigit())
    if len(digitos) == 13 and digitos.startswith("55"):
        return f"+{digitos[:2]} ({digitos[2:4]}) {digitos[4:9]}-{digitos[9:]}"
    if len(digitos) == 12 and digitos.startswith("55"):
        return f"+{digitos[:2]} ({digitos[2:4]}) {digitos[4:8]}-{digitos[8:]}"
    return (numero or "").strip()


def _nomear_conversas(user: AbstractBaseUser, conversas: list[dict]) -> list[dict]:
    """Completa nomes ausentes com os destinatários cadastrados e monta o rótulo."""
    from .syncwa import normalizar_destino

    cadastrados: dict[str, str] = {}
    qs = Destinatario.objects.filter(ativo=True)
    qs = qs.filter(owner__isnull=True) if eh_gestor(user) else qs.filter(owner=user)
    for jid, nome in qs.values_list("jid", "nome"):
        try:
            cadastrados.setdefault(chave_conversa(normalizar_destino(jid)), nome)
        except SyncWAError:
            continue

    saida = []
    for c in conversas:
        nome = c["nome"]
        cadastrado = cadastrados.get(chave_conversa(c["jid"]))
        if cadastrado and (nome == "Grupo" or nome.isdigit()):
            nome = cadastrado
        rotulo = nome
        if not c["grupo"] and "@lid" not in c["jid"]:
            numero = _numero_exibicao(c["jid"].split("@", 1)[0])
            if numero and numero != nome:
                rotulo = f"{nome} · {numero}"
        saida.append({**c, "nome": nome, "rotulo": rotulo})
    saida.sort(key=lambda c: (not c["grupo"], c["nome"].casefold()))
    return saida


def preparar_mensagem_livre(user: AbstractBaseUser | None) -> dict:
    """Sessão do WhatsApp logado e as conversas, grupos e contatos dele."""
    from django.core.exceptions import ObjectDoesNotExist

    from .evolution_connection import EvolutionConnectionService
    from .instancia import MSG_SEM_INSTANCIA, gravar_status, instancia_global

    sessao = {
        "connected": False,
        "numero": "",
        "numero_exibicao": "",
        "erro": "",
        "instance": "",
    }
    vazio = {"sessao": sessao, "grupos": [], "individuais": []}
    if user is None or not getattr(user, "pk", None):
        sessao["erro"] = MSG_SEM_INSTANCIA
        return vazio
    if not syncwa_configurado():
        sessao["erro"] = "WhatsApp (Evolution) não está configurado neste ambiente."
        return vazio
    from tickets.acesso import eh_gestor

    if eh_gestor(user):
        inst = instancia_global()
    else:
        try:
            inst = user.instancia_whatsapp.nome
        except (ObjectDoesNotExist, AttributeError):
            sessao["erro"] = MSG_SEM_INSTANCIA
            return vazio
    sessao["instance"] = inst
    servico = EvolutionConnectionService(instance_name=inst)
    status = dict(servico.get_status())
    if status.get("connected") and not status.get("owner"):
        status["owner"] = servico.get_owner()
    if not eh_gestor(user):
        gravar_status(user, status)
    sessao["connected"] = bool(status.get("connected"))
    sessao["numero"] = str(status.get("owner") or "")
    if sessao["connected"] and not sessao["numero"] and not eh_gestor(user):
        sessao["numero"] = user.instancia_whatsapp.numero or ""
    sessao["numero_exibicao"] = _numero_exibicao(sessao["numero"])
    if not sessao["connected"]:
        sessao["erro"] = "Conecte o WhatsApp para ver as conversas abertas."
        return vazio
    lista = listar_conversas(instance=inst)
    if not lista.get("ok"):
        sessao["erro"] = str(lista.get("error") or "Não foi possível ler as conversas.")
        return vazio
    conversas = _nomear_conversas(user, lista.get("conversas") or [])
    return {
        "sessao": sessao,
        "grupos": [c for c in conversas if c["grupo"]],
        "individuais": [c for c in conversas if not c["grupo"]],
    }


IMAGEM_LIVRE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
IMAGEM_LIVRE_MIMES = {
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/webp",
    "image/gif",
}
IMAGEM_LIVRE_MAX_BYTES = 8 * 1024 * 1024


def _ler_imagem_mensagem_livre(uploaded) -> tuple[bytes, str, str] | str:
    """Valida upload de imagem. Retorna (bytes, nome, mime) ou mensagem de erro."""
    if uploaded is None:
        return "Anexe uma imagem."
    nome = Path(getattr(uploaded, "name", "") or "imagem.png").name
    ext = Path(nome).suffix.lower()
    mime_raw = (getattr(uploaded, "content_type", None) or "").split(";")[0].strip().lower()
    if ext not in IMAGEM_LIVRE_EXTS and mime_raw not in IMAGEM_LIVRE_MIMES:
        return "Só é permitido anexar imagem (PNG, JPG, JPEG, WEBP ou GIF)."
    if mime_raw and mime_raw not in IMAGEM_LIVRE_MIMES and not mime_raw.startswith("image/"):
        return "Só é permitido anexar imagem (PNG, JPG, JPEG, WEBP ou GIF)."
    tamanho = int(getattr(uploaded, "size", 0) or 0)
    if tamanho <= 0:
        return "Arquivo de imagem vazio."
    if tamanho > IMAGEM_LIVRE_MAX_BYTES:
        return "Imagem acima de 8 MB."
    try:
        dados = uploaded.read()
    except Exception as exc:  # pragma: no cover
        return f"Falha ao ler a imagem: {exc}"
    if not dados:
        return "Arquivo de imagem vazio."
    mime = mime_raw if mime_raw in IMAGEM_LIVRE_MIMES else None
    if not mime:
        mime = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
            ".gif": "image/gif",
        }.get(ext) or "image/jpeg"
    if ext not in IMAGEM_LIVRE_EXTS:
        # content-type ok, mas sem extensão reconhecida — força uma
        nome = f"{Path(nome).stem or 'imagem'}.jpg"
    return dados, nome[:80], mime


def enviar_mensagem_livre(
    user: AbstractBaseUser | None,
    *,
    jid: str,
    mensagem: str,
    imagem=None,
) -> ResumoEnvio:
    """Texto e/ou imagem só para uma conversa que já existe no WhatsApp logado."""
    texto = (mensagem or "").strip()
    tem_imagem = imagem is not None and bool(getattr(imagem, "name", None) or getattr(imagem, "size", 0))
    if not texto and not tem_imagem:
        return ResumoEnvio(ignorados=1, detalhes=["Informe a mensagem ou anexe uma imagem."])
    if not (jid or "").strip():
        return ResumoEnvio(erros=1, detalhes=["Escolha uma conversa."])
    if not syncwa_configurado():
        return ResumoEnvio(erros=1, detalhes=["WhatsApp (Evolution) não configurado."])

    imagem_dados = b""
    imagem_nome = ""
    imagem_mime = ""
    if tem_imagem:
        lido = _ler_imagem_mensagem_livre(imagem)
        if isinstance(lido, str):
            return ResumoEnvio(erros=1, detalhes=[lido])
        imagem_dados, imagem_nome, imagem_mime = lido

    try:
        inst = instancia_da_sessao(user)
    except SyncWAError as exc:
        return ResumoEnvio(erros=1, detalhes=[str(exc)])
    lista = listar_conversas(instance=inst)
    if not lista.get("ok"):
        return ResumoEnvio(
            erros=1,
            detalhes=[str(lista.get("error") or "Não foi possível ler as conversas.")],
        )
    chave = chave_conversa(jid)
    conversa = next(
        (c for c in lista.get("conversas") or [] if chave_conversa(c["jid"]) == chave),
        None,
    )
    if not conversa and lista.get("cache"):
        lista = listar_conversas(instance=inst, atualizar=True)
        conversa = next(
            (c for c in lista.get("conversas") or [] if chave_conversa(c["jid"]) == chave),
            None,
        )
    if not conversa:
        return ResumoEnvio(
            erros=1,
            detalhes=["Essa conversa não está aberta neste WhatsApp."],
        )
    conversa = _nomear_conversas(user, [conversa])[0]

    if imagem_dados:
        result = enviar_documento(
            conversa["jid"],
            conteudo=imagem_dados,
            file_name=imagem_nome,
            caption=texto[:1024],
            mime_type=imagem_mime,
            instance=inst,
        )
        msg_registro = f"[imagem] {imagem_nome}" + (f"\n{texto}" if texto else "")
    else:
        result = enviar_texto(conversa["jid"], texto, instance=inst)
        msg_registro = texto

    _registrar(
        tipo=EnvioWhatsApp.Tipo.LIVRE,
        mensagem=msg_registro,
        destinatario=None,
        parceiro=None,
        user=user,
        result=result,
        modo_teste=modo_teste_ativo(),
        destino_nome=conversa["nome"],
    )
    resumo = ResumoEnvio()
    if result.ok:
        resumo.enviados = 1
        resumo.detalhes.append(f"OK → {conversa['nome']}")
    else:
        resumo.erros = 1
        resumo.detalhes.append(f"ERRO → {conversa['nome']}: {result.error}")
    return resumo
