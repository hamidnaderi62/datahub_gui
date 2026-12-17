"""Staff-facing operations views.

The dashboard intentionally keeps write actions small and auditable: status
changes and user activation are explicit POSTs, while provider imports are
submitted to the connector service and tracked locally by request id.
"""

import hashlib
import hmac
import json
import re
import time
import uuid
from datetime import timedelta
from urllib.parse import urlencode, urlparse

import requests
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import user_passes_test
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Q, Sum
from django.db.models.functions import TruncDate
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from dataset.models import (
    Dataset,
    DatasetVersion,
    PipelineRun,
    QualityReport,
)
from dataset.pipeline import publish_dataset_version
from marketplace.models import Order
from model_catalog.models import Model, ModelVersion

from .models import ModelFileSyncAction, ModelFileSyncRequest, ModelImportRequest, ModelReviewEvent, ProviderImportRequest

User = get_user_model()

TEXT = {
    'en': {
        'title': 'Operations center', 'subtitle': 'Monitor your data exchange platform in one place.',
        'overview': 'Overview', 'datasets': 'Datasets', 'users': 'Users', 'orders': 'Marketplace',
        'imports': 'Provider imports', 'welcome': 'Good to see you, {name}',
        'total_users': 'Total users', 'active_users': 'Active users', 'total_datasets': 'Datasets',
        'published': 'Published', 'attention': 'Needs attention', 'orders_count': 'Orders',
        'revenue': 'Paid volume', 'pipeline': 'Pipeline runs', 'recent_datasets': 'Recent datasets',
        'recent_orders': 'Recent transactions', 'quality_queue': 'Quality queue', 'quick_actions': 'Quick actions',
        'new_import': 'Import from Hugging Face / Kaggle', 'manage_datasets': 'Review datasets',
        'manage_users': 'Manage users', 'manage_orders': 'Review transactions', 'name': 'Dataset',
        'owner': 'Owner', 'status': 'Status', 'created': 'Created', 'action': 'Action',
        'no_rows': 'No records found.', 'search': 'Search', 'all_statuses': 'All statuses',
        'save': 'Save', 'active': 'Active', 'inactive': 'Inactive', 'toggle': 'Change access',
        'provider': 'Provider', 'provider_id': 'Dataset ID', 'import_help': 'Enter the provider ID, for example “org/dataset” for Hugging Face or “owner/dataset” for Kaggle.',
        'submit_import': 'Start import', 'owner_user': 'Platform owner', 'imports_recent': 'Recent provider jobs',
        'refresh': 'Refresh status', 'job': 'Job', 'error': 'Error', 'open_dataset': 'Open dataset',
        'import_started': 'Import job queued successfully.', 'status_saved': 'Dataset status updated.', 'publish_blocked': 'This dataset cannot be published until a quality report exists and does not fail.',
        'user_updated': 'User access updated.', 'api_unavailable': 'The connector service is unavailable. Check DATAHUB_API_IMPORT_URL and the shared HMAC secret.',
        'invalid_provider': 'Choose a supported provider.', 'invalid_id': 'Enter a valid provider dataset ID.',
    },
    'fa': {
        'title': 'مرکز مدیریت', 'subtitle': 'پایش و مدیریت پلتفرم تبادل داده در یک نگاه.', 'overview': 'نمای کلی', 'datasets': 'دیتاست‌ها', 'users': 'کاربران', 'orders': 'بازارچه', 'imports': 'دریافت از سرویس‌ها', 'welcome': 'خوش آمدید، {name}', 'total_users': 'کل کاربران', 'active_users': 'کاربران فعال', 'total_datasets': 'دیتاست‌ها', 'published': 'منتشرشده', 'attention': 'نیازمند توجه', 'orders_count': 'سفارش‌ها', 'revenue': 'حجم پرداخت‌شده', 'pipeline': 'اجراهای پردازش', 'recent_datasets': 'دیتاست‌های اخیر', 'recent_orders': 'تراکنش‌های اخیر', 'quality_queue': 'صف کنترل کیفیت', 'quick_actions': 'دسترسی سریع', 'new_import': 'دریافت از Hugging Face / Kaggle', 'manage_datasets': 'بررسی دیتاست‌ها', 'manage_users': 'مدیریت کاربران', 'manage_orders': 'بررسی تراکنش‌ها', 'name': 'دیتاست', 'owner': 'مالک', 'status': 'وضعیت', 'created': 'ایجاد', 'action': 'عملیات', 'no_rows': 'رکوردی پیدا نشد.', 'search': 'جستجو', 'all_statuses': 'همه وضعیت‌ها', 'save': 'ذخیره', 'active': 'فعال', 'inactive': 'غیرفعال', 'toggle': 'تغییر دسترسی', 'provider': 'سرویس', 'provider_id': 'شناسه دیتاست', 'import_help': 'شناسه را وارد کنید؛ برای Hugging Face مانند org/dataset و برای Kaggle مانند owner/dataset.', 'submit_import': 'شروع دریافت', 'owner_user': 'مالک پلتفرم', 'imports_recent': 'درخواست‌های اخیر', 'refresh': 'به‌روزرسانی وضعیت', 'job': 'وظیفه', 'error': 'خطا', 'open_dataset': 'مشاهده دیتاست', 'import_started': 'وظیفه دریافت با موفقیت در صف قرار گرفت.', 'status_saved': 'وضعیت دیتاست به‌روزرسانی شد.', 'publish_blocked': 'تا زمانی که گزارش کیفیت وجود نداشته باشد یا مردود باشد، انتشار ممکن نیست.', 'user_updated': 'دسترسی کاربر به‌روزرسانی شد.', 'api_unavailable': 'سرویس اتصال در دسترس نیست. تنظیمات DATAHUB_API_IMPORT_URL و کلید مشترک را بررسی کنید.', 'invalid_provider': 'یک سرویس معتبر انتخاب کنید.', 'invalid_id': 'شناسه معتبر دیتاست را وارد کنید.',
    },
    'ar': {
        'title': 'مركز العمليات', 'subtitle': 'راقب منصة تبادل البيانات وأدرها من مكان واحد.', 'overview': 'نظرة عامة', 'datasets': 'مجموعات البيانات', 'users': 'المستخدمون', 'orders': 'السوق', 'imports': 'استيراد خارجي', 'welcome': 'مرحباً، {name}', 'total_users': 'إجمالي المستخدمين', 'active_users': 'المستخدمون النشطون', 'total_datasets': 'مجموعات البيانات', 'published': 'منشورة', 'attention': 'تحتاج إلى مراجعة', 'orders_count': 'الطلبات', 'revenue': 'حجم المدفوعات', 'pipeline': 'عمليات المعالجة', 'recent_datasets': 'أحدث مجموعات البيانات', 'recent_orders': 'أحدث المعاملات', 'quality_queue': 'قائمة فحص الجودة', 'quick_actions': 'إجراءات سريعة', 'new_import': 'استيراد من Hugging Face / Kaggle', 'manage_datasets': 'مراجعة مجموعات البيانات', 'manage_users': 'إدارة المستخدمين', 'manage_orders': 'مراجعة المعاملات', 'name': 'مجموعة البيانات', 'owner': 'المالك', 'status': 'الحالة', 'created': 'الإنشاء', 'action': 'الإجراء', 'no_rows': 'لا توجد سجلات.', 'search': 'بحث', 'all_statuses': 'كل الحالات', 'save': 'حفظ', 'active': 'نشط', 'inactive': 'غير نشط', 'toggle': 'تغيير الوصول', 'provider': 'المصدر', 'provider_id': 'معرّف مجموعة البيانات', 'import_help': 'أدخل المعرّف، مثل org/dataset في Hugging Face أو owner/dataset في Kaggle.', 'submit_import': 'بدء الاستيراد', 'owner_user': 'مالك المنصة', 'imports_recent': 'عمليات الاستيراد الأخيرة', 'refresh': 'تحديث الحالة', 'job': 'المهمة', 'error': 'خطأ', 'open_dataset': 'فتح مجموعة البيانات', 'import_started': 'تم وضع مهمة الاستيراد في قائمة الانتظار.', 'status_saved': 'تم تحديث حالة مجموعة البيانات.', 'publish_blocked': 'لا يمكن النشر حتى يتوفر تقرير جودة ولا تكون نتيجته فاشلة.', 'user_updated': 'تم تحديث وصول المستخدم.', 'api_unavailable': 'خدمة الموصل غير متاحة. تحقق من DATAHUB_API_IMPORT_URL والمفتاح المشترك.', 'invalid_provider': 'اختر مصدراً مدعوماً.', 'invalid_id': 'أدخل معرّفاً صالحاً.',
    },
}


