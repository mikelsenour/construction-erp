from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.template.response import TemplateResponse
from django.urls import path

from core.admin import AuditedAdmin
from inventory.models import Store
from projects.access import projects_for_user

from .compliance import compliance
from .dashboard import project_dashboard, stock_status
from .models import (
    DailySafetyRecord, HeadcountLine, Incident, IncidentAction, IncidentAttachment,
    IncidentError, SiteWorker, TreatmentLine, WorkerAbsence,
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
    autocomplete_fields = ("worker","incident",)

    @admin.display(description="Level")
    def worker_level(self, obj):
        return obj.worker.get_level_display()

    @admin.display(description="Still off", boolean=True)
    def still_off(self, obj):
        return obj.is_open

class IncidentActionInline(admin.TabularInline):
    model = IncidentAction
    extra = 2
    fields = ("description", "responsible", "due_date", "completed")

    def _locked(self, obj):
        return obj is not None and obj.status == "closed"

    def has_add_permission(self, request, obj=None):
        return super().has_add_permission(request, obj) and not self._locked(obj)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and not self._locked(obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and not self._locked(obj)


class IncidentAttachmentInline(IncidentActionInline):
    model = IncidentAttachment
    extra = 1
    fields = ("file", "caption")


@admin.register(Incident)
class IncidentAdmin(AuditedAdmin):
    list_display = (
        "incident_number", "project", "incident_date", "category", "injured_name",
        "worker_level", "referred", "treatment_paid_by", "company_cost_display",
        "lost_days", "status",
    )
    list_filter = ("category", "status", "referred", "treatment_paid_by")
    date_hierarchy = "incident_date"
    search_fields = (
        "incident_number", "description", "person_name",
        "worker__full_name", "project__project_number",
    )
    autocomplete_fields = ("worker",)
    inlines = [IncidentActionInline, IncidentAttachmentInline]
    actions = ["start_investigation_action", "close_action", "post_cost_action"]

    COST_FIELDS = (
        "treatment_paid_by", "insurer_name", "insurance_claim_number",
        "treatment_cost", "company_compensation", "compensation_date",
        "compensation_notes",
    )

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "incident_number", "status", "closed_by", "closed_at",
            "cost_summary",
        )
        if obj is None:
            return base
        if obj.status == "closed":
            every = tuple(
                f.name for f in Incident._meta.fields if f.editable and not f.primary_key
            )
            return base + every
        if obj.cost_entry_id:
            return base + self.COST_FIELDS
        return base

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.filter(project__in=projects_for_user(request.user).values("pk"))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "project":
            kwargs["queryset"] = projects_for_user(request.user).exclude(status="cancelled")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description="Company cost")
    def company_cost_display(self, obj):
        return f"{obj.company_cost:,.2f}"

    @admin.display(description="Cost position")
    def cost_summary(self, obj):
        if not obj.pk:
            return "-"
        posted = "Posted to the project cost report" if obj.cost_entry_id else "Not yet posted"
        return (
            f"Company cost {obj.company_cost:,.2f} (treatment paid by the company "
            f"plus compensation). {posted}. Lost days: {obj.lost_days}."
        )

    def has_close_permission(self, request):
        return request.user.has_perm("safety.close_incident")

    def has_post_cost_permission(self, request):
        return request.user.has_perm("safety.post_incident_cost")

    def _run(self, request, queryset, method, done_text):
        done = 0
        for incident in queryset:
            try:
                getattr(incident, method)(request.user)
            except IncidentError as exc:
                self.message_user(request, f"{incident}: {exc}", messages.ERROR)
            else:
                done += 1
        if done:
            self.message_user(request, f"{done} incident(s) {done_text}.", messages.SUCCESS)

    @admin.action(description="Start the investigation", permissions=["change"])
    def start_investigation_action(self, request, queryset):
        self._run(request, queryset, "start_investigation", "put under investigation")

    @admin.action(description="Close the incident (findings and actions must be complete)",
                  permissions=["close"])
    def close_action(self, request, queryset):
        self._run(request, queryset, "close", "closed")

    @admin.action(description="Post the company cost to the project cost report",
                  permissions=["post_cost"])
    def post_cost_action(self, request, queryset):
        self._run(request, queryset, "post_cost", "posted to the project")

    # ---- the dashboard and stock pages
    def get_urls(self):
        custom = [
            path("dashboard/<int:project_id>/",
                 self.admin_site.admin_view(self.dashboard_view), name="safety_dashboard"),
            path("stock/", self.admin_site.admin_view(self.stock_view), name="safety_stock"),
        ]
        return custom + super().get_urls()

    def dashboard_view(self, request, project_id):
        if not self.has_view_permission(request):
            raise PermissionDenied
        project = projects_for_user(request.user).filter(pk=project_id).first()
        if project is None:
            raise Http404
        context = project_dashboard(project)
        context.update(self.admin_site.each_context(request))
        context["opts"] = Incident._meta
        context["title"] = f"Safety dashboard: {project}"
        return TemplateResponse(request, "admin/safety/dashboard.html", context)

    def stock_view(self, request):
        if not self.has_view_permission(request):
            raise PermissionDenied
        store_id = request.GET.get("store", "")
        store = Store.objects.filter(pk=store_id).first() if store_id.isdigit() else None
        context = {
            "rows": stock_status(store),
            "stores": Store.objects.filter(is_active=True),
            "selected_store": store.pk if store else None,
        }
        context.update(self.admin_site.each_context(request))
        context["opts"] = Incident._meta
        context["title"] = "Safety and first-aid stock"
        return TemplateResponse(request, "admin/safety/stock.html", context)