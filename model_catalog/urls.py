from django.urls import path

from . import views
from .external_import_views import receive_model_import

app_name = 'model_catalog'

urlpatterns = [
    path('api/v1/external-imports', receive_model_import, name='receive_external_import'),
    path('', views.model_list, name='list'),
    path('<int:pk>/files/<int:artifact_id>/download/', views.download_artifact, name='download_artifact'),
    path('<int:pk>/', views.model_detail, name='detail'),
]
