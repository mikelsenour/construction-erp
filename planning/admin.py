from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.template.response import TemplateResponse
from django.urls import path

from .gantt import build_gantt
from django import forms
from django.contrib import admin, messages

from core.admin import AuditedAdmin
from projects.access import projects_for_user

from .models import Activity, ProjectPhase


def _ancestor_ids(activity):
    """Every activity that this one depends on, directly or indirectly."""
    seen, stack = set(), [activity]
    while stack:
        current = stack.pop()
        for pred in current.predecessors.all():
            if pred.pk not in seen:
                seen.add(pred.pk)
                stack.append(pred)
    return seen


class ActivityForm(forms.ModelForm):
    class Meta:
        model = Activity
        fields = "__all__"

    def clean(self):
        data = super().clean()
        phase = data.get("phase")
        start = data.get("planned_start")
        finish = data.get("planned_finish")
        preds = data.get("predecessors")
        if not (phase and start and finish):
            return data

        if self.instance.pk and phase.project_id != self.instance.project_id:
            self.add_error("phase", "An activity cannot be moved to another project.")

        for pred in preds or []:
            if pred.project_id != phase.project_id:
                self.add_error("predecessors", f"{pred.code} belongs to another project.")
            elif self.instance.pk and pred.pk == self.instance.pk:
                self.add_error("predecessors", "An activity cannot follow itself.")
            elif self.instance.pk and self.instance.pk in _ancestor_ids(pred):
                self.add_error(
                    "predecessors",
                    f"{pred.code} already depends on this activity (circular chain).",
                )
            elif start <= pred.planned_finish:
                self.add_error(
                    "planned_start",
                    f"Must start after predecessor {pred.code} finishes "
                    f"({pred.planned_finish:%d %b %Y}).",
                )

        if self.instance.pk:
            for succ in self.instance.successors.all():
                if succ.planned_start <= finish:
                    self.add_error(
                        "planned_finish",
                        f"Activity {succ.code} starts on {succ.planned_start:%d %b %Y}. "
                        f"Move it first.",
                    )
        return data


@admin.register(ProjectPhase)
class ProjectPhaseAdmin(AuditedAdmin):
    list_display = (
        "project", "code", "name", "start_display", "finish_display", "cost_display",
    )
    search_fields = ("project__project_number", "project__name", "name")

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.filter(project__in=projects_for_user(request.user).values("pk"))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "project":
            kwargs["queryset"] = projects_for_user(request.user)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description="Starts")
    def start_display(self, obj):
        return obj.start_date or "-"

    @admin.display(description="Finishes")
    def finish_display(self, obj):
        return obj.finish_date or "-"

    @admin.display(description="Planned cost")
    def cost_display(self, obj):
        return f"{obj.planned_cost:,.2f}"


@admin.register(Activity)
class ActivityAdmin(AuditedAdmin):
    form = ActivityForm
    list_display = (
        "code", "name", "project", "phase", "responsible", "planned_start",
        "planned_finish", "duration_days", "completed_quantity",
        "remaining_display", "percent_display", "progress_status",
        "baseline_flag",
    )
    list_filter = ("is_milestone",)
    search_fields = ("code", "name", "project__project_number", "project__name")
    filter_horizontal = ("predecessors",)
    actions = ["set_baseline"]

    @admin.display(description="Remaining")
    def remaining_display(self, obj):
        return f"{obj.planned_quantity - obj.completed_quantity:,.3f}"

    def get_readonly_fields(self, request, obj=None):
        return AuditedAdmin.readonly_fields + (
            "code", "baseline_start", "baseline_finish", "actual_start",
            "actual_finish", "completed_quantity", "percent_display",
            "progress_status",
        )

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.filter(project__in=projects_for_user(request.user).values("pk"))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "phase":
            allowed = projects_for_user(request.user).values("pk")
            kwargs["queryset"] = ProjectPhase.objects.filter(project__in=allowed)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        if db_field.name == "predecessors":
            allowed = projects_for_user(request.user).values("pk")
            kwargs["queryset"] = Activity.objects.filter(project__in=allowed)
        return super().formfield_for_manytomany(db_field, request, **kwargs)

    @admin.display(description="Complete %")
    def percent_display(self, obj):
        return f"{obj.percent_complete}%" if obj.pk else "-"

    @admin.display(description="Status")
    def progress_status(self, obj):
        return obj.progress_status if obj.pk else "-"

    @admin.display(description="Baseline set", boolean=True)
    def baseline_flag(self, obj):
        return obj.baseline_start is not None

    def has_set_baseline_permission(self, request):
        return request.user.has_perm("planning.set_baseline")

    @admin.action(description="Freeze the current dates as the baseline",
                  permissions=["set_baseline"])
    def set_baseline(self, request, queryset):
        done = skipped = 0
        for activity in queryset:
            if activity.baseline_start:
                skipped += 1
                continue
            activity.baseline_start = activity.planned_start
            activity.baseline_finish = activity.planned_finish
            activity.updated_by = request.user
            activity.save()
            done += 1
        if done:
            self.message_user(request, f"Baseline set on {done} activity(ies).", messages.SUCCESS)
        if skipped:
            self.message_user(
                request,
                f"{skipped} already had a baseline, which is never overwritten.",
                messages.WARNING,
            )
    def get_urls(self):
        custom = [
            path(
                "gantt/<int:project_id>/",
                self.admin_site.admin_view(self.gantt_view),
                name="planning_gantt",
            ),
        ]
        return custom + super().get_urls()

    def gantt_view(self, request, project_id):
        if not request.user.has_perm("planning.view_activity"):
            raise PermissionDenied
        project = projects_for_user(request.user).filter(pk=project_id).first()
        if project is None:
            raise Http404

        def number(name):
            value = request.GET.get(name, "")
            return int(value) if value.isdigit() else None

        context = build_gantt(project, number("phase"), number("responsible"))
        context.update(self.admin_site.each_context(request))
        context["opts"] = Activity._meta
        context["title"] = f"Gantt chart: {project}"
        return TemplateResponse(request, "admin/planning/gantt.html", context)