from django.contrib import admin, messages
from django.urls import reverse
from django.utils.html import format_html

from core.admin import AuditedAdmin

from .access import projects_for_user
from .models import Project, ProjectMember


class ProjectMemberInline(admin.TabularInline):
    model = ProjectMember
    extra = 1
    autocomplete_fields = ("user",)


@admin.register(Project)
class ProjectAdmin(AuditedAdmin):
    list_display = (
        "project_number",
        "name",
        "client",
        "project_type",
        "project_manager",
        "status",
        "planned_start",
        "planned_completion",
        "gantt_link",
        "cost_link",
        "safety_link",
        "dashboard_link",
    )
    list_filter = ("status", "project_type")
    search_fields = ("project_number", "name", "client__name", "contract_reference")
    autocomplete_fields = ("client", "project_manager")
    readonly_fields = AuditedAdmin.readonly_fields + (
        "project_number",
        "approved_budget",
        "contract_sum",
    )
    inlines = [ProjectMemberInline]
    actions = ["add_standard_phases"]

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        allowed = projects_for_user(request.user).values("pk")
        return qs.filter(pk__in=allowed)

    def has_add_phases_permission(self, request):
        return request.user.has_perm("planning.add_projectphase")

    @admin.action(
        description="Add the standard phases to selected projects",
        permissions=["add_phases"],
    )
    def add_standard_phases(self, request, queryset):
        from planning.models import ProjectPhase

        standard = [
            ("1", "Substructure"),
            ("2", "Superstructure"),
            ("3", "Roofing"),
            ("4", "Finishes"),
            ("5", "External works"),
        ]
        for project in queryset:
            if project.phases.exists():
                self.message_user(
                    request, f"{project} already has phases.", messages.WARNING
                )
                continue
            for order, (code, name) in enumerate(standard, start=1):
                ProjectPhase.objects.create(
                    project=project,
                    code=code,
                    name=name,
                    sort_order=order * 10,
                    created_by=request.user,
                    updated_by=request.user,
                )
            self.message_user(request, f"Added phases to {project}.", messages.SUCCESS)

    @admin.display(description="Plan")
    def gantt_link(self, obj):
        return format_html(
            '<a href="{}">Gantt chart</a>', reverse("admin:planning_gantt", args=[obj.pk])
        )

    @admin.display(description="Costs")
    def cost_link(self, obj):
        return format_html(
            '<a href="{}">Cost report</a>',
            reverse("admin:costcontrol_report", args=[obj.pk]),
        )

    @admin.display(description="Safety")
    def safety_link(self, obj):
        return format_html(
            '<a href="{}">Safety dashboard</a>',
            reverse("admin:safety_dashboard", args=[obj.pk]),
        )

    @admin.display(description="Dashboard")
    def dashboard_link(self, obj):
        return format_html(
            '<a href="{}">Dashboard</a>',
            reverse("project_dashboard", args=[obj.pk]),
        )