from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone

from core.models import AuditedModel
from core.numbering import next_document_number
from costcontrol.models import CostEntry
from projects.models import Project
from suppliers.models import Supplier


def money(value):
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class EquipmentError(Exception):
    pass


class Equipment(AuditedModel):
    TYPES = [
        ("excavator", "Excavator / backhoe"),
        ("loader", "Loader / dozer"),
        ("truck", "Truck / tipper"),
        ("roller", "Roller / compactor"),
        ("mixer", "Concrete mixer / pump"),
        ("compressor", "Compressor / generator"),
        ("scaffold", "Scaffolding / formwork"),
        ("vehicle", "Light vehicle"),
        ("tools", "Tools"),
        ("other", "Other"),
    ]
    OWNERSHIP = [("owned", "Owned"), ("hired", "Hired")]
    STATUS = [
        ("available", "Available"),
        ("allocated", "Allocated to a project"),
        ("maintenance", "Under maintenance"),
        ("out", "Out of service"),
    ]

    equipment_number = models.CharField(max_length=30, unique=True, editable=False)
    name = models.CharField(max_length=150)
    equipment_type = models.CharField(max_length=12, choices=TYPES)
    description = models.TextField(blank=True)
    quantity = models.PositiveIntegerField(
        default=1, validators=[MinValueValidator(1)],
        help_text="Number of identical units, for example 3 mixers or 20 wheelbarrows.",
    )
    ownership = models.CharField(max_length=6, choices=OWNERSHIP, default="owned")
    registration_number = models.CharField(max_length=60, blank=True)
    insurance_expiry = models.DateField(null=True, blank=True)
    purchase_date = models.DateField(null=True, blank=True)
    purchase_cost = models.DecimalField(
        "Purchase cost per unit", max_digits=15, decimal_places=2,
        default=0, validators=[MinValueValidator(0)],
    )
    hourly_rate = models.DecimalField(
        "Internal charge per hour per unit", max_digits=12, decimal_places=2,
        default=0, validators=[MinValueValidator(0)],
        help_text="Used to cost the machine's work to projects (owned equipment).",
    )
    supplier = models.ForeignKey(
        Supplier, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    hire_start = models.DateField(null=True, blank=True)
    hire_expected_end = models.DateField(null=True, blank=True)
    hire_returned = models.DateField(null=True, blank=True)
    hire_rate = models.DecimalField(
        "Hire rate per unit per day", max_digits=12, decimal_places=2,
        default=0, validators=[MinValueValidator(0)],
    )
    status = models.CharField(max_length=12, choices=STATUS, default="available", editable=False)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "Equipment"

    def clean(self):
        errors = {}
        if self.ownership == "hired":
            if not self.supplier_id:
                errors["supplier"] = "Choose the supplier the equipment is hired from."
            if not self.hire_start:
                errors["hire_start"] = "Enter the hire start date."
            if self.hire_rate <= 0:
                errors["hire_rate"] = "Enter the hire rate per day."
        if self.hire_start and self.hire_expected_end and self.hire_expected_end < self.hire_start:
            errors["hire_expected_end"] = "The expected return cannot be before the hire start."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self.equipment_number:
            self.equipment_number = next_document_number("EQP")
        super().save(*args, **kwargs)

    @property
    def current_allocation(self):
        return self.allocations.filter(end_date__isnull=True).first()

    @property
    def units_allocated(self):
        return sum((a.quantity for a in self.allocations.filter(end_date__isnull=True)), 0)

    @property
    def units_broken(self):
        return sum(
            (m.units_affected for m in self.maintenance.filter(kind="breakdown", status="open")),
            0,
        )

    @property
    def units_available(self):
        return max(self.quantity - self.units_allocated - self.units_broken, 0)

    @property
    def allocation_summary(self):
        parts = [
            f"{a.project.project_number} x{a.quantity}"
            for a in self.allocations.filter(end_date__isnull=True).select_related("project")
        ]
        return ", ".join(parts) or "-"

    def refresh_status(self):
        if self.status == "out":
            return
        if self.units_broken >= self.quantity:
            new_status = "maintenance"
        elif self.units_available > 0:
            new_status = "available"
        else:
            new_status = "allocated"
        if new_status != self.status:
            self.status = new_status
            self.save(update_fields=["status", "updated_at"])

    @property
    def hire_days(self):
        if self.ownership != "hired" or not self.hire_start:
            return 0
        end = self.hire_returned or timezone.localdate()
        return max((end - self.hire_start).days + 1, 0)

    @property
    def hire_charge(self):
        return money(self.hire_days * self.hire_rate * self.quantity)

    @property
    def next_service_due(self):
        record = (
            self.maintenance.filter(kind="preventive", next_due_date__isnull=False)
            .order_by("-record_date", "-id").first()
        )
        return record.next_due_date if record else None

    @property
    def service_overdue(self):
        due = self.next_service_due
        return due is not None and due < timezone.localdate()

    @property
    def insurance_expired(self):
        return self.insurance_expiry is not None and self.insurance_expiry < timezone.localdate()

    def set_out_of_service(self, user):
        if self.status == "out":
            raise EquipmentError("This equipment is already out of service.")
        if self.units_allocated or self.units_broken:
            raise EquipmentError("Return the units from projects and finish repairs first.")
        self.status = "out"
        self.updated_by = user
        self.save()

    def return_to_service(self, user):
        if self.status != "out":
            raise EquipmentError("This equipment is not out of service.")
        self.status = "available"
        self.updated_by = user
        self.save()

    def __str__(self):
        return f"{self.equipment_number} - {self.name}"


class EquipmentAllocation(AuditedModel):
    equipment = models.ForeignKey(Equipment, on_delete=models.PROTECT, related_name="allocations")
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="equipment_allocations")
    quantity = models.PositiveIntegerField(
        default=1, validators=[MinValueValidator(1)], help_text="Number of units sent to the project."
    )
    operator = models.CharField("Operator or responsible person", max_length=150, blank=True)
    start_date = models.DateField(default=timezone.localdate)
    end_date = models.DateField(null=True, blank=True, help_text="Leave blank while it is on the project.")
    notes = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-start_date", "-id"]

    @property
    def is_open(self):
        return self.end_date is None

    def clean(self):
        errors = {}
        if self.start_date and self.end_date and self.end_date < self.start_date:
            errors["end_date"] = "The end date cannot be before the start date."
        if self._state.adding and self.equipment_id and self.end_date is None:
            if self.equipment.status == "out":
                errors["equipment"] = "This equipment is out of service."
            elif self.quantity and self.quantity > self.equipment.units_available:
                errors["quantity"] = (
                    f"Only {self.equipment.units_available} unit(s) are available."
                )
        if self._state.adding and self.project_id and self.project.status != "active":
            errors["project"] = "Equipment can only be allocated to an active project."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        self.equipment.refresh_status()

    def release(self, user):
        if self.end_date is not None:
            raise EquipmentError("This allocation has already ended.")
        self.end_date = timezone.localdate()
        self.updated_by = user
        self.save()

    def __str__(self):
        return f"{self.equipment.name} on {self.project.project_number}"


