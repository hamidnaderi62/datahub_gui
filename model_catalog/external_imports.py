"""Validate signed model metadata and optional quarantined file manifests."""

import hashlib
import json
import re

import boto3
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.conf import settings

from .models import Model, ModelArtifact, ModelImportReceipt, ModelVersion


MODEL_ID_RE = re.compile(r'^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$')
SHA256_RE = re.compile(r'^[a-f0-9]{64}$')


class ModelImportConflict(Exception):
    pass


def _text(value, field, limit, required=False):
    if not isinstance(value, str):
        raise ValidationError({field: 'A string is required.'})
    value = value.strip()
    if (required and not value) or len(value) > limit:
        raise ValidationError({field: 'Invalid value.'})
    return value


def _strings(value, field, limit=40):
    if not isinstance(value, list) or len(value) > limit or any(not isinstance(item, str) or len(item) > 100 for item in value):
        raise ValidationError({field: 'A bounded list of strings is required.'})
    return list(dict.fromkeys(item.strip() for item in value if item.strip()))


def _artifacts(payload, request_key, provider):
    raw = payload.get('artifacts', [])
    if not isinstance(raw, list) or len(raw) > 50:
        raise ValidationError({'artifacts': 'Provide at most fifty artifacts.'})
    allowed_buckets = set(settings.EXTERNAL_IMPORT_BUCKETS)
    key_prefix = f'model-imports/{provider}/{hashlib.sha256(request_key.encode()).hexdigest()}/'
    result = []
    seen_paths = set()
    for index, artifact in enumerate(raw):
        field = f'artifacts[{index}]'
        if not isinstance(artifact, dict):
            raise ValidationError({field: 'An object is required.'})
        path = _text(artifact.get('path'), f'{field}.path', 1000, required=True)
        parts = path.replace('\\', '/').split('/')
        if path.startswith('/') or any(part in ('', '.', '..') for part in parts) or '\x00' in path:
            raise ValidationError({f'{field}.path': 'Use a safe relative path.'})
        if path in seen_paths:
            raise ValidationError({f'{field}.path': 'Duplicate artifact path.'})
        seen_paths.add(path)
        bucket = _text(artifact.get('bucket'), f'{field}.bucket', 255, required=True)
        object_key = _text(artifact.get('object_key'), f'{field}.object_key', 1000, required=True)
        if bucket not in allowed_buckets:
            raise ValidationError({f'{field}.bucket': 'Bucket is not approved for imports.'})
        if not object_key.startswith(key_prefix) or '..' in object_key.split('/'):
            raise ValidationError({f'{field}.object_key': 'Object key is outside the model quarantine prefix.'})
        digest = _text(artifact.get('sha256'), f'{field}.sha256', 64, required=True)
        if not SHA256_RE.fullmatch(digest):
            raise ValidationError({f'{field}.sha256': 'A lowercase SHA-256 digest is required.'})
        try:
            byte_size = int(artifact.get('byte_size'))
        except (TypeError, ValueError):
            raise ValidationError({f'{field}.byte_size': 'A positive integer is required.'}) from None
        if byte_size < 1:
            raise ValidationError({f'{field}.byte_size': 'A positive integer is required.'})
        role = artifact.get('role', ModelArtifact.Role.OTHER)
        if role not in ModelArtifact.Role.values:
            raise ValidationError({f'{field}.role': 'Unsupported artifact role.'})
        result.append({
            'path': path, 'bucket': bucket, 'object_key': object_key,
            'byte_size': byte_size, 'sha256': digest, 'role': role,
            'media_type': _text(artifact.get('media_type', ''), f'{field}.media_type', 255),
        })
    return result


def _verify_artifacts(artifacts):
    if not artifacts:
        return
    storage = settings.CLOUD_STORAGE_CONFIG
    client = boto3.client(
        's3', endpoint_url=storage.get('S3_ENDPOINT'),
        aws_access_key_id=storage.get('ACCESS_KEY'),
        aws_secret_access_key=storage.get('SECRET_KEY'),
        region_name=storage.get('REGION', 'us-east-1'), verify=True,
    )
    for artifact in artifacts:
        try:
            head = client.head_object(Bucket=artifact['bucket'], Key=artifact['object_key'])
        except Exception as exc:
            raise ValidationError({'artifacts': 'An imported object is not accessible.'}) from exc
        if head.get('ContentLength') != artifact['byte_size']:
            raise ValidationError({'artifacts': 'An imported object size does not match the manifest.'})
        remote_sha = (head.get('Metadata') or {}).get('sha256')
        if remote_sha and remote_sha != artifact['sha256']:
            raise ValidationError({'artifacts': 'An imported object checksum does not match the manifest.'})


