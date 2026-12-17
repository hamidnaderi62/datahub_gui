"""Read-only, versioned JSON endpoints for the published DataHub catalogs."""

import hashlib
import json
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from django.core.paginator import Paginator
from django.db.models import Prefetch, Q
from django.http import HttpResponse, JsonResponse
from django.urls import reverse
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_GET

from dataset.models import Dataset, DatasetAsset, DatasetVersion, ExternalImportReceipt
from marketplace.models import Listing
from model_catalog.models import Model, ModelArtifact, ModelVersion


DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100
MAX_SEARCH_LENGTH = 200
SUPPORTED_DATASET_PROVIDERS = {'datahub', 'huggingface', 'kaggle'}
SUPPORTED_MODEL_PROVIDERS = {'datahub', 'huggingface', 'kaggle'}


def _error(code, message, status=400):
    return JsonResponse({'error': {'code': code, 'message': message}}, status=status)


def _parse_updated_since(request):
    raw_value = request.GET.get('updated_since')
    if not raw_value:
        return None, None
    value = parse_datetime(raw_value)
    if value is None or value.utcoffset() is None:
        return None, _error(
            'invalid_updated_since',
            'Use an ISO 8601 timestamp with a timezone, for example 2026-12-17T10:30:00Z.',
        )
    return value, None


def _pagination(request, queryset):
    page_size_raw = request.GET.get('page_size', str(DEFAULT_PAGE_SIZE))
    page_raw = request.GET.get('page', '1')
    try:
        page_size = int(page_size_raw)
        page_number = int(page_raw)
    except (TypeError, ValueError):
        return None, _error('invalid_pagination', 'page and page_size must be positive integers.')
    if page_size < 1 or page_size > MAX_PAGE_SIZE or page_number < 1:
        return None, _error(
            'invalid_pagination',
            f'page must be positive and page_size must be between 1 and {MAX_PAGE_SIZE}.',
        )
    paginator = Paginator(queryset, page_size)
    if page_number > paginator.num_pages and paginator.num_pages:
        return None, _error('page_not_found', 'The requested page is outside the result set.', 404)
    page = paginator.page(page_number) if paginator.num_pages else paginator.page(1)
    return (paginator, page), None


def _page_link(request, page_number):
    params = request.GET.copy()
    params['page'] = page_number
    return request.build_absolute_uri(f'{request.path}?{params.urlencode()}')


def _json_response(request, payload, status=200):
    body = json.dumps(payload, ensure_ascii=False, separators=(',', ':'), sort_keys=True)
    etag = '"' + hashlib.sha256(body.encode('utf-8')).hexdigest() + '"'
    if request.headers.get('If-None-Match') == etag:
        response = HttpResponse(status=304)
    else:
        response = HttpResponse(body, status=status, content_type='application/json; charset=utf-8')
    response['ETag'] = etag
    response['Cache-Control'] = 'public, max-age=60, stale-while-revalidate=300'
    return response


def _list_response(request, queryset, serializer):
    result, error = _pagination(request, queryset)
    if error:
        return error
    paginator, page = result
    payload = {
        'api_version': 'v1',
        'count': paginator.count,
        'next': _page_link(request, page.next_page_number()) if page.has_next() else None,
        'previous': _page_link(request, page.previous_page_number()) if page.has_previous() else None,
        'results': [serializer(item, request) for item in page.object_list],
    }
    return _json_response(request, payload)


def _dataset_source(dataset):
    imports = getattr(dataset, '_catalog_imports', ())
    receipt = imports[0] if imports else None
    provider = receipt.provider if receipt else (dataset.referenceOwner or '').strip().lower()
    if provider not in {'huggingface', 'kaggle'}:
        provider = 'datahub'
    source_id = receipt.external_dataset_id if receipt else (dataset.internalId or '')
    source_url = ''
    if provider == 'huggingface' and source_id:
        source_url = f'https://huggingface.co/datasets/{source_id}'
    elif provider == 'kaggle' and source_id:
        source_url = f'https://www.kaggle.com/datasets/{source_id}'
    elif provider == 'datahub' and dataset.refLink:
        candidate = dataset.refLink.strip()
        try:
            parsed = urlsplit(candidate)
            if parsed.scheme == 'https' and parsed.hostname and not parsed.username and not parsed.password:
                source_url = candidate
        except ValueError:
            pass
    return {'provider': provider, 'id': source_id or None, 'url': source_url or None}


def _dataset_tags(dataset):
    values = [tag.name.strip() for tag in dataset.tags.all() if tag.name.strip()]
    legacy = (dataset.dataset_tags or '').split(',')
    values.extend(tag.strip() for tag in legacy if tag.strip())
    return list(dict.fromkeys(values))


