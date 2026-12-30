from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("gestao", "0042_loteimportacao_arquivo"),
    ]

    operations = [
        migrations.AddField(
            model_name="vendaosab",
            name="numero_ba",
            field=models.CharField(
                blank=True,
                db_index=True,
                max_length=40,
                verbose_name="SA da instalação (numero_ba)",
            ),
        ),
    ]