TEXT['en'].update({'models': 'Models', 'manage_models': 'Review models', 'model_status_saved': 'Model status updated.', 'model_publish_blocked': 'Add a license and source URL before publishing this model.'})
TEXT['fa'].update({'models': 'مدل‌ها', 'manage_models': 'بازبینی مدل‌ها', 'model_status_saved': 'وضعیت مدل به‌روزرسانی شد.', 'model_publish_blocked': 'پیش از انتشار مدل، مجوز استفاده و لینک منبع را ثبت کنید.'})
TEXT['ar'].update({'models': 'النماذج', 'manage_models': 'مراجعة النماذج', 'model_status_saved': 'تم تحديث حالة النموذج.', 'model_publish_blocked': 'أضف الترخيص ورابط المصدر قبل نشر النموذج.'})
TEXT['en'].update({'publish_requires_review': 'A dataset can only be published after its pipeline finishes and its latest version is awaiting review.'})
TEXT['fa'].update({'publish_requires_review': 'انتشار فقط پس از پایان پردازش و رسیدن آخرین نسخه به مرحلهٔ بازبینی امکان‌پذیر است.'})
TEXT['ar'].update({'publish_requires_review': 'لا يمكن النشر إلا بعد اكتمال المعالجة ووصول أحدث إصدار إلى مرحلة المراجعة.'})
TEXT['en'].update({'publish_quality_required': 'A quality report is required before this dataset can be published.', 'publish_quality_failed': 'This version failed its quality checks and cannot be published.'})
TEXT['fa'].update({'publish_quality_required': 'پیش از انتشار، گزارش کیفیت برای این نسخه لازم است.', 'publish_quality_failed': 'کنترل کیفیت این نسخه ناموفق بوده و امکان انتشار آن وجود ندارد.'})
TEXT['ar'].update({'publish_quality_required': 'يلزم وجود تقرير جودة قبل نشر مجموعة البيانات.', 'publish_quality_failed': 'فشلت هذه النسخة في فحوص الجودة ولا يمكن نشرها.'})
TEXT['en'].update({'model_imports': 'Model imports', 'new_model_import': 'Import model metadata', 'model_import_help': 'Enter owner/model or its provider URL. This step imports metadata only; model files are not downloaded.', 'model_id': 'Model ID', 'open_model_admin': 'Review model', 'model_import_started': 'Model metadata import queued.', 'invalid_model_id': 'Enter a valid owner/model ID.'})
TEXT['fa'].update({'model_imports': 'دریافت مدل‌ها', 'new_model_import': 'دریافت فراداده مدل', 'model_import_help': 'شناسه owner/model یا لینک آن را وارد کنید. در این مرحله فقط فراداده دریافت می‌شود و فایل‌ها بارگذاری نمی‌شوند.', 'model_id': 'شناسه مدل', 'open_model_admin': 'بازبینی مدل', 'model_import_started': 'دریافت فراداده مدل در صف قرار گرفت.', 'invalid_model_id': 'شناسه معتبر owner/model وارد کنید.'})
TEXT['ar'].update({'model_imports': 'استيراد النماذج', 'new_model_import': 'استيراد بيانات النموذج الوصفية', 'model_import_help': 'أدخل owner/model أو رابط المصدر. تُستورد البيانات الوصفية فقط دون تنزيل الملفات.', 'model_id': 'معرّف النموذج', 'open_model_admin': 'مراجعة النموذج', 'model_import_started': 'أُضيف استيراد بيانات النموذج إلى قائمة الانتظار.', 'invalid_model_id': 'أدخل معرّف owner/model صالحاً.'})
TEXT['en'].update({'model_files': 'Model files', 'preview_files': 'Preview files', 'source_ref': 'Model variation', 'source_ref_help': 'Choose the Kaggle variation to host. Its current version is pinned when you preview the files.', 'hf_version_auto': 'The imported Hugging Face commit is selected automatically.', 'choose_model_version': 'Choose a model variation', 'no_model_sources': 'No downloadable model variations were found.', 'select_files': 'Select files to host', 'start_file_sync': 'Copy selected files to S3', 'file_sync_started': 'Model file transfer queued. Metadata remains available if copying fails.', 'recent_file_syncs': 'Recent file transfers', 'no_file_preview': 'Preview a version to choose its files.', 'manage_files': 'Manage files'})
TEXT['fa'].update({'model_files': 'فایل‌های مدل', 'preview_files': 'پیش‌نمایش فایل‌ها', 'source_ref': 'نوع و نسخه مدل', 'source_ref_help': 'نوع مدل را از فهرست Kaggle انتخاب کنید. نسخهٔ فعلی آن هنگام پیش‌نمایش ثبت می‌شود.', 'hf_version_auto': 'نسخهٔ ثبت‌شدهٔ Hugging Face به‌صورت خودکار انتخاب می‌شود.', 'choose_model_version': 'نوع مدل را انتخاب کنید', 'no_model_sources': 'نسخهٔ قابل دریافت برای این مدل پیدا نشد.', 'select_files': 'انتخاب فایل‌های قابل میزبانی', 'start_file_sync': 'کپی فایل‌های انتخابی به S3', 'file_sync_started': 'انتقال فایل مدل در صف قرار گرفت. اگر کپی ناموفق باشد، فراداده باقی می‌ماند.', 'recent_file_syncs': 'انتقال‌های اخیر فایل', 'no_file_preview': 'برای انتخاب فایل‌ها ابتدا نسخه را پیش‌نمایش کنید.', 'manage_files': 'مدیریت فایل‌ها'})
TEXT['ar'].update({'model_files': 'ملفات النموذج', 'preview_files': 'معاينة الملفات', 'source_ref': 'نوع النموذج وإصداره', 'source_ref_help': 'اختر نوع النموذج من قائمة Kaggle. يُثبَّت إصداره الحالي عند معاينة الملفات.', 'hf_version_auto': 'يُختار إصدار Hugging Face المستورد تلقائياً.', 'choose_model_version': 'اختر نوع النموذج', 'no_model_sources': 'لم يُعثر على إصدارات قابلة للتنزيل لهذا النموذج.', 'select_files': 'حدد الملفات للاستضافة', 'start_file_sync': 'نسخ الملفات المحددة إلى S3', 'file_sync_started': 'أُضيف نقل ملفات النموذج إلى قائمة الانتظار. تبقى البيانات الوصفية إذا فشل النسخ.', 'recent_file_syncs': 'عمليات نقل الملفات الأخيرة', 'no_file_preview': 'عاين الإصدار لاختيار ملفاته.', 'manage_files': 'إدارة الملفات'})
TEXT['en']['preview_selection_changed'] = 'Preview the newly selected variation before copying files.'
TEXT['fa']['preview_selection_changed'] = 'پیش از کپی فایل‌ها، نوع مدل جدید را پیش‌نمایش کنید.'
TEXT['ar']['preview_selection_changed'] = 'عاين نوع النموذج المحدد حديثاً قبل نسخ الملفات.'
TEXT['en'].update({'license_missing_notice': 'No license was declared in the imported model metadata. This does not block transfer; check the source terms before hosting or sharing.', 'model_license_required': 'The API still enforces the old license requirement. Deploy the updated datahub_api service to allow this transfer.', 'model_import_not_ready': 'Finish importing the model metadata before copying its files.', 'invalid_source_ref': 'The source version could not be verified. Refresh the import and preview the files again.'})
TEXT['fa'].update({'license_missing_notice': 'در فرادادهٔ واردشده مجوزی ثبت نشده است. این موضوع مانع انتقال فایل‌ها نیست؛ پیش از میزبانی یا اشتراک‌گذاری، شرایط منبع را بررسی کنید.', 'model_license_required': 'API هنوز محدودیت قدیمی مجوز را اعمال می‌کند. برای فعال شدن انتقال، نسخهٔ جدید datahub_api را مستقر کنید.', 'model_import_not_ready': 'پیش از کپی فایل‌ها، دریافت فرادادهٔ مدل باید کامل شود.', 'invalid_source_ref': 'نسخهٔ منبع قابل تأیید نیست. وضعیت دریافت را تازه‌سازی و فایل‌ها را دوباره پیش‌نمایش کنید.'})
TEXT['ar'].update({'license_missing_notice': 'لا يوجد ترخيص معلن في بيانات النموذج المستوردة. هذا لا يمنع نقل الملفات؛ تحقق من شروط المصدر قبل الاستضافة أو المشاركة.', 'model_license_required': 'ما زالت واجهة API تفرض شرط الترخيص القديم. انشر إصدار datahub_api المحدّث لإتاحة النقل.', 'model_import_not_ready': 'أكمل استيراد بيانات النموذج قبل نسخ ملفاته.', 'invalid_source_ref': 'تعذّر التحقق من إصدار المصدر. حدّث حالة الاستيراد وعاين الملفات مجدداً.'})
TEXT['en'].update({'select_all_files': 'Select all files', 'select_first_files': 'Select first {count} files', 'selected_file_count': 'Selected', 'select_limit': 'Select at most {count} files per transfer.'})
TEXT['fa'].update({'select_all_files': 'انتخاب همه فایل‌ها', 'select_first_files': 'انتخاب {count} فایل نخست', 'selected_file_count': 'انتخاب‌شده', 'select_limit': 'در هر انتقال حداکثر {count} فایل قابل انتخاب است.'})
TEXT['ar'].update({'select_all_files': 'تحديد جميع الملفات', 'select_first_files': 'تحديد أول {count} ملفًا', 'selected_file_count': 'المحددة', 'select_limit': 'يمكن تحديد {count} ملفًا كحد أقصى لكل عملية نقل.'})
TEXT['en'].update({'new_model_import': 'Import a model', 'model_import_help': 'Choose a provider and model, preview its metadata and files, then confirm one import.', 'model_import_started': 'Model metadata and selected files are queued for import.', 'confirm_model_import': 'Import metadata and selected files', 'preview_model': 'Preview model', 'model_metadata': 'Model metadata', 'model_source_changed': 'The model source changed. Preview it again before importing.', 'model_import_select_files': 'Preview and select at least one file before importing.', 'model_import_files_pending': 'Waiting for file transfer', 'model_import_files_failed': 'File transfer failed; metadata is available for review.'})
TEXT['fa'].update({'new_model_import': 'دریافت مدل', 'model_import_help': 'منبع و نام مدل را انتخاب کنید، فراداده و فایل‌ها را ببینید و سپس با یک تأیید دریافت را آغاز کنید.', 'model_import_started': 'دریافت فراداده و فایل‌های انتخابی در صف قرار گرفت.', 'confirm_model_import': 'دریافت فراداده و فایل‌های انتخابی', 'preview_model': 'پیش‌نمایش مدل', 'model_metadata': 'فراداده مدل', 'model_source_changed': 'نسخهٔ منبع تغییر کرده است. پیش از دریافت دوباره پیش‌نمایش کنید.', 'model_import_select_files': 'ابتدا فایل‌ها را پیش‌نمایش کرده و دست‌کم یک فایل انتخاب کنید.', 'model_import_files_pending': 'در انتظار انتقال فایل‌ها', 'model_import_files_failed': 'انتقال فایل‌ها ناموفق بود؛ فراداده برای بازبینی در دسترس است.'})
TEXT['ar'].update({'new_model_import': 'استيراد نموذج', 'model_import_help': 'اختر المصدر والنموذج، عاين البيانات الوصفية والملفات، ثم أكد الاستيراد مرة واحدة.', 'model_import_started': 'أُدرج استيراد البيانات الوصفية والملفات المحددة في قائمة الانتظار.', 'confirm_model_import': 'استيراد البيانات الوصفية والملفات المحددة', 'preview_model': 'معاينة النموذج', 'model_metadata': 'بيانات النموذج الوصفية', 'model_source_changed': 'تغير إصدار المصدر. عاينه مجددًا قبل الاستيراد.', 'model_import_select_files': 'عاين الملفات وحدد ملفًا واحدًا على الأقل قبل الاستيراد.', 'model_import_files_pending': 'بانتظار نقل الملفات', 'model_import_files_failed': 'فشل نقل الملفات؛ البيانات الوصفية متاحة للمراجعة.'})
TEXT['en']['publish_model'] = 'Publish'
TEXT['fa']['publish_model'] = 'انتشار'
TEXT['ar']['publish_model'] = 'نشر'
for _language in ('en', 'fa', 'ar'):
    TEXT[_language]['MODEL_SOURCE_CHANGED'] = TEXT[_language]['model_source_changed']
