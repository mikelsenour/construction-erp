from django.contrib import admin, messages

from core.admin import ApprovalAdminMixin, AuditedAdmin
from requisitions.access import requisitions_for_user
from requisitions.models import Requisition, RequisitionLine

from .models import (
    AdjustmentLine, IssueError, MaterialIssue, MaterialIssueLine,
    StockAdjustment, StockBalance, StockMovement, Store,
)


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


OPEN_STATUSES = ["approved", "partially_fulfilled"]


class MaterialIssueLineInline(admin.TabularInline):
    model = MaterialIssueLine
    extra = 3
    fields = ("requisition_line", "quantity", "unit_cost", "amount_display")
    readonly_fields = ("unit_cost", "amount_display")

    @admin.display(description="Amount")
    def amount_display(self, obj):
        return f"{obj.amount:,.2f}" if obj.pk else "-"

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "requisition_line":
            kwargs["queryset"] = RequisitionLine.objects.filter(
                requisition__status__in=OPEN_STATUSES
            ).select_related("requisition", "material")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def _locked(self, obj):
        return obj is not None and not obj.is_editable

    def has_add_permission(self, request, obj=None):
        return super().has_add_permission(request, obj) and not self._locked(obj)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and not self._locked(obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and not self._locked(obj)


@admin.register(MaterialIssue)
class MaterialIssueAdmin(AuditedAdmin):
    list_display = (
        "issue_number", "requisition", "store", "issue_date",
        "recipient_name", "status",
    )
    list_filter = ("status", "store")
    search_fields = ("issue_number", "requisition__requisition_number", "recipient_name")
    inlines = [MaterialIssueLineInline]
    actions = ["post_issue"]

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "issue_number", "status", "issued_by", "issued_at", "total_display",
        )
        if obj and not obj.is_editable:
            return base + (
                "requisition", "store", "issue_date", "recipient_name", "remarks",
            )
        return base

    @admin.display(description="Total cost at issue")
    def total_display(self, obj):
        return f"{obj.total_cost:,.2f}" if obj.pk else "-"

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        allowed = requisitions_for_user(request.user).values("pk")
        return qs.filter(requisition__in=allowed)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "requisition":
            allowed = requisitions_for_user(request.user).values("pk")
            kwargs["queryset"] = Requisition.objects.filter(
                pk__in=allowed, status__in=OPEN_STATUSES
            )
        elif db_field.name == "store":
            kwargs["queryset"] = Store.objects.filter(is_active=True)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def has_post_permission(self, request):
        return request.user.has_perm("inventory.post_materialissue")

    @admin.action(
        description="Issue selected notes (reduces stock - final)",
        permissions=["post"],
    )
    def post_issue(self, request, queryset):
        done = 0
        for note in queryset:
            try:
                note.post(request.user)
            except IssueError as exc:
                self.message_user(request, f"{note}: {exc}", messages.ERROR)
            else:
                done += 1
        if done:
            self.message_user(request, f"{done} issue note(s) issued.", messages.SUCCESS)