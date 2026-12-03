# -*- coding: utf-8 -*-
from django.db import migrations

TIPOS_KIT_SEM_CANCELAMENTO = (
    "pendencia_indevida,pendencia_tecnica,agenda_nao_cumprida,slot_alongado,"
    "reagendamento_nao_solicitado,agendamento_cancelado,os_nao_atribuida"
)

TIPOS_KIT_COM_CANCELAMENTO = (
    "pendencia_indevida,pendencia_tecnica,agenda_nao_cumprida,slot_alongado,"
    "reagendamento_nao_solicitado,agendamento_cancelado,"
    "cancelamento_reemissao_indevida,os_nao_atribuida"
)

NOME_CANCELAMENTO = "Cancelamento/reemissão indevida"

TEMPLATE_CANCELAMENTO = (
    "*CANCELAMENTO / REEMISSÃO INDEVIDA*\n\n"
    "- *OS:* {{os}}\n"
    "- *SA:* {{sa}}\n"
    "- *CLIENTE:* {{nome_cliente}}\n"
    "- *CPF DO CLIENTE:* {{documento}}\n"
    "- *CONTATO:* {{solicitante}}\n"
    "- *TELEFONE:* {{contato}}\n"
    "- *CIDADE:* {{cidade}}\n"
    "- *ENDEREÇO:* {{endereco}}\n"
    "- *DATA:* {{data}}\n"
    "- *TIPO DA PENDÊNCIA:* {{tipo_pendencia}}\n"
    "- *RECORRÊNCIA:* {{recorrencia}}\n"
    "- *DETALHAMENTO:* {{descricao}}\n"
    "- *PDV:* {{pdv}} - {{parceiro}}\n"
)

TEMPLATE_KIT = (
    "*{{tipo}}*\n\n"
    "- *OS:* {{os}}\n"
    "- *SA:* {{sa}}\n"
    "- *CLIENTE:* {{nome_cliente}}\n"
    "- *CONTATO:* {{solicitante}}\n"
    "- *TELEFONE:* {{contato}}\n"
    "- *CIDADE:* {{cidade}}\n"
    "- *ENDEREÇO:* {{endereco}}\n"
    "- *DATA:* {{data}}\n"
    "- *TIPO DA PENDÊNCIA:* {{tipo_pendencia}}\n"
    "- *RECORRÊNCIA:* {{recorrencia}}\n"
    "- *DETALHAMENTO:* {{descricao}}\n"
    "- *PDV:* {{pdv}} - {{parceiro}}\n"
)


def atualizar(apps, schema_editor):
    Mascara = apps.get_model("tickets", "Mascara")
    Mascara.objects.filter(nome="Kit operação — OS / pendência / agenda").update(
        tipos=TIPOS_KIT_SEM_CANCELAMENTO,
        template=TEMPLATE_KIT,
    )
    Mascara.objects.update_or_create(
        nome=NOME_CANCELAMENTO,
        defaults={
            "destino": "Operação / GC",
            "tipos": "cancelamento_reemissao_indevida",
            "template": TEMPLATE_CANCELAMENTO,
            "ativo": True,
        },
    )


def reverter(apps, schema_editor):
    Mascara = apps.get_model("tickets", "Mascara")
    Mascara.objects.filter(nome=NOME_CANCELAMENTO).delete()
    Mascara.objects.filter(nome="Kit operação — OS / pendência / agenda").update(
        tipos=TIPOS_KIT_COM_CANCELAMENTO,
        template=TEMPLATE_KIT,
    )


class Migration(migrations.Migration):

    dependencies = [
        ("tickets", "0052_plano_operacao_dezembro"),
    ]

    operations = [
        migrations.RunPython(atualizar, reverter),
    ]
