from django.db import migrations, models


TIPOS_CHOICES = [
    ("agendar_reagendar", "Orientações de pendências"),
    ("endereco_doc", "Endereço do Pedido"),
    ("status_pedido", "Status do pedido - agendamento atual"),
    ("prioridade_elite", "Prioridade na instalação (Grupo Elite)"),
    ("reset_senha", "Reset de senha"),
    ("remover_authenticator", "Remover Dispositivo do Authenticator"),
    ("viabilidade", "Consulta de viabilidade (sistema fora)"),
    ("acesso_app", "Chamado acesso App NIO"),
    ("abrir_chamado_ti", "Abrir chamado com TI"),
    ("mobilidade_5g_chip", "Problema Mobilidade 5G"),
    ("sem_slot", "Sinalização — sem slot / liberação de agenda"),
    ("instalacao_fisica", "Sinalização — instalação física / pendência"),
    ("reparo", "Reparo — internet pós-instalação (até 14 dias)"),
    ("pendencia_indevida", "Pendência indevida"),
    ("pendencia_tecnica", "Pendência técnica"),
    ("agenda_nao_cumprida", "Agenda não cumprida"),
    ("slot_alongado", "Slot alongado"),
    ("reagendamento_nao_solicitado", "Reagendamento não solicitado"),
    ("agendamento_cancelado", "Agendamento cancelado"),
    ("cancelamento_reemissao_indevida", "Cancelamento/reemissão indevida"),
    ("os_nao_atribuida", "OS não atribuída"),
    ("vazamento_dados", "Vazamento de dados"),
    ("gestao_acessos", "Apoio gestão de acessos"),
    ("abrir_ga_brpronto", "Abrir GA para BrPronto"),
    ("outros", "Outros / suporte geral"),
]

NOME_MASCARA = "Remover dispositivo do Authenticator"
TEMPLATE_MASCARA = (
    "*REMOVER DISPOSITIVO DO AUTHENTICATOR*\n"
    "Protocolo: {{protocolo}}\n"
    "PDV: {{pdv}} — {{parceiro}}\n"
    "TT: {{tt}}\n"
    "Solicitante: {{solicitante}} | Contato: {{contato}}\n"
)
CAMPOS_RESPOSTA = [
    {
        "name": "dispositivo_removido",
        "label": "Dispositivo removido",
        "help": "Confirmação da remoção do dispositivo no Authenticator",
        "widget": "text",
        "required": True,
        "placeholder": "Ex.: dispositivo removido da TT",
        "ativo": True,
    }
]


def seed_tipo(apps, schema_editor):
    Mascara = apps.get_model("tickets", "Mascara")
    Mascara.objects.update_or_create(
        nome=NOME_MASCARA,
        defaults={
            "destino": "Reset senha",
            "tipos": "remover_authenticator",
            "template": TEMPLATE_MASCARA,
            "ativo": True,
        },
    )
    Config = apps.get_model("tickets", "ConfigRespostaTipo")
    Config.objects.get_or_create(
        tipo="remover_authenticator",
        defaults={"campos": CAMPOS_RESPOSTA},
    )


def reverter_tipo(apps, schema_editor):
    Mascara = apps.get_model("tickets", "Mascara")
    Mascara.objects.filter(nome=NOME_MASCARA).delete()
    Config = apps.get_model("tickets", "ConfigRespostaTipo")
    Config.objects.filter(tipo="remover_authenticator").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("tickets", "0056_retorno_parceiro"),
    ]

    operations = [
        migrations.AlterField(
            model_name="ticket",
            name="tipo",
            field=models.CharField(choices=TIPOS_CHOICES, max_length=40),
        ),
        migrations.AlterField(
            model_name="configrespostatipo",
            name="tipo",
            field=models.CharField(
                choices=TIPOS_CHOICES,
                db_index=True,
                max_length=40,
                unique=True,
            ),
        ),
        migrations.RunPython(seed_tipo, reverter_tipo),
    ]
