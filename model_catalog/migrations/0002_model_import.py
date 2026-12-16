import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('model_catalog', '0001_initial')]

    operations = [
        migrations.AddField(
            model_name='modelversion', name='status',
            field=models.CharField(choices=[('pending', 'Pending review'), ('approved', 'Approved')], default='approved', max_length=20),
        ),
        migrations.CreateModel(
            name='ModelImportReceipt',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('request_key', models.CharField(max_length=255, unique=True)),
                ('payload_sha256', models.CharField(max_length=64)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('model', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='import_receipts', to='model_catalog.model')),
                ('model_version', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='import_receipts', to='model_catalog.modelversion')),
            ],
        ),
    ]
