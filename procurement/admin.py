from django.contrib import admin, messages
from django.utils.html import escape, format_html, format_html_join
from django.utils.safestring import mark_safe

from core.admin import ApprovalAdminMixin, AuditedAdmin
from core.models import Company
from inventory.models import Store
from requisitions.models import Requisition

from .models import (
    POLine, ProcurementError, PurchaseOrder, Quotation, QuotationLine,
    RFQ, RFQLine, RFQSupplier,
)


class DraftOnlyMixin:
    """Rows can be changed only while the RFQ is a draft."""

    def _draft(self, obj):
        return obj is None or obj.status == "draft"

    def has_add_permission(self, request, obj=None):
        return super().has_add_permission(request, obj) and self._draft(obj)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and self._draft(obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and self._draft(obj)


class RFQLineInline(DraftOnlyMixin, admin.TabularInline):
    model = RFQLine
    extra = 3
    fields = ("material", "quantity", "specification")
    autocomplete_fields = ("material",)


class RFQSupplierInline(DraftOnlyMixin, admin.TabularInline):
    model = RFQSupplier
    extra = 3
    autocomplete_fields = ("supplier",)


@admin.register(RFQ)
class RFQAdmin(ApprovalAdminMixin, AuditedAdmin):
    list_display = (
        "rfq_number", "title", "requisition", "closing_date",
        "status", "selected_quotation",
    )
    list_filter = ("status",)
    search_fields = ("rfq_number", "title", "requisition__requisition_number")
    inlines = [RFQLineInline, RFQSupplierInline]
    actions = [
        "fill_from_requisition", "issue_rfq", "create_po",
    ] + ApprovalAdminMixin.approval_actions

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "rfq_number", "issue_date", "status",
            "submitted_by", "submitted_at", "decided_by", "decided_at",
            "decision_comment", "approval_history", "comparison",
        )
        header = (
            "requisition", "title", "description",
            "closing_date", "delivery_location",
        )
        selection = ("selected_quotation", "selection_reason")
        if obj is None or obj.status == "draft":
            return base + selection
        if obj.status in ("issued", "rejected"):
            return base + header
        return base + header + selection

    def get_form(self, request, obj=None, **kwargs):
        request._rfq_obj = obj
        return super().get_form(request, obj, **kwargs)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "selected_quotation":
            rfq = getattr(request, "_rfq_obj", None)
            kwargs["queryset"] = (
                Quotation.objects.filter(rfq=rfq) if rfq else Quotation.objects.none()
            )
        elif db_field.name == "requisition":
            kwargs["queryset"] = Requisition.objects.filter(
                status__in=["approved", "partially_fulfilled"]
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    # ---- actions
    def _run(self, request, queryset, method, done_text):
        done = 0
        for rfq in queryset:
            try:
                getattr(rfq, method)(request.user)
            except ProcurementError as exc:
                self.message_user(request, f"{rfq}: {exc}", messages.ERROR)
            else:
                done += 1
        if done:
            self.message_user(request, f"{done} RFQ(s) {done_text}.", messages.SUCCESS)

    @admin.action(description="Fill lines from the chosen requisition (draft, no lines yet)",
                  permissions=["change"])
    def fill_from_requisition(self, request, queryset):
        self._run(request, queryset, "fill_from_requisition", "filled")

    @admin.action(description="Issue selected RFQs to suppliers", permissions=["change"])
    def issue_rfq(self, request, queryset):
        self._run(request, queryset, "issue", "issued")
    def has_create_po_permission(self, request):
        return request.user.has_perm("procurement.add_purchaseorder")

    @admin.action(description="Create a purchase order from the approved award",
                  permissions=["create_po"])
    def create_po(self, request, queryset):
        for rfq in queryset:
            try:
                po = rfq.create_purchase_order(request.user)
            except ProcurementError as exc:
                self.message_user(request, f"{rfq}: {exc}", messages.ERROR)
            else:
                self.message_user(
                    request, f"Created draft {po} from {rfq}.", messages.SUCCESS
                )

    # ---- comparison table
    @admin.display(description="Quotation comparison")
    def comparison(self, obj):
        if not obj or not obj.pk:
            return "-"
        quotes = list(
            obj.quotations.select_related("supplier").prefetch_related("lines__rfq_line")
        )
        if not quotes:
            return "No quotations entered yet."
        lowest = obj.lowest_complete_quotation()

        def row(label, cells, bold=None):
            bold = bold or [False] * len(cells)
            out = f"<tr><td style='padding:4px 12px'>{escape(label)}</td>"
            for text, is_bold in zip(cells, bold):
                text = escape(text)
                if is_bold:
                    text = f"<b>{text}</b>"
                out += f"<td style='padding:4px 12px;text-align:right'>{text}</td>"
            return out + "</tr>"

        head = "<tr><th></th>" + "".join(
            f"<th style='padding:4px 12px'>{escape(q.supplier.name)}</th>" for q in quotes
        ) + "</tr>"

        rows = []
        for rfq_line in obj.lines.select_related("material__unit"):
            cells = []
            for q in quotes:
                price = next(
                    (l.unit_price for l in q.lines.all() if l.rfq_line_id == rfq_line.id),
                    None,
                )
                cells.append("-" if price is None else f"{price:,.2f}")
            rows.append(row(str(rfq_line), cells))

        totals = [
            f"{q.total:,.2f}" + ("" if q.is_complete else " (incomplete)")
            for q in quotes
        ]
        flags = [bool(lowest and q.pk == lowest.pk) for q in quotes]
        rows.append(row("TOTAL (excl. VAT)", totals, flags))
        rows.append(row("Delivery (days)", [str(q.delivery_days) for q in quotes]))
        rows.append(row("Payment terms (days)", [str(q.payment_terms_days) for q in quotes]))
        rows.append(row("Quality rating", [str(q.quality_rating or "-") for q in quotes]))

        note = "<p>The lowest complete quotation is shown in bold.</p>"
        return mark_safe(f"<table>{head}{''.join(rows)}</table>{note}")


class QuotationLineInline(admin.TabularInline):
    model = QuotationLine
    extra = 0
    fields = ("rfq_line", "unit_price", "amount_display")
    readonly_fields = ("rfq_line", "amount_display")

    @admin.display(description="Amount")
    def amount_display(self, obj):
        return f"{obj.amount:,.2f}" if obj.pk else "-"

    def has_add_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        open_rfq = obj is None or obj.rfq.status in ("issued", "rejected")
        return super().has_change_permission(request, obj) and open_rfq


@admin.register(Quotation)
class QuotationAdmin(AuditedAdmin):
    list_display = (
        "rfq", "supplier", "quotation_date", "total_display",
        "complete_flag", "delivery_days", "payment_terms_days", "quality_rating",
    )
    list_filter = ("rfq",)
    search_fields = ("rfq__rfq_number", "supplier__name", "reference")
    inlines = [QuotationLineInline]

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields
        if obj:
            return base + ("rfq", "supplier")
        return base

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "rfq":
            kwargs["queryset"] = RFQ.objects.filter(status="issued")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def has_change_permission(self, request, obj=None):
        open_rfq = obj is None or obj.rfq.status in ("issued", "rejected")
        return super().has_change_permission(request, obj) and open_rfq

    def has_delete_permission(self, request, obj=None):
        open_rfq = obj is None or obj.rfq.status in ("issued", "rejected")
        return super().has_delete_permission(request, obj) and open_rfq

    @admin.display(description="Total (excl. VAT)")
    def total_display(self, obj):
        return f"{obj.total:,.2f}"

    @admin.display(description="Complete", boolean=True)
    def complete_flag(self, obj):
        return obj.is_complete
CANCEL_STATES = ("draft", "rejected", "approved", "issued", "acknowledged")


class POLineInline(admin.TabularInline):
    model = POLine
    extra = 3
    fields = ("material", "quantity", "unit_price", "received_quantity", "amount_display")
    readonly_fields = ("received_quantity", "amount_display")
    autocomplete_fields = ("material",)

    @admin.display(description="Amount")
    def amount_display(self, obj):
        return f"{obj.amount:,.2f}" if obj.pk else "-"

    def _locked(self, obj):
        return obj is not None and not obj.is_editable

    def has_add_permission(self, request, obj=None):
        return super().has_add_permission(request, obj) and not self._locked(obj)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and not self._locked(obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and not self._locked(obj)


@admin.register(PurchaseOrder)
class PurchaseOrderAdmin(ApprovalAdminMixin, AuditedAdmin):
    list_display = (
        "po_number", "supplier", "order_date", "delivery_date",
        "total_display", "status",
    )
    list_filter = ("status",)
    search_fields = ("po_number", "supplier__name", "requisition__requisition_number")
    inlines = [POLineInline]
    actions = [
        "fill_from_requisition", "issue_po", "acknowledge_po", "cancel_po",
    ] + ApprovalAdminMixin.approval_actions

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "po_number", "status", "submitted_by", "submitted_at",
            "decided_by", "decided_at", "decision_comment", "approval_history",
            "totals_summary", "issued_by", "issued_at", "acknowledged_at",
            "cancelled_by", "cancelled_at",
        )
        header = (
            "supplier", "requisition", "rfq", "delivery_store", "order_date",
            "delivery_date", "payment_terms_days", "vat_percent", "terms",
        )
        fields = base
        if obj is not None and not obj.is_editable:
            fields = fields + header
        if obj is None or obj.status not in CANCEL_STATES:
            fields = fields + ("cancellation_reason",)
        return fields

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "supplier":
            kwargs["queryset"] = db_field.related_model.objects.filter(status="active")
        elif db_field.name == "requisition":
            kwargs["queryset"] = Requisition.objects.filter(
                status__in=["approved", "partially_fulfilled"]
            )
        elif db_field.name == "rfq":
            kwargs["queryset"] = RFQ.objects.filter(status="approved")
        elif db_field.name == "delivery_store":
            kwargs["queryset"] = Store.objects.filter(is_active=True)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description="Total (incl. VAT)")
    def total_display(self, obj):
        return f"{obj.total:,.2f}"

    @admin.display(description="Totals")
    def totals_summary(self, obj):
        if not obj.pk:
            return "-"
        company = Company.objects.first()
        threshold = company.quotation_threshold if company else 100000
        rows = [
            ("Subtotal (excl. VAT)", f"{obj.subtotal:,.2f}"),
            (f"VAT ({obj.vat_percent}%)", f"{obj.vat_amount:,.2f}"),
            ("TOTAL", f"{obj.total:,.2f}"),
            (
                f"Quotation comparison required (from {threshold:,.2f})",
                "Yes" if obj.total >= threshold else "No",
            ),
        ]
        return format_html(
            "<table>{}</table>",
            format_html_join(
                "",
                "<tr><td style='padding-right:2em'>{}</td>"
                "<td style='text-align:right'>{}</td></tr>",
                rows,
            ),
        )

    # ---- permissions for the custom actions
    def has_issue_permission(self, request):
        return request.user.has_perm("procurement.issue_purchaseorder")

    def has_cancel_permission(self, request):
        return request.user.has_perm("procurement.cancel_purchaseorder")

    def _run(self, request, queryset, method, done_text):
        done = 0
        for po in queryset:
            try:
                getattr(po, method)(request.user)
            except ProcurementError as exc:
                self.message_user(request, f"{po}: {exc}", messages.ERROR)
            else:
                done += 1
        if done:
            self.message_user(request, f"{done} order(s) {done_text}.", messages.SUCCESS)

    @admin.action(description="Fill lines from the chosen requisition (draft, no lines yet)",
                  permissions=["change"])
    def fill_from_requisition(self, request, queryset):
        self._run(request, queryset, "fill_from_requisition", "filled")

    @admin.action(description="Issue selected orders to suppliers", permissions=["issue"])
    def issue_po(self, request, queryset):
        self._run(request, queryset, "issue", "issued")

    @admin.action(description="Record supplier acknowledgement", permissions=["issue"])
    def acknowledge_po(self, request, queryset):
        self._run(request, queryset, "acknowledge", "acknowledged")

    @admin.action(description="Cancel selected (enter the reason and save first)",
                  permissions=["cancel"])
    def cancel_po(self, request, queryset):
        self._run(request, queryset, "cancel", "cancelled")