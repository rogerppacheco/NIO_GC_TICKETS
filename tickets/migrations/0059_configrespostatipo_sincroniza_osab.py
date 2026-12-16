from django.db import migrations, models

TIPOS_SEM_SYNC = ["reparo", "mobilidade_5g_chip"]


def desligar_sync_pos_instalacao(apps, schema_editor):
    Config = apps.get_model("tickets", "ConfigRespostaTipo")
    Config.objects.filter(tipo__in=TIPOS_SEM_SYNC).update(sincroniza_osab=False)


class Migration(migrations.Migration):

    dependencies = [
        ("tickets", "0058_perfilstaff_ausencia_cobertura"),
    ]

    operations = [
        migrations.AddField(
            model_name="configrespostatipo",
            name="sincroniza_osab",
            field=models.BooleanField(
                default=True,
                help_text=(
                    "Ligado: ao importar/sincronizar a OSAB, tickets deste tipo viram Resolvido "
                    "(pedido Concluído) ou Fechado (pedido Cancelado). Desligue para demandas "
                    "pós-instalação (reparo, mobilidade…), que não se resolvem só porque o pedido foi concluído."
                ),
                verbose_name="Resolver/fechar automaticamente pela OSAB",
            ),
        ),
        migrations.RunPython(desligar_sync_pos_instalacao, migrations.RunPython.noop),
    ]
