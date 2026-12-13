from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from core.models import AuditedModel
from core.numbering import next_document_number
from planning.models import Activity
from projects.models import Project


class QualityError(Exception):
    pass


class InspectionRequest(AuditedModel):
    TYPES = [
        ("excavation", "Excavation / foundation"),
        ("concrete", "Concrete pour"),
        ("reinforcement", "Reinforcement"),
        ("formwork", "Formwork"),
        ("blockwork", "Blockwork / masonry"),
        ("roofing", "Roofing"),
        ("finishes", "Plastering / finishes"),
        ("electrical", "Electrical"),
        ("plumbing", "Plumbing / drainage"),
        ("other", "Other"),
    ]
    STATUS = [("pending", "Pending"), ("approved", "Approved"), ("rejected", "Rejected")]

    request_number = models.CharField(max_length=30, unique=True, editable=False)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="inspections")
    activity = models.ForeignKey(
        Activity, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    inspection_type = models.CharField(max_length=14, choices=TYPES)
    location = models.CharField(max_length=150)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    request_date = models.DateField(default=timezone.localdate)
    planned_date = models.DateField()
    hold_point = models.BooleanField(
        default=False, help_text="Work on the activity cannot be signed off until this is approved."
    )
    inspector = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.PROTECT, related_name="+",
    )
    findings = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="pending")
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    decided_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-request_date", "-id"]
        permissions = [("decide_inspection", "Can approve or reject inspections")]

    def clean(self):
        errors = {}
        if self.activity_id and self.project_id:
            if self.activity.project_id != self.project_id:
                errors["activity"] = "This activity belongs to another project."
        if self.hold_point and not self.activity_id:
            errors["activity"] = "A hold point must be linked to an activity."
        if self.planned_date and self.request_date and self.planned_date < self.request_date:
            errors["planned_date"] = "The planned date cannot be before the request date."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self.request_number:
            self.request_number = next_document_number("IRQ")
        super().save(*args, **kwargs)

    def _decide(self, user, status):
        if self.status != "pending":
            raise QualityError("This inspection has already been decided.")
        if self.requested_by_id == user.id:
            raise QualityError("You cannot decide an inspection you requested.")
        self.status = status
        self.decided_by = user
        self.decided_at = timezone.now()
        self.updated_by = user
        self.save()

    def approve(self, user):
        self._decide(user, "approved")

    def reject(self, user):
        if not self.findings.strip():
            raise QualityError("Record the findings before rejecting.")
        self._decide(user, "rejected")

    def __str__(self):
        return f"{self.request_number} - {self.get_inspection_type_display()}"


class InspectionAttachment(AuditedModel):
    inspection = models.ForeignKey(
        InspectionRequest, on_delete=models.CASCADE, related_name="attachments"
    )
    file = models.FileField(upload_to="inspections/")
    caption = models.CharField(max_length=150, blank=True)

    def __str__(self):
        return self.caption or f"Attachment {self.pk}"


class MaterialTest(AuditedModel):
    TYPES = [
        ("cube", "Concrete cube strength"),
        ("slump", "Concrete slump"),
        ("compaction", "Soil compaction / density"),
        ("aggregate", "Aggregate test"),
        ("reinforcement", "Reinforcement test"),
        ("other", "Other"),
    ]

    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="material_tests")
    test_type = models.CharField(max_length=14, choices=TYPES)
    element = models.CharField("Element or location tested", max_length=150)
    sample_date = models.DateField(default=timezone.localdate)
    due_date = models.DateField(null=True, blank=True, help_text="When the result is expected.")
    laboratory = models.CharField(max_length=150, blank=True)
    lab_reference = models.CharField(max_length=60, blank=True)
    unit = models.CharField(max_length=20, blank=True, help_text="For example N/mm2 or mm.")
    min_value = models.DecimalField(
        "Specified minimum", max_digits=12, decimal_places=3, null=True, blank=True
    )
    max_value = models.DecimalField(
        "Specified maximum", max_digits=12, decimal_places=3, null=True, blank=True
    )
    result_value = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    report = models.FileField(upload_to="test_reports/", blank=True)
    notes = models.CharField(max_length=250, blank=True)

    class Meta:
        ordering = ["-sample_date", "-id"]

    @property
    def outcome(self):
        if self.result_value is None:
            if self.due_date and self.due_date < timezone.localdate():
                return "Overdue (result missing)"
            return "Awaiting result"
        if self.min_value is not None and self.result_value < self.min_value:
            return "Failed"
        if self.max_value is not None and self.result_value > self.max_value:
            return "Failed"
        return "Passed"

    def clean(self):
        errors = {}
        if self.min_value is None and self.max_value is None:
            errors["min_value"] = "Enter the specified minimum and/or maximum."
        elif (
            self.min_value is not None and self.max_value is not None
            and self.min_value > self.max_value
        ):
            errors["max_value"] = "The maximum cannot be below the minimum."
        if self.sample_date and self.sample_date > timezone.localdate():
            errors["sample_date"] = "The sample date cannot be in the future."
        if self.due_date and self.sample_date and self.due_date < self.sample_date:
            errors["due_date"] = "The due date cannot be before the sample date."
        if errors:
            raise ValidationError(errors)

    def raise_ncr(self, user):
        if self.outcome != "Failed":
            raise QualityError("Only a failed test can raise a non-conformance report.")
        if self.ncrs.exists():
            raise QualityError("A report already exists for this test.")
        return NonConformance.objects.create(
            project=self.project, test=self, defect_type="material", severity="major",
            location=self.element,
            description=(
                f"Failed {self.get_test_type_display()}: result {self.result_value} {self.unit}; "
                f"specified minimum {self.min_value}, maximum {self.max_value}."
            ),
            raised_by=user, created_by=user, updated_by=user,
        )

    def __str__(self):
        return f"{self.get_test_type_display()} - {self.element}"