def _dataset_access(dataset, version):
    listing = getattr(version, 'listing', None)
    if listing and listing.status == Listing.Status.ACTIVE:
        access = {'type': listing.access_model}
        if listing.access_model == Listing.AccessModel.PAID:
            access['price'] = {
                'amount_minor': listing.amount_minor,
                'currency': listing.currency,
            }
        return access
    if dataset.requestRequired == 'Yes':
        return {'type': 'request'}
    try:
        legacy_price = Decimal(dataset.price or 0)
    except (InvalidOperation, TypeError, ValueError):
        legacy_price = Decimal('0')
    if legacy_price > 0:
        # Older dataset records have no currency field; avoid guessing one.
        return {'type': 'paid', 'legacy_price': str(legacy_price), 'currency': None}
    return {'type': 'free'}


def _dataset_payload(dataset, request, detail=False):
    versions = getattr(dataset, '_catalog_versions', ())
    version = versions[0] if versions else None
    assets = list(version.assets.all()) if version else []
    source_assets = [asset for asset in assets if asset.kind == DatasetAsset.Kind.SOURCE]
    access = _dataset_access(dataset, version) if version else None
    price = None
    if access:
        price = access.get('price')
        if 'legacy_price' in access:
            price = {'legacy_price': access['legacy_price'], 'currency': None}
    payload = {
        'id': dataset.pk,
        'name': dataset.name or '',
        'description': dataset.desc or '',
        'tags': _dataset_tags(dataset),
        'license': dataset.license or None,
        'format': dataset.format or None,
        'language': dataset.language or None,
        'tasks': [task.strip() for task in (dataset.tasks or '').split(',') if task.strip()],
        'provider': _dataset_source(dataset)['provider'],
        'source': _dataset_source(dataset),
        'updated_at': dataset.updated_at.isoformat().replace('+00:00', 'Z'),
        'detail_url': request.build_absolute_uri(
            reverse('dataset:dataset_detail', kwargs={'pk': dataset.pk})
        ),
        'published_version': None,
        'access': access,
        'price': price,
        'total_size_bytes': sum(asset.byte_size for asset in source_assets),
        'file_count': len(source_assets),
    }
    if version:
        payload['published_version'] = {
            'number': version.version,
            'published_at': version.published_at.isoformat().replace('+00:00', 'Z') if version.published_at else None,
        }
        if detail:
            payload['published_version']['files'] = [
                {
                    'name': asset.relative_path or asset.original_name,
                    'media_type': asset.media_type or None,
                    'size_bytes': asset.byte_size,
                }
                for asset in assets
            ]
    return payload


def _dataset_queryset(detail=False):
    version_queryset = DatasetVersion.objects.filter(
        status=DatasetVersion.Status.PUBLISHED,
    ).order_by('-version').select_related('listing')
    asset_queryset = DatasetAsset.objects.filter(status='published')
    if not detail:
        asset_queryset = asset_queryset.filter(kind=DatasetAsset.Kind.SOURCE)
    version_queryset = version_queryset.prefetch_related(
        Prefetch('assets', queryset=asset_queryset.order_by('relative_path', 'original_name')),
    )
    return Dataset.objects.filter(
        status='published',
        versions__status=DatasetVersion.Status.PUBLISHED,
    ).distinct().prefetch_related(
        'tags',
        Prefetch('external_imports', queryset=ExternalImportReceipt.objects.order_by('-created_at'), to_attr='_catalog_imports'),
        Prefetch('versions', queryset=version_queryset, to_attr='_catalog_versions'),
    )


@require_GET
def dataset_list(request):
    queryset = _dataset_queryset()
    query = request.GET.get('search', '').strip()
    if len(query) > MAX_SEARCH_LENGTH:
        return _error('invalid_search', f'search must be {MAX_SEARCH_LENGTH} characters or fewer.')
    if query:
        queryset = queryset.filter(
            Q(name__icontains=query) | Q(desc__icontains=query) | Q(internalId__icontains=query)
            | Q(dataset_tags__icontains=query) | Q(tags__name__icontains=query) | Q(tasks__icontains=query)
        ).distinct()
    task = request.GET.get('task', '').strip()
    if len(task) > 120:
        return _error('invalid_task', 'task must be 120 characters or fewer.')
    if task:
        queryset = queryset.filter(tasks__icontains=task)
    provider = request.GET.get('provider', '').strip().lower()
    if provider:
        if provider not in SUPPORTED_DATASET_PROVIDERS:
            return _error('invalid_provider', 'provider must be datahub, huggingface, or kaggle.')
        if provider == 'datahub':
            queryset = queryset.exclude(
                Q(external_imports__isnull=False)
                | Q(referenceOwner__iexact='huggingface')
                | Q(referenceOwner__iexact='kaggle')
            )
        else:
            queryset = queryset.filter(
                Q(external_imports__provider=provider) | Q(referenceOwner__iexact=provider)
            )
    updated_since, error = _parse_updated_since(request)
    if error:
        return error
    if updated_since:
        queryset = queryset.filter(updated_at__gt=updated_since)
    queryset = queryset.order_by('-updated_at', '-pk')
    return _list_response(request, queryset, lambda item, req: _dataset_payload(item, req))


