from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ('dashboard', '0004_model_review_event'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name='modelfilesyncrequest', name='attempt_count',
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name='modelfilesyncrequest', name='completed_files',
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name='modelfilesyncrequest', name='completed_paths',
            field=models.JSONField(default=list, blank=True),
        ),
        migrations.AddField(
            model_name='modelfilesyncrequest', name='completed_bytes',
            field=models.PositiveBigIntegerField(default=0),
        ),
        migrations.AddField(
            model_name='modelfilesyncrequest', name='total_bytes',
            field=models.PositiveBigIntegerField(default=0),
        ),
        migrations.AddField(
            model_name='modelfilesyncrequest', name='current_file',
            field=models.CharField(max_length=1000, blank=True),
        ),
        migrations.AddField(
            model_name='modelfilesyncrequest', name='handoff_started',
            field=models.BooleanField(default=False),
        ),
        migrations.CreateModel(
            name='ModelFileSyncAction',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('action', models.CharField(choices=[('retry', 'Retry'), ('cancel', 'Cancel')], max_length=10)),
                ('previous_status', models.CharField(max_length=20)),
                ('new_status', models.CharField(max_length=20)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('actor', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='model_file_sync_actions', to=settings.AUTH_USER_MODEL)),
                ('file_sync', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='actions', to='dashboard.modelfilesyncrequest')),
            ],
            options={'ordering': ('-created_at',)},
        ),
    ]
