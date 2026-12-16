import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("tickets", "0057_remover_authenticator"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="perfilstaff",
            name="ausente",
            field=models.BooleanField(
                db_index=True,
                default=False,
                help_text=(
                    "Continua sendo o especialista dos PDVs, mas os tickets também passam a cair "
                    "na fila de quem vai cobrir."
                ),
                verbose_name="Ausente",
            ),
        ),
        migrations.AddField(
            model_name="perfilstaff",
            name="ausencia_motivo",
            field=models.CharField(
                blank=True,
                choices=[
                    ("ferias", "Férias"),
                    ("day_off", "Day off"),
                    ("licenca", "Licença / atestado"),
                    ("outro", "Outro"),
                ],
                max_length=20,
                verbose_name="Motivo da ausência",
            ),
        ),
        migrations.AddField(
            model_name="perfilstaff",
            name="ausente_ate",
            field=models.DateField(
                blank=True,
                help_text="Último dia da ausência. Depois dessa data a cobertura encerra sozinha.",
                null=True,
                verbose_name="Ausente até",
            ),
        ),
        migrations.AddField(
            model_name="perfilstaff",
            name="cobertura",
            field=models.ForeignKey(
                blank=True,
                help_text="Especialista que verá os tickets dos PDVs deste especialista na própria fila.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="perfis_cobertos",
                to=settings.AUTH_USER_MODEL,
                verbose_name="Quem cobre",
            ),
        ),
    ]
