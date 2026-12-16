from django.contrib import admin

from .models import Model, ModelArtifact, ModelImportReceipt, ModelVersion


class ModelVersionInline(admin.TabularInline):
    model = ModelVersion
    extra = 0
    show_change_link = True
    readonly_fields = ('status',)


@admin.register(Model)
class ModelAdmin(admin.ModelAdmin):
    list_display = ('title', 'provider', 'source_id', 'owner', 'task', 'status', 'updated_at')
    list_filter = ('provider', 'status', 'task', 'framework')
    search_fields = ('title', 'source_id', 'owner__username', 'task', 'framework')
    readonly_fields = ('created_at', 'updated_at', 'published_at')
    inlines = (ModelVersionInline,)


class ModelArtifactInline(admin.TabularInline):
    model = ModelArtifact
    extra = 0


@admin.register(ModelVersion)
class ModelVersionAdmin(admin.ModelAdmin):
    list_display = ('model', 'revision', 'label', 'status', 'created_at')
    list_filter = ('status',)
    search_fields = ('model__title', 'revision')
    readonly_fields = ('status',)
    inlines = (ModelArtifactInline,)


@admin.register(ModelArtifact)
class ModelArtifactAdmin(admin.ModelAdmin):
    list_display = ('path', 'version', 'role', 'byte_size', 'created_at')
    search_fields = ('path', 'version__model__title')


@admin.register(ModelImportReceipt)
class ModelImportReceiptAdmin(admin.ModelAdmin):
    list_display = ('request_key', 'model', 'model_version', 'created_at')
    search_fields = ('request_key', 'model__title')
    readonly_fields = ('request_key', 'payload_sha256', 'model', 'model_version', 'created_at')
