from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('dashboard', '0005_model_file_sync_controls')]

    operations = [
        migrations.AddField(model_name='modelimportrequest', name='file_transfer_requested', field=models.BooleanField(default=False)),
    ]