class NonConformance(AuditedModel):
    SEVERITY = [("minor", "Minor"), ("major", "Major"), ("critical", "Critical")]
    DEFECTS = [
        ("concrete", "Concrete defect (honeycombing, cracks)"),
        ("dimensions", "Wrong dimensions or levels"),
        ("finishing", "Finishing defect"),
        ("material", "Wrong or substandard material"),
        ("workmanship", "Poor workmanship"),
        ("services", "Electrical or plumbing defect"),
        ("other", "Other"),
    ]
    STATUS = [
        ("open", "Open"),
        ("corrected", "Corrected, awaiting reinspection"),
        ("closed", "Closed"),
    ]

    ncr_number = models.CharField(max_length=30, unique=True, editable=False)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="ncrs")
    activity = models.ForeignKey(
        Activity, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    location = models.CharField(max_length=150, blank=True)
    defect_type = models.CharField(max_length=12, choices=DEFECTS)
    severity = models.CharField(max_length=8, choices=SEVERITY, default="minor")
    description = models.TextField()
    inspection = models.ForeignKey(
        InspectionRequest, null=True, blank=True, on_delete=models.PROTECT, related_name="ncrs"
    )
    test = models.ForeignKey(
        MaterialTest, null=True, blank=True, on_delete=models.PROTECT, related_name="ncrs"
    )
    raised_date = models.DateField(default=timezone.localdate)
    raised_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    corrective_action = models.TextField(blank=True)
    responsible = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.PROTECT, related_name="+",
    )
    due_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="open")
    corrected_on = models.DateField(null=True, blank=True, editable=False)
    reinspection_notes = models.TextField(blank=True)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    closed_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-raised_date", "-id"]
        verbose_name = "Non-conformance report"
        permissions = [("close_ncr", "Can verify and close non-conformance reports")]

    @property
    def recurrence_count(self):
        return NonConformance.objects.filter(
            project=self.project, defect_type=self.defect_type
        ).exclude(pk=self.pk).count()

    @property
    def is_overdue(self):
        return (
            self.status != "closed" and self.due_date is not None
            and self.due_date < timezone.localdate()
        )

    def clean(self):
        if self.activity_id and self.project_id and self.activity.project_id != self.project_id:
            raise ValidationError({"activity": "This activity belongs to another project."})

    def save(self, *args, **kwargs):
        if not self.ncr_number:
            self.ncr_number = next_document_number("NCR")
        super().save(*args, **kwargs)

    def mark_corrected(self, user):
        if self.status != "open":
            raise QualityError("Only an open report can be marked as corrected.")
        if not self.corrective_action.strip():
            raise QualityError("Describe the corrective action first.")
        self.status = "corrected"
        self.corrected_on = timezone.localdate()
        self.updated_by = user
        self.save()

    def close(self, user):
        if self.status != "corrected":
            raise QualityError("The work must be marked as corrected before closing.")
        if not self.reinspection_notes.strip():
            raise QualityError("Record the reinspection result in the notes first.")
        self.status = "closed"
        self.closed_by = user
        self.closed_at = timezone.now()
        self.updated_by = user
        self.save()

    def __str__(self):
        return f"{self.ncr_number} - {self.get_defect_type_display()}"


class NCRAttachment(AuditedModel):
    ncr = models.ForeignKey(NonConformance, on_delete=models.CASCADE, related_name="attachments")
    file = models.FileField(upload_to="ncr/")
    caption = models.CharField(max_length=150, blank=True)

    def __str__(self):
        return self.caption or f"Attachment {self.pk}"