import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.db.models import Q


class Migration(migrations.Migration):
    initial = True

    dependencies = [migrations.swappable_dependency(settings.AUTH_USER_MODEL)]

    operations = [
        migrations.CreateModel(
            name='Model',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('title', models.CharField(max_length=255)),
                ('summary', models.TextField(blank=True)),
                ('model_card', models.TextField(blank=True)),
                ('provider', models.CharField(choices=[('local', 'DataHub'), ('huggingface', 'Hugging Face'), ('kaggle', 'Kaggle')], default='local', max_length=20)),
                ('source_id', models.CharField(blank=True, max_length=500)),
                ('source_url', models.URLField(blank=True, max_length=1000)),
                ('task', models.CharField(blank=True, db_index=True, max_length=120)),
                ('framework', models.CharField(blank=True, db_index=True, max_length=120)),
                ('modality', models.CharField(blank=True, max_length=100)),
                ('languages', models.JSONField(blank=True, default=list)),
                ('tags', models.JSONField(blank=True, default=list)),
                ('license', models.CharField(blank=True, max_length=150)),
                ('status', models.CharField(choices=[('draft', 'Draft'), ('needs_review', 'Needs review'), ('published', 'Published'), ('archived', 'Archived')], db_index=True, default='draft', max_length=20)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('published_at', models.DateTimeField(blank=True, null=True)),
                ('owner', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='catalog_models', to=settings.AUTH_USER_MODEL)),
            ],
            options={'ordering': ('-published_at', '-created_at')},
        ),
        migrations.CreateModel(
            name='ModelVersion',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('revision', models.CharField(max_length=255)),
                ('label', models.CharField(blank=True, max_length=255)),
                ('upstream_url', models.URLField(blank=True, max_length=1000)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('model', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='versions', to='model_catalog.model')),
            ],
            options={'ordering': ('-created_at',)},
        ),
        migrations.CreateModel(
            name='ModelArtifact',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('path', models.CharField(max_length=1000)),
                ('role', models.CharField(choices=[('weights', 'Weights'), ('config', 'Configuration'), ('tokenizer', 'Tokenizer'), ('card', 'Model card'), ('other', 'Other')], default='other', max_length=20)),
                ('byte_size', models.PositiveBigIntegerField(default=0)),
                ('sha256', models.CharField(blank=True, max_length=64)),
                ('media_type', models.CharField(blank=True, max_length=255)),
                ('s3_bucket', models.CharField(blank=True, max_length=255)),
                ('s3_key', models.CharField(blank=True, max_length=1000)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('version', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='artifacts', to='model_catalog.modelversion')),
            ],
            options={'ordering': ('path',)},
        ),
        migrations.AddConstraint(model_name='model', constraint=models.UniqueConstraint(condition=~Q(source_id=''), fields=('provider', 'source_id'), name='unique_model_provider_source')),
        migrations.AddConstraint(model_name='modelversion', constraint=models.UniqueConstraint(fields=('model', 'revision'), name='unique_model_revision')),
        migrations.AddConstraint(model_name='modelartifact', constraint=models.UniqueConstraint(fields=('version', 'path'), name='unique_model_artifact_path')),
        migrations.AddIndex(model_name='model', index=models.Index(fields=['status', 'created_at'], name='model_status_created_idx')),
    ]
