import json
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse

from dataset.models import Dataset, DatasetVersion, QualityReport
from model_catalog.models import Model, ModelArtifact, ModelVersion

from .models import ModelFileSyncAction, ModelFileSyncRequest, ModelImportRequest, ModelReviewEvent, ProviderImportRequest
from .views import _normalize_model_id, _normalize_provider_id

User = get_user_model()


@override_settings(EXTERNAL_IMPORT_HMAC_SECRET='test-secret', DATAHUB_API_IMPORT_URL='http://api.test/import-jobs/')
class DashboardTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user('ops', 'ops@example.com', 'pass12345', is_staff=True)
        self.owner = User.objects.create_user('owner', 'owner@example.com', 'pass12345')
        self.client.force_login(self.admin)

    def test_staff_can_open_overview_and_dataset_queue(self):
        Dataset.objects.create(user=self.owner, name='Reviewed corpus', status='needs_review')
        response = self.client.get(reverse('dashboard:overview'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Reviewed corpus')
        self.assertEqual(self.client.get(reverse('dashboard:datasets')).status_code, 200)
        self.assertEqual(self.client.get(reverse('dashboard:users')).status_code, 200)
        self.assertEqual(self.client.get(reverse('dashboard:orders')).status_code, 200)
        self.assertEqual(self.client.get(reverse('dashboard:imports')).status_code, 200)
        self.assertEqual(self.client.get(reverse('dashboard:model_imports')).status_code, 200)

    def test_staff_cannot_publish_dataset_while_pipeline_is_processing(self):
        dataset = Dataset.objects.create(user=self.owner, name='Still processing', status='processing')
        version = DatasetVersion.objects.create(
            dataset=dataset, version=1, status=DatasetVersion.Status.PROCESSING,
            created_by=self.owner,
        )

        response = self.client.post(reverse('dashboard:dataset_status', args=[dataset.pk]), {
            'status': DatasetVersion.Status.PUBLISHED,
        })

        self.assertRedirects(response, reverse('dashboard:datasets'))
        dataset.refresh_from_db()
        version.refresh_from_db()
        self.assertEqual(dataset.status, 'processing')
        self.assertEqual(version.status, DatasetVersion.Status.PROCESSING)

    def test_staff_can_publish_dataset_after_review_and_quality_report(self):
        dataset = Dataset.objects.create(user=self.owner, name='Ready to publish', status='needs_review')
        version = DatasetVersion.objects.create(
            dataset=dataset, version=1, status=DatasetVersion.Status.NEEDS_REVIEW,
            created_by=self.owner,
        )
        QualityReport.objects.create(
            dataset_version=version, result=QualityReport.Result.REVIEW,
        )

        response = self.client.post(reverse('dashboard:dataset_status', args=[dataset.pk]), {
            'status': DatasetVersion.Status.PUBLISHED,
        })

        self.assertRedirects(response, reverse('dashboard:datasets'))
        dataset.refresh_from_db()
        version.refresh_from_db()
        self.assertEqual(dataset.status, 'published')
        self.assertEqual(version.status, DatasetVersion.Status.PUBLISHED)
        self.assertEqual(version.published_by, self.admin)

    def test_non_staff_is_redirected(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse('dashboard:overview'))
        self.assertEqual(response.status_code, 302)
        self.assertIn('/account/', response['Location'])

    def test_provider_url_is_normalized_to_dataset_id(self):
        self.assertEqual(
            _normalize_provider_id('huggingface', 'https://huggingface.co/datasets/lhoestq/demo1'),
            'lhoestq/demo1',
        )
        self.assertEqual(
            _normalize_provider_id('kaggle', 'https://www.kaggle.com/datasets/uciml/iris/'),
            'uciml/iris',
        )

    def test_model_urls_are_normalized_without_accepting_other_hosts(self):
        self.assertEqual(_normalize_model_id('huggingface', 'https://huggingface.co/owner/model'), 'owner/model')
        self.assertEqual(_normalize_model_id('kaggle', 'https://www.kaggle.com/models/owner/model/pytorch/base'), 'owner/model')
        self.assertEqual(_normalize_model_id('kaggle', 'https://evil.example/models/owner/model'), '')

    @patch('dashboard.views.requests.request')
    def test_staff_model_import_is_signed_and_tracked(self, request_mock):
        response = Mock(status_code=202)
        response.json.return_value = {'id': '4bd3a6c8-4a69-4eab-882f-1c9cb0b2d020', 'status': 'queued'}
        request_mock.return_value = response
        result = self.client.post(reverse('dashboard:model_imports'), {
            'provider': 'huggingface', 'provider_model_id': 'org/model', 'owner_id': self.owner.pk,
            'source_ref': 'a' * 40, 'selected_paths': ['weights.safetensors'],
        })
        self.assertRedirects(result, reverse('dashboard:model_imports'))
        self.assertEqual(ModelImportRequest.objects.count(), 1)
        self.assertTrue(request_mock.call_args.kwargs['headers']['X-DataHub-Signature'])
        self.assertIn('model-import-jobs', request_mock.call_args.args[1])
        self.assertIn('weights.safetensors', request_mock.call_args.kwargs['data'].decode())

    @patch('dashboard.views.requests.request')
    def test_staff_previews_model_before_creating_import(self, request_mock):
        response = Mock(status_code=200)
        response.json.return_value = {
            'metadata': {'title': 'Example model', 'summary': 'A model', 'license': 'apache-2.0'},
            'sources': [{'source_ref': 'a' * 40, 'label': 'Current commit'}],
            'preview': {'source_ref': 'a' * 40, 'files': [{'path': 'weights.safetensors', 'byte_size': 4}], 'total_bytes': 4, 'max_selected_files': 50},
        }
        request_mock.return_value = response
        result = self.client.get(reverse('dashboard:model_imports'), {
            'preview': '1', 'provider': 'huggingface', 'provider_model_id': 'org/model',
        })
        self.assertEqual(result.status_code, 200)
        self.assertContains(result, 'Example model')
        self.assertContains(result, 'weights.safetensors')
        self.assertEqual(ModelImportRequest.objects.count(), 0)
        self.assertIn('model-previews/', request_mock.call_args.args[1])

    @patch('dashboard.views.requests.request')
    def test_model_status_updates_audit_record(self, request_mock):
        record = ModelImportRequest.objects.create(
            api_job_id='4bd3a6c8-4a69-4eab-882f-1c9cb0b2d020', request_key='model-key',
            provider='kaggle', provider_model_id='owner/model', owner=self.owner, requested_by=self.admin,
        )
        response = Mock(status_code=200)
        response.json.return_value = {'status': 'succeeded', 'error_code': '', 'gui_model_id': 3, 'gui_model_version_id': 4}
        request_mock.return_value = response
        result = self.client.get(reverse('dashboard:model_import_status', args=[record.pk]))
        self.assertEqual(result.status_code, 200)
        record.refresh_from_db()
        self.assertEqual(record.gui_model_id, 3)
        self.assertIn('/admin-dashboard/models/3/review/', result.json()['model_review_url'])

    @patch('dashboard.views.requests.request')
    def test_import_status_tracks_automatically_queued_file_job(self, request_mock):
        record = ModelImportRequest.objects.create(
            api_job_id='4bd3a6c8-4a69-4eab-882f-1c9cb0b2d020', request_key='combined-model-key',
            provider='huggingface', provider_model_id='owner/model', owner=self.owner,
            requested_by=self.admin, file_transfer_requested=True,
        )
        response = Mock(status_code=200)
        response.json.return_value = {
            'status': 'succeeded', 'error_code': '', 'gui_model_id': 3, 'gui_model_version_id': 4,
            'file_sync_job': {
                'id': '5ccda7c3-d217-49c7-8c3d-8821a8cd4ef2', 'status': 'queued',
                'source_ref': 'a' * 40, 'selected_paths': ['weights.safetensors'], 'error_code': '',
            },
        }
        request_mock.return_value = response
        result = self.client.get(reverse('dashboard:model_import_status', args=[record.pk]))
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()['status'], 'queued')
        self.assertEqual(ModelFileSyncRequest.objects.filter(model_import=record).count(), 1)
        self.client.get(reverse('dashboard:model_import_status', args=[record.pk]))
        self.assertEqual(ModelFileSyncRequest.objects.filter(model_import=record).count(), 1)

    def test_model_list_offers_publish_only_after_version_approval(self):
        model = self.make_review_model()
        url = reverse('dashboard:models')
        self.assertNotContains(self.client.get(url), 'name="status" value="published"')
        ModelVersion.objects.create(model=model, revision='a' * 40, status=ModelVersion.Status.APPROVED)
        self.assertContains(self.client.get(url), 'name="status" value="published"')

    def make_review_model(self, **overrides):
        fields = {
            'owner': self.owner, 'title': 'Reviewed model', 'provider': Model.Provider.HUGGINGFACE,
            'source_id': 'example/reviewed-model', 'source_url': 'https://huggingface.co/example/reviewed-model',
            'license': 'apache-2.0', 'model_card': '<script>alert(1)</script>',
            'status': Model.Status.NEEDS_REVIEW,
        }
        fields.update(overrides)
        return Model.objects.create(**fields)

    def test_staff_reviews_metadata_and_pending_version_stays_private(self):
        model = self.make_review_model()
        version = ModelVersion.objects.create(model=model, revision='a' * 40, status=ModelVersion.Status.PENDING)
        ModelArtifact.objects.create(version=version, path='weights.safetensors', byte_size=4,
                                     s3_bucket='private', s3_key='model-imports/huggingface/example/weights.safetensors')
        review_url = reverse('dashboard:model_review', args=[model.pk])
        response = self.client.get(review_url)
        self.assertContains(response, model.source_url)
        self.assertContains(response, 'apache-2.0')
        self.assertContains(response, 'weights.safetensors')
        self.assertContains(response, '&lt;script&gt;alert(1)&lt;/script&gt;')
        self.assertEqual(self.client.get(reverse('model_catalog:detail', args=[model.pk])).status_code, 404)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(review_url).status_code, 302)
        self.assertEqual(self.client.post(reverse('dashboard:model_version_approve', args=[model.pk, version.pk])).status_code, 302)
        version.refresh_from_db()
        self.assertEqual(version.status, ModelVersion.Status.PENDING)

    def test_version_approval_requires_confirmations_and_publication_is_audited(self):
        model = self.make_review_model()
        version = ModelVersion.objects.create(model=model, revision='a' * 40, status=ModelVersion.Status.PENDING)
        approve_url = reverse('dashboard:model_version_approve', args=[model.pk, version.pk])
        publish_url = reverse('dashboard:model_status', args=[model.pk])
        self.client.post(publish_url, {'status': Model.Status.PUBLISHED})
        model.refresh_from_db()
        self.assertEqual(model.status, Model.Status.NEEDS_REVIEW)
        model.status = Model.Status.PUBLISHED
        with self.assertRaises(ValidationError):
            model.save()
        model.refresh_from_db()
        self.client.post(approve_url, {'rights_confirmed': 'on'})
        version.refresh_from_db()
        self.assertEqual(version.status, ModelVersion.Status.PENDING)
        self.client.post(approve_url, {'rights_confirmed': 'on', 'metadata_only_confirmed': 'on', 'note': 'License checked'})
        version.refresh_from_db()
        self.assertEqual(version.status, ModelVersion.Status.APPROVED)
        self.assertEqual(ModelReviewEvent.objects.filter(action=ModelReviewEvent.Action.VERSION_APPROVED).count(), 1)
        self.client.post(approve_url, {'rights_confirmed': 'on', 'metadata_only_confirmed': 'on'})
        self.assertEqual(ModelReviewEvent.objects.filter(action=ModelReviewEvent.Action.VERSION_APPROVED).count(), 1)
        self.client.post(publish_url, {'status': Model.Status.PUBLISHED, 'note': 'Ready for catalog'})
        model.refresh_from_db()
        self.assertEqual(model.status, Model.Status.PUBLISHED)
        self.assertEqual(self.client.get(reverse('model_catalog:detail', args=[model.pk])).status_code, 200)
        self.assertEqual(list(ModelReviewEvent.objects.filter(model=model).values_list('new_status', flat=True)),
                         [Model.Status.PUBLISHED, ModelVersion.Status.APPROVED])

    def test_missing_license_is_explained_and_can_be_saved_during_approval(self):
        model = self.make_review_model(license='')
        version = ModelVersion.objects.create(model=model, revision='a' * 40, status=ModelVersion.Status.PENDING)
        ModelArtifact.objects.create(
            version=version, path='weights.safetensors', byte_size=4,
            s3_bucket='private', s3_key='model-imports/huggingface/example/weights.safetensors',
        )
        review_url = reverse('dashboard:model_review', args=[model.pk])
        approve_url = reverse('dashboard:model_version_approve', args=[model.pk, version.pk])
        review = self.client.get(review_url)
        self.assertContains(review, 'name="license"')
        self.assertContains(review, 'name="status" value="published"')
        self.assertContains(review, 'disabled')

        response = self.client.post(approve_url, {'rights_confirmed': 'on'}, follow=True)
        self.assertContains(response, 'مجوز واقعی و بررسی‌شدهٔ منبع را وارد کنید')
        version.refresh_from_db()
        self.assertEqual(version.status, ModelVersion.Status.PENDING)

        self.client.post(approve_url, {'rights_confirmed': 'on', 'license': 'apache-2.0'})
        model.refresh_from_db()
        version.refresh_from_db()
        self.assertEqual(model.license, 'apache-2.0')
        self.assertEqual(version.status, ModelVersion.Status.APPROVED)
        self.assertEqual(ModelReviewEvent.objects.get(version=version).license_snapshot, 'apache-2.0')
        self.assertNotContains(self.client.get(review_url), 'name="license"')

    def test_missing_license_default_is_honest_and_requires_explicit_review(self):
        model = self.make_review_model(license='')
        version = ModelVersion.objects.create(model=model, revision='b' * 40, status=ModelVersion.Status.PENDING)
        approve_url = reverse('dashboard:model_version_approve', args=[model.pk, version.pk])
        review = self.client.get(reverse('dashboard:model_review', args=[model.pk]))
        self.assertContains(review, 'value="not-specified"')
        self.assertContains(review, 'در منبع مشخص نشده')

        self.client.post(approve_url, {'license': Model.LICENSE_NOT_SPECIFIED, 'metadata_only_confirmed': 'on'})
        version.refresh_from_db()
        model.refresh_from_db()
        self.assertEqual(version.status, ModelVersion.Status.PENDING)
        self.assertEqual(model.license, '')

        self.client.post(approve_url, {
            'license': Model.LICENSE_NOT_SPECIFIED,
            'metadata_only_confirmed': 'on', 'rights_confirmed': 'on',
        })
        version.refresh_from_db()
        model.refresh_from_db()
        self.assertEqual(version.status, ModelVersion.Status.APPROVED)
        self.assertEqual(model.license, Model.LICENSE_NOT_SPECIFIED)
        self.assertEqual(ModelReviewEvent.objects.get(version=version).license_snapshot, Model.LICENSE_NOT_SPECIFIED)

        self.client.post(reverse('dashboard:model_status', args=[model.pk]), {'status': Model.Status.PUBLISHED})
        model.refresh_from_db()
        self.assertEqual(model.status, Model.Status.PUBLISHED)
        detail = self.client.get(reverse('model_catalog:detail', args=[model.pk]))
        self.assertContains(detail, 'در منبع مشخص نشده')
        self.assertNotContains(detail, 'not-specified')

    def test_active_file_transfer_blocks_approval_until_status_refreshed(self):
        model = self.make_review_model()
        version = ModelVersion.objects.create(model=model, revision='a' * 40, status=ModelVersion.Status.PENDING)
        import_record = ModelImportRequest.objects.create(
            api_job_id='4bd3a6c8-4a69-4eab-882f-1c9cb0b2d020', request_key='review-import',
            provider='huggingface', provider_model_id=model.source_id, owner=self.owner,
            requested_by=self.admin, status='succeeded', gui_model_id=model.pk, gui_model_version_id=version.pk,
        )
        transfer = ModelFileSyncRequest.objects.create(
            api_job_id='5ccda7c3-d217-49c7-8c3d-8821a8cd4ef2', request_key='review-transfer',
            model_import=import_record, requested_by=self.admin, source_ref=version.revision,
            selected_paths=['weights.safetensors'], status='queued',
        )
        approve_url = reverse('dashboard:model_version_approve', args=[model.pk, version.pk])
        payload = {'rights_confirmed': 'on', 'metadata_only_confirmed': 'on'}
        self.client.post(approve_url, payload)
        version.refresh_from_db()
        self.assertEqual(version.status, ModelVersion.Status.PENDING)
        self.assertEqual(ModelReviewEvent.objects.count(), 0)
        transfer.status = 'failed'
        transfer.save(update_fields=['status'])
        self.client.post(approve_url, payload)
        version.refresh_from_db()
        self.assertEqual(version.status, ModelVersion.Status.APPROVED)

    def test_selected_file_import_blocks_approval_before_status_poll(self):
        model = self.make_review_model()
        version = ModelVersion.objects.create(model=model, revision='a' * 40, status=ModelVersion.Status.PENDING)
        ModelImportRequest.objects.create(
            api_job_id='4bd3a6c8-4a69-4eab-882f-1c9cb0b2d020', request_key='pending-selection',
            provider='huggingface', provider_model_id=model.source_id, owner=self.owner,
            requested_by=self.admin, status='running', file_transfer_requested=True,
        )
        self.client.post(reverse('dashboard:model_version_approve', args=[model.pk, version.pk]), {
            'rights_confirmed': 'on', 'metadata_only_confirmed': 'on',
        })
        version.refresh_from_db()
        self.assertEqual(version.status, ModelVersion.Status.PENDING)

    @patch('dashboard.views.requests.request')
    def test_staff_previews_and_queues_selected_model_files(self, request_mock):
        record = ModelImportRequest.objects.create(
            api_job_id='4bd3a6c8-4a69-4eab-882f-1c9cb0b2d020', request_key='model-key',
            provider='huggingface', provider_model_id='owner/model', owner=self.owner,
            requested_by=self.admin, status='succeeded', gui_model_id=3,
        )
        source_response = Mock(status_code=200)
        source_response.json.return_value = {'sources': [{'source_ref': 'a' * 40, 'label': 'Imported commit'}]}
        preview_response = Mock(status_code=200)
        preview_response.json.return_value = {
            'source_ref': 'a' * 40,
            'files': [{'path': 'weights.safetensors', 'byte_size': 4, 'role': 'weights'}],
            'total_bytes': 4, 'max_selected_files': 50,
        }
        queue_response = Mock(status_code=202)
        queue_response.json.return_value = {'id': '5ccda7c3-d217-49c7-8c3d-8821a8cd4ef2', 'status': 'queued'}
        request_mock.side_effect = [source_response, preview_response, queue_response, source_response]
        url = reverse('dashboard:model_import_files', args=[record.pk])
        preview = self.client.get(url, {'preview': '1'})
        self.assertContains(preview, 'weights.safetensors')
        self.assertContains(preview, 'انتخاب همه فایل‌ها')
        self.assertNotContains(preview, 'name="redistribution_confirmed"')
        self.assertContains(preview, 'a' * 40)
        self.assertIn('/files/', request_mock.call_args.args[1])
        self.assertTrue(request_mock.call_args.kwargs['headers']['X-DataHub-Signature'])

        queued = self.client.post(url, {
            'source_ref': 'a' * 40, 'selected_paths': ['weights.safetensors'],
        })
        self.assertRedirects(queued, url)
        self.assertEqual(ModelFileSyncRequest.objects.count(), 1)
        self.assertEqual(ModelFileSyncRequest.objects.get().selected_paths, ['weights.safetensors'])
        self.assertIn('/model-file-sync-jobs/', request_mock.call_args_list[2].args[1])
        self.assertNotIn('redistribution_confirmed', json.loads(request_mock.call_args_list[2].kwargs['data']))

    @patch('dashboard.views.requests.request')
    def test_select_all_explains_fifty_file_limit(self, request_mock):
        record = ModelImportRequest.objects.create(
            api_job_id='4bd3a6c8-4a69-4eab-882f-1c9cb0b2d020', request_key='many-files',
            provider='huggingface', provider_model_id='owner/many-files', owner=self.owner,
            requested_by=self.admin, status='succeeded',
        )
        source_response = Mock(status_code=200)
        source_response.json.return_value = {'sources': [{'source_ref': 'a' * 40, 'label': 'Imported commit'}]}
        preview_response = Mock(status_code=200)
        preview_response.json.return_value = {
            'source_ref': 'a' * 40,
            'files': [{'path': f'{index}.bin', 'byte_size': 1} for index in range(51)],
            'total_bytes': 51, 'max_selected_files': 50,
        }
        request_mock.side_effect = [source_response, preview_response]
        page = self.client.get(reverse('dashboard:model_import_files', args=[record.pk]), {'preview': '1'})
        self.assertContains(page, 'انتخاب 50 فایل نخست')
        self.assertContains(page, 'data-max-files="50"')
        self.assertContains(page, 'در هر انتقال حداکثر 50 فایل قابل انتخاب است.')

    @patch('dashboard.views.requests.request')
    def test_huggingface_source_version_defaults_to_imported_commit(self, request_mock):
        model = self.make_review_model()
        version = ModelVersion.objects.create(model=model, revision='a' * 40, status=ModelVersion.Status.PENDING)
        record = ModelImportRequest.objects.create(
            api_job_id='4bd3a6c8-4a69-4eab-882f-1c9cb0b2d020', request_key='hf-default',
            provider='huggingface', provider_model_id=model.source_id, owner=self.owner,
            requested_by=self.admin, status='succeeded', gui_model_id=model.pk,
            gui_model_version_id=version.pk,
        )
        url = reverse('dashboard:model_import_files', args=[record.pk])
        source_response = Mock(status_code=200)
        source_response.json.return_value = {'sources': [{'source_ref': 'c' * 40, 'label': 'Imported commit'}]}
        request_mock.return_value = source_response
        page = self.client.get(url)
        self.assertEqual(page.context['source_ref'], 'c' * 40)
        self.assertNotContains(page, 'name="source_ref"')
        self.assertIn('/file-sources/', request_mock.call_args.args[1])

        preview_response = Mock(status_code=200)
        preview_response.json.return_value = {'source_ref': 'c' * 40, 'files': [], 'total_bytes': 0}
        request_mock.side_effect = [source_response, preview_response]
        self.client.get(url, {'preview': '1', 'source_ref': 'b' * 40})
        self.assertTrue(request_mock.call_args.args[1].endswith('/files/'))
        self.assertNotIn('b' * 40, request_mock.call_args.args[1])

    @patch('dashboard.views.requests.request')
    def test_missing_model_license_warns_but_allows_preview(self, request_mock):
        model = self.make_review_model(license='', source_id='owner/unlicensed',
                                       source_url='https://huggingface.co/owner/unlicensed')
        record = ModelImportRequest.objects.create(
            api_job_id='4bd3a6c8-4a69-4eab-882f-1c9cb0b2d020', request_key='hf-unlicensed',
            provider='huggingface', provider_model_id='owner/unlicensed', owner=self.owner,
            requested_by=self.admin, status='succeeded', gui_model_id=model.pk,
        )
        source_response = Mock(status_code=200)
        source_response.json.return_value = {'sources': [{'source_ref': 'a' * 40, 'label': 'Imported commit'}]}
        preview_response = Mock(status_code=200)
        preview_response.json.return_value = {
            'source_ref': 'a' * 40, 'files': [{'path': 'weights.safetensors', 'byte_size': 4}], 'total_bytes': 4,
        }
        request_mock.side_effect = [source_response, preview_response]
        page = self.client.get(reverse('dashboard:model_import_files', args=[record.pk]), {'preview': '1'})
        self.assertContains(page, 'این موضوع مانع انتقال فایل‌ها نیست')
        self.assertContains(page, 'weights.safetensors')
        self.assertEqual(request_mock.call_count, 2)

    @patch('dashboard.views.requests.request')
    def test_kaggle_source_version_defaults_only_to_previous_selection(self, request_mock):
        record = ModelImportRequest.objects.create(
            api_job_id='4bd3a6c8-4a69-4eab-882f-1c9cb0b2d020', request_key='kaggle-default',
            provider='kaggle', provider_model_id='owner/model', owner=self.owner,
            requested_by=self.admin, status='succeeded',
        )
        url = reverse('dashboard:model_import_files', args=[record.pk])
        source_response = Mock(status_code=200)
        source_response.json.return_value = {'sources': [
            {'source_ref': 'owner/model/pytorch/base/1', 'label': 'PyTorch · base · v1'},
            {'source_ref': 'owner/model/pytorch/base/2', 'label': 'PyTorch · base · v2'},
        ]}
        request_mock.return_value = source_response
        self.assertEqual(self.client.get(url).context['source_ref'], '')
        self.assertContains(self.client.get(url), 'PyTorch · base · v2')
        self.assertIn('/file-sources/', request_mock.call_args.args[1])
        ModelFileSyncRequest.objects.create(
            api_job_id='5ccda7c3-d217-49c7-8c3d-8821a8cd4ef2', request_key='kaggle-files',
            model_import=record, requested_by=self.admin,
            source_ref='owner/model/pytorch/base/2', selected_paths=['weights.bin'],
        )
        self.assertEqual(self.client.get(url).context['source_ref'], 'owner/model/pytorch/base/2')
        self.assertEqual(
            self.client.get(url, {'source_ref': 'owner/model/pytorch/base/1'}).context['source_ref'],
            'owner/model/pytorch/base/1',
        )
        self.assertEqual(self.client.get(url, {'source_ref': 'owner/model/invalid/other/9'}).context['source_ref'],
                         'owner/model/pytorch/base/2')

        source_response.json.return_value = {'sources': [
            {'source_ref': 'owner/model/pytorch/base/1', 'label': 'PyTorch · base · v1'},
        ]}
        self.assertEqual(self.client.get(url).context['source_ref'], 'owner/model/pytorch/base/1')

    @patch('dashboard.views.requests.request')
    def test_kaggle_preview_uses_selected_version_from_source_choices(self, request_mock):
        record = ModelImportRequest.objects.create(
            api_job_id='4bd3a6c8-4a69-4eab-882f-1c9cb0b2d020', request_key='kaggle-preview',
            provider='kaggle', provider_model_id='owner/model', owner=self.owner,
            requested_by=self.admin, status='succeeded',
        )
        sources = Mock(status_code=200)
        sources.json.return_value = {'sources': [
            {'source_ref': 'owner/model/pytorch/base/1', 'label': 'PyTorch · base · v1'},
        ]}
        preview = Mock(status_code=200)
        preview.json.return_value = {
            'source_ref': 'owner/model/pytorch/base/1',
            'files': [{'path': 'weights.bin', 'byte_size': 4}], 'total_bytes': 4,
        }
        request_mock.side_effect = [sources, preview]
        page = self.client.get(reverse('dashboard:model_import_files', args=[record.pk]), {'preview': '1'})
        self.assertContains(page, 'weights.bin')
        self.assertEqual(page.context['source_ref'], 'owner/model/pytorch/base/1')
        self.assertIn('source_ref=owner%2Fmodel%2Fpytorch%2Fbase%2F1', request_mock.call_args.args[1])

    @patch('dashboard.views.requests.request')
    def test_staff_cannot_queue_model_files_without_selection(self, request_mock):
        record = ModelImportRequest.objects.create(
            api_job_id='4bd3a6c8-4a69-4eab-882f-1c9cb0b2d020', request_key='model-key',
            provider='huggingface', provider_model_id='owner/model', owner=self.owner,
            requested_by=self.admin, status='succeeded', gui_model_id=3,
        )
        self.client.post(reverse('dashboard:model_import_files', args=[record.pk]), {
            'source_ref': 'a' * 40, 'selected_paths': [],
        })
        self.assertEqual(ModelFileSyncRequest.objects.count(), 0)
        request_mock.assert_not_called()

    @patch('dashboard.views.requests.request')
    def test_staff_retry_cancel_model_file_sync_is_signed_and_audited(self, request_mock):
        record = ModelImportRequest.objects.create(
            api_job_id='4bd3a6c8-4a69-4eab-882f-1c9cb0b2d020', request_key='control-model',
            provider='huggingface', provider_model_id='owner/model', owner=self.owner,
            requested_by=self.admin, status='succeeded',
        )
        transfer = ModelFileSyncRequest.objects.create(
            api_job_id='5ccda7c3-d217-49c7-8c3d-8821a8cd4ef2', request_key='control-files',
            model_import=record, requested_by=self.admin, source_ref='a' * 40,
            selected_paths=['weights.safetensors'], status='failed',
        )
        retry_response = Mock(status_code=200)
        retry_response.json.return_value = {'status': 'queued', 'changed': True}
        cancel_response = Mock(status_code=200)
        cancel_response.json.return_value = {'status': 'cancelled', 'changed': True}
        source_response = Mock(status_code=200)
        source_response.json.return_value = {'sources': [{'source_ref': 'a' * 40, 'label': 'Imported commit'}]}
        request_mock.side_effect = [retry_response, source_response, cancel_response, source_response]

        retry_url = reverse('dashboard:model_file_sync_action', args=[transfer.pk, 'retry'])
        cancel_url = reverse('dashboard:model_file_sync_action', args=[transfer.pk, 'cancel'])
        self.assertEqual(self.client.get(retry_url).status_code, 405)
        self.assertRedirects(self.client.post(retry_url), reverse('dashboard:model_import_files', args=[record.pk]))
        transfer.refresh_from_db()
        self.assertEqual(transfer.status, 'queued')
        self.assertTrue(request_mock.call_args_list[0].kwargs['headers']['X-DataHub-Signature'])
        self.assertIn('/retry/', request_mock.call_args_list[0].args[1])
        self.assertRedirects(self.client.post(cancel_url), reverse('dashboard:model_import_files', args=[record.pk]))
        transfer.refresh_from_db()
        self.assertEqual(transfer.status, 'cancelled')
        self.assertEqual(list(ModelFileSyncAction.objects.values_list('action', flat=True)), ['cancel', 'retry'])

        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(retry_url).status_code, 302)
        self.assertEqual(request_mock.call_count, 4)

    @patch('dashboard.views.requests.request')
    def test_model_file_progress_is_saved_and_rendered(self, request_mock):
        record = ModelImportRequest.objects.create(
            api_job_id='4bd3a6c8-4a69-4eab-882f-1c9cb0b2d020', request_key='progress-model',
            provider='huggingface', provider_model_id='owner/model', owner=self.owner,
            requested_by=self.admin, status='succeeded',
        )
        transfer = ModelFileSyncRequest.objects.create(
            api_job_id='5ccda7c3-d217-49c7-8c3d-8821a8cd4ef2', request_key='progress-files',
            model_import=record, requested_by=self.admin, source_ref='a' * 40,
            selected_paths=['one.safetensors', 'two.safetensors'], status='running',
        )
        response = Mock(status_code=200)
        response.json.return_value = {
            'status': 'running', 'error_code': '', 'attempt_count': 2,
            'completed_files': 1, 'completed_bytes': 1024, 'total_bytes': 2048,
            'completed_paths': ['one.safetensors'],
            'current_file': 'two.safetensors', 'phase': 'transfer',
        }
        request_mock.return_value = response
        status = self.client.get(reverse('dashboard:model_file_sync_status', args=[transfer.pk]))
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json()['completed_files'], 1)
        transfer.refresh_from_db()
        self.assertEqual(transfer.current_file, 'two.safetensors')
        self.assertEqual(transfer.attempt_count, 2)
        page = self.client.get(reverse('dashboard:model_import_files', args=[record.pk]))
        self.assertContains(page, 'two.safetensors')
        self.assertContains(page, 'data-import-progress-bar')
        self.assertContains(page, 'data-confirm-message')

    @patch('dashboard.views.requests.request')
    def test_retry_is_blocked_after_version_approval(self, request_mock):
        model = self.make_review_model()
        version = ModelVersion.objects.create(model=model, revision='a' * 40, status=ModelVersion.Status.APPROVED)
        record = ModelImportRequest.objects.create(
            api_job_id='4bd3a6c8-4a69-4eab-882f-1c9cb0b2d020', request_key='approved-model',
            provider='huggingface', provider_model_id='owner/model', owner=self.owner,
            requested_by=self.admin, status='succeeded', gui_model_id=model.pk, gui_model_version_id=version.pk,
        )
        transfer = ModelFileSyncRequest.objects.create(
            api_job_id='5ccda7c3-d217-49c7-8c3d-8821a8cd4ef2', request_key='approved-files',
            model_import=record, requested_by=self.admin, source_ref='a' * 40,
            selected_paths=['weights.safetensors'], status='failed',
        )
        self.client.post(reverse('dashboard:model_file_sync_action', args=[transfer.pk, 'retry']))
        request_mock.assert_not_called()
        self.assertEqual(ModelFileSyncAction.objects.count(), 0)

    @patch('dashboard.views.requests.request')
    def test_provider_import_is_signed_and_tracked(self, request_mock):
        response = Mock(status_code=202)
        response.json.return_value = {'id': '4bd3a6c8-4a69-4eab-882f-1c9cb0b2d020', 'status': 'queued'}
        request_mock.return_value = response
        result = self.client.post(reverse('dashboard:imports'), {
            'provider': 'huggingface', 'provider_dataset_id': 'org/corpus', 'owner_id': self.owner.pk,
        })
        self.assertRedirects(result, reverse('dashboard:imports'))
        self.assertEqual(ProviderImportRequest.objects.count(), 1)
        self.assertEqual(request_mock.call_args.kwargs['headers']['Content-Type'], 'application/json')
        self.assertTrue(request_mock.call_args.kwargs['headers']['X-DataHub-Signature'])

    @patch('dashboard.views.requests.request')
    def test_import_status_updates_local_record(self, request_mock):
        record = ProviderImportRequest.objects.create(
            api_job_id='4bd3a6c8-4a69-4eab-882f-1c9cb0b2d020', request_key='key-1', provider='kaggle',
            provider_dataset_id='owner/corpus', owner=self.owner, requested_by=self.admin,
        )
        response = Mock(status_code=200)
        response.json.return_value = {'status': 'succeeded', 'error_code': '', 'gui_dataset_id': 19, 'gui_dataset_version_id': 4}
        request_mock.return_value = response
        result = self.client.get(reverse('dashboard:import_status', args=[record.pk]))
        self.assertEqual(result.status_code, 200)
        record.refresh_from_db()
        self.assertEqual(record.status, 'succeeded')
        self.assertEqual(record.gui_dataset_id, 19)
        self.assertEqual(request_mock.call_args.kwargs['data'], b'')

    def test_recent_provider_job_keeps_actions_in_responsive_row(self):
        ProviderImportRequest.objects.create(
            api_job_id='4bd3a6c8-4a69-4eab-882f-1c9cb0b2d020',
            request_key='long-provider-id',
            provider='kaggle',
            provider_dataset_id=f"owner/{'long-dataset-name-' * 25}",
            owner=self.owner,
            requested_by=self.admin,
        )

        response = self.client.get(reverse('dashboard:imports'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'ops-import-actions')
        self.assertContains(response, 'js-refresh-import')
