from datetime import date

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone

from core.models import AuditedModel
from core.numbering import next_document_number
from projects.models import Project
from subcontractors.models import Subcontractor

LEVELS = [
    ("foreman", "Foreman"),
    ("supervisor", "Supervisor / engineer"),
    ("tradesman", "Tradesman (skilled)"),
    ("operator", "Plant operator / driver"),
    ("helper", "Helper / labourer"),
    ("other", "Other"),
]


class SiteWorker(AuditedModel):
    EMPLOYERS = [
        ("company", "Company employee"),
        ("subcontractor", "Subcontractor worker"),
        ("casual", "Casual / daily worker"),
    ]
    STATUS = [("active", "Active"), ("inactive", "Inactive")]

    worker_number = models.CharField(max_length=30, unique=True, editable=False)
    full_name = models.CharField(max_length=150)
    level = models.CharField("Level / type of worker", max_length=12, choices=LEVELS)
    trade = models.CharField(
        max_length=60, blank=True, help_text="For example mason, carpenter, electrician."
    )
    employer_type = models.CharField(max_length=14, choices=EMPLOYERS, default="company")
    subcontractor = models.ForeignKey(
        Subcontractor, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    project = models.ForeignKey(
        Project, null=True, blank=True, on_delete=models.PROTECT,
        related_name="site_workers", verbose_name="Current site",
    )
    phone = models.CharField(max_length=30, blank=True)
    id_number = models.CharField(
        "ID / passport number", max_length=30, blank=True,
        help_text="Personal data. Only enter it if you need it.",
    )
    emergency_contact_name = models.CharField(max_length=150, blank=True)
    emergency_contact_phone = models.CharField(max_length=30, blank=True)
    induction_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="active")

    class Meta:
        ordering = ["full_name"]

    def clean(self):
        errors = {}
        if self.employer_type == "subcontractor" and not self.subcontractor_id:
            errors["subcontractor"] = "Choose the subcontractor this worker belongs to."
        if self.induction_date and self.induction_date > timezone.localdate():
            errors["induction_date"] = "The induction date cannot be in the future."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self.worker_number:
            self.worker_number = next_document_number("WRK")
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.worker_number} {self.full_name}"


class DailySafetyRecord(AuditedModel):
    project = models.ForeignKey(
        Project, on_delete=models.PROTECT, related_name="safety_records"
    )
    record_date = models.DateField(default=timezone.localdate)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.PROTECT, related_name="+",
        help_text="Leave blank to use yourself.",
    )
    toolbox_talk_held = models.BooleanField(default=False)
    talk_topic = models.CharField(max_length=200, blank=True)
    first_aid_kit_checked = models.BooleanField(default=False)
    ppe_checked = models.BooleanField("PPE checked and worn", default=False)
    hazards_observed = models.TextField(blank=True)
    actions_taken = models.TextField(blank=True)
    remarks = models.TextField(blank=True)

    class Meta:
        ordering = ["-record_date"]
        unique_together = ("project", "record_date")
        verbose_name = "Daily safety record"

    @property
    def total_headcount(self):
        return sum(line.count for line in self.headcount_lines.all())

    @property
    def people_treated(self):
        return self.treatments.count()

    def clean(self):
        errors = {}
        if self.record_date and self.record_date > timezone.localdate():
            errors["record_date"] = "The date cannot be in the future."
        if self._state.adding and self.project_id and self.project.status != "active":
            errors["project"] = "Records can only be kept for active projects."
        if self.toolbox_talk_held and not self.talk_topic.strip():
            errors["talk_topic"] = "Give the topic of the toolbox talk."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        adding = self._state.adding
        super().save(*args, **kwargs)
        if adding:
            for level, _ in LEVELS:
                HeadcountLine.objects.create(
                    record=self, level=level, count=0,
                    created_by=self.created_by, updated_by=self.updated_by,
                )

    def __str__(self):
        return f"{self.project.project_number} - {self.record_date}"


class HeadcountLine(AuditedModel):
    record = models.ForeignKey(
        DailySafetyRecord, on_delete=models.CASCADE, related_name="headcount_lines"
    )
    level = models.CharField(max_length=12, choices=LEVELS)
    count = models.PositiveSmallIntegerField(default=0)

    class Meta:
        unique_together = ("record", "level")

    def __str__(self):
        return f"{self.get_level_display()}: {self.count}"


class TreatmentLine(AuditedModel):
    record = models.ForeignKey(
        DailySafetyRecord, on_delete=models.CASCADE, related_name="treatments"
    )
    worker = models.ForeignKey(
        SiteWorker, null=True, blank=True, on_delete=models.PROTECT, related_name="treatments"
    )
    person_name = models.CharField(
        "Name (if not on the worker register)", max_length=150, blank=True
    )
    time_treated = models.TimeField(null=True, blank=True)
    complaint = models.CharField("Complaint or injury", max_length=250)
    treatment_given = models.CharField(max_length=250)
    referred_for_further_care = models.BooleanField(default=False)
    notes = models.CharField(max_length=200, blank=True)

    def clean(self):
        if not self.worker_id and not self.person_name.strip():
            raise ValidationError(
                "Choose the worker, or type the person's name if they are not registered."
            )

    def __str__(self):
        who = self.worker.full_name if self.worker_id else self.person_name
        return f"{who}: {self.complaint}"


class WorkerAbsence(AuditedModel):
    TYPES = [
        ("sick", "Sick leave"),
        ("work_injury", "Work-related injury"),
        ("compassionate", "Compassionate leave"),
        ("other", "Other"),
    ]
    PAID = [
        ("pending", "Not yet decided"),
        ("paid", "Paid by the company"),
        ("unpaid", "Unpaid"),
        ("insurance", "Paid by the insurer"),
    ]

    worker = models.ForeignKey(SiteWorker, on_delete=models.PROTECT, related_name="absences")
    absence_type = models.CharField(max_length=14, choices=TYPES, default="sick")
    start_date = models.DateField()
    end_date = models.DateField(
        null=True, blank=True, help_text="Leave blank while the worker is still off."
    )
    paid_status = models.CharField(max_length=10, choices=PAID, default="pending")
    certificate = models.FileField(upload_to="absence_certificates/", blank=True)
    notes = models.CharField(max_length=250, blank=True)

    class Meta:
        ordering = ["-start_date"]

    @property
    def is_open(self):
        return self.end_date is None

    @property
    def days_off(self):
        end = self.end_date or timezone.localdate()
        return max((end - self.start_date).days + 1, 0)

    def clean(self):
        errors = {}
        if self.start_date and self.start_date > timezone.localdate():
            errors["start_date"] = "The start date cannot be in the future."
        if self.start_date and self.end_date and self.end_date < self.start_date:
            errors["end_date"] = "The end date cannot be before the start date."
        if self.worker_id and self.start_date and not errors:
            mine_end = self.end_date or date.max
            for other in WorkerAbsence.objects.filter(worker=self.worker).exclude(pk=self.pk):
                other_end = other.end_date or date.max
                if other.start_date <= mine_end and self.start_date <= other_end:
                    errors["start_date"] = (
                        f"This overlaps another absence starting {other.start_date:%d %b %Y}."
                    )
                    break
        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return f"{self.worker.full_name}: {self.get_absence_type_display()} from {self.start_date}"