TEXT['en'].update({'file_sync_retry': 'Retry', 'file_sync_cancel': 'Cancel', 'file_sync_cancel_confirm': 'Cancel this transfer? Completed S3 files will be retained for a possible retry.', 'file_sync_retry_queued': 'The transfer was queued for retry.', 'file_sync_cancelled': 'The transfer was cancelled.', 'file_sync_state_changed': 'The transfer state changed. Refresh and try again.', 'file_sync_progress': 'Files completed', 'file_sync_current': 'Current file', 'file_sync_attempts': 'Attempts', 'file_sync_handoff': 'Updating model catalog', 'file_sync_file_status': 'File status', 'file_sync_done': 'Completed', 'file_sync_pending': 'Pending', 'file_sync_active': 'Transferring'})
TEXT['fa'].update({'file_sync_retry': 'تلاش دوباره', 'file_sync_cancel': 'لغو', 'file_sync_cancel_confirm': 'این انتقال لغو شود؟ فایل‌های تکمیل‌شده در S3 برای تلاش دوباره نگه داشته می‌شوند.', 'file_sync_retry_queued': 'انتقال برای تلاش دوباره در صف قرار گرفت.', 'file_sync_cancelled': 'انتقال لغو شد.', 'file_sync_state_changed': 'وضعیت انتقال تغییر کرده است. صفحه را به‌روز کنید و دوباره تلاش کنید.', 'file_sync_progress': 'فایل‌های تکمیل‌شده', 'file_sync_current': 'فایل فعلی', 'file_sync_attempts': 'تعداد تلاش‌ها', 'file_sync_handoff': 'به‌روزرسانی فهرست مدل‌ها', 'file_sync_file_status': 'وضعیت فایل‌ها', 'file_sync_done': 'تکمیل‌شده', 'file_sync_pending': 'در انتظار', 'file_sync_active': 'در حال انتقال'})
TEXT['ar'].update({'file_sync_retry': 'إعادة المحاولة', 'file_sync_cancel': 'إلغاء', 'file_sync_cancel_confirm': 'هل تريد إلغاء هذا النقل؟ ستبقى الملفات المكتملة في S3 لإعادة المحاولة.', 'file_sync_retry_queued': 'أُعيدت عملية النقل إلى قائمة الانتظار.', 'file_sync_cancelled': 'أُلغيت عملية النقل.', 'file_sync_state_changed': 'تغيرت حالة النقل. حدّث الصفحة ثم حاول مجدداً.', 'file_sync_progress': 'الملفات المكتملة', 'file_sync_current': 'الملف الحالي', 'file_sync_attempts': 'عدد المحاولات', 'file_sync_handoff': 'تحديث فهرس النماذج', 'file_sync_file_status': 'حالة الملفات', 'file_sync_done': 'مكتمل', 'file_sync_pending': 'قيد الانتظار', 'file_sync_active': 'جارٍ النقل'})
TEXT['en']['model_version_approved'] = 'This model version is already approved. Import files before approving a version.'
TEXT['fa']['model_version_approved'] = 'این نسخه مدل قبلاً تأیید شده است. فایل‌ها باید پیش از تأیید نسخه دریافت شوند.'
TEXT['ar']['model_version_approved'] = 'تمت الموافقة على هذا الإصدار. استورد الملفات قبل الموافقة على الإصدار.'
TEXT['en'].update({
    'review_model': 'Review model', 'review_public': 'Open public page', 'review_intro': 'Check provenance, license, model card, and version files before making this model public.',
    'review_metadata': 'Metadata and provenance', 'review_versions': 'Version review', 'review_history': 'Review history',
    'review_license': 'License', 'review_source': 'Source', 'review_task': 'Task', 'review_framework': 'Framework',
    'review_modality': 'Modality', 'review_languages': 'Languages', 'review_tags': 'Tags',
    'review_card': 'Model card', 'review_no_card': 'No model card was provided.', 'review_revision': 'Revision',
    'review_files': 'Files', 'review_size': 'Size', 'review_no_files': 'No hosted files are attached to this version.',
    'review_sync_active': 'A file transfer is still queued or running. Refresh its status, then reload this page before approving.',
    'review_rights': 'I reviewed the source terms and confirm this version may be shown on DataHub.',
    'review_metadata_only': 'I understand this version has no hosted files and will be published as metadata only.',
    'review_approve': 'Approve version', 'review_approved': 'Version approved and recorded.',
    'review_approval_blocked': 'Check the review confirmations and finish any active file transfer before approving.',
    'review_version_required': 'Approve at least one version before publishing this model.',
    'review_publish': 'Publish model', 'review_unpublish': 'Change model status',
    'review_note': 'Review note (optional)', 'review_imports': 'Import and file transfer history',
    'review_no_history': 'No review decisions recorded yet.', 'review_open_files': 'Manage imported files',
    'hosted': 'Hosted on DataHub', 'metadata_only': 'Metadata only',
})
TEXT['fa'].update({
    'review_model': 'بازبینی مدل', 'review_public': 'نمایش صفحه عمومی', 'review_intro': 'پیش از انتشار مدل، منبع، مجوز، کارت مدل و فایل‌های هر نسخه را بررسی کنید.',
    'review_metadata': 'فراداده و منبع', 'review_versions': 'بازبینی نسخه‌ها', 'review_history': 'تاریخچه بازبینی',
    'review_license': 'مجوز', 'review_source': 'منبع', 'review_task': 'کاربرد', 'review_framework': 'چارچوب',
    'review_modality': 'نوع داده', 'review_languages': 'زبان‌ها', 'review_tags': 'برچسب‌ها',
    'review_card': 'کارت مدل', 'review_no_card': 'کارت مدلی ارائه نشده است.', 'review_revision': 'شناسه نسخه',
    'review_files': 'فایل‌ها', 'review_size': 'حجم', 'review_no_files': 'فایل میزبانی‌شده‌ای برای این نسخه وجود ندارد.',
    'review_sync_active': 'انتقال فایل هنوز در صف یا در حال اجرا است. پیش از تأیید، وضعیت آن را به‌روز و صفحه را بازخوانی کنید.',
    'review_rights': 'شرایط منبع را بررسی کرده‌ام و نمایش این نسخه در دیتاهاب را تأیید می‌کنم.',
    'review_metadata_only': 'می‌دانم این نسخه فایل میزبانی‌شده ندارد و فقط فراداده آن منتشر می‌شود.',
    'review_approve': 'تأیید نسخه', 'review_approved': 'نسخه تأیید و ثبت شد.',
    'review_approval_blocked': 'تأییدیه‌های بازبینی را ثبت کنید و منتظر پایان انتقال فایل بمانید.',
    'review_version_required': 'پیش از انتشار مدل، دست‌کم یک نسخه را تأیید کنید.',
    'review_publish': 'انتشار مدل', 'review_unpublish': 'تغییر وضعیت مدل',
    'review_note': 'یادداشت بازبینی (اختیاری)', 'review_imports': 'تاریخچه دریافت و انتقال فایل',
    'review_no_history': 'هنوز تصمیمی برای بازبینی ثبت نشده است.', 'review_open_files': 'مدیریت فایل‌های دریافتی',
    'hosted': 'میزبانی‌شده در دیتاهاب', 'metadata_only': 'فقط فراداده',
})
TEXT['ar'].update({
    'review_model': 'مراجعة النموذج', 'review_public': 'عرض الصفحة العامة', 'review_intro': 'راجع المصدر والترخيص وبطاقة النموذج وملفات الإصدار قبل النشر.',
    'review_metadata': 'البيانات الوصفية والمصدر', 'review_versions': 'مراجعة الإصدارات', 'review_history': 'سجل المراجعة',
    'review_license': 'الترخيص', 'review_source': 'المصدر', 'review_task': 'المهمة', 'review_framework': 'إطار العمل',
    'review_modality': 'نوع البيانات', 'review_languages': 'اللغات', 'review_tags': 'الوسوم',
    'review_card': 'بطاقة النموذج', 'review_no_card': 'لم تُقدَّم بطاقة للنموذج.', 'review_revision': 'معرّف الإصدار',
    'review_files': 'الملفات', 'review_size': 'الحجم', 'review_no_files': 'لا توجد ملفات مستضافة لهذا الإصدار.',
    'review_sync_active': 'نقل الملفات ما زال في الانتظار أو قيد التنفيذ. حدّث حالته ثم أعد تحميل الصفحة قبل الموافقة.',
    'review_rights': 'راجعت شروط المصدر وأؤكد إمكانية عرض هذا الإصدار على DataHub.',
    'review_metadata_only': 'أفهم أن هذا الإصدار بلا ملفات مستضافة وسيُنشر ببياناته الوصفية فقط.',
    'review_approve': 'الموافقة على الإصدار', 'review_approved': 'تمت الموافقة على الإصدار وتسجيل القرار.',
    'review_approval_blocked': 'أكد المراجعة وانتظر اكتمال نقل الملفات قبل الموافقة.',
    'review_version_required': 'وافق على إصدار واحد على الأقل قبل نشر النموذج.',
    'review_publish': 'نشر النموذج', 'review_unpublish': 'تغيير حالة النموذج',
    'review_note': 'ملاحظة المراجعة (اختيارية)', 'review_imports': 'سجل الاستيراد ونقل الملفات',
    'review_no_history': 'لم تُسجَّل قرارات مراجعة بعد.', 'review_open_files': 'إدارة الملفات المستوردة',
    'hosted': 'مستضاف في DataHub', 'metadata_only': 'بيانات وصفية فقط',
})

