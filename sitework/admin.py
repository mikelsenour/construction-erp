from django.contrib import admin
from django.utils.html import format_html, format_html_join

from core.admin import ApprovalAdminMixin, AuditedAdmin
from inventory.models import StockMovement
from planning.models import Activity
from projects.access import projects_for_user

from .models import (
    DiaryEquipmentLine, DiaryLabourLine, DiaryPhoto, DiaryProgressLine, SiteDiary,
)


class DraftOnlyInline(admin.TabularInline):
    """Rows can be changed only while the diary is a draft or rejected."""

    def _locked(self, obj):
        return obj is not None and not obj.is_editable

    def has_add_permission(self, request, obj=None):
        return super().has_add_permission(request, obj) and not self._locked(obj)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and not self._locked(obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and not self._locked(obj)


class ProgressInline(DraftOnlyInline):
    model = DiaryProgressLine
    extra = 3
    fields = (
        "activity", "location", "quantity_done", "mark_complete", "remarks",
        "planned_display", "done_display", "remaining_display",
    )
    readonly_fields = ("planned_display", "done_display", "remaining_display")

    @admin.display(description="Planned")
    def planned_display(self, obj):
        if not obj.pk:
            return "-"
        a = obj.activity
        return f"{a.planned_quantity:,.3f} {a.unit}"

    @admin.display(description="Done so far (approved)")
    def done_display(self, obj):
        return f"{obj.activity.completed_quantity:,.3f}" if obj.pk else "-"

    @admin.display(description="Remaining")
    def remaining_display(self, obj):
        if not obj.pk:
            return "-"
        a = obj.activity
        return f"{a.planned_quantity - a.completed_quantity:,.3f}"

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "activity":
            diary = getattr(request, "_diary_obj", None)
            if diary is not None:
                kwargs["queryset"] = Activity.objects.filter(
                    project=diary.project, actual_finish__isnull=True
                )
            else:
                kwargs["queryset"] = Activity.objects.none()
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class LabourInline(DraftOnlyInline):
    model = DiaryLabourLine
    extra = 3


class EquipmentInline(DraftOnlyInline):
    model = DiaryEquipmentLine
    extra = 2


class PhotoInline(DraftOnlyInline):
    model = DiaryPhoto
    extra = 2


@admin.register(SiteDiary)
class SiteDiaryAdmin(ApprovalAdminMixin, AuditedAdmin):
    list_display = (
        "diary_number", "project", "diary_date", "reported_by", "weather", "status",
    )
    list_filter = ("status", "weather")
    date_hierarchy = "diary_date"
    search_fields = ("diary_number", "project__project_number", "project__name")
    inlines = [ProgressInline, LabourInline, EquipmentInline, PhotoInline]
    actions = ApprovalAdminMixin.approval_actions

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "diary_number", "status", "submitted_by", "submitted_at",
            "decided_by", "decided_at", "decision_comment",
            "approval_history", "materials_summary",
        )
        if obj is None:
            return base
        fixed = base + ("project", "diary_date")
        if not obj.is_editable:
            return fixed + (
                "reported_by", "weather", "activities_summary",
                "visitors_inspections", "delays", "instructions", "remarks",
            )
        return fixed

    def get_form(self, request, obj=None, **kwargs):
        request._diary_obj = obj
        return super().get_form(request, obj, **kwargs)

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.filter(project__in=projects_for_user(request.user).values("pk"))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "project":
            kwargs["queryset"] = projects_for_user(request.user).filter(status="active")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        if not change and not obj.reported_by_id:
            obj.reported_by = request.user
        super().save_model(request, obj, form, change)

    @admin.display(description="Materials (from the stock ledger)")
    def materials_summary(self, obj):
        if not obj.pk:
            return "-"
        issued = StockMovement.objects.filter(
            project=obj.project, movement_date=obj.diary_date, movement_type="issue"
        ).select_related("material__unit")
        received = StockMovement.objects.filter(
            store__project=obj.project, movement_date=obj.diary_date,
            movement_type__in=("receipt", "transfer_in"),
        ).select_related("material__unit", "store")

        def block(title, rows):
            if not rows:
                return format_html("<p><b>{}:</b> none</p>", title)
            items = format_html_join(
                "", "<li>{} {} {}</li>",
                ((m.material.name, abs(m.quantity).normalize(), m.material.unit.code)
                 for m in rows),
            )
            return format_html("<p><b>{}:</b></p><ul>{}</ul>", title, items)

        return format_html(
            "{}{}",
            block("Issued to this project", list(issued)),
            block("Received into this project's site stores", list(received)),
        )