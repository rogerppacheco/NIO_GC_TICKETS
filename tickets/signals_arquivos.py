"""Signals de auditoria para modelos com FileField."""
from __future__ import annotations

from django.db.models.signals import post_save, pre_delete, pre_save
from django.dispatch import receiver

from .arquivo_auditoria import _basename, arquivar_copia, registrar_historico, usuario_atual
from .models import Anexo, ComunicadoAnexo, HistoricoArquivo, ProcessoAnexo


def _nome_exibicao(instance) -> str:
    for attr in ("nome_original", "titulo", "nome_exibicao"):
        valor = getattr(instance, attr, None)
        if callable(valor):
            try:
                valor = valor()
            except Exception:  # noqa: BLE001
                valor = None
        if valor:
            return str(valor)
    arquivo = getattr(instance, "arquivo", None)
    return _basename(getattr(arquivo, "name", "") or "") or "arquivo"


def _origem_de(instance) -> str:
    if isinstance(instance, Anexo):
        return HistoricoArquivo.Origem.TICKET
    if isinstance(instance, ProcessoAnexo):
        return HistoricoArquivo.Origem.REPOSITORIO
    if isinstance(instance, ComunicadoAnexo):
        return HistoricoArquivo.Origem.COMUNICADO
    return HistoricoArquivo.Origem.TICKET


def _ticket_de(instance):
    return getattr(instance, "ticket", None)


def _usuario_de(instance):
    user = usuario_atual()
    if user:
        return user
    return getattr(instance, "enviado_por", None)


@receiver(pre_save, sender=Anexo)
@receiver(pre_save, sender=ProcessoAnexo)
@receiver(pre_save, sender=ComunicadoAnexo)
def arquivo_pre_save(sender, instance, **kwargs):
    if getattr(instance, "_skip_arquivo_auditoria", False):
        return
    if not instance.pk:
        instance._arquivo_antigo_nome = None
        return
    try:
        antigo = sender.objects.get(pk=instance.pk)
    except sender.DoesNotExist:
        instance._arquivo_antigo_nome = None
        return
    antigo_nome = getattr(antigo.arquivo, "name", "") or ""
    novo_nome = getattr(instance.arquivo, "name", "") or ""
    if antigo_nome and novo_nome and antigo_nome != novo_nome:
        instance._arquivo_antigo_nome = antigo_nome
        instance._arquivo_antigo_exibicao = _nome_exibicao(antigo)
        instance._arquivo_arquivado = arquivar_copia(antigo_nome)
    else:
        instance._arquivo_antigo_nome = None


@receiver(post_save, sender=Anexo)
@receiver(post_save, sender=ProcessoAnexo)
@receiver(post_save, sender=ComunicadoAnexo)
def arquivo_post_save(sender, instance, created, **kwargs):
    if getattr(instance, "_skip_arquivo_auditoria", False):
        return
    arquivo_nome = getattr(instance.arquivo, "name", "") or ""
    if created:
        registrar_historico(
            acao=HistoricoArquivo.Acao.CRIADO,
            nome_arquivo=_nome_exibicao(instance),
            url_ou_caminho=arquivo_nome,
            origem=_origem_de(instance),
            content_object=instance,
            ticket=_ticket_de(instance),
            usuario=_usuario_de(instance),
        )
        return

    antigo = getattr(instance, "_arquivo_antigo_nome", None)
    if not antigo:
        return
    registrar_historico(
        acao=HistoricoArquivo.Acao.ATUALIZADO,
        nome_arquivo=getattr(instance, "_arquivo_antigo_exibicao", None) or _basename(antigo),
        nome_arquivo_novo=_nome_exibicao(instance),
        url_ou_caminho=getattr(instance, "_arquivo_arquivado", None) or antigo,
        origem=_origem_de(instance),
        content_object=instance,
        ticket=_ticket_de(instance),
        usuario=_usuario_de(instance),
    )
    instance._arquivo_antigo_nome = None


@receiver(pre_delete, sender=Anexo)
@receiver(pre_delete, sender=ProcessoAnexo)
@receiver(pre_delete, sender=ComunicadoAnexo)
def arquivo_pre_delete(sender, instance, **kwargs):
    if getattr(instance, "_skip_arquivo_auditoria", False):
        return
    arquivo_nome = getattr(instance.arquivo, "name", "") or ""
    caminho = arquivar_copia(arquivo_nome) if arquivo_nome else ""
    registrar_historico(
        acao=HistoricoArquivo.Acao.DELETADO,
        nome_arquivo=_nome_exibicao(instance),
        url_ou_caminho=caminho or arquivo_nome,
        origem=_origem_de(instance),
        content_object=instance,
        ticket=_ticket_de(instance),
        usuario=_usuario_de(instance),
    )
    # Marca para o post_delete legado do comunicado: original pode ser apagado;
    # a cópia em historico_arquivos permanece para download.
    instance._arquivo_historico_caminho = caminho