TEXT['en'].update({
    'review_license_input': 'Verified source license',
    'review_license_unspecified': 'Not specified by source',
    'review_license_hint': 'The source did not declare a license. Keep the default only if you have checked the source terms; replace it if you verified a license. This default does not grant usage rights.',
    'review_license_required': 'Enter the verified source license before approving this version.',
    'review_license_too_long': 'The license must be 150 characters or fewer.',
    'review_source_required': 'Add a valid source URL before approving this version.',
    'review_rights_required': 'Confirm that you reviewed the source and its terms.',
    'review_metadata_only_required': 'Confirm metadata-only publication, or import files first.',
    'review_transfer_pending': 'Wait for the requested file transfer to finish before approving this version.',
})
TEXT['fa'].update({
    'review_license_input': 'مجوز تأییدشدهٔ منبع',
    'review_license_unspecified': 'در منبع مشخص نشده',
    'review_license_hint': 'منبع مجوزی اعلام نکرده است. فقط پس از بررسی شرایط منبع، مقدار پیش‌فرض را نگه دارید؛ اگر مجوز واقعی را تأیید کردید، آن را جایگزین کنید. این مقدار مجوز استفاده نیست.',
    'review_license_required': 'پیش از تأیید نسخه، مجوز واقعی و بررسی‌شدهٔ منبع را وارد کنید.',
    'review_license_too_long': 'مجوز نباید بیشتر از ۱۵۰ نویسه باشد.',
    'review_source_required': 'پیش از تأیید نسخه، لینک معتبر منبع را ثبت کنید.',
    'review_rights_required': 'بررسی منبع و شرایط استفاده را تأیید کنید.',
    'review_metadata_only_required': 'انتشار فقط فراداده را تأیید کنید یا ابتدا فایل‌ها را دریافت کنید.',
    'review_transfer_pending': 'پیش از تأیید نسخه، منتظر پایان انتقال فایل‌های انتخابی بمانید.',
})
TEXT['ar'].update({
    'review_license_input': 'ترخيص المصدر المتحقق منه',
    'review_license_unspecified': 'غير محدد في المصدر',
    'review_license_hint': 'لم يعلن المصدر عن ترخيص. أبقِ القيمة الافتراضية فقط بعد مراجعة شروط المصدر، أو استبدلها بالترخيص المتحقق منه. هذه القيمة ليست إذنًا بالاستخدام.',
    'review_license_required': 'أدخل ترخيص المصدر المتحقق منه قبل الموافقة على الإصدار.',
    'review_license_too_long': 'يجب ألا يتجاوز الترخيص 150 حرفًا.',
    'review_source_required': 'أضف رابط مصدر صالحًا قبل الموافقة على الإصدار.',
    'review_rights_required': 'أكد أنك راجعت المصدر وشروط استخدامه.',
    'review_metadata_only_required': 'أكد نشر البيانات الوصفية فقط أو استورد الملفات أولًا.',
    'review_transfer_pending': 'انتظر اكتمال نقل الملفات المحددة قبل الموافقة على الإصدار.',
})


def _text(request):
    language = (getattr(request, 'LANGUAGE_CODE', None) or 'fa').split('-')[0]
    return TEXT.get(language, TEXT['en']), language


def _staff(user):
    return user.is_authenticated and (user.is_staff or user.is_superuser)


staff_required = user_passes_test(_staff, login_url='account:login')


def _base_context(request, **extra):
    labels, language = _text(request)
    context = {'labels': labels, 'dashboard_language': language}
    context.update(extra)
    return context


