import calendar
from datetime import date
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone

from core.models import ApprovableModel, ApprovalError, AuditedModel
from equipment.models import EquipmentAllocation
from inventory.models import StockBalance
from planning.models import Activity
from projects.models import Project
from quality.models import NonConformance
from workflow.models import Task


class HandoverError(Exception):
    pass


def add_months(day, months):
    index = day.month - 1 + months
    year, month = day.year + index // 12, index % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


DEFAULT_CHECKLIST = [
    ("drawings", "As-built architectural drawings"),
    ("drawings", "As-built structural drawings"),
    ("drawings", "As-built civil and drainage drawings"),
    ("drawings", "As-built electrical drawings"),
    ("drawings", "As-built mechanical drawings"),
    ("manuals", "Operation and maintenance manuals"),
    ("warranties", "Equipment and material warranties"),
    ("certificates", "Certificate of completion or occupation (as applicable)"),
    ("certificates", "Statutory approvals and permits"),
    ("testing", "Test and commissioning results (electrical, plumbing, fire)"),
    ("keys", "Keys and access devices handed over"),
    ("training", "Client training completed"),
    ("other", "Handover meeting held"),
]
FILE_CATEGORIES = ("drawings", "manuals", "warranties", "certificates", "testing")


class ProjectHandover(ApprovableModel):
    STATUS = [
        ("draft", "Draft"),
        ("submitted", "Practical completion submitted"),
        ("approved", "Practical completion certified"),
        ("rejected", "Rejected"),
    ]
    approval_permission = "handover.approve_projecthandover"

    project = models.OneToOneField(Project, on_delete=models.PROTECT, related_name="handover")
    practical_completion_date = models.DateField()
    handover_date = models.DateField("Date handed over to the client", null=True, blank=True)
    notes = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="draft")
    closing_notes = models.TextField(blank=True)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    closed_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-practical_completion_date"]
        permissions = [
            ("approve_projecthandover", "Can certify practical completion"),
            ("close_project", "Can close projects"),
        ]

    @property
    def is_editable(self):
        return self.status in ("draft", "rejected")

    @property
    def is_closed(self):
        return self.closed_at is not None

    @property
    def defects_liability_end(self):
        contract = getattr(self.project, "client_contract", None)
        months = contract.defects_liability_months if contract else 0
        return add_months(self.practical_completion_date, months)

    def clean(self):
        errors = {}
        if self._state.adding and self.project_id and self.project.status != "active":
            errors["project"] = "Handover can only be recorded for an active project."
        if self.practical_completion_date and self.practical_completion_date > timezone.localdate():
            errors["practical_completion_date"] = "The date cannot be in the future."
        if (
            self.handover_date and self.practical_completion_date
            and self.handover_date < self.practical_completion_date
        ):
            errors["handover_date"] = "Handover cannot be before practical completion."
        if errors:
            raise ValidationError(errors)

    # ---- helpers
    def generate_checklist(self, user):
        if self.checklist.exists():
            raise HandoverError("The checklist already exists.")
        for category, description in DEFAULT_CHECKLIST:
            HandoverChecklistItem.objects.create(
                handover=self, category=category, description=description,
                created_by=user, updated_by=user,
            )

    def import_open_items(self, user):
        added = 0
        for ncr in NonConformance.objects.filter(project=self.project).exclude(status="closed"):
            if not self.defects.filter(ncr=ncr).exists():
                HandoverDefect.objects.create(
                    handover=self, kind="defect",
                    description=f"{ncr.ncr_number}: {ncr.description[:200]}",
                    location=ncr.location, responsible=ncr.responsible, due_date=ncr.due_date,
                    ncr=ncr, created_by=user, updated_by=user,
                )
                added += 1
        for activity in Activity.objects.filter(
            project=self.project, actual_finish__isnull=True, is_milestone=False
        ):
            if not self.defects.filter(activity=activity).exists():
                HandoverDefect.objects.create(
                    handover=self, kind="outstanding",
                    description=f"{activity.code} {activity.name} is not complete",
                    responsible=activity.responsible, activity=activity,
                    created_by=user, updated_by=user,
                )
                added += 1
        return added

    def submit(self, user):
        problems = []
        critical = NonConformance.objects.filter(project=self.project, severity="critical").exclude(
            status="closed"
        ).count()
        if critical:
            problems.append(f"{critical} critical non-conformance report(s) are still open.")
        if not self.defects.exists() and not self.notes.strip():
            problems.append(
                "Import the open items into the defects list, or write in the notes that there are none."
            )
        if problems:
            raise ApprovalError(" ".join(problems))
        super().submit(user)

    # ---- closing
    def closure_problems(self):
        problems = []
        project = self.project
        today = timezone.localdate()
        if self.is_closed:
            return ["The project is already closed."]
        if self.status != "approved":
            problems.append("Practical completion has not been certified.")
        open_defects = self.defects.exclude(status__in=("verified", "waived")).count()
        if open_defects:
            problems.append(f"{open_defects} defect or outstanding item(s) are not verified or waived.")
        missing = self.checklist.filter(required=True, provided=False).count()
        if missing:
            problems.append(f"{missing} required handover document(s) have not been provided.")
        final = getattr(self, "final_account", None)
        if final is None or final.status != "approved":
            problems.append("The final account has not been approved.")
        if EquipmentAllocation.objects.filter(project=project, end_date__isnull=True).exists():
            problems.append("Equipment is still allocated to the project. Return it first.")
        if StockBalance.objects.filter(store__project=project, quantity__gt=0).exists():
            problems.append("A site store of this project still holds stock. Transfer or return it first.")
        open_tasks = Task.objects.filter(project=project, status__in=("open", "in_progress")).count()
        if open_tasks:
            problems.append(f"{open_tasks} task(s) on this project are still open.")
        notes = self.closing_notes.strip()
        if self.defects_liability_end > today and not notes:
            problems.append(
                f"The defects liability period runs to {self.defects_liability_end:%d %b %Y}. "
                f"Explain in the closing notes why the project is closing early."
            )
        contract = getattr(project, "client_contract", None)
        if contract and contract.retention_held > 0 and not notes:
            problems.append(
                f"The client still holds retention of {contract.retention_held:,.2f}. "
                f"Release it, or explain in the closing notes."
            )
        return problems

    def close(self, user):
        with transaction.atomic():
            problems = self.closure_problems()
            if problems:
                raise HandoverError(" ".join(problems))
            project = Project.objects.select_for_update().get(pk=self.project_id)
            project.status = "completed"
            project.updated_by = user
            project.save(update_fields=["status", "updated_at", "updated_by"])
            contract = getattr(project, "client_contract", None)
            if contract and contract.status == "approved":
                contract.status = "completed"
                contract.updated_by = user
                contract.save(update_fields=["status", "updated_at", "updated_by"])
            self.closed_by = user
            self.closed_at = timezone.now()
            self.updated_by = user
            self.save()

    def __str__(self):
        return f"Handover of {self.project.project_number}"