class EquipmentUsage(AuditedModel):
    equipment = models.ForeignKey(Equipment, on_delete=models.PROTECT, related_name="usage")
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="equipment_usage")
    usage_date = models.DateField(default=timezone.localdate)
    hours_used = models.DecimalField(
        max_digits=4, decimal_places=1,
        validators=[MinValueValidator(Decimal("0.1")), MaxValueValidator(24)],
    )
    units_used = models.PositiveIntegerField(
        default=1, validators=[MinValueValidator(1)],
        help_text="How many units were working.",
    )
    fuel_litres = models.DecimalField(
        max_digits=8, decimal_places=1, default=0, validators=[MinValueValidator(0)]
    )
    operator = models.CharField(max_length=150, blank=True)
    remarks = models.CharField(max_length=200, blank=True)
    cost_entry = models.ForeignKey(
        "costcontrol.CostEntry", null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )

    class Meta:
        ordering = ["-usage_date", "-id"]
        unique_together = ("equipment", "project", "usage_date")
        permissions = [("post_equipmentusage_cost", "Can post equipment usage costs to projects")]

    @property
    def cost(self):
        return money(self.hours_used * self.equipment.hourly_rate * self.units_used)

    def clean(self):
        errors = {}
        if self.usage_date and self.usage_date > timezone.localdate():
            errors["usage_date"] = "The date cannot be in the future."
        if self.equipment_id and self.project_id and self.usage_date:
            on_site = sum(
                a.quantity for a in EquipmentAllocation.objects.filter(
                    equipment=self.equipment, project=self.project,
                    start_date__lte=self.usage_date,
                ).filter(Q(end_date__isnull=True) | Q(end_date__gte=self.usage_date))
            )
            if on_site == 0:
                errors["project"] = "The equipment was not allocated to this project on that date."
            elif self.units_used > on_site:
                errors["units_used"] = f"Only {on_site} unit(s) were on this project that day."
        if errors:
            raise ValidationError(errors)

    def post_cost(self, user):
        if self.cost_entry_id:
            raise EquipmentError("This usage has already been posted.")
        if self.cost <= 0:
            raise EquipmentError("There is no hourly rate on this equipment, so no cost to post.")
        entry = CostEntry.objects.create(
            project=self.project, category="equipment", entry_date=self.usage_date,
            description=f"{self.equipment.name}: {self.units_used} unit(s) x {self.hours_used} hours",
            reference=self.equipment.equipment_number, amount=self.cost,
            created_by=user, updated_by=user,
        )
        self.cost_entry = entry
        self.updated_by = user
        self.save()

    def __str__(self):
        return f"{self.equipment.name} {self.usage_date} ({self.hours_used} h)"


