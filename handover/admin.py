from django.contrib import admin, messages
from django.utils.html import format_html, format_html_join

from core.admin import ApprovalAdminMixin, AuditedAdmin
from projects.access import projects_for_user

from .models import (
    FinalAccount, HandoverChecklistItem, HandoverDefect, HandoverError,
    HandoverMeeting, ProjectHandover,
)


class OpenOnlyMixin:
    """Inline rows are editable until the project is closed."""

    def _locked(self, obj):
        return obj is not None and obj.is_closed

    def has_add_permission(self, request, obj=None):
        return super().has_add_permission(request, obj) and not self._locked(obj)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and not self._locked(obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and not self._locked(obj)


class DefectInline(OpenOnlyMixin, admin.TabularInline):
    model = HandoverDefect
    extra = 2
    fields = (
        "kind", "description", "location", "responsible", "responsible_party",
        "due_date", "status", "waiver_reason",
    )
    readonly_fields = ("status",)


class ChecklistInline(OpenOnlyMixin, admin.TabularInline):
    model = HandoverChecklistItem
    extra = 0
    fields = ("category", "description", "required", "provided", "file", "document", "notes")
    autocomplete_fields = ("document",)


class MeetingInline(OpenOnlyMixin, admin.TabularInline):
    model = HandoverMeeting
    extra = 1


@admin.register(ProjectHandover)
class ProjectHandoverAdmin(ApprovalAdminMixin, AuditedAdmin):
    list_display = ("project", "practical_completion_date", "status", "closed_at")
    list_filter = ("status",)
    search_fields = ("project__project_number", "project__name")
    inlines = [DefectInline, ChecklistInline, MeetingInline]
    actions = ApprovalAdminMixin.approval_actions + [
        "checklist_action", "import_action", "close_action",
    ]

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "status", "closed_by", "closed_at", "submitted_by", "submitted_at",
            "decided_by", "decided_at", "decision_comment", "approval_history", "summary",
        )
        if obj is None:
            return base
        if obj.is_closed:
            return base + tuple(
                f.name for f in ProjectHandover._meta.fields if f.editable and not f.primary_key
            )
        if obj.status == "approved":
            return base + ("project", "practical_completion_date")
        if obj.status == "submitted":
            return base + ("project", "practical_completion_date", "handover_date", "notes")
        return base + ("project",)

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.filter(project__in=projects_for_user(request.user).values("pk"))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "project":
            kwargs["queryset"] = projects_for_user(request.user).filter(
                status="active", handover__isnull=True
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description="Handover summary")
    def summary(self, obj):
        if not obj.pk:
            return "-"
        defects = obj.defects.all()
        rows = [
            ("Defects liability ends", f"{obj.defects_liability_end:%d %b %Y}"),
            ("Defect / outstanding items", f"{defects.count()}"),
            ("  open", f"{defects.filter(status='open').count()}"),
            ("  rectified, awaiting verification", f"{defects.filter(status='rectified').count()}"),
            ("  verified or waived", f"{defects.filter(status__in=('verified', 'waived')).count()}"),
            ("Required handover documents provided",
             f"{obj.checklist.filter(required=True, provided=True).count()} of {obj.checklist.filter(required=True).count()}"),
        ]
        final = getattr(obj, "final_account", None)
        rows.append(("Final account", final.get_status_display() if final else "Not started"))
        blockers = obj.closure_problems()
        table = format_html(
            "<table>{}</table>",
            format_html_join(
                "", "<tr><td style='padding-right:2em'>{}</td><td>{}</td></tr>", rows
            ),
        )
        if not blockers:
            return table
        return format_html(
            "{}<p><b>Before the project can be closed:</b></p><ul>{}</ul>",
            table, format_html_join("", "<li>{}</li>", ((b,) for b in blockers)),
        )

    def has_close_permission(self, request):
        return request.user.has_perm("handover.close_project")

    def _run(self, request, queryset, method, text):
        for obj in queryset:
            try:
                result = getattr(obj, method)(request.user)
            except HandoverError as exc:
                self.message_user(request, f"{obj}: {exc}", messages.ERROR)
            else:
                extra = f" ({result} item(s))" if isinstance(result, int) else ""
                self.message_user(request, f"{obj}: {text}{extra}.", messages.SUCCESS)

    @admin.action(description="Create the handover document checklist", permissions=["change"])
    def checklist_action(self, request, queryset):
        self._run(request, queryset, "generate_checklist", "checklist created")

    @admin.action(description="Import open NCRs and unfinished activities into the defects list",
                  permissions=["change"])
    def import_action(self, request, queryset):
        self._run(request, queryset, "import_open_items", "open items imported")

    @admin.action(description="Close the project (all checks must pass)", permissions=["close"])
    def close_action(self, request, queryset):
        self._run(request, queryset, "close", "project closed")