@staff_required
def overview(request):
    attention_q = Q(status__in=['quarantined', 'needs_review', 'failed'])
    paid = Order.objects.filter(status=Order.Status.PAID).aggregate(total=Sum('amount_minor'))['total'] or 0
    since = timezone.now() - timedelta(days=13)
    dataset_by_day = {
        row['day']: row['total']
        for row in Dataset.objects.filter(created__gte=since).annotate(day=TruncDate('created')).values('day').annotate(total=Count('id'))
    }
    order_by_day = {
        row['day']: row['total']
        for row in Order.objects.filter(created_at__gte=since).annotate(day=TruncDate('created_at')).values('day').annotate(total=Count('id'))
    }
    daily = []
    for day in range(14):
        date = (since + timedelta(days=day)).date()
        daily.append({
            'label': date.isoformat()[5:],
            'datasets': dataset_by_day.get(date, 0),
            'orders': order_by_day.get(date, 0),
        })
    context = _base_context(
        request,
        metrics={
            'users': User.objects.count(),
            'active_users': User.objects.filter(is_active=True).count(),
            'datasets': Dataset.objects.count(),
            'published': Dataset.objects.filter(status='published').count(),
            'attention': Dataset.objects.filter(attention_q).count(),
            'orders': Order.objects.count(),
            'paid': paid,
            'pipeline': PipelineRun.objects.filter(status__in=['queued', 'running']).count(),
        },
        recent_datasets=Dataset.objects.select_related('user').order_by('-created')[:7],
        recent_orders=Order.objects.select_related('buyer', 'listing__dataset_version__dataset').order_by('-created_at')[:7],
        quality_queue=Dataset.objects.select_related('user').filter(attention_q).order_by('-created')[:7],
        chart_data=daily,
        chart_max=max(max((point['datasets'] for point in daily), default=0), 1),
        order_max=max(max((point['orders'] for point in daily), default=0), 1),
        active_nav='overview',
    )
    return render(request, 'dashboard/overview.html', context)


@staff_required
def datasets(request):
    query = request.GET.get('q', '').strip()
    status = request.GET.get('status', '').strip()
    queryset = Dataset.objects.select_related('user').order_by('-created')
    if query:
        queryset = queryset.filter(Q(name__icontains=query) | Q(referenceOwner__icontains=query) | Q(user__username__icontains=query))
    if status:
        queryset = queryset.filter(status=status)
    paginator = Paginator(queryset, 20)
    page_obj = paginator.get_page(request.GET.get('page'))
    return render(request, 'dashboard/datasets.html', _base_context(request, page_obj=page_obj, query=query, selected_status=status, statuses=Dataset._meta.get_field('status').choices, active_nav='datasets'))


@staff_required
def models(request):
    query = request.GET.get('q', '').strip()[:200]
    status = request.GET.get('status', '').strip()
    queryset = Model.objects.select_related('owner').annotate(
        can_publish=Exists(ModelVersion.objects.filter(model_id=OuterRef('pk'), status=ModelVersion.Status.APPROVED)),
    )
    if query:
        queryset = queryset.filter(Q(title__icontains=query) | Q(source_id__icontains=query) | Q(owner__username__icontains=query))
    if status in Model.Status.values:
        queryset = queryset.filter(status=status)
    page_obj = Paginator(queryset, 20).get_page(request.GET.get('page'))
    return render(request, 'dashboard/models.html', _base_context(
        request, page_obj=page_obj, query=query, selected_status=status,
        statuses=Model.Status.choices, active_nav='models',
    ))


@staff_required
@require_GET
def model_review(request, model_id):
    model = get_object_or_404(Model.objects.select_related('owner'), pk=model_id)
    versions = list(model.versions.prefetch_related('artifacts').all())
    active_sync_versions = set(ModelFileSyncRequest.objects.filter(
        model_import__gui_model_version_id__in=[version.pk for version in versions],
        status__in=(ProviderImportRequest.Status.QUEUED, ProviderImportRequest.Status.RUNNING,
                    ProviderImportRequest.Status.UNKNOWN),
    ).values_list('model_import__gui_model_version_id', flat=True))
    pending_import_versions = set(ModelImportRequest.objects.filter(
        gui_model_version_id__in=[version.pk for version in versions], file_transfer_requested=True,
    ).exclude(file_sync_requests__status=ProviderImportRequest.Status.SUCCEEDED).values_list('gui_model_version_id', flat=True))
    active_sync_versions.update(pending_import_versions)
    for version in versions:
        version.has_active_sync = version.pk in active_sync_versions
        version.has_hosted_artifacts = any(artifact.s3_bucket and artifact.s3_key for artifact in version.artifacts.all())
    has_approved_version = any(version.status == ModelVersion.Status.APPROVED for version in versions)
    can_publish = has_approved_version and bool(model.license) and (
        model.provider == Model.Provider.LOCAL or bool(model.source_url)
    )
    import_requests = ModelImportRequest.objects.filter(gui_model_id=model.pk).select_related('requested_by')[:10]
    file_syncs = ModelFileSyncRequest.objects.filter(model_import__gui_model_id=model.pk).select_related('model_import')[:15]
    return render(request, 'dashboard/model_review.html', _base_context(
        request, model=model, versions=versions, import_requests=import_requests,
        file_syncs=file_syncs, review_events=model.review_events.select_related('actor', 'version')[:20],
        has_approved_version=has_approved_version, can_publish=can_publish,
        default_license=Model.LICENSE_NOT_SPECIFIED,
        statuses=Model.Status.choices, active_nav='models',
    ))


@staff_required
@require_POST
def model_version_approve(request, model_id, version_id):
    labels, _ = _text(request)
    review_url = reverse('dashboard:model_review', args=[model_id])
    with transaction.atomic():
        model = get_object_or_404(Model.objects.select_for_update(), pk=model_id)
        version = get_object_or_404(ModelVersion.objects.select_for_update(), pk=version_id, model=model)
        if version.status == ModelVersion.Status.APPROVED:
            messages.info(request, labels['model_version_approved'])
            return redirect(review_url)
        active_sync = ModelFileSyncRequest.objects.filter(
            model_import__gui_model_version_id=version.pk,
            status__in=(ProviderImportRequest.Status.QUEUED, ProviderImportRequest.Status.RUNNING,
                        ProviderImportRequest.Status.UNKNOWN),
        ).exists()
        pending_requested_transfer = ModelImportRequest.objects.filter(
            Q(gui_model_version_id=version.pk) |
            Q(gui_model_version_id__isnull=True, provider=model.provider,
              provider_model_id=model.source_id, owner=model.owner),
            file_transfer_requested=True,
        ).exclude(file_sync_requests__status=ProviderImportRequest.Status.SUCCEEDED).exists()
        hosted = version.artifacts.exclude(s3_bucket='').exclude(s3_key='').exists()
        submitted_license = request.POST.get('license', '').strip()
        license_value = submitted_license or model.license
        if active_sync or pending_requested_transfer:
            messages.error(request, labels['review_transfer_pending'])
            return redirect(review_url)
        if request.POST.get('rights_confirmed') != 'on':
            messages.error(request, labels['review_rights_required'])
            return redirect(review_url)
        if not hosted and request.POST.get('metadata_only_confirmed') != 'on':
            messages.error(request, labels['review_metadata_only_required'])
            return redirect(review_url)
        if not license_value:
            messages.error(request, labels['review_license_required'])
            return redirect(review_url)
        if len(license_value) > 150:
            messages.error(request, labels['review_license_too_long'])
            return redirect(review_url)
        if model.provider != Model.Provider.LOCAL and not model.source_url:
            messages.error(request, labels['review_source_required'])
            return redirect(review_url)
        if license_value != model.license:
            model.license = license_value
            model.save(update_fields=['license', 'updated_at'])
        version.status = ModelVersion.Status.APPROVED
        version.save(update_fields=['status'])
        ModelReviewEvent.objects.create(
            model=model, version=version, actor=request.user,
            action=ModelReviewEvent.Action.VERSION_APPROVED,
            previous_status=ModelVersion.Status.PENDING, new_status=ModelVersion.Status.APPROVED,
            license_snapshot=model.license, note=request.POST.get('note', '').strip()[:2000],
        )
    messages.success(request, labels['review_approved'])
    return redirect(review_url)


