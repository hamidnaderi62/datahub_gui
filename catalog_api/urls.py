from django.urls import path

from . import views


app_name = 'catalog_api'

urlpatterns = [
    path('datasets/', views.dataset_list, name='dataset_list'),
    path('datasets/<int:pk>/', views.dataset_detail, name='dataset_detail'),
    path('models/', views.model_list, name='model_list'),
    path('models/<int:pk>/', views.model_detail, name='model_detail'),
]