@admin.register(HandoverDefect)
class HandoverDefectAdmin(AuditedAdmin):
    list_display = (
        "description", "handover", "kind", "responsible", "responsible_party",
        "due_date", "status",
    )
    list_filter = ("status", "kind")
    search_fields = ("description", "handover__project__project_number")
    actions = ["rectify_action", "verify_action", "waive_action"]

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "status", "rectified_on", "rectified_by", "verified_by", "verified_at",
        )
        return base + (("handover",) if obj else ())

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.filter(handover__project__in=projects_for_user(request.user).values("pk"))

    def has_verify_permission(self, request):
        return request.user.has_perm("handover.verify_defect")

    def has_waive_permission(self, request):
        return request.user.has_perm("handover.waive_defect")

    def _run(self, request, queryset, method, text):
        for defect in queryset:
            try:
                getattr(defect, method)(request.user)
            except HandoverError as exc:
                self.message_user(request, f"{defect}: {exc}", messages.ERROR)
            else:
                self.message_user(request, f"{defect} {text}.", messages.SUCCESS)

    @admin.action(description="Mark as rectified", permissions=["change"])
    def rectify_action(self, request, queryset):
        self._run(request, queryset, "mark_rectified", "marked as rectified")

    @admin.action(description="Verify the rectification", permissions=["verify"])
    def verify_action(self, request, queryset):
        self._run(request, queryset, "verify", "verified")

    @admin.action(description="Waive (enter the waiver reason and save first)", permissions=["waive"])
    def waive_action(self, request, queryset):
        self._run(request, queryset, "waive", "waived")


@admin.register(FinalAccount)
class FinalAccountAdmin(ApprovalAdminMixin, AuditedAdmin):
    list_display = ("handover", "status")
    list_filter = ("status",)
    actions = ApprovalAdminMixin.approval_actions + ["refresh_action"]

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "status", "submitted_by", "submitted_at", "decided_by", "decided_at",
            "decision_comment", "approval_history", "figures_table", "blockers",
        )
        if obj is None:
            return base
        fixed = base + ("handover",)
        return fixed if obj.is_editable else fixed + ("notes",)

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        allowed = projects_for_user(request.user).values("pk")
        return qs.filter(handover__project__in=allowed)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "handover":
            allowed = projects_for_user(request.user).values("pk")
            kwargs["queryset"] = ProjectHandover.objects.filter(
                project__in=allowed, final_account__isnull=True, closed_at__isnull=True
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description="Figures")
    def figures_table(self, obj):
        if not obj.pk or not obj.figures:
            return "Choose 'Refresh the figures' to calculate them."
        f = obj.figures
        labels = [
            ("original_sum", "Original contract sum"), ("variations", "Approved variations"),
            ("revised_sum", "Revised contract sum"), ("certified_value", "Final certified value"),
            ("unvalued", "Contract value not certified"), ("client_retention", "Retention held by the client"),
            ("invoiced", "Invoiced to the client"), ("credits", "Credit notes"),
            ("received", "Received from the client"), ("client_balance", "Client balance due"),
            ("total_cost", "Total project cost"), ("result", "RESULT (certified value less cost)"),
        ]
        top = format_html(
            "<table>{}</table>",
            format_html_join(
                "",
                "<tr><td style='padding-right:2em'>{}</td><td style='text-align:right'>{}</td></tr>",
                ((label, f"{float(f[key]):,.2f}") for key, label in labels),
            ),
        )
        subs = format_html_join(
            "",
            "<tr><td>{}</td><td>{}</td><td style='text-align:right;padding-left:1em'>{}</td>"
            "<td style='text-align:right;padding-left:1em'>{}</td>"
            "<td style='text-align:right;padding-left:1em'>{}</td>"
            "<td style='text-align:right;padding-left:1em'>{}</td></tr>",
            (
                (s["number"], s["name"], f"{float(s['revised']):,.2f}", f"{float(s['certified']):,.2f}",
                 f"{float(s['paid']):,.2f}", f"{float(s['retention']):,.2f}")
                for s in f.get("subcontracts", [])
            ),
        )
        return format_html(
            "{}<p><b>Subcontractors</b> (revised amount, certified incl. VAT, paid, retention held)</p>"
            "<table>{}</table>", top, subs,
        )

    @admin.display(description="Before it can be submitted")
    def blockers(self, obj):
        if not obj.pk:
            return "-"
        try:
            problems = obj.problems()
        except HandoverError as exc:
            problems = [str(exc)]
        if not problems:
            return "Nothing is blocking submission."
        return format_html("<ul>{}</ul>", format_html_join("", "<li>{}</li>", ((p,) for p in problems)))

    @admin.action(description="Refresh the figures from the records", permissions=["change"])
    def refresh_action(self, request, queryset):
        for account in queryset:
            try:
                account.refresh(request.user)
            except HandoverError as exc:
                self.message_user(request, f"{account}: {exc}", messages.ERROR)
            else:
                self.message_user(request, f"{account}: figures refreshed.", messages.SUCCESS)