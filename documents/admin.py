import os

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.urls import path, reverse
from django.utils.html import format_html

from core.admin import ApprovalAdminMixin, AuditedAdmin
from projects.access import projects_for_user

from .models import Document, DocumentAccessLog, DocumentRevision


def _visible_documents(user):
    allowed = projects_for_user(user).values("pk")
    qs = Document.objects.filter(Q(project__isnull=True) | Q(project__in=allowed))
    if not user.has_perm("documents.view_confidential_document"):
        qs = qs.filter(confidential=False)
    return qs


@admin.register(Document)
class DocumentAdmin(AuditedAdmin):
    list_display = (
        "document_number", "title", "category", "project", "reference",
        "current_rev", "confidential",
    )
    list_filter = ("category", "confidential")
    search_fields = ("document_number", "title", "reference", "originator", "project__project_number")
    readonly_fields = AuditedAdmin.readonly_fields + ("document_number",)

    def get_queryset(self, request):
        return _visible_documents(request.user)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "project":
            kwargs["queryset"] = projects_for_user(request.user).exclude(status="cancelled")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description="Current revision")
    def current_rev(self, obj):
        rev = obj.current_revision
        return rev.revision_code if rev else "-"


@admin.register(DocumentRevision)
class DocumentRevisionAdmin(ApprovalAdminMixin, AuditedAdmin):
    list_display = ("document", "revision_code", "issue_date", "status", "download_link")
    list_filter = ("status",)
    search_fields = ("document__document_number", "document__title", "revision_code")
    actions = ApprovalAdminMixin.approval_actions

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "status", "submitted_by", "submitted_at", "decided_by", "decided_at",
            "decision_comment", "approval_history", "download_link",
        )
        if obj is None:
            return base
        fixed = base + ("document", "file")
        if not obj.is_editable:
            return fixed + ("revision_code", "issue_date", "change_description")
        return fixed

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.filter(document__in=_visible_documents(request.user))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "document":
            kwargs["queryset"] = _visible_documents(request.user)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description="File")
    def download_link(self, obj):
        if not obj or not obj.pk:
            return "-"
        return format_html(
            '<a href="{}">Download</a>', reverse("admin:documents_download", args=[obj.pk])
        )

    def get_urls(self):
        custom = [
            path("download/<int:pk>/", self.admin_site.admin_view(self.download_view),
                 name="documents_download"),
        ]
        return custom + super().get_urls()

    def download_view(self, request, pk):
        revision = get_object_or_404(self.get_queryset(request), pk=pk)
        if not self.has_view_permission(request, revision):
            raise PermissionDenied
        DocumentAccessLog.objects.create(revision=revision, user=request.user)
        return FileResponse(
            revision.file.open("rb"), as_attachment=True,
            filename=os.path.basename(revision.file.name),
        )


@admin.register(DocumentAccessLog)
class DocumentAccessLogAdmin(admin.ModelAdmin):
    list_display = ("accessed_at", "user", "revision", "action")
    list_filter = ("action",)
    date_hierarchy = "accessed_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False