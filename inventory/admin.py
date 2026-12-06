from django.contrib import admin

from core.admin import ApprovalAdminMixin, AuditedAdmin

from .models import AdjustmentLine, StockAdjustment, StockBalance, StockMovement, Store


@admin.register(Store)
class StoreAdmin(AuditedAdmin):
    list_display = ("code", "name", "store_type", "project", "storekeeper", "is_active")
    list_filter = ("store_type", "is_active")
    search_fields = ("code", "name")


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(StockBalance)
class StockBalanceAdmin(ReadOnlyAdmin):
    list_display = (
        "store", "material", "quantity", "average_cost",
        "value_display", "reorder_flag",
    )
    list_filter = ("store",)
    search_fields = ("material__name", "material__material_code")
    list_select_related = ("store", "material")

    @admin.display(description="Value")
    def value_display(self, obj):
        return f"{obj.value:,.2f}"

    @admin.display(description="At or below reorder level", boolean=True)
    def reorder_flag(self, obj):
        level = obj.material.reorder_level
        return level > 0 and obj.quantity <= level


@admin.register(StockMovement)
class StockMovementAdmin(ReadOnlyAdmin):
    list_display = (
        "movement_date", "store", "material", "movement_type",
        "quantity", "unit_cost", "document_number", "created_by",
    )
    list_filter = ("movement_type", "store")
    search_fields = ("material__name", "material__material_code", "document_number")
    date_hierarchy = "movement_date"
    list_select_related = ("store", "material", "created_by")


class AdjustmentLineInline(admin.TabularInline):
    model = AdjustmentLine
    extra = 3
    fields = ("material", "quantity_change", "unit_cost")
    autocomplete_fields = ("material",)

    def _locked(self, obj):
        return obj is not None and not obj.is_editable

    def has_add_permission(self, request, obj=None):
        return super().has_add_permission(request, obj) and not self._locked(obj)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and not self._locked(obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and not self._locked(obj)


@admin.register(StockAdjustment)
class StockAdjustmentAdmin(ApprovalAdminMixin, AuditedAdmin):
    list_display = (
        "adjustment_number", "store", "adjustment_date", "reason", "status",
    )
    list_filter = ("status", "reason", "store")
    search_fields = ("adjustment_number", "remarks")
    inlines = [AdjustmentLineInline]
    actions = ApprovalAdminMixin.approval_actions

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "adjustment_number", "status",
            "submitted_by", "submitted_at", "decided_by", "decided_at",
            "decision_comment", "approval_history",
        )
        if obj and not obj.is_editable:
            return base + (
                "store", "adjustment_date", "reason",
                "remarks", "supporting_document",
            )
        return base