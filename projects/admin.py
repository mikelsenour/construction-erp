from django.contrib import admin

from core.admin import AuditedAdmin

from .models import Project, ProjectMember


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
    list_filter = ("status", "project_type")
    search_fields = ("project_number", "name", "client__name", "contract_reference")
    autocomplete_fields = ("client", "project_manager")
    readonly_fields = AuditedAdmin.readonly_fields + ("project_number",)
    inlines = [ProjectMemberInline]