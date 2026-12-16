from django.urls import path

from . import views

app_name = 'dashboard'

urlpatterns = [
    path('', views.overview, name='overview'),
    path('datasets/', views.datasets, name='datasets'),
    path('models/', views.models, name='models'),
    path('models/<int:model_id>/review/', views.model_review, name='model_review'),
    path('models/<int:model_id>/versions/<int:version_id>/approve/', views.model_version_approve, name='model_version_approve'),
    path('models/<int:model_id>/status/', views.model_status, name='model_status'),
    path('datasets/<int:dataset_id>/status/', views.dataset_status, name='dataset_status'),
    path('users/', views.users, name='users'),
    path('users/<int:user_id>/toggle-active/', views.toggle_user_active, name='toggle_user_active'),
    path('orders/', views.orders, name='orders'),
    path('imports/', views.imports, name='imports'),
    path('imports/<uuid:request_id>/status/', views.import_status, name='import_status'),
    path('model-imports/', views.model_imports, name='model_imports'),
    path('model-imports/<uuid:request_id>/status/', views.model_import_status, name='model_import_status'),
    path('model-imports/<uuid:request_id>/files/', views.model_import_files, name='model_import_files'),
    path('model-file-syncs/<uuid:request_id>/status/', views.model_file_sync_status, name='model_file_sync_status'),
    path('model-file-syncs/<uuid:request_id>/<str:action>/', views.model_file_sync_action, name='model_file_sync_action'),
]
