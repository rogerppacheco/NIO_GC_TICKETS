# -*- coding: utf-8 -*-
import datetime

from django.db import migrations, models


DESCRICAO_V1 = (
    "Este formulário organiza o plano de dezembro já em curso. "
    "O objetivo é dar visibilidade ao esforço planejado, diferenciando "
    "aceleração (01–20) e sustentação/recuperação (21–31).\n"
    "Não há aprovação formal: o especialista faz devolutivas para aprimoramento."
)

REFORCO_KEYS = (
    "lideranca_presente",
    "escala_apresentada",
    "campanhas_comunicadas",
    "criterios_explicados",
    "blitz_apresentadas",
    "reforcos_comunicados",
    "evidencia_registrada",
)


def atualizar_campanha_e_respostas(apps, schema_editor):
    CampanhaFormulario = apps.get_model("tickets", "CampanhaFormulario")
    PlanoOperacaoResposta = apps.get_model("tickets", "PlanoOperacaoResposta")

    campanha = CampanhaFormulario.objects.filter(slug="operacao-21-31-dez-2026").first()
    if campanha is None:
        campanha = CampanhaFormulario.objects.filter(slug="operacao-dez-2026").first()
    if campanha is None:
        CampanhaFormulario.objects.create(
            slug="operacao-dez-2026",
            titulo="Plano de Operação | Dezembro 2026",
            descricao=DESCRICAO_V1,
            ativo=True,
            ano=2026,
            data_inicio=datetime.date(2026, 12, 1),
            data_fim=datetime.date(2026, 12, 31),
        )
        return

    campanha.slug = "operacao-dez-2026"
    campanha.titulo = "Plano de Operação | Dezembro 2026"
    campanha.descricao = DESCRICAO_V1
    campanha.data_inicio = datetime.date(2026, 12, 1)
    campanha.data_fim = datetime.date(2026, 12, 31)
    campanha.ano = 2026
    campanha.save()

    for plano in PlanoOperacaoResposta.objects.filter(campanha=campanha):
        linhas = list(plano.acoes_21_31 or [])
        if not linhas:
            texto_pres = (plano.acoes_presenca or "").strip()
            texto_prod = (plano.acoes_produtividade or "").strip()
            if texto_pres or texto_prod:
                partes = [p for p in (texto_pres, texto_prod) if p]
                linhas.append(
                    {
                        "acao": "Ações migradas do formulário anterior",
                        "mecanica": " | ".join(partes),
                        "previsao_vendas": "",
                        "responsavel": (plano.responsavel_nome or "").strip(),
                    }
                )
                plano.acoes_21_31 = linhas
        if plano.acoes_01_20 is None:
            plano.acoes_01_20 = []
        if plano.checkpoint is None:
            plano.checkpoint = {}
        if plano.reforco_18_12 is None:
            plano.reforco_18_12 = {k: "" for k in REFORCO_KEYS}
        plano.save()


def reverter_campanha(apps, schema_editor):
    CampanhaFormulario = apps.get_model("tickets", "CampanhaFormulario")
    campanha = CampanhaFormulario.objects.filter(slug="operacao-dez-2026").first()
    if not campanha:
        return
    campanha.slug = "operacao-21-31-dez-2026"
    campanha.titulo = "Operação 21–31 Dezembro 2026"
    campanha.data_inicio = datetime.date(2026, 12, 21)
    campanha.data_fim = datetime.date(2026, 12, 31)
    campanha.save()


class Migration(migrations.Migration):

    dependencies = [
        ("tickets", "0053_cancelamento_reemissao_cpf"),
    ]

    operations = [
        migrations.AddField(
            model_name="planooperacaoresposta",
            name="acoes_01_20",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="planooperacaoresposta",
            name="acoes_21_31",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="planooperacaoresposta",
            name="compromisso_confirmado",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="planooperacaoresposta",
            name="compromisso_em",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="planooperacaoresposta",
            name="checkpoint",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="planooperacaoresposta",
            name="reforco_18_12",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AlterField(
            model_name="planooperacaoresposta",
            name="status",
            field=models.CharField(
                choices=[
                    ("rascunho", "Rascunho"),
                    ("enviado", "Enviado"),
                    ("ajustar", "Aprimorar"),
                    ("reenviado", "Atualizado"),
                    ("aprovado", "Aprovado"),
                ],
                db_index=True,
                default="rascunho",
                max_length=20,
            ),
        ),
        migrations.RunPython(atualizar_campanha_e_respostas, reverter_campanha),
    ]