def _validate(payload):
    if not isinstance(payload, dict):
        raise ValidationError('The request body must be an object.')
    request_key = _text(payload.get('request_key'), 'request_key', 255, required=True)
    provider = _text(payload.get('provider'), 'provider', 20, required=True).lower()
    if provider not in (Model.Provider.HUGGINGFACE, Model.Provider.KAGGLE):
        raise ValidationError({'provider': 'Unsupported model provider.'})
    source_id = _text(payload.get('external_model_id'), 'external_model_id', 500, required=True)
    if not MODEL_ID_RE.fullmatch(source_id) or '..' in source_id:
        raise ValidationError({'external_model_id': 'Use owner/model format.'})
    revision = _text(payload.get('revision'), 'revision', 255, required=True)
    try:
        owner_id = int(payload.get('owner_user_id'))
    except (TypeError, ValueError):
        raise ValidationError({'owner_user_id': 'A positive integer is required.'}) from None
    if owner_id < 1:
        raise ValidationError({'owner_user_id': 'A positive integer is required.'})
    metadata = payload.get('metadata')
    if not isinstance(metadata, dict):
        raise ValidationError({'metadata': 'An object is required.'})
    title = _text(metadata.get('title'), 'metadata.title', 255, required=True)
    fields = {
        'summary': _text(metadata.get('summary', ''), 'metadata.summary', 2000),
        'model_card': _text(metadata.get('model_card', ''), 'metadata.model_card', 50000),
        'task': _text(metadata.get('task', ''), 'metadata.task', 120),
        'framework': _text(metadata.get('framework', ''), 'metadata.framework', 120),
        'modality': _text(metadata.get('modality', ''), 'metadata.modality', 100),
        'license': _text(metadata.get('license', ''), 'metadata.license', 150),
        'languages': _strings(metadata.get('languages', []), 'metadata.languages', 20),
        'tags': _strings(metadata.get('tags', []), 'metadata.tags'),
    }
    artifacts = _artifacts(payload, request_key, provider)
    return request_key, provider, source_id, revision, owner_id, title, fields, artifacts


def _accept_model_import(payload):
    request_key, provider, source_id, revision, owner_id, title, fields, artifacts = _validate(payload)
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()
    owner = get_user_model().objects.filter(pk=owner_id, is_active=True).first()
    if owner is None:
        raise ValidationError({'owner_user_id': 'Active GUI user not found.'})
    prior = ModelImportReceipt.objects.filter(request_key=request_key).first()
    if prior:
        if prior.payload_sha256 != digest:
            raise ModelImportConflict('Request key was reused with different content.')
        return prior, False
    if artifacts:
        _verify_artifacts(artifacts)
    source_url = (
        f'https://huggingface.co/{source_id}' if provider == Model.Provider.HUGGINGFACE
        else f'https://www.kaggle.com/models/{source_id}'
    )
    with transaction.atomic():
        receipt = ModelImportReceipt.objects.select_for_update().filter(request_key=request_key).first()
        if receipt:
            if receipt.payload_sha256 != digest:
                raise ModelImportConflict('Request key was reused with different content.')
            return receipt, False

        model = Model.objects.select_for_update().filter(provider=provider, source_id=source_id).first()
        if model and model.owner_id != owner.pk:
            raise ModelImportConflict('Model is already assigned to another owner.')
        if model is None:
            model = Model.objects.create(
                owner=owner, provider=provider, source_id=source_id, source_url=source_url,
                title=title, status=Model.Status.NEEDS_REVIEW, **fields,
            )
        elif model.status != Model.Status.PUBLISHED:
            model.title = title
            model.source_url = source_url
            for name, value in fields.items():
                setattr(model, name, value)
            model.status = Model.Status.NEEDS_REVIEW
            model.save()

        version, _ = ModelVersion.objects.get_or_create(
            model=model, revision=revision,
            defaults={'status': ModelVersion.Status.PENDING, 'upstream_url': source_url},
        )
        if artifacts and version.status != ModelVersion.Status.PENDING:
            raise ValidationError({'artifacts': 'The model version is already approved.'})
        for artifact in artifacts:
            existing = ModelArtifact.objects.filter(version=version, path=artifact['path']).first()
            if existing:
                expected = {**artifact, 's3_bucket': artifact['bucket'], 's3_key': artifact['object_key']}
                if any(getattr(existing, name) != value for name, value in expected.items() if name not in ('bucket', 'object_key')):
                    raise ModelImportConflict('Artifact path already exists with different content.')
            else:
                ModelArtifact.objects.create(
                    version=version,
                    **{name: value for name, value in artifact.items() if name not in ('bucket', 'object_key')},
                    s3_bucket=artifact['bucket'], s3_key=artifact['object_key'],
                )
        receipt = ModelImportReceipt.objects.create(
            request_key=request_key, payload_sha256=digest, model=model, model_version=version,
        )
        return receipt, True


def accept_model_import(payload):
    """Handle concurrent retries of the same signed handoff safely."""
    try:
        return _accept_model_import(payload)
    except IntegrityError as exc:
        request_key = payload.get('request_key') if isinstance(payload, dict) else None
        receipt = ModelImportReceipt.objects.filter(request_key=request_key).first() if request_key else None
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()
        if receipt and receipt.payload_sha256 == digest:
            return receipt, False
        raise ModelImportConflict('Model import already exists.') from exc
