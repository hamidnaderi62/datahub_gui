import hashlib
import hmac
import json
import time
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from .external_imports import ModelImportConflict, accept_model_import
from .models import Model, ModelArtifact, ModelImportReceipt, ModelVersion


class ModelCatalogTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user('model-owner', 'owner@example.test', 'pass12345')

    def make_model(self, **overrides):
        fields = {
            'owner': self.owner,
            'title': 'Speech model',
            'provider': Model.Provider.HUGGINGFACE,
            'source_id': 'example/speech-model',
            'source_url': 'https://huggingface.co/example/speech-model',
            'task': 'automatic-speech-recognition',
            'license': 'apache-2.0',
        }
        fields.update(overrides)
        return Model.objects.create(**fields)

    def test_only_published_models_are_public(self):
        model = self.make_model()
        list_url = reverse('model_catalog:list')
        detail_url = reverse('model_catalog:detail', args=[model.pk])
        self.assertNotContains(self.client.get(list_url), model.title)
        self.assertEqual(self.client.get(detail_url).status_code, 404)
        model.status = Model.Status.PUBLISHED
        model.save()
        self.assertIsNotNone(model.published_at)
        self.assertContains(self.client.get(list_url), model.title)
        self.assertEqual(self.client.get(detail_url).status_code, 200)
        model.status = Model.Status.ARCHIVED
        model.save()
        self.assertIsNone(model.published_at)
        self.assertEqual(self.client.get(detail_url).status_code, 404)

    def test_filter_and_search(self):
        self.make_model(status=Model.Status.PUBLISHED)
        url = reverse('model_catalog:list')
        self.assertContains(self.client.get(url, {'q': 'speech', 'provider': 'huggingface'}), 'Speech model')
        self.assertNotContains(self.client.get(url, {'provider': 'kaggle'}), 'Speech model')
        self.assertNotContains(self.client.get(url, {'task': 'text-generation'}), 'Speech model')

    def test_public_pages_follow_selected_language(self):
        model = self.make_model(status=Model.Status.PUBLISHED)
        for language, title in [('en', 'Explore models'), ('fa', 'کشف مدل‌ها'), ('ar', 'استكشف النماذج')]:
            response = self.client.get(reverse('model_catalog:list'), HTTP_ACCEPT_LANGUAGE=language)
            self.assertContains(response, title)
            self.assertContains(response, model.title)

    def test_detail_escapes_untrusted_model_card_and_has_no_raw_s3_link(self):
        model = self.make_model(status=Model.Status.PUBLISHED, model_card='<script>alert(1)</script>')
        version = ModelVersion.objects.create(model=model, revision='abc123')
        ModelArtifact.objects.create(version=version, path='weights.safetensors', s3_bucket='private-bucket', s3_key='secret/key')
        response = self.client.get(reverse('model_catalog:detail', args=[model.pk]))
        self.assertContains(response, '&lt;script&gt;alert(1)&lt;/script&gt;')
        self.assertNotContains(response, '<script>alert(1)</script>', html=False)
        self.assertNotContains(response, 'secret/key')

    @patch('model_catalog.views.boto3.client')
    def test_artifact_download_requires_published_model_and_approved_version(self, client_factory):
        model = self.make_model()
        version = ModelVersion.objects.create(model=model, revision='abc123', status=ModelVersion.Status.PENDING)
        artifact = ModelArtifact.objects.create(
            version=version, path='weights.safetensors', s3_bucket='private-bucket', s3_key='secret/key',
        )
        url = reverse('model_catalog:download_artifact', args=[model.pk, artifact.pk])
        self.assertEqual(self.client.get(url).status_code, 404)
        ModelVersion.objects.create(model=model, revision='approved-revision', status=ModelVersion.Status.APPROVED)
        model.status = Model.Status.PUBLISHED
        model.save()
        self.assertFalse(model.has_hosted_files)
        self.assertEqual(self.client.get(url).status_code, 404)
        version.status = ModelVersion.Status.APPROVED
        version.save(update_fields=['status'])
        client_factory.return_value.generate_presigned_url.return_value = 'https://storage.example.test/signed'
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], 'https://storage.example.test/signed')
        self.assertEqual(response['Cache-Control'], 'no-store')
        client_factory.return_value.generate_presigned_url.assert_called_once()

    def test_source_and_revision_are_idempotent(self):
        model = self.make_model()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make_model(title='Duplicate')
        ModelVersion.objects.create(model=model, revision='abc123')
        with self.assertRaises(IntegrityError), transaction.atomic():
            ModelVersion.objects.create(model=model, revision='abc123')

    def test_staff_review_and_publication_require_license(self):
        staff = get_user_model().objects.create_user('ops', 'ops@example.test', 'pass12345', is_staff=True)
        model = self.make_model(license='', status=Model.Status.DRAFT)
        ModelVersion.objects.create(model=model, revision='approved-revision', status=ModelVersion.Status.APPROVED)
        list_url = reverse('dashboard:models')
        status_url = reverse('dashboard:model_status', args=[model.pk])
        self.assertNotEqual(self.client.get(list_url).status_code, 200)
        self.client.force_login(staff)
        self.assertContains(self.client.get(list_url), model.title)
        self.assertEqual(self.client.get(status_url).status_code, 405)
        self.client.post(status_url, {'status': Model.Status.PUBLISHED})
        model.refresh_from_db()
        self.assertEqual(model.status, Model.Status.DRAFT)
        model.license = 'apache-2.0'
        model.save()
        self.client.post(status_url, {'status': Model.Status.PUBLISHED})
        model.refresh_from_db()
        self.assertEqual(model.status, Model.Status.PUBLISHED)

    def test_external_source_and_artifact_path_are_validated(self):
        with self.assertRaises(ValidationError):
            self.make_model(source_url='javascript:alert(1)')
        model = self.make_model()
        version = ModelVersion.objects.create(model=model, revision='abc123')
        with self.assertRaises(ValidationError):
            ModelArtifact.objects.create(version=version, path='../unsafe.bin')


class ModelImportHandoffTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user('import-owner', 'import@example.test', 'pass12345')
        self.payload = {
            'request_key': 'gui-model-001', 'provider': 'huggingface',
            'external_model_id': 'owner/example-model', 'revision': 'abc123',
            'owner_user_id': self.owner.pk,
            'metadata': {
                'title': 'Example model', 'summary': 'A useful model',
                'model_card': 'About this model', 'task': 'text-generation',
                'framework': 'transformers', 'modality': '', 'languages': ['en'],
                'tags': ['NLP', 'text-generation'], 'license': 'apache-2.0',
            },
        }

    def test_signed_handoff_creates_review_draft_and_is_idempotent(self):
        from django.test import override_settings
        body = json.dumps(self.payload).encode()
        timestamp = str(int(time.time()))
        signature = hmac.new(b'test-shared-secret', timestamp.encode() + b'.' + body, hashlib.sha256).hexdigest()
        with override_settings(EXTERNAL_IMPORT_HMAC_SECRET='test-shared-secret'):
            url = reverse('model_catalog:receive_external_import')
            response = self.client.post(url, body, content_type='application/json', HTTP_X_DATAHUB_TIMESTAMP=timestamp, HTTP_X_DATAHUB_SIGNATURE=signature)
            replay = self.client.post(url, body, content_type='application/json', HTTP_X_DATAHUB_TIMESTAMP=timestamp, HTTP_X_DATAHUB_SIGNATURE=signature)
            rejected = self.client.post(url, body, content_type='application/json')
        self.assertEqual(response.status_code, 202)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(rejected.status_code, 401)
        self.assertEqual(Model.objects.count(), 1)
        self.assertEqual(ModelImportReceipt.objects.count(), 1)
        model = Model.objects.get()
        self.assertEqual(model.status, Model.Status.NEEDS_REVIEW)
        self.assertEqual(model.tags, ['NLP', 'text-generation'])
        self.assertEqual(model.versions.get().status, ModelVersion.Status.PENDING)
        self.assertEqual(self.client.get(reverse('model_catalog:detail', args=[model.pk])).status_code, 404)

    def test_reimport_keeps_published_metadata_and_new_version_pending(self):
        receipt, _ = accept_model_import(self.payload)
        model = receipt.model
        receipt.model_version.status = ModelVersion.Status.APPROVED
        receipt.model_version.save(update_fields=['status'])
        model.status = Model.Status.PUBLISHED
        model.save()
        newer = {**self.payload, 'request_key': 'gui-model-002', 'revision': 'def456', 'metadata': {**self.payload['metadata'], 'title': 'Changed upstream title'}}
        second, created = accept_model_import(newer)
        model.refresh_from_db()
        self.assertTrue(created)
        self.assertEqual(model.title, 'Example model')
        self.assertEqual(model.status, Model.Status.PUBLISHED)
        self.assertEqual(second.model_version.status, ModelVersion.Status.PENDING)
        self.assertNotContains(self.client.get(reverse('model_catalog:detail', args=[model.pk])), 'def456')

    def test_conflicting_replay_does_not_change_model(self):
        accept_model_import(self.payload)
        changed = {**self.payload, 'metadata': {**self.payload['metadata'], 'title': 'Different'}}
        with self.assertRaises(ModelImportConflict):
            accept_model_import(changed)
        self.assertEqual(Model.objects.get().title, 'Example model')

    @patch('model_catalog.external_imports._verify_artifacts')
    def test_artifact_manifest_is_quarantined_with_pending_version(self, verify):
        from django.test import override_settings

        request_key = 'gui-model-001-files'
        prefix = f'model-imports/huggingface/{hashlib.sha256(request_key.encode()).hexdigest()}/'
        artifact = {
            'path': 'weights/model.safetensors', 'role': 'weights',
            'bucket': 'model-quarantine', 'object_key': prefix + 'model.safetensors',
            'byte_size': 1024, 'sha256': 'a' * 64,
            'media_type': 'application/octet-stream',
        }
        with override_settings(EXTERNAL_IMPORT_BUCKETS=['model-quarantine']):
            metadata_receipt, _ = accept_model_import(self.payload)
            payload = {**self.payload, 'request_key': request_key, 'artifacts': [artifact]}
            receipt, created = accept_model_import(payload)
            replay, again = accept_model_import(payload)
        self.assertTrue(created)
        self.assertFalse(again)
        self.assertEqual(receipt.pk, replay.pk)
        self.assertEqual(receipt.model_version_id, metadata_receipt.model_version_id)
        hosted = ModelArtifact.objects.get()
        self.assertEqual(hosted.s3_bucket, 'model-quarantine')
        self.assertEqual(hosted.s3_key, artifact['object_key'])
        self.assertEqual(hosted.sha256, 'a' * 64)
        self.assertEqual(hosted.version.status, ModelVersion.Status.PENDING)
        verify.assert_called_once()

    @patch('model_catalog.external_imports._verify_artifacts')
    def test_artifact_manifest_rejects_approved_version_and_bad_key(self, verify):
        from django.test import override_settings

        with override_settings(EXTERNAL_IMPORT_BUCKETS=['model-quarantine']):
            receipt, _ = accept_model_import(self.payload)
            receipt.model_version.status = ModelVersion.Status.APPROVED
            receipt.model_version.save(update_fields=['status'])
            request_key = 'gui-model-001-files'
            prefix = f'model-imports/huggingface/{hashlib.sha256(request_key.encode()).hexdigest()}/'
            artifact = {
                'path': 'weights.safetensors', 'bucket': 'model-quarantine',
                'object_key': prefix + 'weights.safetensors', 'byte_size': 1,
                'sha256': 'b' * 64,
            }
            payload = {**self.payload, 'request_key': request_key, 'artifacts': [artifact]}
            with self.assertRaises(ValidationError):
                accept_model_import(payload)
            with self.assertRaises(ValidationError):
                accept_model_import({**payload, 'artifacts': [{**artifact, 'object_key': 'other/key'}]})
        self.assertEqual(ModelArtifact.objects.count(), 0)
        self.assertFalse(ModelImportReceipt.objects.filter(request_key=request_key).exists())

    @patch('model_catalog.external_imports.boto3.client')
    def test_artifact_manifest_checks_s3_object_size(self, client_factory):
        from django.test import override_settings
        from .external_imports import _verify_artifacts

        client_factory.return_value.head_object.return_value = {'ContentLength': 3}
        artifact = {'bucket': 'model-quarantine', 'object_key': 'model-imports/test/object', 'byte_size': 3}
        with override_settings(CLOUD_STORAGE_CONFIG={'S3_ENDPOINT': 'https://s3.example.test', 'ACCESS_KEY': 'test', 'SECRET_KEY': 'test', 'REGION': 'us-east-1'}):
            _verify_artifacts([artifact])
            with self.assertRaises(ValidationError):
                _verify_artifacts([{**artifact, 'byte_size': 4}])
            client_factory.return_value.head_object.return_value = {'ContentLength': 3, 'Metadata': {'sha256': 'b' * 64}}
            with self.assertRaises(ValidationError):
                _verify_artifacts([{**artifact, 'sha256': 'a' * 64}])
