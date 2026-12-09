from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.db.models import Max, Min, Sum
from django.utils import timezone

from core.models import AuditedModel
from projects.models import Project


class ProjectPhase(AuditedModel):
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="phases")
    code = models.CharField(max_length=10)
    name = models.CharField(max_length=100)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["project", "sort_order", "code"]
        unique_together = ("project", "code")

    @property
    def planned_cost(self):
        total = self.activities.aggregate(t=Sum("planned_cost"))["t"]
        return total or Decimal("0")

    @property
    def start_date(self):
        return self.activities.aggregate(d=Min("planned_start"))["d"]

    @property
    def finish_date(self):
        return self.activities.aggregate(d=Max("planned_finish"))["d"]

    def __str__(self):
        return f"{self.project.project_number} {self.code} {self.name}"


class Activity(AuditedModel):
    project = models.ForeignKey(
        Project, on_delete=models.PROTECT, related_name="activities", editable=False
    )
    phase = models.ForeignKey(
        ProjectPhase, on_delete=models.PROTECT, related_name="activities"
    )
    sequence = models.PositiveIntegerField(default=0, editable=False)
    code = models.CharField(max_length=20, editable=False)
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    responsible = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.PROTECT, related_name="+",
    )
    unit = models.CharField(max_length=20, blank=True)
    planned_quantity = models.DecimalField(
        max_digits=14, decimal_places=3, default=0, validators=[MinValueValidator(0)]
    )
    planned_cost = models.DecimalField(
        "Planned cost (budget)", max_digits=15, decimal_places=2,
        default=0, validators=[MinValueValidator(0)],
    )
    boq_item = models.ForeignKey(
        "boq.BOQItem", null=True, blank=True,
        on_delete=models.PROTECT, related_name="+",
    )
    planned_start = models.DateField()
    planned_finish = models.DateField()
    is_milestone = models.BooleanField(default=False)
    predecessors = models.ManyToManyField(
        "self", symmetrical=False, blank=True, related_name="successors"
    )
    baseline_start = models.DateField(null=True, blank=True, editable=False)
    baseline_finish = models.DateField(null=True, blank=True, editable=False)
    actual_start = models.DateField(null=True, blank=True, editable=False)
    actual_finish = models.DateField(null=True, blank=True, editable=False)
    completed_quantity = models.DecimalField(
        max_digits=14, decimal_places=3, default=0, editable=False
    )

    class Meta:
        ordering = ["project", "phase__sort_order", "sequence"]
        unique_together = ("project", "code")
        verbose_name_plural = "Activities"
        permissions = [("set_baseline", "Can set the schedule baseline")]

    def clean(self):
        errors = {}
        if self.planned_start and self.planned_finish:
            if self.planned_finish < self.planned_start:
                errors["planned_finish"] = "The finish date cannot be before the start date."
            elif self.is_milestone and self.planned_finish != self.planned_start:
                errors["planned_finish"] = (
                    "A milestone has the same start and finish date."
                )
        if self.boq_item_id and self.phase_id:
            if self.boq_item.section.boq.project_id != self.phase.project_id:
                errors["boq_item"] = "This BOQ item belongs to another project."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.project_id = self.phase.project_id
        if self._state.adding and not self.sequence:
            with transaction.atomic():
                ProjectPhase.objects.select_for_update().get(pk=self.phase_id)
                last = Activity.objects.filter(phase=self.phase).aggregate(
                    m=Max("sequence")
                )["m"] or 0
                self.sequence = last + 1
                self.code = f"{self.phase.code}.{self.sequence:02d}"
                super().save(*args, **kwargs)
            return
        super().save(*args, **kwargs)

    @property
    def duration_days(self):
        return (self.planned_finish - self.planned_start).days + 1

    @property
    def percent_complete(self):
        if self.actual_finish:
            return Decimal("100")
        if self.planned_quantity > 0:
            pct = self.completed_quantity / self.planned_quantity * 100
            return min(pct, Decimal("100")).quantize(Decimal("0.1"))
        return Decimal("0")

    @property
    def progress_status(self):
        today = timezone.localdate()
        if self.actual_finish:
            return "Completed"
        if self.actual_start or self.completed_quantity > 0:
            return "Delayed" if self.planned_finish < today else "In progress"
        return "Delayed (not started)" if self.planned_start < today else "Not started"

    def __str__(self):
        return f"{self.project.project_number} {self.code} {self.name}"