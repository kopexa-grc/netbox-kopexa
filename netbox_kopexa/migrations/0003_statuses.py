from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("netbox_kopexa", "0002_target_group")]

    operations = [
        migrations.AddField("connection", "statuses", models.JSONField(default=dict)),
        migrations.AddField("syncrecord", "status", models.CharField(blank=True, max_length=20)),
    ]
