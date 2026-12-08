from django.utils import timezone
from procurement.models import PurchaseOrder
from django.contrib import admin, messages

from core.admin import ApprovalAdminMixin, AuditedAdmin
from requisitions.access import requisitions_for_user
from requisitions.models import Requisition, RequisitionLine

from .models import (
    AdjustmentLine, IssueError, MaterialIssue, MaterialIssueLine,
    StockAdjustment, StockBalance, StockMovement, Store,GoodsReceivedNote, GRNError, GRNLine, SupplierClaim,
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
from .models import (
    MaterialReturn, ReturnError, ReturnLine, StoreTransfer, TransferError,
    TransferLine,
)


class LockableInlineMixin:
    """Inline rows can be added, changed or deleted only while the parent is a draft."""

    def _is_draft(self, obj):
        return obj is None or obj.status == "draft"

    def has_add_permission(self, request, obj=None):
        return super().has_add_permission(request, obj) and self._is_draft(obj)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and self._is_draft(obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and self._is_draft(obj)


class TransferLineInline(admin.TabularInline):
    model = TransferLine
    extra = 3
    fields = ("material", "quantity", "received_quantity", "unit_cost")
    autocomplete_fields = ("material",)

    def get_readonly_fields(self, request, obj=None):
        if obj is None or obj.status == "draft":
            return ("received_quantity", "unit_cost")
        if obj.status == "in_transit":
            return ("material", "quantity", "unit_cost")
        return ("material", "quantity", "received_quantity", "unit_cost")

    def has_add_permission(self, request, obj=None):
        return super().has_add_permission(request, obj) and (
            obj is None or obj.status == "draft"
        )

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and (
            obj is None or obj.status == "draft"
        )

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and (
            obj is None or obj.status in ("draft", "in_transit")
        )


@admin.register(StoreTransfer)
class StoreTransferAdmin(AuditedAdmin):
    list_display = (
        "transfer_number", "from_store", "to_store", "transfer_date",
        "status", "shortage_display",
    )
    list_filter = ("status", "from_store", "to_store")
    search_fields = ("transfer_number", "remarks")
    inlines = [TransferLineInline]
    actions = ["dispatch_selected", "receive_selected"]

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "transfer_number", "status", "dispatched_by", "dispatched_at",
            "received_by", "received_at",
        )
        if obj is None or obj.status == "draft":
            return base + ("receipt_remarks",)
        if obj.status == "in_transit":
            return base + ("from_store", "to_store", "transfer_date", "remarks")
        return base + (
            "from_store", "to_store", "transfer_date", "remarks", "receipt_remarks",
        )

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name in ("from_store", "to_store"):
            kwargs["queryset"] = Store.objects.filter(is_active=True)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description="Shortage")
    def shortage_display(self, obj):
        short = obj.shortage_quantity
        return f"{short:,.3f}" if short else "-"

    def has_dispatch_permission(self, request):
        return request.user.has_perm("inventory.dispatch_storetransfer")

    def has_receive_permission(self, request):
        return request.user.has_perm("inventory.receive_storetransfer")

    def _run(self, request, queryset, method, done_text):
        done = 0
        for transfer in queryset:
            try:
                getattr(transfer, method)(request.user)
            except TransferError as exc:
                self.message_user(request, f"{transfer}: {exc}", messages.ERROR)
            else:
                done += 1
        if done:
            self.message_user(request, f"{done} transfer(s) {done_text}.", messages.SUCCESS)

    @admin.action(description="Dispatch selected (removes stock from sending store)",
                  permissions=["dispatch"])
    def dispatch_selected(self, request, queryset):
        self._run(request, queryset, "dispatch", "dispatched")

    @admin.action(description="Receive selected (adds stock to receiving store)",
                  permissions=["receive"])
    def receive_selected(self, request, queryset):
        self._run(request, queryset, "receive", "received")


class ReturnLineInline(LockableInlineMixin, admin.TabularInline):
    model = ReturnLine
    extra = 3
    fields = ("material", "quantity", "unit_cost")
    readonly_fields = ("unit_cost",)
    autocomplete_fields = ("material",)


