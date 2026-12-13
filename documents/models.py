from django.conf import settings
from django.db import models, transaction
from django.utils import timezone

from core.models import ApprovableModel, AuditedModel
from core.numbering import next_document_number
from projects.models import Project


class Document(AuditedModel):
    CATEGORIES = [
        ("arch", "Architectural drawing"),
        ("struct", "Structural drawing"),
        ("civil", "Civil and drainage drawing"),
        ("elec", "Electrical drawing"),
        ("mech", "Mechanical drawing"),
        ("contract", "Contract document"),
        ("spec", "Specification"),
        ("report", "Report"),
        ("permit", "Permit or approval"),
        ("letter", "Correspondence"),
        ("other", "Other"),
    ]

    document_number = models.CharField(max_length=30, unique=True, editable=False)
    project = models.ForeignKey(
        Project, null=True, blank=True, on_delete=models.PROTECT, related_name="documents",
        help_text="Leave blank for a company-wide document.",
    )
    title = models.CharField(max_length=200)
    category = models.CharField(max_length=10, choices=CATEGORIES)
    reference = models.CharField(
        "Author's drawing or document number", max_length=60, blank=True
    )
    originator = models.CharField("Author or originator", max_length=150, blank=True)
    work_package = models.CharField(max_length=100, blank=True)
    confidential = models.BooleanField(
        default=False, help_text="Only people with the confidential-viewing permission can see it."
    )

    class Meta:
        ordering = ["-created_at"]
        permissions = [
            ("view_confidential_document", "Can view confidential documents"),
        ]

    @property
    def current_revision(self):
        return self.revisions.filter(status="approved").order_by("-issue_date", "-id").first()

    def save(self, *args, **kwargs):
        if not self.document_number:
            self.document_number = next_document_number("DOC")
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.document_number} - {self.title}"


class DocumentRevision(ApprovableModel):
    STATUS = [
        ("draft", "Draft"),
        ("submitted", "Submitted for approval"),
        ("approved", "Current"),
        ("rejected", "Rejected"),
        ("superseded", "Superseded"),
    ]
    approval_permission = "documents.approve_documentrevision"

    document = models.ForeignKey(Document, on_delete=models.PROTECT, related_name="revisions")
    revision_code = models.CharField(max_length=10, help_text="For example A, B or 01.")
    file = models.FileField(upload_to="documents/")
    issue_date = models.DateField(default=timezone.localdate)
    change_description = models.CharField(max_length=250, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="draft")

    class Meta:
        ordering = ["document", "-issue_date", "-id"]
        unique_together = ("document", "revision_code")
        permissions = [("approve_documentrevision", "Can approve and reject document revisions")]

    @property
    def is_editable(self):
        return self.status in ("draft", "rejected")

    def approve(self, user, comment=""):
        with transaction.atomic():
            super().approve(user, comment)
            others = DocumentRevision.objects.filter(
                document=self.document, status="approved"
            ).exclude(pk=self.pk)
            for other in others:
                other.status = "superseded"
                other.updated_by = user
                other.save()

    def __str__(self):
        return f"{self.document.document_number} Rev {self.revision_code}"


class DocumentAccessLog(models.Model):
    revision = models.ForeignKey(DocumentRevision, on_delete=models.PROTECT, related_name="access_log")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    accessed_at = models.DateTimeField(auto_now_add=True)
    action = models.CharField(max_length=20, default="download")

    class Meta:
        ordering = ["-accessed_at"]

    def __str__(self):
        return f"{self.user} {self.action} {self.revision} at {self.accessed_at:%Y-%m-%d %H:%M}"