@staff_required
@require_POST
def model_status(request, model_id):
    status = request.POST.get('status', '')
    labels, _ = _text(request)
    if status not in Model.Status.values:
        return JsonResponse({'error': 'Invalid model status.'}, status=400)
    with transaction.atomic():
        model = get_object_or_404(Model.objects.select_for_update(), pk=model_id)
        review_url = reverse('dashboard:model_review', args=[model.pk])
        if status == model.status:
            return redirect(review_url)
        if status == Model.Status.PUBLISHED and model.provider != Model.Provider.LOCAL and not model.versions.filter(
            status=ModelVersion.Status.APPROVED,
        ).exists():
            messages.error(request, labels['review_version_required'])
            return redirect(review_url)
        previous_status = model.status
        model.status = status
        try:
            model.save(update_fields=['status', 'published_at', 'updated_at'])
        except ValidationError:
            messages.error(request, labels['model_publish_blocked'])
            return redirect(review_url)
        ModelReviewEvent.objects.create(
            model=model, actor=request.user, action=ModelReviewEvent.Action.MODEL_STATUS_CHANGED,
            previous_status=previous_status, new_status=status, license_snapshot=model.license,
            note=request.POST.get('note', '').strip()[:2000],
        )
    messages.success(request, labels['model_status_saved'])
    return redirect(review_url)


@staff_required
@require_POST
def dataset_status(request, dataset_id):
    dataset = get_object_or_404(Dataset, pk=dataset_id)
    status = request.POST.get('status', '').strip()
    valid = {value for value, _ in Dataset._meta.get_field('status').choices}
    if status not in valid:
        messages.error(request, 'Invalid dataset status.')
    elif status == DatasetVersion.Status.PUBLISHED:
        latest = dataset.versions.order_by('-version').first()
        if not latest or latest.status != DatasetVersion.Status.NEEDS_REVIEW:
            messages.error(request, _text(request)[0]['publish_requires_review'])
        else:
            report = QualityReport.objects.filter(dataset_version=latest).first()
            labels = _text(request)[0]
            if report is None:
                messages.error(request, labels['publish_quality_required'])
            elif report.result == QualityReport.Result.FAIL:
                messages.error(request, labels['publish_quality_failed'])
            else:
                try:
                    publish_dataset_version(latest.pk, request.user)
                except ValidationError as exc:
                    messages.error(request, exc.messages[0] if exc.messages else labels['publish_blocked'])
                else:
                    messages.success(request, labels['status_saved'])
    else:
        latest = dataset.versions.order_by('-version').first()
        dataset.status = status
        dataset.save(update_fields=['status'])
        if latest and status in {choice for choice, _ in DatasetVersion._meta.get_field('status').choices}:
            latest.status = status
            if status == 'published':
                latest.published_at = timezone.now()
                latest.published_by = request.user
                latest.assets.update(status='published')
                latest.save(update_fields=['status', 'published_at', 'published_by'])
            else:
                latest.save(update_fields=['status'])
        messages.success(request, _text(request)[0]['status_saved'])
    return redirect(request.POST.get('next') or reverse('dashboard:datasets'))


@staff_required
def users(request):
    query = request.GET.get('q', '').strip()
    queryset = User.objects.order_by('-date_joined')
    if query:
        queryset = queryset.filter(Q(username__icontains=query) | Q(email__icontains=query) | Q(first_name__icontains=query) | Q(last_name__icontains=query))
    page_obj = Paginator(queryset, 25).get_page(request.GET.get('page'))
    return render(request, 'dashboard/users.html', _base_context(request, page_obj=page_obj, query=query, active_nav='users'))


@staff_required
@require_POST
def toggle_user_active(request, user_id):
    user = get_object_or_404(User, pk=user_id)
    if user == request.user:
        messages.error(request, 'You cannot deactivate your own account.')
    else:
        user.is_active = not user.is_active
        user.save(update_fields=['is_active'])
        messages.success(request, _text(request)[0]['user_updated'])
    return redirect(request.POST.get('next') or reverse('dashboard:users'))


@staff_required
def orders(request):
    status = request.GET.get('status', '').strip()
    query = request.GET.get('q', '').strip()
    queryset = Order.objects.select_related('buyer', 'listing__dataset_version__dataset').order_by('-created_at')
    if status:
        queryset = queryset.filter(status=status)
    if query:
        queryset = queryset.filter(Q(buyer__username__icontains=query) | Q(listing__dataset_version__dataset__name__icontains=query) | Q(idempotency_key__icontains=query))
    page_obj = Paginator(queryset, 25).get_page(request.GET.get('page'))
    return render(request, 'dashboard/orders.html', _base_context(request, page_obj=page_obj, query=query, selected_status=status, statuses=Order.Status.choices, active_nav='orders'))


def _api_url(job_id=None):
    base = getattr(settings, 'DATAHUB_API_IMPORT_URL', 'http://api:8001/api/v1/import-jobs/').rstrip('/') + '/'
    return base if job_id is None else f'{base}{job_id}/'


def _model_api_url(job_id=None):
    base = settings.DATAHUB_API_MODEL_IMPORT_URL.rstrip('/') + '/'
    return base if job_id is None else f'{base}{job_id}/'


def _model_file_api_url(job_id=None):
    base = settings.DATAHUB_API_MODEL_FILE_SYNC_URL.rstrip('/') + '/'
    return base if job_id is None else f'{base}{job_id}/'


def _model_preview_api_url(provider, model_id, source_ref=''):
    base = settings.DATAHUB_API_MODEL_PREVIEW_URL.rstrip('/') + '/'
    return base + '?' + urlencode({'provider': provider, 'provider_model_id': model_id, 'source_ref': source_ref})


def _model_file_api_error(data, labels, status_code):
    code = data.get('error') if isinstance(data, dict) else ''
    if code == 'NO_MODEL_VERSIONS':
        return labels['no_model_sources']
    return labels.get(code, code or f'HTTP {status_code}')


def _normalize_model_id(provider, value):
    value = (value or '').strip().rstrip('/')
    try:
        parsed = urlparse(value)
    except ValueError:
        return ''
    if parsed.scheme or parsed.netloc:
        host = (parsed.hostname or '').lower()
        parts = [part for part in parsed.path.split('/') if part]
        if parsed.scheme != 'https':
            return ''
        if provider == 'huggingface' and host == 'huggingface.co' and len(parts) == 2:
            value = '/'.join(parts)
        elif provider == 'kaggle' and host in {'kaggle.com', 'www.kaggle.com'} and len(parts) >= 3 and parts[0] == 'models':
            value = '/'.join(parts[1:3])
        else:
            return ''
    value = value.split('?', 1)[0].split('#', 1)[0].strip('/')
    return value if re.fullmatch(r'[A-Za-z0-9._-]+/[A-Za-z0-9._-]+', value) and '..' not in value else ''


def _normalize_provider_id(provider, value):
    """Accept either provider IDs or the common dataset page URL formats."""
    value = (value or '').strip().rstrip('/')
    parsed = urlparse(value)
    if parsed.netloc:
        parts = [part for part in parsed.path.split('/') if part]
        if len(parts) >= 3 and parts[0] == 'datasets':
            value = '/'.join(parts[1:3])
        else:
            value = ''
    elif value.startswith('datasets/'):
        value = value[len('datasets/'):]
    value = value.split('?', 1)[0].split('#', 1)[0].strip('/')
    if provider in ProviderImportRequest.Provider.values and re.fullmatch(r'[A-Za-z0-9._/-]{1,500}', value or ''):
        return value
    return ''


