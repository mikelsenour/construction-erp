from django.contrib import admin
from django.db.models import Sum

from core.admin import ApprovalAdminMixin, AuditedAdmin
from inventory.models import StockBalance  # adjust app path if StockBalance lives elsewhere
from projects.access import projects_for_user

from .access import requisitions_for_user
from .models import Requisition, RequisitionLine


class RequisitionLineInline(admin.TabularInline):
    model = RequisitionLine
    extra = 3
    fields = (
        "material", "quantity", "unit_display", "ordered_quantity",
        "fulfilled_quantity", "stock_on_hand", "remarks",
    )
    readonly_fields = (
        "unit_display", "ordered_quantity", "fulfilled_quantity", "stock_on_hand",
    )

    @admin.display(description="Unit")
    def unit_display(self, obj):
        return obj.material.unit.code if obj.pk else "-"

    @admin.display(description="Stock on hand (all stores)")
    def stock_on_hand(self, obj):
        if not obj.pk:
            return "-"
        total = StockBalance.objects.filter(material=obj.material).aggregate(
            t=Sum("quantity")
        )["t"]
        return f"{total or 0:,.3f}"

    def _locked(self, obj):
        return obj is not None and not obj.is_editable

    def has_add_permission(self, request, obj=None):
        return super().has_add_permission(request, obj) and not self._locked(obj)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and not self._locked(obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and not self._locked(obj)


@admin.register(Requisition)
class RequisitionAdmin(ApprovalAdminMixin, AuditedAdmin):
    list_display = (
        "requisition_number", "project", "requested_by",
        "required_date", "urgency", "status",
    )
    list_filter = ("status", "urgency")
    search_fields = (
        "requisition_number", "project__project_number",
        "project__name", "purpose",
    )
    inlines = [RequisitionLineInline]
    actions = ApprovalAdminMixin.approval_actions

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "requisition_number", "status",
            "submitted_by", "submitted_at", "decided_by", "decided_at",
            "decision_comment", "approval_history",
        )
        if obj and not obj.is_editable:
            return base + (
                "project", "requested_by", "required_date",
                "urgency", "purpose", "justification",
            )
        return base

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        allowed = requisitions_for_user(request.user).values("pk")
        return qs.filter(pk__in=allowed)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "project":
            kwargs["queryset"] = projects_for_user(request.user)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        if not change and not obj.requested_by_id:
            obj.requested_by = request.user
        super().save_model(request, obj, form, change)