from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("netbox_kopexa", "0001_initial")]

    operations = [
        migrations.AddField("target", "group", models.CharField(blank=True, max_length=255)),
    ]
