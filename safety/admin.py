from django.core.exceptions import PermissionDenied
from django.contrib import admin
from django.template.response import TemplateResponse
from django.urls import path

from core.admin import AuditedAdmin
from projects.access import projects_for_user

from .compliance import compliance
from .models import (
    DailySafetyRecord, HeadcountLine, SiteWorker, TreatmentLine, WorkerAbsence,
)


@admin.register(SiteWorker)
class SiteWorkerAdmin(AuditedAdmin):
    list_display = (
        "worker_number", "full_name", "level", "trade", "employer_type",
        "project", "induction_date", "status",
    )
    list_filter = ("level", "employer_type", "status")
    search_fields = ("worker_number", "full_name", "trade", "phone")
    readonly_fields = AuditedAdmin.readonly_fields + ("worker_number",)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "project":
            kwargs["queryset"] = projects_for_user(request.user).filter(status="active")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class HeadcountInline(admin.TabularInline):
    model = HeadcountLine
    extra = 0
    fields = ("level", "count")
    readonly_fields = ("level",)

    def has_add_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class TreatmentInline(admin.TabularInline):
    model = TreatmentLine
    extra = 2
    fields = (
        "worker", "person_name", "time_treated", "complaint",
        "treatment_given", "referred_for_further_care", "notes",
    )
    autocomplete_fields = ("worker",)


@admin.register(DailySafetyRecord)
class DailySafetyRecordAdmin(AuditedAdmin):
    list_display = (
        "record_date", "project", "total_headcount", "people_treated",
        "toolbox_talk_held", "first_aid_kit_checked", "ppe_checked", "recorded_by",
    )
    list_filter = ("toolbox_talk_held",)
    date_hierarchy = "record_date"
    search_fields = ("project__project_number", "project__name", "hazards_observed")
    inlines = [HeadcountInline, TreatmentInline]

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields
        if obj:
            return base + ("project", "record_date")
        return base

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.filter(project__in=projects_for_user(request.user).values("pk"))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "project":
            kwargs["queryset"] = projects_for_user(request.user).filter(status="active")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        if not change and not obj.recorded_by_id:
            obj.recorded_by = request.user
        super().save_model(request, obj, form, change)

    def get_urls(self):
        custom = [
            path(
                "compliance/",
                self.admin_site.admin_view(self.compliance_view),
                name="safety_compliance",
            ),
        ]
        return custom + super().get_urls()

    def compliance_view(self, request):
        if not self.has_view_permission(request):
            raise PermissionDenied
        projects = projects_for_user(request.user).filter(status="active")
        context = compliance(projects)
        context.update(self.admin_site.each_context(request))
        context["opts"] = DailySafetyRecord._meta
        context["title"] = "Daily safety records: missing days"
        return TemplateResponse(request, "admin/safety/compliance.html", context)


@admin.register(WorkerAbsence)
class WorkerAbsenceAdmin(AuditedAdmin):
    list_display = (
        "worker", "worker_level", "absence_type", "start_date", "end_date",
        "days_off", "still_off", "paid_status",
    )
    list_filter = ("absence_type", "paid_status")
    date_hierarchy = "start_date"
    search_fields = ("worker__full_name", "worker__worker_number")
    autocomplete_fields = ("worker",)

    @admin.display(description="Level")
    def worker_level(self, obj):
        return obj.worker.get_level_display()

    @admin.display(description="Still off", boolean=True)
    def still_off(self, obj):
        return obj.is_open