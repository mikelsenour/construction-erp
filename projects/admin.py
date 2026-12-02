from django.contrib import admin

from core.admin import AuditedAdmin

from .models import Project, ProjectMember
from .access import projects_for_user


class ProjectMemberInline(admin.TabularInline):
    model = ProjectMember
    extra = 1
    autocomplete_fields = ("user",)


@admin.register(Project)
class ProjectAdmin(AuditedAdmin):
    list_display = (
        "project_number", "name", "client", "project_type",
        "project_manager", "status", "planned_start", "planned_completion",
    )
    def get_queryset(self, request):
        qs = super().get_queryset(request)
        allowed = projects_for_user(request.user).values("pk")
        return qs.filter(pk__in=allowed)
    list_filter = ("status", "project_type")
    search_fields = ("project_number", "name", "client__name", "contract_reference")
    autocomplete_fields = ("client", "project_manager")
    readonly_fields = AuditedAdmin.readonly_fields + ("project_number",)
    inlines = [ProjectMemberInline]