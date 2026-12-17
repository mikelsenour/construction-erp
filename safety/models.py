from datetime import date
from decimal import Decimal
from costcontrol.models import CostEntry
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
    employee = models.ForeignKey(
        "hr.Employee", null=True, blank=True, on_delete=models.PROTECT, related_name="+",
        help_text="Link a company employee to their HR record.",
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
    incident = models.ForeignKey(
        "safety.Incident", null=True, blank=True,
        on_delete=models.PROTECT, related_name="absences",
        help_text="Link this absence to the incident that caused it, if any.",
    )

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

class IncidentError(Exception):
    pass


class Incident(AuditedModel):
    CATEGORIES = [
        ("near_miss", "Near miss"),
        ("first_aid", "First aid case"),
        ("minor_injury", "Minor injury"),
        ("serious_injury", "Serious injury"),
        ("fatality", "Fatality"),
        ("dangerous_occurrence", "Dangerous occurrence"),
        ("property_damage", "Property damage"),
        ("environmental", "Environmental incident"),
    ]
    SERIOUS = ("serious_injury", "fatality")
    INJURY = ("first_aid", "minor_injury", "serious_injury", "fatality")
    STATUS = [
        ("reported", "Reported"),
        ("investigating", "Under investigation"),
        ("closed", "Closed"),
    ]
    TRANSPORT = [
        ("company", "Company vehicle"),
        ("ambulance", "Ambulance"),
        ("private", "Private vehicle"),
        ("other", "Other"),
    ]
    OUTCOMES = [
        ("admitted", "Admitted"),
        ("discharged", "Treated and discharged"),
        ("deceased", "Deceased"),
        ("unknown", "Not yet known"),
    ]
    PAYERS = [
        ("pending", "Not yet decided"),
        ("company", "Company"),
        ("client", "Client"),
        ("insurer", "Insurance company"),
        ("worker", "Worker / own arrangement"),
        ("none", "No cost"),
    ]

    incident_number = models.CharField(max_length=30, unique=True, editable=False)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="incidents")
    incident_date = models.DateField(default=timezone.localdate)
    incident_time = models.TimeField(null=True, blank=True)
    location = models.CharField(max_length=150, blank=True)
    category = models.CharField(max_length=22, choices=CATEGORIES)
    description = models.TextField()
    immediate_response = models.TextField(blank=True)

    worker = models.ForeignKey(
        SiteWorker, null=True, blank=True, on_delete=models.PROTECT, related_name="incidents"
    )
    person_name = models.CharField(
        "Name (if not on the worker register)", max_length=150, blank=True
    )
    worker_level = models.CharField(
        "Level / type of worker", max_length=12, choices=LEVELS, blank=True,
        help_text="Filled in from the register when a worker is chosen.",
    )
    injury_description = models.CharField(max_length=250, blank=True)
    witnesses = models.TextField(blank=True)

    # forwarding for further care
    referred = models.BooleanField("Forwarded for further medical care", default=False)
    facility_name = models.CharField("Hospital or clinic", max_length=150, blank=True)
    referred_at = models.DateTimeField(null=True, blank=True)
    transport = models.CharField(max_length=10, choices=TRANSPORT, blank=True)
    outcome = models.CharField(max_length=10, choices=OUTCOMES, blank=True)
    outcome_date = models.DateField(null=True, blank=True)

    # reporting to the authorities
    reported_to_authority = models.BooleanField(default=False)
    authority_name = models.CharField(max_length=150, blank=True)
    authority_report_date = models.DateField(null=True, blank=True)
    authority_reference = models.CharField(max_length=100, blank=True)

    # who pays
    treatment_paid_by = models.CharField(max_length=10, choices=PAYERS, default="pending")
    insurer_name = models.CharField(max_length=150, blank=True)
    insurance_claim_number = models.CharField(max_length=100, blank=True)
    treatment_cost = models.DecimalField(
        max_digits=15, decimal_places=2, default=0, validators=[MinValueValidator(0)]
    )
    company_compensation = models.DecimalField(
        "Compensation paid or agreed by the company", max_digits=15, decimal_places=2,
        default=0, validators=[MinValueValidator(0)],
    )
    compensation_date = models.DateField(null=True, blank=True)
    compensation_notes = models.CharField(max_length=250, blank=True)

    # investigation and closing
    status = models.CharField(max_length=14, choices=STATUS, default="reported")
    investigation_findings = models.TextField(blank=True)
    root_cause = models.CharField(max_length=250, blank=True)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    closed_at = models.DateTimeField(null=True, blank=True, editable=False)
    cost_entry = models.ForeignKey(
        "costcontrol.CostEntry", null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )

    class Meta:
        ordering = ["-incident_date", "-id"]
        permissions = [
            ("close_incident", "Can close incidents"),
            ("post_incident_cost", "Can post incident costs to the project"),
        ]

    @property
    def injured_name(self):
        return self.worker.full_name if self.worker_id else self.person_name

    @property
    def company_cost(self):
        treatment = self.treatment_cost if self.treatment_paid_by == "company" else Decimal("0")
        return treatment + self.company_compensation

    @property
    def lost_days(self):
        return sum((a.days_off for a in self.absences.all()), 0) if self.pk else 0

    def clean(self):
        errors = {}
        today = timezone.localdate()
        if self.incident_date and self.incident_date > today:
            errors["incident_date"] = "The date cannot be in the future."
        if self.category in self.INJURY and not self.worker_id and not self.person_name.strip():
            errors["person_name"] = "Choose the injured worker, or type the person's name."
        if self.referred and not self.facility_name.strip():
            errors["facility_name"] = "Enter the hospital or clinic."
        if self.reported_to_authority and (
            not self.authority_name.strip() or not self.authority_report_date
        ):
            errors["authority_name"] = "Enter who it was reported to, and the date."
        if self.authority_report_date and self.authority_report_date > today:
            errors["authority_report_date"] = "The date cannot be in the future."
        if self.treatment_paid_by == "insurer" and not self.insurer_name.strip():
            errors["insurer_name"] = "Enter the insurance company."
        if self.compensation_date and self.company_compensation <= 0:
            errors["compensation_date"] = "There is no compensation amount."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self.incident_number:
            self.incident_number = next_document_number("INC")
        if self.worker_id and not self.worker_level:
            self.worker_level = self.worker.level
        super().save(*args, **kwargs)

    def start_investigation(self, user):
        if self.status != "reported":
            raise IncidentError("Only a newly reported incident can be put under investigation.")
        self.status = "investigating"
        self.updated_by = user
        self.save()

    def close(self, user):
        if self.status != "investigating":
            raise IncidentError("Start the investigation before closing.")
        problems = []
        if not self.investigation_findings.strip() or not self.root_cause.strip():
            problems.append("Record the investigation findings and the root cause.")
        if self.actions.filter(completed=False).exists():
            problems.append("Complete all corrective actions first.")
        if self.category in self.SERIOUS and not self.reported_to_authority:
            problems.append("A serious injury or fatality must be reported to the authorities.")
        if self.referred and not self.outcome:
            problems.append("Record the outcome of the referral.")
        if self.treatment_paid_by == "pending" and (self.referred or self.category in self.SERIOUS):
            problems.append("Record who pays for the treatment.")
        if problems:
            raise IncidentError(" ".join(problems))
        self.status = "closed"
        self.closed_by = user
        self.closed_at = timezone.now()
        self.updated_by = user
        self.save()

    def post_cost(self, user):
        if self.company_cost <= 0:
            raise IncidentError("There is no company cost to post.")
        if self.cost_entry_id:
            raise IncidentError("The cost has already been posted.")
        entry = CostEntry.objects.create(
            project=self.project,
            category="safety",
            entry_date=timezone.localdate(),
            description=f"Incident {self.incident_number}: treatment and compensation paid by the company",
            reference=self.incident_number,
            amount=self.company_cost,
            created_by=user,
            updated_by=user,
        )
        self.cost_entry = entry
        self.updated_by = user
        self.save()

    def __str__(self):
        return f"{self.incident_number} - {self.get_category_display()}"


class IncidentAction(AuditedModel):
    incident = models.ForeignKey(Incident, on_delete=models.CASCADE, related_name="actions")
    description = models.CharField("Corrective or preventive action", max_length=250)
    responsible = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.PROTECT, related_name="+",
    )
    due_date = models.DateField(null=True, blank=True)
    completed = models.BooleanField(default=False)

    def __str__(self):
        return self.description


class IncidentAttachment(AuditedModel):
    incident = models.ForeignKey(Incident, on_delete=models.CASCADE, related_name="attachments")
    file = models.FileField(upload_to="incidents/")
    caption = models.CharField(max_length=150, blank=True)

    def __str__(self):
        return self.caption or f"Attachment {self.pk}"