@require_GET
def dataset_detail(request, pk):
    dataset = _dataset_queryset(detail=True).filter(pk=pk).first()
    if dataset is None:
        return _error('not_found', 'Published dataset was not found.', 404)
    return _json_response(request, {
        'api_version': 'v1',
        'data': _dataset_payload(dataset, request, detail=True),
    })


def _model_queryset():
    version_queryset = ModelVersion.objects.filter(
        status=ModelVersion.Status.APPROVED,
    ).order_by('-created_at')
    version_queryset = version_queryset.prefetch_related(
        Prefetch(
            'artifacts',
            queryset=ModelArtifact.objects.exclude(s3_key='').exclude(s3_bucket='').order_by('path'),
        ),
    )
    return Model.objects.filter(
        status=Model.Status.PUBLISHED,
        versions__status=ModelVersion.Status.APPROVED,
    ).distinct().prefetch_related(
        Prefetch('versions', queryset=version_queryset, to_attr='_catalog_versions'),
    )


def _model_payload(model, request, detail=False):
    versions = getattr(model, '_catalog_versions', ())
    hosted_artifacts = [artifact for version in versions for artifact in version.artifacts.all()]
    payload = {
        'id': model.pk,
        'name': model.title,
        'description': model.summary or '',
        'tags': model.tags or [],
        'license': model.license or None,
        'provider': 'datahub' if model.provider == Model.Provider.LOCAL else model.provider,
        'source': {
            'provider': 'datahub' if model.provider == Model.Provider.LOCAL else model.provider,
            'id': model.source_id or None,
            'url': model.source_url or None,
        },
        'task': model.task or None,
        'framework': model.framework or None,
        'modality': model.modality or None,
        'languages': model.languages or [],
        'updated_at': model.updated_at.isoformat().replace('+00:00', 'Z'),
        'detail_url': request.build_absolute_uri(reverse('model_catalog:detail', args=[model.pk])),
        'price': 0,
        'total_size_bytes': sum(artifact.byte_size for artifact in hosted_artifacts),
        'file_count': len(hosted_artifacts),
        'versions': [],
    }
    for version in versions:
        version_data = {
            'revision': version.revision,
            'label': version.label or None,
            'created_at': version.created_at.isoformat().replace('+00:00', 'Z'),
        }
        if detail:
            payload.setdefault('model_card', model.model_card or '')
            version_data['files'] = [
                {
                    'path': artifact.path,
                    'size_bytes': artifact.byte_size,
                    'media_type': artifact.media_type or None,
                }
                for artifact in version.artifacts.all()
            ]
        payload['versions'].append(version_data)
    return payload


@require_GET
def model_list(request):
    queryset = _model_queryset()
    query = request.GET.get('search', '').strip()
    if len(query) > MAX_SEARCH_LENGTH:
        return _error('invalid_search', f'search must be {MAX_SEARCH_LENGTH} characters or fewer.')
    if query:
        queryset = queryset.filter(
            Q(title__icontains=query) | Q(summary__icontains=query)
            | Q(source_id__icontains=query) | Q(task__icontains=query)
        )
    task = request.GET.get('task', '').strip()
    if len(task) > 120:
        return _error('invalid_task', 'task must be 120 characters or fewer.')
    if task:
        queryset = queryset.filter(task__iexact=task)
    provider = request.GET.get('provider', '').strip().lower()
    if provider:
        if provider not in SUPPORTED_MODEL_PROVIDERS:
            return _error('invalid_provider', 'provider must be datahub, huggingface, or kaggle.')
        queryset = queryset.filter(provider=Model.Provider.LOCAL if provider == 'datahub' else provider)
    updated_since, error = _parse_updated_since(request)
    if error:
        return error
    if updated_since:
        queryset = queryset.filter(updated_at__gt=updated_since)
    queryset = queryset.order_by('-updated_at', '-pk')
    return _list_response(request, queryset, lambda item, req: _model_payload(item, req))


@require_GET
def model_detail(request, pk):
    model = _model_queryset().filter(pk=pk).first()
    if model is None:
        return _error('not_found', 'Published model was not found.', 404)
    return _json_response(request, {
        'api_version': 'v1',
        'data': _model_payload(model, request, detail=True),
    })
