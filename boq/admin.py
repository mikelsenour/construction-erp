from django.contrib import admin
from django.utils.html import format_html, format_html_join

from core.admin import AuditedAdmin
from projects.access import projects_for_user

from .models import BOQ, BOQItem, BOQSection


class BOQSectionInline(admin.TabularInline):
    model = BOQSection
    extra = 1
    fields = ("number", "title", "sort_order", "section_total")
    readonly_fields = ("section_total",)
    show_change_link = True

    @admin.display(description="Section total")
    def section_total(self, obj):
        return f"{obj.total:,.2f}" if obj.pk else "-"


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
    readonly_fields = AuditedAdmin.readonly_fields + ("boq_number", "totals_summary")

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        allowed = projects_for_user(request.user).values("pk")
        return qs.filter(project__in=allowed)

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


class BOQItemInline(admin.TabularInline):
    model = BOQItem
    extra = 3
    fields = (
        "item_number", "description", "unit", "quantity", "rate",
        "amount", "is_provisional", "sort_order",
    )
    readonly_fields = ("amount",)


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