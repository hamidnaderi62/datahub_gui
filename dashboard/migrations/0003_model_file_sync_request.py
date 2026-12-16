import django.db.models.deletion
import uuid
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('dashboard', '0002_model_import_request'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='ModelFileSyncRequest',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('api_job_id', models.UUIDField(unique=True)),
                ('request_key', models.CharField(max_length=255, unique=True)),
                ('source_ref', models.CharField(max_length=500)),
                ('selected_paths', models.JSONField(default=list)),
                ('status', models.CharField(choices=[('queued', 'Queued'), ('running', 'Running'), ('succeeded', 'Succeeded'), ('failed', 'Failed'), ('cancelled', 'Cancelled'), ('unknown', 'Unknown')], default='queued', max_length=20)),
                ('error_code', models.CharField(blank=True, max_length=120)),
                ('last_checked_at', models.DateTimeField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('model_import', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='file_sync_requests', to='dashboard.modelimportrequest')),
                ('requested_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='requested_model_file_syncs', to=settings.AUTH_USER_MODEL)),
            ],
            options={'ordering': ('-created_at',)},
        ),
        migrations.AddIndex(model_name='modelfilesyncrequest', index=models.Index(fields=['status', 'created_at'], name='modelfiles_status_idx')),
    ]
