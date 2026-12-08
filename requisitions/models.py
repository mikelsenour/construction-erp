from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone

from catalogue.models import Material
from core.models import ApprovableModel, AuditedModel
from core.numbering import next_document_number
from projects.models import Project


class Requisition(ApprovableModel):
    URGENCY = [
        ("normal", "Normal"),
        ("urgent", "Urgent"),
        ("emergency", "Emergency"),
    ]
    STATUS = [
        ("draft", "Draft"),
        ("submitted", "Submitted for approval"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
        ("partially_fulfilled", "Partially fulfilled"),
        ("fulfilled", "Fulfilled"),
        ("cancelled", "Cancelled"),
    ]
    approval_permission = "requisitions.approve_requisition"

    requisition_number = models.CharField(max_length=30, unique=True, editable=False)
    project = models.ForeignKey(
        Project, on_delete=models.PROTECT, related_name="requisitions"
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.PROTECT, related_name="requisitions_made",
        help_text="Leave blank to use yourself.",
    )
    required_date = models.DateField()
    urgency = models.CharField(max_length=10, choices=URGENCY, default="normal")
    purpose = models.TextField("Purpose / work to be done", blank=True)
    justification = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=STATUS, default="draft")

    class Meta:
        ordering = ["-created_at"]
        permissions = [
            ("approve_requisition", "Can approve and reject requisitions"),
        ]

    @property
    def is_editable(self):
        return self.status in ("draft", "rejected")

    def clean(self):
        errors = {}
        if self.status in ("draft", "rejected"):
            if self.project_id and self.project.status not in ("awarded", "active"):
                errors["project"] = (
                    "Materials can only be requested for awarded or active projects."
                )
            if (
                not self.pk
                and self.required_date
                and self.required_date < timezone.localdate()
            ):
                errors["required_date"] = "The required date cannot be in the past."
            if self.urgency != "normal" and not self.justification.strip():
                errors["justification"] = (
                    "Please give a justification for an urgent or emergency request."
                )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self.requisition_number:
            self.requisition_number = next_document_number("REQ")
        super().save(*args, **kwargs)

    def refresh_fulfilment_status(self, user):
        """Set fulfilled / partially fulfilled from the line quantities."""
        if self.status not in ("approved", "partially_fulfilled"):
            return
        lines = list(self.lines.all())
        if not lines:
            return
        if all(line.fulfilled_quantity >= line.quantity for line in lines):
            new_status = "fulfilled"
        elif any(line.fulfilled_quantity > 0 for line in lines):
            new_status = "partially_fulfilled"
        else:
            return
        if new_status != self.status:
            self.status = new_status
            self.updated_by = user
            self.save()

    def __str__(self):
        return f"{self.requisition_number} - {self.project.project_number}"


class RequisitionLine(AuditedModel):
    requisition = models.ForeignKey(
        Requisition, on_delete=models.CASCADE, related_name="lines"
    )
    material = models.ForeignKey(Material, on_delete=models.PROTECT, related_name="+")
    quantity = models.DecimalField(
        max_digits=14, decimal_places=3,
        validators=[MinValueValidator(Decimal("0.001"))],
    )
    fulfilled_quantity = models.DecimalField(
        max_digits=14, decimal_places=3, default=0, editable=False
    )
    ordered_quantity = models.DecimalField(
        max_digits=14, decimal_places=3, default=0, editable=False
    )
    remarks = models.CharField(max_length=200, blank=True)

    class Meta:
        unique_together = ("requisition", "material")

    def clean(self):
        if self.material_id and not self.material.is_active:
            raise ValidationError({"material": "This material is no longer active."})

    @property
    def remaining_quantity(self):
        return self.quantity - self.fulfilled_quantity
    @property
    def to_order_quantity(self):
        return self.quantity - self.ordered_quantity

    def __str__(self):
        return (
            f"{self.requisition.requisition_number} | {self.material.name} "
            f"| remaining {self.remaining_quantity:,.3f}"
        )