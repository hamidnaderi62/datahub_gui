import boto3
from django.conf import settings
from django.core.paginator import Paginator
from django.db.models import Prefetch, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET

from .models import Model, ModelArtifact, ModelVersion


TEXT = {
    'en': {
        'eyebrow': 'Model catalog', 'title': 'Explore models',
        'intro': 'Find models with clear provenance, versions, licenses, and files.',
        'search': 'Search models', 'all_providers': 'All sources', 'all_tasks': 'All tasks',
        'filter': 'Apply filters', 'empty': 'No published models match your search.',
        'clear': 'Clear filters', 'owner': 'Owner', 'task': 'Task', 'framework': 'Framework',
        'license': 'License', 'modality': 'Modality', 'source': 'Source',
        'license_unspecified': 'Not specified by source',
        'about': 'About this model', 'versions': 'Versions and files', 'files': 'Files',
        'no_card': 'A model card has not been added yet.', 'no_files': 'No hosted files are available yet.',
        'view_source': 'View original source', 'back': 'All models', 'latest': 'Latest update',
        'prev': 'Previous', 'next': 'Next', 'metadata_only': 'Metadata only',
        'hosted': 'Hosted on DataHub', 'languages': 'Languages', 'tags': 'Tags',
        'download': 'Download',
    },
    'fa': {
        'eyebrow': 'فهرست مدل‌ها', 'title': 'کشف مدل‌ها',
        'intro': 'مدل‌ها را همراه با منبع، نسخه‌ها، مجوز استفاده و فایل‌ها بررسی کنید.',
        'search': 'جستجوی مدل', 'all_providers': 'همه منابع', 'all_tasks': 'همه کاربردها',
        'filter': 'اعمال فیلتر', 'empty': 'مدل منتشرشده‌ای با این جستجو پیدا نشد.',
        'clear': 'پاک کردن فیلترها', 'owner': 'مالک', 'task': 'کاربرد', 'framework': 'چارچوب',
        'license': 'مجوز', 'modality': 'نوع داده', 'source': 'منبع',
        'license_unspecified': 'در منبع مشخص نشده',
        'about': 'درباره مدل', 'versions': 'نسخه‌ها و فایل‌ها', 'files': 'فایل‌ها',
        'no_card': 'هنوز توضیحات مدل ثبت نشده است.', 'no_files': 'هنوز فایل میزبانی‌شده‌ای موجود نیست.',
        'view_source': 'مشاهده منبع اصلی', 'back': 'همه مدل‌ها', 'latest': 'آخرین به‌روزرسانی',
        'prev': 'قبلی', 'next': 'بعدی', 'metadata_only': 'فقط فراداده',
        'hosted': 'میزبانی‌شده در دیتاهاب', 'languages': 'زبان‌ها', 'tags': 'برچسب‌ها',
        'download': 'دریافت',
    },
    'ar': {
        'eyebrow': 'فهرس النماذج', 'title': 'استكشف النماذج',
        'intro': 'اكتشف النماذج مع المصدر والإصدارات والتراخيص والملفات.',
        'search': 'ابحث عن نموذج', 'all_providers': 'جميع المصادر', 'all_tasks': 'جميع المهام',
        'filter': 'تطبيق المرشحات', 'empty': 'لا توجد نماذج منشورة تطابق البحث.',
        'clear': 'مسح المرشحات', 'owner': 'المالك', 'task': 'المهمة', 'framework': 'إطار العمل',
        'license': 'الترخيص', 'modality': 'نوع البيانات', 'source': 'المصدر',
        'license_unspecified': 'غير محدد في المصدر',
        'about': 'حول النموذج', 'versions': 'الإصدارات والملفات', 'files': 'الملفات',
        'no_card': 'لم تُضف بطاقة النموذج بعد.', 'no_files': 'لا توجد ملفات مستضافة حتى الآن.',
        'view_source': 'عرض المصدر الأصلي', 'back': 'كل النماذج', 'latest': 'آخر تحديث',
        'prev': 'السابق', 'next': 'التالي', 'metadata_only': 'بيانات وصفية فقط',
        'hosted': 'مستضاف في DataHub', 'languages': 'اللغات', 'tags': 'الوسوم',
        'download': 'تنزيل',
    },
}


def _labels(request):
    language = (getattr(request, 'LANGUAGE_CODE', None) or 'fa').split('-')[0]
    return TEXT.get(language, TEXT['en'])


def model_list(request):
    models = Model.objects.filter(status=Model.Status.PUBLISHED).select_related('owner')
    query = request.GET.get('q', '').strip()[:200]
    provider = request.GET.get('provider', '').strip()
    task = request.GET.get('task', '').strip()[:120]
    if query:
        models = models.filter(
            Q(title__icontains=query) | Q(summary__icontains=query) |
            Q(source_id__icontains=query) | Q(task__icontains=query)
        )
    if provider in Model.Provider.values:
        models = models.filter(provider=provider)
    if task:
        models = models.filter(task__iexact=task)
    page_obj = Paginator(models, 12).get_page(request.GET.get('page'))
    return render(request, 'model_catalog/model_list.html', {
        'page_obj': page_obj,
        'query': query,
        'selected_provider': provider,
        'selected_task': task,
        'providers': Model.Provider.choices,
        'tasks': Model.objects.filter(status=Model.Status.PUBLISHED).exclude(task='').order_by('task').values_list('task', flat=True).distinct(),
        'labels': _labels(request), 'default_license': Model.LICENSE_NOT_SPECIFIED,
    })


def model_detail(request, pk):
    model = get_object_or_404(
        Model.objects.filter(status=Model.Status.PUBLISHED).select_related('owner').prefetch_related(
            Prefetch('versions', queryset=ModelVersion.objects.filter(status=ModelVersion.Status.APPROVED).prefetch_related('artifacts')),
        ),
        pk=pk,
    )
    return render(request, 'model_catalog/model_detail.html', {
        'model': model, 'labels': _labels(request), 'default_license': Model.LICENSE_NOT_SPECIFIED,
    })


@require_GET
def download_artifact(request, pk, artifact_id):
    artifact = get_object_or_404(
        ModelArtifact.objects.select_related('version__model').filter(
            pk=artifact_id, version__model_id=pk,
            version__model__status=Model.Status.PUBLISHED,
            version__status=ModelVersion.Status.APPROVED,
        ).exclude(s3_bucket='').exclude(s3_key=''),
    )
    storage = settings.CLOUD_STORAGE_CONFIG
    try:
        client = boto3.client(
            's3', endpoint_url=storage.get('S3_ENDPOINT'),
            aws_access_key_id=storage.get('ACCESS_KEY'),
            aws_secret_access_key=storage.get('SECRET_KEY'),
            region_name=storage.get('REGION', 'us-east-1'), verify=True,
        )
        url = client.generate_presigned_url(
            'get_object',
            Params={
                'Bucket': artifact.s3_bucket, 'Key': artifact.s3_key,
                'ResponseContentDisposition': 'attachment',
            },
            ExpiresIn=300,
        )
    except Exception:
        return HttpResponse(status=503)
    response = redirect(url)
    response['Cache-Control'] = 'no-store'
    return response
