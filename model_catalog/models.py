from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone
from urllib.parse import urlparse


class Model(models.Model):
    """Catalog record, independent of dataset marketplace products."""

    # A disclosure of missing upstream metadata, not a grant of usage rights.
    LICENSE_NOT_SPECIFIED = 'not-specified'

    class Provider(models.TextChoices):
        LOCAL = 'local', 'DataHub'
        HUGGINGFACE = 'huggingface', 'Hugging Face'
        KAGGLE = 'kaggle', 'Kaggle'

    class Status(models.TextChoices):
        DRAFT = 'draft', 'Draft'
        NEEDS_REVIEW = 'needs_review', 'Needs review'
        PUBLISHED = 'published', 'Published'
        ARCHIVED = 'archived', 'Archived'

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='catalog_models')
    title = models.CharField(max_length=255)
    summary = models.TextField(blank=True)
    model_card = models.TextField(blank=True)
    provider = models.CharField(max_length=20, choices=Provider.choices, default=Provider.LOCAL)
    source_id = models.CharField(max_length=500, blank=True)
    source_url = models.URLField(max_length=1000, blank=True)
    task = models.CharField(max_length=120, blank=True, db_index=True)
    framework = models.CharField(max_length=120, blank=True, db_index=True)
    modality = models.CharField(max_length=100, blank=True)
    languages = models.JSONField(default=list, blank=True)
    tags = models.JSONField(default=list, blank=True)
    license = models.CharField(max_length=150, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ('-published_at', '-created_at')
        constraints = [
            models.UniqueConstraint(
                fields=('provider', 'source_id'),
                condition=~Q(source_id=''),
                name='unique_model_provider_source',
            ),
        ]
        indexes = [models.Index(fields=('status', 'created_at'), name='model_status_created_idx')]

    def __str__(self):
        return self.title

    def clean(self):
        if self.provider != self.Provider.LOCAL and not self.source_id:
            raise ValidationError({'source_id': 'A provider model ID is required.'})
        if self.source_url:
            try:
                parsed = urlparse(self.source_url)
            except ValueError:
                raise ValidationError({'source_url': 'Use a valid HTTPS source URL.'}) from None
            if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
                raise ValidationError({'source_url': 'Use a valid HTTPS source URL.'})
        if self.status == self.Status.PUBLISHED:
            if not self.license:
                raise ValidationError({'license': 'A license is required before publication.'})
            if self.provider != self.Provider.LOCAL and not self.source_url:
                raise ValidationError({'source_url': 'A provider source URL is required before publication.'})
            if self.pk and self.versions.exists() and not self.versions.filter(status=ModelVersion.Status.APPROVED).exists():
                raise ValidationError({'status': 'Approve a model version before publication.'})

    def save(self, *args, **kwargs):
        self.clean()
        if self.status == self.Status.PUBLISHED and self.published_at is None:
            self.published_at = timezone.now()
        elif self.status != self.Status.PUBLISHED:
            self.published_at = None
        if kwargs.get('update_fields') is not None:
            kwargs['update_fields'] = set(kwargs['update_fields']) | {'published_at'}
        super().save(*args, **kwargs)

    @property
    def has_hosted_files(self):
        return any(
            artifact.s3_key for version in self.versions.all()
            if version.status == ModelVersion.Status.APPROVED
            for artifact in version.artifacts.all()
        )


class ModelVersion(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending review'
        APPROVED = 'approved', 'Approved'

    model = models.ForeignKey(Model, on_delete=models.CASCADE, related_name='versions')
    revision = models.CharField(max_length=255)
    label = models.CharField(max_length=255, blank=True)
    upstream_url = models.URLField(max_length=1000, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.APPROVED)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-created_at',)
        constraints = [models.UniqueConstraint(fields=('model', 'revision'), name='unique_model_revision')]

    def __str__(self):
        return f'{self.model.title} @ {self.revision}'


class ModelArtifact(models.Model):
    class Role(models.TextChoices):
        WEIGHTS = 'weights', 'Weights'
        CONFIG = 'config', 'Configuration'
        TOKENIZER = 'tokenizer', 'Tokenizer'
        CARD = 'card', 'Model card'
        OTHER = 'other', 'Other'

    version = models.ForeignKey(ModelVersion, on_delete=models.CASCADE, related_name='artifacts')
    path = models.CharField(max_length=1000)
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.OTHER)
    byte_size = models.PositiveBigIntegerField(default=0)
    sha256 = models.CharField(max_length=64, blank=True)
    media_type = models.CharField(max_length=255, blank=True)
    s3_bucket = models.CharField(max_length=255, blank=True)
    s3_key = models.CharField(max_length=1000, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('path',)
        constraints = [models.UniqueConstraint(fields=('version', 'path'), name='unique_model_artifact_path')]

    def __str__(self):
        return self.path

    def clean(self):
        parts = self.path.replace('\\', '/').split('/')
        if not self.path or self.path.startswith('/') or any(part in ('', '.', '..') for part in parts):
            raise ValidationError({'path': 'Use a safe relative artifact path.'})
        if '\x00' in self.path:
            raise ValidationError({'path': 'Artifact paths cannot contain null bytes.'})

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)


class ModelImportReceipt(models.Model):
    """Idempotent receipt for signed connector-to-GUI model handoffs."""

    request_key = models.CharField(max_length=255, unique=True)
    payload_sha256 = models.CharField(max_length=64)
    model = models.ForeignKey(Model, on_delete=models.PROTECT, related_name='import_receipts')
    model_version = models.ForeignKey(ModelVersion, on_delete=models.PROTECT, related_name='import_receipts')
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.request_key
