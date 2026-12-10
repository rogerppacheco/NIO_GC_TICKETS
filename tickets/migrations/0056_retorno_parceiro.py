from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("tickets", "0055_problemas_mobilidade"),
    ]

    operations = [
        migrations.AddField(
            model_name="ticket",
            name="retorno_parceiro_em",
            field=models.DateTimeField(
                blank=True,
                help_text="Momento em que a mensagem do parceiro devolveu a demanda para A tratar.",
                null=True,
                verbose_name="Retorno do parceiro em",
            ),
        ),
        migrations.AlterField(
            model_name="ticket",
            name="status",
            field=models.CharField(
                choices=[
                    ("novo", "Novo"),
                    ("retorno_parceiro", "Retorno do parceiro"),
                    ("em_analise", "Em análise"),
                    ("aguardando_parceiro", "Aguardando parceiro"),
                    ("encaminhado", "Encaminhado"),
                    ("resolvido", "Resolvido"),
                    ("fechado", "Fechado"),
                    ("cancelado", "Cancelado"),
                ],
                db_index=True,
                default="novo",
                max_length=30,
            ),
        ),
    ]
