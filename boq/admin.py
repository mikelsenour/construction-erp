from django.contrib import admin, messages
from django.utils.html import format_html, format_html_join

from core.admin import AuditedAdmin
from projects.access import projects_for_user

from .models import BOQ, BOQItem, BOQSection


class DraftOnlyInline(admin.TabularInline):
    """Rows inside a BOQ can only be changed while the BOQ is a draft."""

    def parent_boq(self, obj):
        return obj

    def _locked(self, obj):
        boq = self.parent_boq(obj) if obj else None
        return boq is not None and boq.status != "draft"

    def has_add_permission(self, request, obj=None):
        return super().has_add_permission(request, obj) and not self._locked(obj)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and not self._locked(obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and not self._locked(obj)


class BOQSectionInline(DraftOnlyInline):
    model = BOQSection
    extra = 1
    fields = ("number", "title", "sort_order", "section_total")
    readonly_fields = ("section_total",)
    show_change_link = True

    @admin.display(description="Section total")
    def section_total(self, obj):
        return f"{obj.total:,.2f}" if obj.pk else "-"


class BOQItemInline(DraftOnlyInline):
    model = BOQItem
    extra = 3
    fields = (
        "item_number", "description", "unit", "quantity", "rate",
        "amount", "is_provisional", "sort_order",
    )
    readonly_fields = ("amount",)

    def parent_boq(self, obj):
        return obj.boq


@admin.register(BOQ)
class BOQAdmin(AuditedAdmin):
    list_display = (
        "boq_number", "project", "revision", "title", "status", "grand_total_display",
    )
    list_filter = ("status",)
    search_fields = (
        "boq_number", "title", "project__project_number", "project__name",
    )
    autocomplete_fields = ("project",)
    inlines = [BOQSectionInline]
    actions = ["create_revision"]

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + ("boq_number", "totals_summary")
        if obj and obj.status != "draft":
            # Approved or superseded BOQs are locked
            return base + (
                "project", "revision", "title", "status",
                "discount_percent", "contingency_percent", "vat_percent",
            )
        return base

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        allowed = projects_for_user(request.user).values("pk")
        return qs.filter(project__in=allowed)

    @admin.action(
        description="Create a new revision from the selected BOQ",
        permissions=["add"],
    )
    def create_revision(self, request, queryset):
        if queryset.count() != 1:
            self.message_user(
                request, "Please select exactly one BOQ.", messages.ERROR
            )
            return
        new = queryset.first().create_revision(request.user)
        self.message_user(
            request, f"Created {new} as a draft copy.", messages.SUCCESS
        )

    @admin.display(description="Grand total")
    def grand_total_display(self, obj):
        return f"{obj.grand_total:,.2f}"

    @admin.display(description="Totals")
    def totals_summary(self, obj):
        if not obj.pk:
            return "-"
        rows = [
            ("Measured work", obj.measured_total),
            ("Provisional sums", obj.provisional_total),
            ("Subtotal", obj.subtotal),
            ("Less discount", obj.discount_amount),
            ("Add contingency", obj.contingency_amount),
            ("Total before VAT", obj.total_before_vat),
            ("VAT", obj.vat_amount),
            ("GRAND TOTAL", obj.grand_total),
        ]
        return format_html(
            "<table>{}</table>",
            format_html_join(
                "",
                "<tr><td style='padding-right:2em'>{}</td>"
                "<td style='text-align:right'>{}</td></tr>",
                ((label, f"{value:,.2f}") for label, value in rows),
            ),
        )


@admin.register(BOQSection)
class BOQSectionAdmin(AuditedAdmin):
    list_display = ("number", "title", "boq")
    search_fields = ("number", "title", "boq__boq_number")
    autocomplete_fields = ("boq",)
    inlines = [BOQItemInline]

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        allowed = projects_for_user(request.user).values("pk")
        return qs.filter(boq__project__in=allowed)

    def has_change_permission(self, request, obj=None):
        locked = obj is not None and obj.boq.status != "draft"
        return super().has_change_permission(request, obj) and not locked

    def has_delete_permission(self, request, obj=None):
        locked = obj is not None and obj.boq.status != "draft"
        return super().has_delete_permission(request, obj) and not locked