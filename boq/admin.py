from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.html import format_html, format_html_join

from core.admin import ApprovalAdminMixin, AuditedAdmin
from projects.access import projects_for_user

from .excel import BOQImportError, export_workbook, import_workbook
from .models import BOQ, BOQItem, BOQSection


def _boq_is_editable(boq):
    """Return whether a BOQ instance can still be edited."""
    if boq is None:
        return True
    if hasattr(boq, "is_editable"):
        return bool(boq.is_editable)
    return getattr(boq, "status", None) == "draft"


class DraftOnlyInline(admin.TabularInline):
    """Rows inside a BOQ can only be changed while the BOQ is editable."""

    def parent_boq(self, obj):
        return obj

    def _locked(self, obj):
        boq = self.parent_boq(obj) if obj else None
        return boq is not None and not _boq_is_editable(boq)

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


class BOQImportForm(forms.Form):
    file = forms.FileField(label="Excel file (.xlsx)")

    def clean_file(self):
        f = self.cleaned_data["file"]
        if not f.name.lower().endswith(".xlsx"):
            raise ValidationError("Please upload an .xlsx file.")
        if f.size > 5 * 1024 * 1024:
            raise ValidationError("The file is larger than 5 MB.")
        return f


@admin.register(BOQ)
class BOQAdmin(ApprovalAdminMixin, AuditedAdmin):
    list_display = (
        "boq_number", "project", "revision", "title", "status", "grand_total_display",
    )
    list_filter = ("status",)
    search_fields = (
        "boq_number", "title", "project__project_number", "project__name",
    )
    autocomplete_fields = ("project",)
    inlines = [BOQSectionInline]
    actions = ApprovalAdminMixin.approval_actions + [
        "create_revision", "export_excel", "import_excel",
    ]

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "boq_number", "totals_summary", "status",
            "submitted_by", "submitted_at", "decided_by", "decided_at",
            "decision_comment", "approval_history",
        )
        if obj and not _boq_is_editable(obj):
            return base + (
                "project", "revision", "title",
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

    @admin.action(
        description="Download the selected BOQ as Excel",
        permissions=["view"],
    )
    def export_excel(self, request, queryset):
        if queryset.count() != 1:
            self.message_user(
                request, "Please select exactly one BOQ.", messages.ERROR
            )
            return None
        boq = queryset.first()
        response = HttpResponse(
            export_workbook(boq),
            content_type=(
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            ),
        )
        response["Content-Disposition"] = (
            f'attachment; filename="{boq.boq_number}-rev{boq.revision}.xlsx"'
        )
        return response

    @admin.action(
        description="Import items from Excel into the selected BOQ",
        permissions=["add"],
    )
    def import_excel(self, request, queryset):
        if queryset.count() != 1:
            self.message_user(
                request, "Please select exactly one BOQ.", messages.ERROR
            )
            return None
        return HttpResponseRedirect(
            reverse("admin:boq_boq_import", args=[queryset.first().pk])
        )

    def get_urls(self):
        custom = [
            path(
                "<path:object_id>/import/",
                self.admin_site.admin_view(self.import_view),
                name="boq_boq_import",
            ),
        ]
        return custom + super().get_urls()

    def import_view(self, request, object_id):
        boq = self.get_object(request, object_id)
        if boq is None:
            raise Http404
        if not request.user.has_perms(["boq.add_boqsection", "boq.add_boqitem"]):
            raise PermissionDenied

        change_url = reverse("admin:boq_boq_change", args=[boq.pk])
        if not _boq_is_editable(boq) or boq.sections.exists():
            self.message_user(
                request,
                "Items can only be imported into a draft BOQ that has no "
                "sections yet. Create a new empty BOQ first.",
                messages.ERROR,
            )
            return HttpResponseRedirect(change_url)

        errors = []
        if request.method == "POST":
            form = BOQImportForm(request.POST, request.FILES)
            if form.is_valid():
                try:
                    sections, items = import_workbook(
                        boq, form.cleaned_data["file"], request.user
                    )
                except BOQImportError as exc:
                    errors = exc.errors
                else:
                    self.message_user(
                        request,
                        f"Imported {items} items in {sections} sections.",
                        messages.SUCCESS,
                    )
                    return HttpResponseRedirect(change_url)
        else:
            form = BOQImportForm()

        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "original": boq,
            "title": f"Import items into {boq}",
            "form": form,
            "errors": errors,
            "change_url": change_url,
        }
        return TemplateResponse(request, "admin/boq/import.html", context)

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
        locked = obj is not None and not _boq_is_editable(obj.boq)
        return super().has_change_permission(request, obj) and not locked

    def has_delete_permission(self, request, obj=None):
        locked = obj is not None and not _boq_is_editable(obj.boq)
        return super().has_delete_permission(request, obj) and not locked