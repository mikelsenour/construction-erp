from django.contrib import admin, messages
from django.utils.html import escape
from django.utils.safestring import mark_safe

from core.admin import ApprovalAdminMixin, AuditedAdmin
from requisitions.models import Requisition

from .models import (
    ProcurementError, Quotation, QuotationLine, RFQ, RFQLine, RFQSupplier,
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
    actions = ["fill_from_requisition", "issue_rfq"] + ApprovalAdminMixin.approval_actions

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