from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from catalogue.models import Material
from core.models import ApprovableModel, ApprovalError, AuditedModel
from core.numbering import next_document_number
from projects.models import Project


class Store(AuditedModel):
    TYPES = [("central", "Central store"), ("site", "Site store")]

    code = models.CharField(max_length=10, unique=True)
    name = models.CharField(max_length=100)
    store_type = models.CharField(max_length=10, choices=TYPES, default="central")
    project = models.ForeignKey(
        Project, null=True, blank=True, on_delete=models.PROTECT, related_name="stores"
    )
    location = models.CharField(max_length=200, blank=True)
    storekeeper = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.PROTECT, related_name="stores_kept",
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]

    def clean(self):
        if self.store_type == "site" and not self.project_id:
            raise ValidationError({"project": "A site store must be linked to a project."})

    def __str__(self):
        return f"{self.code} - {self.name}"


class StockBalance(models.Model):
    """Current quantity and average cost. Changed only by inventory.services."""

    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="balances")
    material = models.ForeignKey(Material, on_delete=models.PROTECT, related_name="balances")
    quantity = models.DecimalField(max_digits=16, decimal_places=3, default=0)
    average_cost = models.DecimalField(max_digits=14, decimal_places=4, default=0)

    class Meta:
        unique_together = ("store", "material")
        ordering = ["store", "material"]

    @property
    def value(self):
        return (self.quantity * self.average_cost).quantize(Decimal("0.01"))

    def __str__(self):
        return f"{self.material.name} in {self.store.code}: {self.quantity}"


class StockMovement(models.Model):
    """The stock ledger. Rows are never changed or deleted."""

    TYPES = [
        ("opening", "Opening stock"),
        ("receipt", "Receipt"),
        ("return", "Return to store"),
        ("transfer_in", "Transfer in"),
        ("transfer_out", "Transfer out"),
        ("issue", "Issue"),
        ("adjustment_in", "Adjustment (increase)"),
        ("adjustment_out", "Adjustment (decrease)"),
    ]

    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="movements")
    material = models.ForeignKey(Material, on_delete=models.PROTECT, related_name="movements")
    movement_type = models.CharField(max_length=20, choices=TYPES)
    quantity = models.DecimalField(
        max_digits=16, decimal_places=3, help_text="Positive adds stock, negative removes it."
    )
    unit_cost = models.DecimalField(max_digits=14, decimal_places=4)
    movement_date = models.DateField(default=timezone.localdate)
    project = models.ForeignKey(
        Project, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    document_type = models.CharField(max_length=30, blank=True)
    document_number = models.CharField(max_length=40, blank=True)
    remarks = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError(
                "Stock movements cannot be changed. Post a correcting adjustment instead."
            )
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Stock movements cannot be deleted.")

    @property
    def value(self):
        return (self.quantity * self.unit_cost).quantize(Decimal("0.01"))

    def __str__(self):
        return f"{self.get_movement_type_display()} {self.quantity} x {self.material.name}"


class StockAdjustment(ApprovableModel):
    REASONS = [
        ("opening_stock", "Opening stock"),
        ("damaged", "Damaged"),
        ("lost", "Lost or stolen"),
        ("expired", "Expired"),
        ("count_correction", "Stock count correction"),
        ("other", "Other"),
    ]
    STATUS = [
        ("draft", "Draft"),
        ("submitted", "Submitted for approval"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
    ]
    approval_permission = "inventory.approve_stockadjustment"

    adjustment_number = models.CharField(max_length=30, unique=True, editable=False)
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="adjustments")
    adjustment_date = models.DateField(default=timezone.localdate)
    reason = models.CharField(max_length=20, choices=REASONS)
    remarks = models.TextField("Explanation", blank=True)
    supporting_document = models.FileField(upload_to="adjustments/", blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="draft")

    class Meta:
        ordering = ["-created_at"]
        permissions = [
            ("approve_stockadjustment", "Can approve and reject stock adjustments"),
        ]

    @property
    def is_editable(self):
        return self.status in ("draft", "rejected")

    def save(self, *args, **kwargs):
        if not self.adjustment_number:
            self.adjustment_number = next_document_number("ADJ")
        super().save(*args, **kwargs)

    def approve(self, user, comment=""):
        from django.db import transaction

        from .services import StockError, post_movement

        with transaction.atomic():
            super().approve(user, comment)
            for line in self.lines.select_related("material"):
                increase = line.quantity_change > 0
                try:
                    post_movement(
                        store=self.store,
                        material=line.material,
                        movement_type="adjustment_in" if increase else "adjustment_out",
                        quantity=abs(line.quantity_change),
                        unit_cost=line.unit_cost if increase else None,
                        movement_date=self.adjustment_date,
                        document_type="ADJ",
                        document_number=self.adjustment_number,
                        remarks=self.get_reason_display(),
                        user=user,
                        opening=self.reason == "opening_stock",
                    )
                except StockError as exc:
                    raise ApprovalError(str(exc))

    def __str__(self):
        return f"{self.adjustment_number} - {self.store.code}"


class AdjustmentLine(AuditedModel):
    adjustment = models.ForeignKey(
        StockAdjustment, on_delete=models.CASCADE, related_name="lines"
    )
    material = models.ForeignKey(Material, on_delete=models.PROTECT, related_name="+")
    quantity_change = models.DecimalField(
        max_digits=14, decimal_places=3,
        help_text="Use a minus sign to reduce stock.",
    )
    unit_cost = models.DecimalField(
        max_digits=14, decimal_places=4, null=True, blank=True,
        help_text="Cost per unit for stock being added.",
    )

    class Meta:
        unique_together = ("adjustment", "material")

    def clean(self):
        errors = {}
        if self.quantity_change == 0:
            errors["quantity_change"] = "The quantity change cannot be zero."
        if self.material_id and not self.material.is_active:
            errors["material"] = "This material is no longer active."
        if self.quantity_change and self.quantity_change > 0:
            reason = getattr(self.adjustment, "reason", "") if self.adjustment_id else ""
            if reason == "opening_stock" and self.unit_cost is None:
                errors["unit_cost"] = "Opening stock needs a unit cost."
        if self.unit_cost is not None and self.unit_cost < 0:
            errors["unit_cost"] = "The unit cost cannot be negative."
        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return f"{self.material.name} {self.quantity_change}"