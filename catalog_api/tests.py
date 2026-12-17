from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from dataset.models import Dataset, DatasetAsset, DatasetVersion
from marketplace.models import Listing
from model_catalog.models import Model, ModelArtifact, ModelVersion


class PublicCatalogFileSummaryTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user('catalog-api-owner')

    def test_dataset_list_and_detail_include_price_and_source_file_totals(self):
        dataset = Dataset.objects.create(
            user=self.owner, name='Published dataset', status='published', price='99.00',
        )
        version = DatasetVersion.objects.create(
            dataset=dataset, version=1, created_by=self.owner, status=DatasetVersion.Status.PUBLISHED,
        )
        Listing.objects.create(
            dataset_version=version, seller=self.owner, status=Listing.Status.ACTIVE,
            access_model=Listing.AccessModel.PAID, amount_minor=1250, currency='USD',
        )
        for name, kind, size in (
            ('a.csv', DatasetAsset.Kind.SOURCE, 100),
            ('b.csv', DatasetAsset.Kind.SOURCE, 250),
            ('preview.json', DatasetAsset.Kind.PREVIEW, 20),
        ):
            DatasetAsset.objects.create(
                dataset_version=version, kind=kind, object_key=f'test/{name}',
                original_name=name, status='published', byte_size=size,
            )
        # A previous version must not be included in the published file summary.
        old_version = DatasetVersion.objects.create(
            dataset=dataset, version=2, created_by=self.owner, status=DatasetVersion.Status.ARCHIVED,
        )
        DatasetAsset.objects.create(
            dataset_version=old_version, kind=DatasetAsset.Kind.SOURCE,
            object_key='test/old.csv', status='published', byte_size=999,
        )

        expected = {'amount_minor': 1250, 'currency': 'USD'}
        list_data = self.client.get(reverse('public_catalog_api:dataset_list')).json()['results'][0]
        detail_data = self.client.get(reverse('public_catalog_api:dataset_detail', args=[dataset.pk])).json()['data']
        for data in (list_data, detail_data):
            self.assertEqual(data['price'], expected)
            self.assertEqual(data['total_size_bytes'], 350)
            self.assertEqual(data['file_count'], 2)
        self.assertEqual(len(detail_data['published_version']['files']), 3)

    def test_legacy_dataset_price_has_no_invented_currency(self):
        dataset = Dataset.objects.create(
            user=self.owner, name='Legacy dataset', status='published', price='12.50',
        )
        DatasetVersion.objects.create(
            dataset=dataset, version=1, created_by=self.owner, status=DatasetVersion.Status.PUBLISHED,
        )
        data = self.client.get(reverse('public_catalog_api:dataset_detail', args=[dataset.pk])).json()['data']
        self.assertEqual(data['price'], {'legacy_price': '12.50', 'currency': None})
        self.assertEqual(data['total_size_bytes'], 0)
        self.assertEqual(data['file_count'], 0)

    def test_model_list_and_detail_sum_only_hosted_approved_artifacts(self):
        model = Model.objects.create(
            owner=self.owner, title='Published model', license='apache-2.0',
        )
        approved = ModelVersion.objects.create(model=model, revision='v1', status=ModelVersion.Status.APPROVED)
        pending = ModelVersion.objects.create(model=model, revision='v2', status=ModelVersion.Status.PENDING)
        ModelArtifact.objects.create(
            version=approved, path='weights.bin', byte_size=1024,
            s3_bucket='private', s3_key='secret/weights.bin',
        )
        ModelArtifact.objects.create(version=approved, path='remote-only.json', byte_size=100)
        ModelArtifact.objects.create(
            version=pending, path='pending.bin', byte_size=999,
            s3_bucket='private', s3_key='secret/pending.bin',
        )
        model.status = Model.Status.PUBLISHED
        model.save()

        list_data = self.client.get(reverse('public_catalog_api:model_list')).json()['results'][0]
        detail_data = self.client.get(reverse('public_catalog_api:model_detail', args=[model.pk])).json()['data']
        for data in (list_data, detail_data):
            self.assertEqual(data['price'], 0)
            self.assertEqual(data['total_size_bytes'], 1024)
            self.assertEqual(data['file_count'], 1)
        self.assertEqual(len(detail_data['versions']), 1)
        self.assertEqual(len(detail_data['versions'][0]['files']), 1)