class MaintenanceRecord(AuditedModel):
    KINDS = [
        ("preventive", "Preventive service"),
        ("inspection", "Inspection"),
        ("breakdown", "Breakdown / repair"),
    ]
    STATUS = [("open", "Open"), ("completed", "Completed")]

    equipment = models.ForeignKey(Equipment, on_delete=models.PROTECT, related_name="maintenance")
    kind = models.CharField(max_length=10, choices=KINDS)
    units_affected = models.PositiveIntegerField(
        default=1, validators=[MinValueValidator(1)],
        help_text="For a breakdown: how many units are out of use.",
    )
    record_date = models.DateField(default=timezone.localdate)
    description = models.CharField(max_length=250)
    spare_parts = models.CharField("Spare parts used", max_length=250, blank=True)
    cost = models.DecimalField(
        max_digits=15, decimal_places=2, default=0, validators=[MinValueValidator(0)]
    )
    downtime_hours = models.DecimalField(
        max_digits=6, decimal_places=1, default=0, validators=[MinValueValidator(0)]
    )
    performed_by = models.CharField(max_length=150, blank=True)
    next_due_date = models.DateField(
        null=True, blank=True, help_text="When the next service is due (preventive)."
    )
    status = models.CharField(max_length=10, choices=STATUS, default="completed")

    class Meta:
        ordering = ["-record_date", "-id"]

    def clean(self):
        errors = {}
        if self.record_date and self.record_date > timezone.localdate():
            errors["record_date"] = "The date cannot be in the future."
        if self.equipment_id and self.units_affected > self.equipment.quantity:
            errors["units_affected"] = f"The record only has {self.equipment.quantity} unit(s)."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        self.equipment.refresh_status()

    def __str__(self):
        return f"{self.equipment.name}: {self.get_kind_display()} {self.record_date}"