class HandoverDefect(AuditedModel):
    KINDS = [("defect", "Defect"), ("outstanding", "Outstanding work")]
    STATUS = [
        ("open", "Open"),
        ("rectified", "Rectified, awaiting verification"),
        ("verified", "Verified"),
        ("waived", "Waived / accepted as is"),
    ]

    handover = models.ForeignKey(ProjectHandover, on_delete=models.CASCADE, related_name="defects")
    kind = models.CharField(max_length=12, choices=KINDS, default="defect")
    description = models.CharField(max_length=250)
    location = models.CharField(max_length=150, blank=True)
    responsible = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    responsible_party = models.CharField(
        max_length=150, blank=True, help_text="For example a subcontractor's name."
    )
    due_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="open", editable=False)
    rectified_on = models.DateField(null=True, blank=True, editable=False)
    rectified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    verified_at = models.DateTimeField(null=True, blank=True, editable=False)
    waiver_reason = models.CharField(max_length=250, blank=True)
    ncr = models.ForeignKey(
        NonConformance, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    activity = models.ForeignKey(
        Activity, null=True, blank=True, editable=False, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["status", "due_date", "id"]
        permissions = [
            ("verify_defect", "Can verify rectified defects"),
            ("waive_defect", "Can waive defects"),
        ]

    def mark_rectified(self, user):
        if self.status != "open":
            raise HandoverError("Only an open item can be marked as rectified.")
        self.status = "rectified"
        self.rectified_on = timezone.localdate()
        self.rectified_by = user
        self.updated_by = user
        self.save()

    def verify(self, user):
        if self.status != "rectified":
            raise HandoverError("Only a rectified item can be verified.")
        if self.rectified_by_id == user.pk:
            raise HandoverError("The person who rectified the item cannot verify it.")
        self.status = "verified"
        self.verified_by = user
        self.verified_at = timezone.now()
        self.updated_by = user
        self.save()

    def waive(self, user):
        if self.status in ("verified", "waived"):
            raise HandoverError("This item is already closed.")
        if not self.waiver_reason.strip():
            raise HandoverError("Enter the reason in 'waiver reason' and save first.")
        self.status = "waived"
        self.verified_by = user
        self.verified_at = timezone.now()
        self.updated_by = user
        self.save()

    def __str__(self):
        return self.description[:60]


class HandoverChecklistItem(AuditedModel):
    CATEGORIES = [
        ("drawings", "As-built drawings"), ("manuals", "Manuals"), ("warranties", "Warranties"),
        ("certificates", "Certificates and approvals"), ("testing", "Test and commissioning"),
        ("keys", "Keys and access"), ("training", "Client training"), ("other", "Other"),
    ]

    handover = models.ForeignKey(ProjectHandover, on_delete=models.CASCADE, related_name="checklist")
    category = models.CharField(max_length=12, choices=CATEGORIES)
    description = models.CharField(max_length=250)
    required = models.BooleanField(default=True)
    provided = models.BooleanField(default=False)
    provided_on = models.DateField(null=True, blank=True, editable=False)
    file = models.FileField(upload_to="handover/", blank=True)
    document = models.ForeignKey(
        "documents.Document", null=True, blank=True, on_delete=models.PROTECT, related_name="+",
        help_text="Or link the document register entry.",
    )
    notes = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["category", "id"]

    def clean(self):
        if self.provided and self.category in FILE_CATEGORIES and not (self.file or self.document_id):
            raise ValidationError("Attach the file or link the document register entry.")

    def save(self, *args, **kwargs):
        if self.provided and not self.provided_on:
            self.provided_on = timezone.localdate()
        if not self.provided:
            self.provided_on = None
        super().save(*args, **kwargs)

    def __str__(self):
        return self.description


class HandoverMeeting(AuditedModel):
    TYPES = [
        ("training", "Client training"),
        ("handover", "Handover meeting"),
        ("other", "Other"),
    ]

    handover = models.ForeignKey(ProjectHandover, on_delete=models.CASCADE, related_name="meetings")
    meeting_type = models.CharField(max_length=10, choices=TYPES)
    meeting_date = models.DateField(default=timezone.localdate)
    attendees = models.TextField()
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["-meeting_date"]

    def __str__(self):
        return f"{self.get_meeting_type_display()} {self.meeting_date}"


class FinalAccount(ApprovableModel):
    STATUS = [
        ("draft", "Draft"),
        ("submitted", "Submitted for approval"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
    ]
    approval_permission = "handover.approve_finalaccount"

    handover = models.OneToOneField(
        ProjectHandover, on_delete=models.PROTECT, related_name="final_account"
    )
    notes = models.TextField(blank=True, help_text="Explain any balance still outstanding.")
    status = models.CharField(max_length=10, choices=STATUS, default="draft")
    figures = models.JSONField(default=dict, editable=False)

    class Meta:
        permissions = [("approve_finalaccount", "Can approve final accounts")]

    @property
    def is_editable(self):
        return self.status in ("draft", "rejected")

    def compute(self):
        from contracts.models import ClientInvoice, _load
        from costcontrol.reports import cost_report
        from subcontractors.models import Subcontract

        project = self.handover.project
        contract = getattr(project, "client_contract", None)
        if contract is None:
            raise HandoverError("This project has no client contract.")
        last = contract.applications.filter(status="certified").order_by("-sequence").first()
        certified = _load(last.certified_figures, "gross_to_date") if last else Decimal("0")
        invoices = list(ClientInvoice.objects.filter(contract=contract))
        cost = cost_report(project)["totals"]["actual"]
        subs = []
        for s in Subcontract.objects.filter(project=project).select_related("subcontractor"):
            subs.append({
                "name": s.subcontractor.name, "number": s.subcontract_number,
                "status": s.get_status_display(), "revised": str(s.revised_amount),
                "certified": str(s.certified_total), "paid": str(s.paid_total),
                "retention": str(s.retention_held), "outstanding": str(s.outstanding_balance),
            })
        values = {
            "original_sum": contract.contract_sum,
            "variations": contract.variations_total,
            "revised_sum": contract.revised_sum,
            "certified_value": certified,
            "unvalued": contract.revised_sum - certified,
            "client_retention": contract.retention_held,
            "invoiced": sum((i.amount for i in invoices), Decimal("0")),
            "credits": sum((i.credits_total for i in invoices), Decimal("0")),
            "received": sum((i.receipts_total for i in invoices), Decimal("0")),
            "client_balance": sum((i.balance for i in invoices), Decimal("0")),
            "total_cost": cost,
            "result": certified - cost,
        }
        data = {k: str(v) for k, v in values.items()}
        data["subcontracts"] = subs
        return data

    def refresh(self, user):
        if not self.is_editable:
            raise HandoverError("A submitted or approved final account cannot be refreshed.")
        self.figures = self.compute()
        self.updated_by = user
        self.save()

    def problems(self):
        from contracts.models import ClientApplication
        from subcontractors.models import Subcontract, SubcontractVariation

        project = self.handover.project
        contract = getattr(project, "client_contract", None)
        problems = []
        if contract is None:
            return ["This project has no client contract."]
        if contract.applications.filter(status__in=ClientApplication.OPEN).exists():
            problems.append("A client payment application is still open.")
        if contract.variations.filter(status="submitted").exists():
            problems.append("A client variation is still waiting for approval.")
        for s in Subcontract.objects.filter(project=project):
            if s.status == "approved":
                problems.append(f"Subcontract {s.subcontract_number} is still active. Complete or terminate it.")
            if s.open_applications().exists():
                problems.append(f"Subcontract {s.subcontract_number} has an open payment application.")
        if SubcontractVariation.objects.filter(subcontract__project=project, status="submitted").exists():
            problems.append("A subcontract variation is still waiting for approval.")
        data = self.compute()
        if Decimal(data["client_balance"]) != 0 and not self.notes.strip():
            problems.append("The client balance is not zero. Explain it in the notes.")
        return problems

    def submit(self, user):
        problems = self.problems()
        if problems:
            raise ApprovalError(" ".join(problems))
        self.figures = self.compute()
        super().submit(user)

    def approve(self, user, comment=""):
        with transaction.atomic():
            problems = self.problems()
            if problems:
                raise ApprovalError(" ".join(problems))
            self.figures = self.compute()
            super().approve(user, comment)

    def __str__(self):
        return f"Final account: {self.handover.project.project_number}"