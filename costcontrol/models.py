from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.utils import timezone

from core.models import ApprovableModel, ApprovalError, AuditedModel
from core.numbering import next_document_number
from planning.models import Activity
from projects.models import Project

CATEGORIES = [
    ("material", "Materials"),
    ("labour", "Labour"),
    ("equipment", "Equipment and plant"),
    ("subcontract", "Subcontractors"),
    ("overhead", "Site overheads"),
    ("contingency", "Contingency"),
    ("profit", "Profit margin"),
    ("other", "Other"),
]
# Costs are only entered against these (materials come from the ledger)
MANUAL_CATEGORIES = [
    c for c in CATEGORIES
    if c[0] in ("labour", "equipment", "subcontract", "overhead", "other")
]


class ProjectBudget(ApprovableModel):
    STATUS = [
        ("draft", "Draft"),
        ("submitted", "Submitted for approval"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
        ("superseded", "Superseded"),
    ]
    approval_permission = "costcontrol.approve_projectbudget"

    budget_number = models.CharField(max_length=30, unique=True, editable=False)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="budgets")
    revision = models.PositiveSmallIntegerField(default=1)
    title = models.CharField(max_length=200)
    notes = models.TextField(blank=True)
    budget_total = models.DecimalField(
        "Total budget (excl. VAT)", max_digits=15, decimal_places=2,
        default=0, validators=[MinValueValidator(0)],
        help_text="Enter the overall figure first, then spread it across the lines.",
    )
    remainder_category = models.CharField(
        "Put any unallocated balance under", max_length=12,
        choices=CATEGORIES, default="contingency",
    )
    status = models.CharField(max_length=12, choices=STATUS, default="draft")

    class Meta:
        ordering = ["project", "revision"]
        unique_together = ("project", "revision")
        permissions = [("approve_projectbudget", "Can approve and reject project budgets")]

    @property
    def is_editable(self):
        return self.status in ("draft", "rejected")

    @property
    def allocated(self):
        return sum(
            (l.amount for l in self.lines.filter(is_system=False)), Decimal("0")
        )

    @property
    def total(self):
        if self.budget_total > 0:
            return self.budget_total
        return sum((l.amount for l in self.lines.all()), Decimal("0"))

    def apply_remainder(self, user):
        """Place any unallocated balance on an automatic line."""
        self.lines.filter(is_system=True).delete()
        if self.budget_total > 0:
            remainder = self.budget_total - self.allocated
            if remainder > 0:
                BudgetLine.objects.create(
                    budget=self,
                    category=self.remainder_category,
                    description="Unallocated balance (added automatically)",
                    amount=remainder,
                    is_system=True,
                    created_by=user,
                    updated_by=user,
                )

    def clean(self):
        if self.status in ("draft", "rejected") and self.project_id:
            if self.project.status in ("completed", "cancelled"):
                raise ValidationError(
                    {"project": "Budgets cannot be prepared for a completed or cancelled project."}
                )

    def save(self, *args, **kwargs):
        if not self.budget_number:
            self.budget_number = next_document_number("BUD")
        super().save(*args, **kwargs)

    def submit(self, user):
        if not self.lines.filter(is_system=False).exists():
            raise ApprovalError("Add at least one budget line first.")
        if self.budget_total > 0 and self.allocated > self.budget_total:
            raise ApprovalError(
                f"The lines add up to {self.allocated:,.2f}, which is "
                f"{self.allocated - self.budget_total:,.2f} over the total budget of "
                f"{self.budget_total:,.2f}. Reduce the lines or raise the total."
            )
        if self.total <= 0:
            raise ApprovalError("The budget total must be above zero.")
        with transaction.atomic():
            self.apply_remainder(user)
            super().submit(user)

    def approve(self, user, comment=""):
        with transaction.atomic():
            super().approve(user, comment)
            others = ProjectBudget.objects.filter(
                project=self.project, status="approved"
            ).exclude(pk=self.pk)
            for other in others:
                other.status = "superseded"
                other.updated_by = user
                other.save()
            project = Project.objects.select_for_update().get(pk=self.project_id)
            project.approved_budget = self.total
            project.updated_by = user
            project.save(update_fields=["approved_budget", "updated_by", "updated_at"])

    @transaction.atomic
    def create_revision(self, user):
        latest = ProjectBudget.objects.filter(project=self.project).aggregate(
            m=models.Max("revision")
        )["m"]
        new = ProjectBudget.objects.create(
            project=self.project, revision=latest + 1, title=self.title,
            notes=self.notes, budget_total=self.budget_total,
            remainder_category=self.remainder_category, status="draft",
            created_by=user, updated_by=user,
        )
        for line in self.lines.filter(is_system=False):
            BudgetLine.objects.create(
                budget=new, category=line.category, description=line.description,
                activity=line.activity, amount=line.amount,
                created_by=user, updated_by=user,
            )
        return new

    def __str__(self):
        return f"{self.budget_number} - {self.project.project_number} Rev {self.revision}"


class BudgetLine(AuditedModel):
    budget = models.ForeignKey(ProjectBudget, on_delete=models.CASCADE, related_name="lines")
    category = models.CharField(max_length=12, choices=CATEGORIES)
    description = models.CharField(max_length=200)
    activity = models.ForeignKey(
        Activity, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    amount = models.DecimalField(
        "Amount (excl. VAT)", max_digits=15, decimal_places=2,
        validators=[MinValueValidator(0)],
    )
    is_system = models.BooleanField(default=False, editable=False)

    def clean(self):
        if self.activity_id and self.budget_id:
            if self.activity.project_id != self.budget.project_id:
                raise ValidationError({"activity": "This activity belongs to another project."})

    def __str__(self):
        return f"{self.get_category_display()}: {self.description}"


class CostEntry(AuditedModel):
    """An actual cost that does not come from the stock ledger. Permanent."""

    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="cost_entries")
    category = models.CharField(max_length=12, choices=MANUAL_CATEGORIES)
    entry_date = models.DateField(default=timezone.localdate)
    description = models.CharField(max_length=200)
    reference = models.CharField(
        "Invoice or receipt number", max_length=60, blank=True
    )
    amount = models.DecimalField(
        "Amount (excl. VAT)", max_digits=15, decimal_places=2,
        help_text="Use a minus sign to correct an earlier entry.",
    )
    activity = models.ForeignKey(
        Activity, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    supporting_document = models.FileField(upload_to="cost_entries/", blank=True)

    class Meta:
        ordering = ["-entry_date", "-id"]
        verbose_name_plural = "Cost entries"

    def clean(self):
        errors = {}
        if self.amount == 0:
            errors["amount"] = "The amount cannot be zero."
        if self.entry_date and self.entry_date > timezone.localdate():
            errors["entry_date"] = "The date cannot be in the future."
        if self.project_id and self.project.status == "cancelled":
            errors["project"] = "This project is cancelled."
        if self.activity_id and self.project_id:
            if self.activity.project_id != self.project_id:
                errors["activity"] = "This activity belongs to another project."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError(
                "Cost entries cannot be changed. Post a correcting entry instead."
            )
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Cost entries cannot be deleted.")

    def __str__(self):
        return f"{self.entry_date} {self.get_category_display()} {self.amount:,.2f}"