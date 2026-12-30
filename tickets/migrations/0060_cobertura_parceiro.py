import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("tickets", "0059_configrespostatipo_sincroniza_osab"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AlterField(
            model_name="perfilstaff",
            name="cobertura",
            field=models.ForeignKey(
                blank=True,
                help_text=(
                    "Especialista padrão da cobertura. PDVs com especialista próprio "
                    "usam a regra cadastrada em cada parceiro."
                ),
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="perfis_cobertos",
                to=settings.AUTH_USER_MODEL,
                verbose_name="Quem cobre",
            ),
        ),
        migrations.CreateModel(
            name="CoberturaParceiro",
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
                (
                    "cobertura",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="parceiros_em_cobertura",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "parceiro",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="coberturas_ausencia",
                        to="tickets.parceiro",
                    ),
                ),
                (
                    "perfil",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="coberturas_parceiro",
                        to="tickets.perfilstaff",
                    ),
                ),
            ],
            options={
                "verbose_name": "Cobertura de parceiro",
                "verbose_name_plural": "Coberturas de parceiro",
            },
        ),
        migrations.AddConstraint(
            model_name="coberturaparceiro",
            constraint=models.UniqueConstraint(
                fields=("perfil", "parceiro"),
                name="uniq_cobertura_perfil_parceiro",
            ),
        ),
    ]
