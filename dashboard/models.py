import uuid

from django.conf import settings
from django.db import models

from dataset.models import Dataset
from model_catalog.models import Model, ModelVersion


class ProviderImportRequest(models.Model):
    """GUI-side audit record for a job owned by the connector service."""

    class Provider(models.TextChoices):
        HUGGINGFACE = 'huggingface', 'Hugging Face'
        KAGGLE = 'kaggle', 'Kaggle'

    class Status(models.TextChoices):
        QUEUED = 'queued', 'Queued'
        RUNNING = 'running', 'Running'
        SUCCEEDED = 'succeeded', 'Succeeded'
        FAILED = 'failed', 'Failed'
        CANCELLED = 'cancelled', 'Cancelled'
        UNKNOWN = 'unknown', 'Unknown'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    api_job_id = models.UUIDField(null=True, blank=True, unique=True)
    request_key = models.CharField(max_length=255, unique=True)
    provider = models.CharField(max_length=20, choices=Provider.choices)
    provider_dataset_id = models.CharField(max_length=500)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='provider_import_requests',
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='requested_provider_imports',
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.QUEUED)
    error_code = models.CharField(max_length=120, blank=True)
    gui_dataset_id = models.PositiveBigIntegerField(null=True, blank=True)
    gui_dataset_version_id = models.PositiveBigIntegerField(null=True, blank=True)
    last_checked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('-created_at',)
        indexes = [
            models.Index(fields=('status', 'created_at')),
            models.Index(fields=('provider', 'created_at')),
        ]

    @property
    def dataset(self):
        if not self.gui_dataset_id:
            return None
        return Dataset.objects.filter(pk=self.gui_dataset_id).first()

    def __str__(self):
        return f'{self.provider}:{self.provider_dataset_id}'


class ModelImportRequest(models.Model):
    """Staff audit record for a model metadata job in datahub_api."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    api_job_id = models.UUIDField(null=True, blank=True, unique=True)
    request_key = models.CharField(max_length=255, unique=True)
    provider = models.CharField(max_length=20, choices=ProviderImportRequest.Provider.choices)
    provider_model_id = models.CharField(max_length=500)
    file_transfer_requested = models.BooleanField(default=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='model_import_requests')
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='requested_model_imports')
    status = models.CharField(max_length=20, choices=ProviderImportRequest.Status.choices, default=ProviderImportRequest.Status.QUEUED)
    error_code = models.CharField(max_length=120, blank=True)
    gui_model_id = models.PositiveBigIntegerField(null=True, blank=True)
    gui_model_version_id = models.PositiveBigIntegerField(null=True, blank=True)
    last_checked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('-created_at',)
        indexes = [models.Index(fields=('status', 'created_at'), name='modelimp_status_idx')]

    def __str__(self):
        return f'{self.provider}:{self.provider_model_id}'


class ModelFileSyncRequest(models.Model):
    """Staff audit record for an optional model-file transfer job."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    api_job_id = models.UUIDField(unique=True)
    request_key = models.CharField(max_length=255, unique=True)
    model_import = models.ForeignKey(ModelImportRequest, on_delete=models.PROTECT, related_name='file_sync_requests')
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='requested_model_file_syncs')
    source_ref = models.CharField(max_length=500)
    selected_paths = models.JSONField(default=list)
    status = models.CharField(max_length=20, choices=ProviderImportRequest.Status.choices, default=ProviderImportRequest.Status.QUEUED)
    error_code = models.CharField(max_length=120, blank=True)
    attempt_count = models.PositiveIntegerField(default=0)
    completed_files = models.PositiveIntegerField(default=0)
    completed_paths = models.JSONField(default=list, blank=True)
    completed_bytes = models.PositiveBigIntegerField(default=0)
    total_bytes = models.PositiveBigIntegerField(default=0)
    current_file = models.CharField(max_length=1000, blank=True)
    handoff_started = models.BooleanField(default=False)
    last_checked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-created_at',)
        indexes = [models.Index(fields=('status', 'created_at'), name='modelfiles_status_idx')]

    def __str__(self):
        return f'{self.model_import.provider}:{self.model_import.provider_model_id} files'


class ModelFileSyncAction(models.Model):
    class Action(models.TextChoices):
        RETRY = 'retry', 'Retry'
        CANCEL = 'cancel', 'Cancel'

    file_sync = models.ForeignKey(ModelFileSyncRequest, on_delete=models.PROTECT, related_name='actions')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='model_file_sync_actions')
    action = models.CharField(max_length=10, choices=Action.choices)
    previous_status = models.CharField(max_length=20)
    new_status = models.CharField(max_length=20)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-created_at',)


class ModelReviewEvent(models.Model):
    """Audit record of staff decisions made in the model review workflow."""

    class Action(models.TextChoices):
        VERSION_APPROVED = 'version_approved', 'Version approved'
        MODEL_STATUS_CHANGED = 'model_status_changed', 'Model status changed'

    model = models.ForeignKey(Model, on_delete=models.PROTECT, related_name='review_events')
    version = models.ForeignKey(ModelVersion, on_delete=models.PROTECT, null=True, blank=True, related_name='review_events')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='model_review_events')
    action = models.CharField(max_length=30, choices=Action.choices)
    previous_status = models.CharField(max_length=20, blank=True)
    new_status = models.CharField(max_length=20)
    license_snapshot = models.CharField(max_length=150, blank=True)
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-created_at',)
        indexes = [models.Index(fields=('model', 'created_at'), name='modelreview_model_idx')]
