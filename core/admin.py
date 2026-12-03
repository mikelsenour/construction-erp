from django import forms
from django.contrib import admin, messages
from django.contrib.contenttypes.models import ContentType
from django.template.response import TemplateResponse
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from simple_history.admin import SimpleHistoryAdmin

from .models import ApprovalError, ApprovalLog, Company, DocumentSequence


class AuditedAdmin(SimpleHistoryAdmin):
    """Base admin: fills in created_by / updated_by and shows history."""

    readonly_fields = ("created_by", "created_at", "updated_by", "updated_at")

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)

    def save_formset(self, request, form, formset, change):
        instances = formset.save(commit=False)
        for obj in formset.deleted_objects:
            obj.delete()
        for obj in instances:
            if hasattr(obj, "updated_by"):
                if obj.pk is None:
                    obj.created_by = request.user
                obj.updated_by = request.user
            obj.save()
        formset.save_m2m()


class DecisionForm(forms.Form):
    comment = forms.CharField(
        label="Comment", required=False, widget=forms.Textarea(attrs={"rows": 3})
    )


class ApprovalAdminMixin:
    """Adds Submit / Approve / Reject actions to the admin of an ApprovableModel."""

    approval_actions = ["submit_for_approval", "approve_selected", "reject_selected"]

    def has_approve_permission(self, request):
        perm = self.model.approval_permission
        return bool(perm) and request.user.has_perm(perm)

    @admin.action(description="Submit selected for approval", permissions=["change"])
    def submit_for_approval(self, request, queryset):
        self._apply(request, queryset, "submit", "submitted for approval")

    @admin.action(description="Approve selected", permissions=["approve"])
    def approve_selected(self, request, queryset):
        return self._decide(request, queryset, "approve")

    @admin.action(description="Reject selected", permissions=["approve"])
    def reject_selected(self, request, queryset):
        return self._decide(request, queryset, "reject")

    def _apply(self, request, queryset, method, past, comment=""):
        done, failures = 0, []
        for obj in queryset:
            try:
                if method == "submit":
                    obj.submit(request.user)
                else:
                    getattr(obj, method)(request.user, comment)
            except ApprovalError as exc:
                failures.append(f"{obj}: {exc}")
            else:
                done += 1
        if done:
            self.message_user(request, f"{done} document(s) {past}.", messages.SUCCESS)
        for text in failures:
            self.message_user(request, text, messages.ERROR)

    def _decide(self, request, queryset, verb):
        if "confirm" in request.POST:
            form = DecisionForm(request.POST)
            if form.is_valid():
                comment = form.cleaned_data["comment"]
                if verb == "reject" and not comment.strip():
                    form.add_error("comment", "A reason is required to reject.")
                else:
                    past = "approved" if verb == "approve" else "rejected"
                    self._apply(request, queryset, verb, past, comment)
                    return None
        else:
            form = DecisionForm()

        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": f"Confirm: {verb}",
            "objects": queryset,
            "form": form,
            "verb": verb,
            "action_name": f"{verb}_selected",
            "back_url": request.path,
        }
        return TemplateResponse(request, "admin/core/decision.html", context)

    @admin.display(description="Approval history")
    def approval_history(self, obj):
        if not obj or not obj.pk:
            return "-"
        logs = ApprovalLog.objects.filter(
            content_type=ContentType.objects.get_for_model(obj), object_id=obj.pk
        ).select_related("user")
        if not logs:
            return "-"
        return format_html(
            "<table>{}</table>",
            format_html_join(
                "",
                "<tr><td style='padding-right:1.5em'>{}</td>"
                "<td style='padding-right:1.5em'>{}</td>"
                "<td style='padding-right:1.5em'>{}</td><td>{}</td></tr>",
                (
                    (
                        timezone.localtime(log.created_at).strftime("%Y-%m-%d %H:%M"),
                        log.get_action_display(),
                        log.user,
                        log.comment,
                    )
                    for log in logs
                ),
            ),
        )


@admin.register(ApprovalLog)
class ApprovalLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "content_type", "object_id", "action", "user", "comment")
    list_filter = ("action", "content_type")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Company)
class CompanyAdmin(AuditedAdmin):
    def has_add_permission(self, request):
        return not Company.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(DocumentSequence)
class DocumentSequenceAdmin(admin.ModelAdmin):
    list_display = (
        "code", "name", "prefix", "next_number",
        "include_year", "reset_yearly",
    )

    def get_readonly_fields(self, request, obj=None):
        return ("code",) if obj else ()

    def has_delete_permission(self, request, obj=None):
        return False