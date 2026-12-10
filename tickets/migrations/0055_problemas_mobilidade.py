import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


TIPOS_CHOICES = [
    ("agendar_reagendar", "Orientações de pendências"),
    ("endereco_doc", "Endereço do Pedido"),
    ("status_pedido", "Status do pedido - agendamento atual"),
    ("prioridade_elite", "Prioridade na instalação (Grupo Elite)"),
    ("reset_senha", "Reset de senha"),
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

NOME_ANTIGO = "Problema Mobilidade 5G — recebimento do Chip"
NOME_NOVO = "Problema Mobilidade 5G"

TEMPLATE_MOBILIDADE = (
    "*{{problema_mobilidade}}*\n\n"
    "*Nome do Gerente de Contas:* {{nome_gc}}\n"
    "*PDV do usuário:* {{pdv}} - {{parceiro}}\n"
    "*Problema de mobilidade:* {{problema_mobilidade}}\n"
    "*Protocolo de atendimento do cliente:* {{protocolo_atendimento}}\n"
    "*TT do vendedor:* {{tt_vendedor}}\n"
    "*TT do backoffice de cadastro:* {{tt_backoffice}}\n"
    "*CNPJ/CPF do cliente:* {{documento}}\n"
    "*Número do Pedido (se houver):* {{pedido}}\n"
    "*Contato:* {{contato}}\n"
    "*Endereço de entrega do chip:* {{endereco}}\n"
    "*Cliente orientado sobre configurações de rede:* {{orientado_config_rede}}\n"
    "*Cliente orientado sobre configurações de APN:* {{orientado_config_apn}}\n"
    "*Qual etapa do erro:* {{etapa_erro}}\n"
    "*Detalhar o cenário reportado:* {{detalhe_cenario}}\n"
    "*Número do registro do atendimento:* {{numero_registro}}\n\n"
    "*Importante!* É obrigatório anexar as evidências contendo data e hora do erro.\n"
)

TEMPLATE_MOBILIDADE_ANTIGA = (
    "*PEDIDO DE AJUDA — PROBLEMA MOBILIDADE 5G — RECEBIMENTO DO CHIP*\n\n"
    "*Nome do Gerente de Contas:* {{nome_gc}}\n"
    "*PDV do usuário:* {{pdv}} - {{parceiro}}\n"
    "*TT do vendedor:* {{tt_vendedor}}\n"
    "*TT do backoffice de cadastro:* {{tt_backoffice}}\n"
    "*CNPJ/CPF do cliente:* {{documento}}\n"
    "*Número do Pedido (se houver):* {{pedido}}\n"
    "*Contato:* {{contato}}\n"
    "*Endereço de entrega do chip:* {{endereco}}\n"
    "*Qual etapa do erro:* {{etapa_erro}}\n"
    "*Detalhar o cenário reportado:* {{detalhe_cenario}}\n"
    "*Número do registro do atendimento:* {{numero_registro}}\n\n"
    "*Importante!* É obrigatório anexar as evidências contendo data e hora do erro.\n"
)

PROBLEMAS_INICIAIS = [
    (10, "Solicitação de recebimento do Chip"),
    (20, "Chip não recebido"),
    (30, "Chip sem sinal"),
    (40, "Falha de dados móveis"),
    (50, "Problema de configuração de rede"),
    (60, "Problema de configuração de APN"),
]


def seed_e_atualizar_mascara(apps, schema_editor):
    ProblemaMobilidade = apps.get_model("tickets", "ProblemaMobilidade")
    for ordem, nome in PROBLEMAS_INICIAIS:
        ProblemaMobilidade.objects.get_or_create(
            nome=nome,
            defaults={"ativo": True, "ordem": ordem},
        )

    Mascara = apps.get_model("tickets", "Mascara")
    antiga = Mascara.objects.filter(nome=NOME_ANTIGO).first()
    if antiga:
        antiga.nome = NOME_NOVO
        antiga.destino = "GC / TI / Mobilidade 5G"
        antiga.tipos = "mobilidade_5g_chip"
        antiga.template = TEMPLATE_MOBILIDADE
        antiga.ativo = True
        antiga.save()
    else:
        Mascara.objects.update_or_create(
            nome=NOME_NOVO,
            defaults={
                "destino": "GC / TI / Mobilidade 5G",
                "tipos": "mobilidade_5g_chip",
                "template": TEMPLATE_MOBILIDADE,
                "ativo": True,
            },
        )
    Mascara.objects.filter(tipos="mobilidade_5g_chip").exclude(nome=NOME_NOVO).update(
        template=TEMPLATE_MOBILIDADE
    )


def reverter_mascara(apps, schema_editor):
    Mascara = apps.get_model("tickets", "Mascara")
    atual = Mascara.objects.filter(nome=NOME_NOVO).first()
    if atual:
        atual.nome = NOME_ANTIGO
        atual.template = TEMPLATE_MOBILIDADE_ANTIGA
        atual.save()


class Migration(migrations.Migration):

    dependencies = [
        ("tickets", "0054_plano_operacao_dezembro_v1"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ProblemaMobilidade",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("nome", models.CharField(max_length=180, unique=True)),
                ("ativo", models.BooleanField(default=True)),
                ("ordem", models.PositiveIntegerField(default=0)),
                ("criado_em", models.DateTimeField(auto_now_add=True)),
                (
                    "criado_por",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="problemas_mobilidade",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "verbose_name": "Problema de mobilidade",
                "verbose_name_plural": "Problemas com mobilidade",
                "ordering": ["ordem", "nome"],
            },
        ),
        migrations.AddField(
            model_name="ticket",
            name="problema_mobilidade",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="tickets",
                to="tickets.problemamobilidade",
                verbose_name="Problema de mobilidade",
            ),
        ),
        migrations.AddField(
            model_name="ticket",
            name="protocolo_atendimento",
            field=models.CharField(
                blank=True,
                help_text="Protocolo aberto no 0800 001 1000 ou no WhatsApp 21 3605-1000.",
                max_length=80,
                verbose_name="Protocolo de atendimento",
            ),
        ),
        migrations.AddField(
            model_name="ticket",
            name="orientado_config_rede",
            field=models.CharField(
                blank=True,
                choices=[("nao", "Não"), ("sim", "Sim")],
                max_length=3,
                verbose_name="Cliente orientado sobre configurações de rede",
            ),
        ),
        migrations.AddField(
            model_name="ticket",
            name="orientado_config_apn",
            field=models.CharField(
                blank=True,
                choices=[("nao", "Não"), ("sim", "Sim")],
                max_length=3,
                verbose_name="Cliente orientado sobre configurações de APN",
            ),
        ),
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
        migrations.AlterField(
            model_name="mascara",
            name="template",
            field=models.TextField(
                help_text=(
                    "Variáveis: {{protocolo}} {{parceiro}} {{pdv}} {{tipo}} {{pedido}} "
                    "{{documento}} {{endereco}} {{cep}} {{fachada}} {{data}} {{turno}} "
                    "{{data_2}} {{turno_2}} {{nome_cliente}} {{data_instalacao}} {{nome_gc}} "
                    "{{descricao}} {{observacoes}} {{solicitante}} {{contato}} {{tt}} "
                    "{{tt_vendedor}} {{tt_backoffice}} {{os}} {{sa}} {{tipo_pendencia}} "
                    "{{recorrencia}} {{variacao_sem_slot}} {{cargo}} {{rg}} {{email}} "
                    "{{tipo_problema}} {{problema_ti}} {{problema_mobilidade}} "
                    "{{protocolo_atendimento}} {{orientado_config_rede}} {{orientado_config_apn}}"
                )
            ),
        ),
        migrations.RunPython(seed_e_atualizar_mascara, reverter_mascara),
    ]