def _signed_request(method, url, payload=None):
    secret = getattr(settings, 'EXTERNAL_IMPORT_HMAC_SECRET', '')
    if not secret:
        raise RuntimeError('missing_hmac_secret')
    # The API signs the exact request body. GET status checks must sign an
    # empty body rather than an empty JSON object.
    body = (
        json.dumps(payload, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
        if payload is not None else b''
    )
    timestamp = str(int(time.time()))
    signature = hmac.new(secret.encode('utf-8'), timestamp.encode('ascii') + b'.' + body, hashlib.sha256).hexdigest()
    headers = {'X-DataHub-Timestamp': timestamp, 'X-DataHub-Signature': signature}
    if payload is not None:
        headers['Content-Type'] = 'application/json'
    return requests.request(method, url, data=body, headers=headers, timeout=getattr(settings, 'DATAHUB_API_TIMEOUT', 30))


@staff_required
def imports(request):
    labels, _ = _text(request)
    if request.method == 'POST':
        provider = request.POST.get('provider', '').strip().lower()
        provider_id = _normalize_provider_id(provider, request.POST.get('provider_dataset_id', ''))
        owner = get_object_or_404(User, pk=request.POST.get('owner_id')) if request.POST.get('owner_id') else request.user
        if provider not in ProviderImportRequest.Provider.values:
            messages.error(request, labels['invalid_provider'])
        elif not provider_id or '..' in provider_id:
            messages.error(request, labels['invalid_id'])
        else:
            request_key = f'gui-dashboard-{uuid.uuid4()}'
            payload = {
                'request_key': request_key,
                'provider': provider,
                'provider_dataset_id': provider_id,
                'owner_user_id': owner.pk,
                'metadata': {'requested_from': 'admin_dashboard', 'requested_by': request.user.username},
            }
            try:
                response = _signed_request('POST', _api_url(), payload)
                data = response.json()
                if response.status_code not in (200, 202):
                    raise RuntimeError(data.get('error') or f'HTTP {response.status_code}')
                ProviderImportRequest.objects.create(api_job_id=data.get('id'), request_key=request_key, provider=provider, provider_dataset_id=provider_id, owner=owner, requested_by=request.user, status=data.get('status', ProviderImportRequest.Status.QUEUED))
                messages.success(request, labels['import_started'])
            except (requests.RequestException, ValueError, RuntimeError) as exc:
                messages.error(request, labels['api_unavailable'] if isinstance(exc, (requests.RequestException, RuntimeError)) else str(exc))
        return redirect('dashboard:imports')
    owner_id = request.GET.get('owner')
    requests_qs = ProviderImportRequest.objects.select_related('owner', 'requested_by').order_by('-created_at')
    if owner_id:
        requests_qs = requests_qs.filter(owner_id=owner_id)
    return render(request, 'dashboard/imports.html', _base_context(request, import_requests=requests_qs[:30], owners=User.objects.filter(is_active=True).order_by('username'), active_nav='imports'))


@staff_required
@require_GET
def import_status(request, request_id):
    job = get_object_or_404(ProviderImportRequest, pk=request_id)
    try:
        response = _signed_request('GET', _api_url(job.api_job_id))
        data = response.json()
        if response.status_code != 200:
            return JsonResponse({'error': data.get('error', 'status_unavailable')}, status=502)
        job.status = data.get('status', ProviderImportRequest.Status.UNKNOWN)
        job.error_code = data.get('error_code') or ''
        job.gui_dataset_id = data.get('gui_dataset_id')
        job.gui_dataset_version_id = data.get('gui_dataset_version_id')
        job.last_checked_at = timezone.now()
        job.save(update_fields=['status', 'error_code', 'gui_dataset_id', 'gui_dataset_version_id', 'last_checked_at', 'updated_at'])
        return JsonResponse({'status': job.status, 'error_code': job.error_code, 'gui_dataset_id': job.gui_dataset_id, 'dataset_url': reverse('dataset:dataset_detail', args=[job.gui_dataset_id]) if job.gui_dataset_id else ''})
    except (requests.RequestException, ValueError, RuntimeError) as exc:
        return JsonResponse({'error': str(exc)}, status=502)


@staff_required
def model_imports(request):
    labels, _ = _text(request)
    provider = (request.POST if request.method == 'POST' else request.GET).get('provider', 'huggingface').strip().lower()
    provider_id = _normalize_model_id(provider, (request.POST if request.method == 'POST' else request.GET).get('provider_model_id', ''))
    source_ref = (request.POST if request.method == 'POST' else request.GET).get('source_ref', '').strip()
    if request.method == 'POST':
        owner = get_object_or_404(User, pk=request.POST.get('owner_id'), is_active=True) if request.POST.get('owner_id') else request.user
        selected = request.POST.getlist('selected_paths')
        if provider not in ProviderImportRequest.Provider.values:
            messages.error(request, labels['invalid_provider'])
        elif not provider_id:
            messages.error(request, labels['invalid_model_id'])
        elif not source_ref or not 1 <= len(selected) <= 50:
            messages.error(request, labels['model_import_select_files'])
        else:
            request_key = f'gui-model-{uuid.uuid4()}'
            payload = {
                'request_key': request_key,
                'provider': provider,
                'provider_model_id': provider_id,
                'owner_user_id': owner.pk,
                'source_ref': source_ref, 'selected_paths': selected,
            }
            try:
                response = _signed_request('POST', _model_api_url(), payload)
                data = response.json()
                if response.status_code not in (200, 202) or not data.get('id'):
                    raise RuntimeError(_model_file_api_error(data, labels, response.status_code))
                ModelImportRequest.objects.create(
                    api_job_id=data['id'], request_key=request_key, provider=provider,
                    provider_model_id=provider_id, owner=owner, requested_by=request.user,
                    file_transfer_requested=True,
                    status=data.get('status', ProviderImportRequest.Status.QUEUED),
                )
                messages.success(request, labels['model_import_started'])
            except (requests.RequestException, ValueError, RuntimeError) as exc:
                messages.error(request, labels['api_unavailable'] if isinstance(exc, requests.RequestException) else str(exc))
        return redirect('dashboard:model_imports')
    preview_data = None
    preview_error = ''
    if request.GET.get('preview') == '1':
        if provider not in ProviderImportRequest.Provider.values or not provider_id:
            preview_error = labels['invalid_model_id']
        else:
            try:
                response = _signed_request('GET', _model_preview_api_url(provider, provider_id, source_ref))
                data = response.json()
                if response.status_code != 200:
                    raise RuntimeError(_model_file_api_error(data, labels, response.status_code))
                preview_data = data
                if data.get('preview'):
                    source_ref = data['preview']['source_ref']
            except (requests.RequestException, ValueError, RuntimeError) as exc:
                preview_error = labels['api_unavailable'] if isinstance(exc, requests.RequestException) else str(exc)
    recent = ModelImportRequest.objects.select_related('owner', 'requested_by').prefetch_related('file_sync_requests')[:30]
    return render(request, 'dashboard/model_imports.html', _base_context(
        request, import_requests=recent,
        owners=User.objects.filter(is_active=True).order_by('username'),
        selected_provider=provider, selected_model_id=provider_id, source_ref=source_ref,
        preview_data=preview_data, preview_error=preview_error,
        max_model_files=min((preview_data or {}).get('preview', {}).get('max_selected_files', 50), 50) if preview_data and preview_data.get('preview') else 50,
        select_all_label=(
            labels['select_first_files'].format(count=min(preview_data['preview']['max_selected_files'], 50))
            if preview_data and preview_data.get('preview') and len(preview_data['preview']['files']) > min(preview_data['preview']['max_selected_files'], 50)
            else labels['select_all_files']
        ),
        active_nav='model_imports',
    ))


@staff_required
@require_GET
def model_import_status(request, request_id):
    labels, _ = _text(request)
    job = get_object_or_404(ModelImportRequest, pk=request_id)
    if not job.api_job_id:
        return JsonResponse({'error': 'missing_api_job_id'}, status=502)
    try:
        response = _signed_request('GET', _model_api_url(job.api_job_id))
        data = response.json()
        if response.status_code != 200:
            return JsonResponse({'error': data.get('error', 'status_unavailable')}, status=502)
        job.status = data.get('status', ProviderImportRequest.Status.UNKNOWN)
        job.error_code = data.get('error_code') or ''
        job.gui_model_id = data.get('gui_model_id')
        job.gui_model_version_id = data.get('gui_model_version_id')
        job.last_checked_at = timezone.now()
        job.save(update_fields=['status', 'error_code', 'gui_model_id', 'gui_model_version_id', 'last_checked_at', 'updated_at'])
        file_job = data.get('file_sync_job')
        if isinstance(file_job, dict) and file_job.get('id'):
            ModelFileSyncRequest.objects.update_or_create(
                api_job_id=file_job['id'], defaults={
                    'request_key': f'{job.request_key}-files', 'model_import': job,
                    'requested_by': job.requested_by, 'source_ref': file_job['source_ref'],
                    'selected_paths': file_job['selected_paths'], 'status': file_job['status'],
                    'error_code': file_job.get('error_code') or '',
                },
            )
        combined_status = file_job['status'] if job.status == 'succeeded' and file_job else job.status
        combined_error = file_job.get('error_code') if file_job and combined_status == 'failed' else job.error_code
        return JsonResponse({
            'status': combined_status, 'error_code': labels.get(combined_error, combined_error),
            'gui_model_id': job.gui_model_id,
            'model_review_url': reverse('dashboard:model_review', args=[job.gui_model_id]) if job.gui_model_id else '',
            'model_file_url': reverse('dashboard:model_import_files', args=[job.pk]) if file_job else '',
        })
    except (requests.RequestException, ValueError, RuntimeError) as exc:
        return JsonResponse({'error': str(exc)}, status=502)


@staff_required
def model_import_files(request, request_id):
    labels, _ = _text(request)
    import_record = get_object_or_404(ModelImportRequest.objects.select_related('owner'), pk=request_id)
    source_license = Model.objects.filter(pk=import_record.gui_model_id).values_list('license', flat=True).first() if import_record.gui_model_id else None
    model_version = ModelVersion.objects.filter(pk=import_record.gui_model_version_id).first() if import_record.gui_model_version_id else None
    version_approved = bool(model_version and model_version.status == ModelVersion.Status.APPROVED)
    if not import_record.api_job_id:
        messages.error(request, labels['api_unavailable'])
        return redirect('dashboard:model_imports')
    if request.method == 'POST':
        selected = request.POST.getlist('selected_paths')
        source_ref = request.POST.get('source_ref', '').strip()
        if version_approved:
            messages.error(request, labels['model_version_approved'])
        elif not 1 <= len(selected) <= 50:
            messages.error(request, labels['select_files'])
        else:
            request_key = f'gui-model-files-{uuid.uuid4()}'
            payload = {
                'request_key': request_key, 'import_job_id': str(import_record.api_job_id),
                'source_ref': source_ref, 'selected_paths': selected,
            }
            try:
                response = _signed_request('POST', _model_file_api_url(), payload)
                data = response.json()
                if response.status_code not in (200, 202) or not data.get('id'):
                    raise RuntimeError(_model_file_api_error(data, labels, response.status_code))
                ModelFileSyncRequest.objects.create(
                    api_job_id=data['id'], request_key=request_key,
                    model_import=import_record, requested_by=request.user,
                    source_ref=source_ref, selected_paths=selected,
                    status=data.get('status', ProviderImportRequest.Status.QUEUED),
                )
                messages.success(request, labels['file_sync_started'])
            except (requests.RequestException, ValueError, RuntimeError) as exc:
                messages.error(request, labels['api_unavailable'] if isinstance(exc, requests.RequestException) else str(exc))
        return redirect('dashboard:model_import_files', request_id=request_id)

    sources = []
    preview = None
    preview_error = ''
    max_model_files = 50
    if not version_approved:
        try:
            response = _signed_request('GET', _model_api_url(import_record.api_job_id) + 'file-sources/')
            data = response.json()
            if response.status_code != 200:
                raise RuntimeError(_model_file_api_error(data, labels, response.status_code))
            sources = [item for item in data.get('sources', []) if isinstance(item, dict) and item.get('source_ref') and item.get('label')]
        except (requests.RequestException, ValueError, RuntimeError) as exc:
            preview_error = labels['api_unavailable'] if isinstance(exc, requests.RequestException) else str(exc)
    if import_record.provider == 'kaggle':
        available_refs = {item['source_ref'] for item in sources}
        requested_ref = request.GET.get('source_ref', '').strip()[:500]
        previous_ref = import_record.file_sync_requests.values_list('source_ref', flat=True).first() or ''
        source_ref = next((ref for ref in (requested_ref, previous_ref) if ref in available_refs), '')
        if not source_ref and len(sources) == 1:
            source_ref = sources[0]['source_ref']
    else:
        source_ref = sources[0]['source_ref'] if sources else ''
    if request.GET.get('preview') == '1' and version_approved:
        preview_error = labels['model_version_approved']
    elif request.GET.get('preview') == '1' and not preview_error and not source_ref:
        preview_error = labels['choose_model_version'] if sources else labels['no_model_sources']
    elif request.GET.get('preview') == '1' and not preview_error:
        try:
            url = _model_api_url(import_record.api_job_id) + 'files/'
            if source_ref and import_record.provider == 'kaggle':
                url += '?' + urlencode({'source_ref': source_ref})
            response = _signed_request('GET', url)
            data = response.json()
            if response.status_code != 200:
                raise RuntimeError(_model_file_api_error(data, labels, response.status_code))
            preview = data
            source_ref = data.get('source_ref', source_ref)
            reported_limit = data.get('max_selected_files')
            if isinstance(reported_limit, int) and not isinstance(reported_limit, bool) and reported_limit > 0:
                max_model_files = min(reported_limit, 50)
        except (requests.RequestException, ValueError, RuntimeError) as exc:
            preview_error = labels['api_unavailable'] if isinstance(exc, requests.RequestException) else str(exc)
    recent = import_record.file_sync_requests.select_related('requested_by')[:20]
    select_all_label = (labels['select_first_files'].format(count=max_model_files)
                        if preview and len(preview.get('files', [])) > max_model_files else labels['select_all_files'])
    return render(request, 'dashboard/model_import_files.html', _base_context(
        request, import_record=import_record, preview=preview, preview_error=preview_error,
        source_ref=source_ref, sources=sources, source_license=source_license, file_sync_requests=recent,
        max_model_files=max_model_files, select_all_label=select_all_label,
        select_limit_label=labels['select_limit'].format(count=max_model_files),
        version_approved=version_approved, active_nav='model_imports',
    ))


@staff_required
@require_GET
def model_file_sync_status(request, request_id):
    record = get_object_or_404(ModelFileSyncRequest.objects.select_related('model_import'), pk=request_id)
    try:
        response = _signed_request('GET', _model_file_api_url(record.api_job_id))
        data = response.json()
        if response.status_code != 200:
            return JsonResponse({'error': data.get('error', 'status_unavailable')}, status=502)
        record.status = data.get('status', ProviderImportRequest.Status.UNKNOWN)
        record.error_code = data.get('error_code') or ''
        record.attempt_count = max(0, int(data.get('attempt_count') or 0))
        reported_paths = data.get('completed_paths') or []
        if not isinstance(reported_paths, list):
            reported_paths = []
        record.completed_paths = [path for path in record.selected_paths if path in reported_paths]
        record.completed_files = len(record.completed_paths)
        record.completed_bytes = max(0, int(data.get('completed_bytes') or 0))
        record.total_bytes = max(0, int(data.get('total_bytes') or 0))
        record.current_file = str(data.get('current_file') or '')[:1000]
        record.handoff_started = data.get('phase') == 'handoff'
        record.last_checked_at = timezone.now()
        record.save(update_fields=[
            'status', 'error_code', 'attempt_count', 'completed_files', 'completed_paths',
            'completed_bytes', 'total_bytes', 'current_file', 'handoff_started', 'last_checked_at',
        ])
        return JsonResponse({
            'status': record.status, 'error_code': record.error_code,
            'attempt_count': record.attempt_count,
            'completed_files': record.completed_files, 'total_files': len(record.selected_paths),
            'completed_paths': record.completed_paths,
            'completed_bytes': record.completed_bytes, 'total_bytes': record.total_bytes,
            'current_file': record.current_file, 'phase': 'handoff' if record.handoff_started else 'transfer',
            'model_admin_url': reverse('admin:model_catalog_model_change', args=[record.model_import.gui_model_id]) if record.model_import.gui_model_id else '',
        })
    except (requests.RequestException, ValueError, TypeError, RuntimeError) as exc:
        return JsonResponse({'error': str(exc)}, status=502)


@staff_required
@require_POST
def model_file_sync_action(request, request_id, action):
    labels, _ = _text(request)
    record = get_object_or_404(ModelFileSyncRequest.objects.select_related('model_import'), pk=request_id)
    destination = reverse('dashboard:model_import_files', args=[record.model_import_id])
    if action not in ModelFileSyncAction.Action.values:
        return JsonResponse({'error': 'invalid_action'}, status=404)
    if action == ModelFileSyncAction.Action.RETRY and record.model_import.gui_model_version_id and ModelVersion.objects.filter(
        pk=record.model_import.gui_model_version_id, status=ModelVersion.Status.APPROVED,
    ).exists():
        messages.error(request, labels['model_version_approved'])
        return redirect(destination)
    try:
        response = _signed_request('POST', _model_file_api_url(record.api_job_id) + action + '/')
        data = response.json()
        if response.status_code == 409:
            messages.error(request, labels['file_sync_state_changed'])
            return redirect(destination)
        if response.status_code != 200 or data.get('status') not in ProviderImportRequest.Status.values:
            messages.error(request, labels['api_unavailable'])
            return redirect(destination)
        previous_status = data.get('previous_status') or record.status
        record.status = data['status']
        record.error_code = ''
        record.current_file = ''
        record.handoff_started = False
        record.last_checked_at = timezone.now()
        record.save(update_fields=['status', 'error_code', 'current_file', 'handoff_started', 'last_checked_at'])
        if data.get('changed'):
            ModelFileSyncAction.objects.create(
                file_sync=record, actor=request.user, action=action,
                previous_status=previous_status, new_status=record.status,
            )
        messages.success(request, labels['file_sync_retry_queued' if action == 'retry' else 'file_sync_cancelled'])
    except (requests.RequestException, ValueError, TypeError, RuntimeError):
        messages.error(request, labels['api_unavailable'])
    return redirect(destination)
