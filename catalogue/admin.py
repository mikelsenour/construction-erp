from django.contrib import admin

from core.admin import AuditedAdmin

from .models import Material, MaterialCategory, Unit


@admin.register(Unit)
class UnitAdmin(admin.ModelAdmin):
    list_display = ("code", "name")
    search_fields = ("code", "name")


@admin.register(MaterialCategory)
class MaterialCategoryAdmin(admin.ModelAdmin):
    search_fields = ("name",)


@admin.register(Material)
class MaterialAdmin(AuditedAdmin):
    list_display = (
        "material_code", "name", "category", "unit", "standard_rate",
        "latest_purchase_rate", "minimum_stock_level", "reorder_level", "is_active",
    )
    list_filter = ("category", "is_active")
    search_fields = ("material_code", "name", "description")
    filter_horizontal = ("preferred_suppliers",)
    readonly_fields = AuditedAdmin.readonly_fields + (
        "material_code", "latest_purchase_rate",
    )