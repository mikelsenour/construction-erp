from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.template.response import TemplateResponse
from django.urls import path
from django.utils.html import format_html, format_html_join

from core.admin import ApprovalAdminMixin, AuditedAdmin
from projects.access import projects_for_user

from .models import CATEGORIES, BudgetLine, CostEntry, ProjectBudget
from .reports import cost_report


class BudgetLineInline(admin.TabularInline):
    model = BudgetLine
    extra = 4
    fields = ("category", "description", "activity", "amount")
    autocomplete_fields = ("activity",)

    def _locked(self, obj):
        return obj is not None and not obj.is_editable

    def has_add_permission(self, request, obj=None):
        return super().has_add_permission(request, obj) and not self._locked(obj)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and not self._locked(obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and not self._locked(obj)


@admin.register(ProjectBudget)
class ProjectBudgetAdmin(ApprovalAdminMixin, AuditedAdmin):
    list_display = ("budget_number", "project", "revision", "title", "status", "total_display")
    list_filter = ("status",)
    search_fields = ("budget_number", "title", "project__project_number", "project__name")
    inlines = [BudgetLineInline]
    actions = ApprovalAdminMixin.approval_actions + ["create_revision"]

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "budget_number", "status", "submitted_by", "submitted_at",
            "decided_by", "decided_at", "decision_comment",
            "approval_history", "totals_summary",
        )
        if obj and not obj.is_editable:
            return base + ("project", "revision", "title", "notes")
        return base

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.filter(project__in=projects_for_user(request.user).values("pk"))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "project":
            kwargs["queryset"] = projects_for_user(request.user).exclude(
                status__in=["completed", "cancelled"]
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description="Total")
    def total_display(self, obj):
        return f"{obj.total:,.2f}"

    @admin.display(description="Totals by category")
    def totals_summary(self, obj):
        if not obj.pk:
            return "-"
        sums = {key: 0 for key, _ in CATEGORIES}
        for line in obj.lines.all():
            sums[line.category] += line.amount
        rows = [(label, f"{sums[key]:,.2f}") for key, label in CATEGORIES]
        rows.append(("TOTAL", f"{obj.total:,.2f}"))
        return format_html(
            "<table>{}</table>",
            format_html_join(
                "",
                "<tr><td style='padding-right:2em'>{}</td>"
                "<td style='text-align:right'>{}</td></tr>",
                rows,
            ),
        )

    @admin.action(description="Create a new revision from the selected budget",
                  permissions=["add"])
    def create_revision(self, request, queryset):
        if queryset.count() != 1:
            self.message_user(request, "Please select exactly one budget.", messages.ERROR)
            return
        new = queryset.first().create_revision(request.user)
        self.message_user(request, f"Created {new} as a draft copy.", messages.SUCCESS)

    # ---- the cost report page
    def get_urls(self):
        custom = [
            path(
                "report/<int:project_id>/",
                self.admin_site.admin_view(self.report_view),
                name="costcontrol_report",
            ),
        ]
        return custom + super().get_urls()

    def report_view(self, request, project_id):
        if not request.user.has_perm("costcontrol.view_projectbudget"):
            raise PermissionDenied
        project = projects_for_user(request.user).filter(pk=project_id).first()
        if project is None:
            raise Http404
        context = cost_report(project)
        context.update(self.admin_site.each_context(request))
        context["opts"] = ProjectBudget._meta
        context["title"] = f"Cost report: {project}"
        return TemplateResponse(request, "admin/costcontrol/report.html", context)


@admin.register(CostEntry)
class CostEntryAdmin(AuditedAdmin):
    list_display = ("entry_date", "project", "category", "description", "reference", "amount")
    list_filter = ("category",)
    date_hierarchy = "entry_date"
    search_fields = ("description", "reference", "project__project_number", "project__name")

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.filter(project__in=projects_for_user(request.user).values("pk"))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "project":
            kwargs["queryset"] = projects_for_user(request.user).exclude(status="cancelled")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def has_change_permission(self, request, obj=None):
        # permanent once saved: the add form only
        return obj is None and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False