@admin.register(MaterialReturn)
class MaterialReturnAdmin(AuditedAdmin):
    list_display = (
        "return_number", "project", "store", "return_date",
        "returned_by_name", "status",
    )
    list_filter = ("status", "store")
    search_fields = ("return_number", "project__project_number", "returned_by_name")
    inlines = [ReturnLineInline]
    actions = ["post_return"]

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "return_number", "status", "posted_by", "posted_at",
        )
        if obj and obj.status != "draft":
            return base + ("project", "store", "return_date", "returned_by_name", "remarks")
        return base

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "store":
            kwargs["queryset"] = Store.objects.filter(is_active=True)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def has_post_permission(self, request):
        return request.user.has_perm("inventory.post_materialreturn")

    @admin.action(description="Post selected returns (adds stock back - final)",
                  permissions=["post"])
    def post_return(self, request, queryset):
        done = 0
        for ret in queryset:
            try:
                ret.post(request.user)
            except ReturnError as exc:
                self.message_user(request, f"{ret}: {exc}", messages.ERROR)
            else:
                done += 1
        if done:
            self.message_user(request, f"{done} return(s) posted.", messages.SUCCESS)

class GRNLineInline(admin.TabularInline):
    model = GRNLine
    extra = 0
    fields = (
        "po_line", "ordered_display", "still_due_display",
        "delivered_quantity", "accepted_quantity", "rejected_display",
        "rejection_reason", "notes",
    )
    readonly_fields = (
        "po_line", "ordered_display", "still_due_display", "rejected_display",
    )

    @admin.display(description="Ordered")
    def ordered_display(self, obj):
        return f"{obj.po_line.quantity:,.3f}" if obj.pk else "-"

    @admin.display(description="Still due")
    def still_due_display(self, obj):
        if not obj.pk:
            return "-"
        due = obj.po_line.quantity - obj.po_line.received_quantity
        return f"{due:,.3f}"

    @admin.display(description="Rejected")
    def rejected_display(self, obj):
        return f"{obj.rejected_quantity:,.3f}" if obj.pk else "-"

    def has_add_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and (
            obj is None or obj.is_editable
        )


@admin.register(GoodsReceivedNote)
class GoodsReceivedNoteAdmin(AuditedAdmin):
    list_display = (
        "grn_number", "purchase_order", "store", "received_date",
        "delivery_note_number", "status",
    )
    list_filter = ("status", "store")
    search_fields = (
        "grn_number", "purchase_order__po_number", "delivery_note_number",
        "supplier_invoice_number",
    )
    inlines = [GRNLineInline]
    actions = ["post_grn"]

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "grn_number", "status", "posted_by", "posted_at",
        )
        if obj is None:
            return base
        if obj.status != "draft":
            return base + (
                "purchase_order", "store", "received_date", "delivery_note_number",
                "supplier_invoice_number", "inspection_done", "remarks",
            )
        return base + ("purchase_order",)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "purchase_order":
            kwargs["queryset"] = PurchaseOrder.objects.filter(
                status__in=["issued", "acknowledged", "partially_delivered"]
            )
        elif db_field.name == "store":
            kwargs["queryset"] = Store.objects.filter(is_active=True)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def has_post_permission(self, request):
        return request.user.has_perm("inventory.post_goodsreceivednote")

    @admin.action(description="Post selected notes (adds accepted stock - final)",
                  permissions=["post"])
    def post_grn(self, request, queryset):
        done = 0
        for grn in queryset:
            try:
                grn.post(request.user)
            except GRNError as exc:
                self.message_user(request, f"{grn}: {exc}", messages.ERROR)
            else:
                done += 1
        if done:
            self.message_user(request, f"{done} note(s) posted.", messages.SUCCESS)


@admin.register(SupplierClaim)
class SupplierClaimAdmin(AuditedAdmin):
    list_display = (
        "created_at", "supplier", "grn", "material", "quantity", "reason", "status",
    )
    list_filter = ("status", "reason", "supplier")
    search_fields = ("supplier__name", "material__name", "grn__grn_number")

    def get_readonly_fields(self, request, obj=None):
        return AuditedAdmin.readonly_fields + (
            "supplier", "grn", "material", "quantity", "reason", "notes",
            "resolved_by", "resolved_at",
        )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        if obj.status == "resolved" and not obj.resolved_at:
            obj.resolved_by = request.user
            obj.resolved_at = timezone.now()
        super().save_model(request, obj, form, change)