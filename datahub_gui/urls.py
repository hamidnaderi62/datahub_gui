from django.contrib import admin
from django.urls import path, include
from django.conf.urls.static import static
from . import settings

app_name = "datahub_gui"
urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/public/v1/', include(('catalog_api.urls', 'catalog_api'), namespace='public_catalog_api')),
    path('', include("home.urls")),
    path('account/', include('account.urls', namespace='account')),
    path('dataset/', include('dataset.urls', namespace='dataset')),
    path('models/', include('model_catalog.urls', namespace='model_catalog')),
    path('marketplace/', include('marketplace.urls', namespace='marketplace')),
    path('admin-dashboard/', include('dashboard.urls', namespace='dashboard')),
    path('i18n/', include('django.conf.urls.i18n')),

    path("pygwalker/", include("djangoaddicts.pygwalker.urls"), ),



]
handler404 = "account.views.custom_page_not_found"
handler403 = "account.views.custom_permission_denied"

urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
