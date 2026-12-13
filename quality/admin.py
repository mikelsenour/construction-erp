from django.contrib import admin, messages

from core.admin import AuditedAdmin
from planning.models import Activity
from projects.access import projects_for_user

from .models import (
    InspectionAttachment, InspectionRequest, MaterialTest, NCRAttachment,
    NonConformance, QualityError,
)


def _run(admin_obj, request, queryset, method, done_text, with_user=True):
    done = 0
    for obj in queryset:
        try:
            getattr(obj, method)(request.user)
        except QualityError as exc:
            admin_obj.message_user(request, f"{obj}: {exc}", messages.ERROR)
        else:
            done += 1
    if done:
        admin_obj.message_user(request, f"{done} record(s) {done_text}.", messages.SUCCESS)


class InspectionAttachmentInline(admin.TabularInline):
    model = InspectionAttachment
    extra = 1


@admin.register(InspectionRequest)
class InspectionRequestAdmin(AuditedAdmin):
    list_display = (
        "request_number", "project", "inspection_type", "location",
        "planned_date", "hold_point", "inspector", "status",
    )
    list_filter = ("status", "inspection_type", "hold_point")
    date_hierarchy = "planned_date"
    search_fields = ("request_number", "location", "project__project_number")
    inlines = [InspectionAttachmentInline]
    actions = ["approve_action", "reject_action"]

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "request_number", "status", "decided_by", "decided_at",
        )
        if obj is None:
            return base + ("findings",)
        if obj.status != "pending":
            return base + (
                "project", "activity", "inspection_type", "location",
                "request_date", "planned_date", "hold_point", "inspector", "findings",
            )
        return base + ("project",)

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.filter(project__in=projects_for_user(request.user).values("pk"))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        allowed = projects_for_user(request.user)
        if db_field.name == "project":
            kwargs["queryset"] = allowed.filter(status="active")
        elif db_field.name == "activity":
            kwargs["queryset"] = Activity.objects.filter(project__in=allowed.values("pk"))
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        if not change:
            obj.requested_by = request.user
        super().save_model(request, obj, form, change)

    def has_decide_permission(self, request):
        return request.user.has_perm("quality.decide_inspection")

    @admin.action(description="Approve the inspection (findings saved first)",
                  permissions=["decide"])
    def approve_action(self, request, queryset):
        _run(self, request, queryset, "approve", "approved")

    @admin.action(description="Reject the inspection (findings required)",
                  permissions=["decide"])
    def reject_action(self, request, queryset):
        _run(self, request, queryset, "reject", "rejected")


@admin.register(MaterialTest)
class MaterialTestAdmin(AuditedAdmin):
    list_display = (
        "project", "test_type", "element", "sample_date", "due_date",
        "lab_reference", "result_value", "spec_display", "outcome",
    )
    list_filter = ("test_type",)
    date_hierarchy = "sample_date"
    search_fields = ("element", "lab_reference", "project__project_number")
    actions = ["raise_ncr_action"]

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.filter(project__in=projects_for_user(request.user).values("pk"))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "project":
            kwargs["queryset"] = projects_for_user(request.user).filter(status="active")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description="Specified")
    def spec_display(self, obj):
        low = "" if obj.min_value is None else f"min {obj.min_value:g}"
        high = "" if obj.max_value is None else f"max {obj.max_value:g}"
        return f"{low} {high} {obj.unit}".strip()

    def has_raise_ncr_permission(self, request):
        return request.user.has_perm("quality.add_nonconformance")

    @admin.action(description="Raise a non-conformance report from the failed test",
                  permissions=["raise_ncr"])
    def raise_ncr_action(self, request, queryset):
        for test in queryset:
            try:
                ncr = test.raise_ncr(request.user)
            except QualityError as exc:
                self.message_user(request, f"{test}: {exc}", messages.ERROR)
            else:
                self.message_user(request, f"Raised {ncr}.", messages.SUCCESS)


class NCRAttachmentInline(admin.TabularInline):
    model = NCRAttachment
    extra = 1


@admin.register(NonConformance)
class NonConformanceAdmin(AuditedAdmin):
    list_display = (
        "ncr_number", "project", "defect_type", "severity", "location",
        "responsible", "due_date", "overdue_flag", "recurrence_count", "status",
    )
    list_filter = ("status", "severity", "defect_type")
    date_hierarchy = "raised_date"
    search_fields = ("ncr_number", "description", "location", "project__project_number")
    inlines = [NCRAttachmentInline]
    actions = ["corrected_action", "close_action"]

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "ncr_number", "status", "raised_by", "corrected_on", "closed_by", "closed_at",
        )
        if obj is None:
            return base + ("reinspection_notes",)
        if obj.status == "closed":
            return base + (
                "project", "activity", "location", "defect_type", "severity", "description",
                "inspection", "test", "raised_date", "corrective_action", "responsible",
                "due_date", "reinspection_notes",
            )
        if obj.status == "corrected":
            return base + (
                "project", "activity", "location", "defect_type", "severity", "description",
                "inspection", "test", "raised_date", "corrective_action", "responsible",
                "due_date",
            )
        return base + ("project", "reinspection_notes")

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.filter(project__in=projects_for_user(request.user).values("pk"))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        allowed = projects_for_user(request.user)
        if db_field.name == "project":
            kwargs["queryset"] = allowed.exclude(status="cancelled")
        elif db_field.name == "activity":
            kwargs["queryset"] = Activity.objects.filter(project__in=allowed.values("pk"))
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        if not change:
            obj.raised_by = request.user
        super().save_model(request, obj, form, change)

    @admin.display(description="Overdue", boolean=True)
    def overdue_flag(self, obj):
        return obj.is_overdue

    @admin.display(description="Earlier same-type defects")
    def recurrence_count(self, obj):
        return obj.recurrence_count

    def has_close_permission(self, request):
        return request.user.has_perm("quality.close_ncr")

    @admin.action(description="Mark as corrected (corrective action saved first)",
                  permissions=["change"])
    def corrected_action(self, request, queryset):
        _run(self, request, queryset, "mark_corrected", "marked as corrected")

    @admin.action(description="Verify and close (reinspection notes saved first)",
                  permissions=["close"])
    def close_action(self, request, queryset):
        _run(self, request, queryset, "close", "closed")