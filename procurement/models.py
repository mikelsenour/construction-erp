from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.utils import timezone

from catalogue.models import Material
from core.models import ApprovableModel, ApprovalError, AuditedModel, Company
from core.numbering import next_document_number
from requisitions.models import Requisition
from suppliers.models import Supplier


class ProcurementError(Exception):
    pass


class RFQ(ApprovableModel):
    STATUS = [
        ("draft", "Draft"),
        ("issued", "Issued to suppliers"),
        ("submitted", "Award submitted for approval"),
        ("approved", "Award approved"),
        ("rejected", "Award rejected"),
        ("cancelled", "Cancelled"),
    ]
    approval_permission = "procurement.approve_rfq"
    submit_from = ("issued", "rejected")

    rfq_number = models.CharField(max_length=30, unique=True, editable=False)
    requisition = models.ForeignKey(
        Requisition, null=True, blank=True,
        on_delete=models.PROTECT, related_name="rfqs",
    )
    title = models.CharField(max_length=200)
    description = models.TextField("Terms and specifications", blank=True)
    issue_date = models.DateField(null=True, blank=True, editable=False)
    closing_date = models.DateField("Quotation closing date")
    delivery_location = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=12, choices=STATUS, default="draft")
    selected_quotation = models.ForeignKey(
        "procurement.Quotation", null=True, blank=True,
        on_delete=models.PROTECT, related_name="+",
    )
    selection_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Request for quotation"
        permissions = [("approve_rfq", "Can approve and reject RFQ awards")]

    # ---- helpers
    def complete_quotations(self):
        quotes = self.quotations.prefetch_related("lines__rfq_line")
        return [q for q in quotes if q.is_complete]

    def lowest_complete_quotation(self):
        complete = self.complete_quotations()
        return min(complete, key=lambda q: q.total) if complete else None

    def selection_problems(self):
        problems = {}
        if not self.selected_quotation_id:
            return problems
        chosen = self.selected_quotation
        if chosen.rfq_id != self.pk:
            problems["selected_quotation"] = "Choose a quotation received for this RFQ."
            return problems
        if not chosen.is_complete:
            problems["selected_quotation"] = "That quotation does not price every line."
            return problems
        reason = self.selection_reason.strip()
        complete = self.complete_quotations()
        lowest = min(complete, key=lambda q: q.total)
        company = Company.objects.first()
        minimum = company.minimum_quotations if company else 3
        if chosen.pk != lowest.pk and not reason:
            problems["selection_reason"] = (
                "Explain why the lowest quotation was not chosen."
            )
        elif len(complete) < minimum and not reason:
            problems["selection_reason"] = (
                f"Fewer than {minimum} complete quotations were received. Please explain."
            )
        return problems

    def clean(self):
        errors = {}
        if not self.pk and self.closing_date and self.closing_date < timezone.localdate():
            errors["closing_date"] = "The closing date cannot be in the past."
        if self.pk and self.status in ("issued", "rejected"):
            errors.update(self.selection_problems())
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self.rfq_number:
            self.rfq_number = next_document_number("RFQ")
        super().save(*args, **kwargs)

    # ---- actions
    def fill_from_requisition(self, user):
        if self.status != "draft":
            raise ProcurementError("Lines can only be filled while the RFQ is a draft.")
        if not self.requisition_id:
            raise ProcurementError("Choose a requisition first.")
        if self.requisition.status not in ("approved", "partially_fulfilled"):
            raise ProcurementError("The requisition is not approved.")
        if self.lines.exists():
            raise ProcurementError("This RFQ already has lines.")
        with transaction.atomic():
            count = 0
            for req_line in self.requisition.lines.select_related("material"):
                remaining = req_line.remaining_quantity
                if remaining > 0:
                    RFQLine.objects.create(
                        rfq=self, material=req_line.material, quantity=remaining,
                        created_by=user, updated_by=user,
                    )
                    count += 1
        if not count:
            raise ProcurementError("Nothing is left to buy on that requisition.")

    def issue(self, user):
        if self.status != "draft":
            raise ProcurementError("This RFQ has already been issued.")
        if not self.lines.exists():
            raise ProcurementError("Add at least one line first.")
        if not self.invitations.exists():
            raise ProcurementError("Invite at least one supplier first.")
        if self.closing_date < timezone.localdate():
            raise ProcurementError("The closing date has already passed.")
        self.status = "issued"
        self.issue_date = timezone.localdate()
        self.updated_by = user
        self.save()

    def submit(self, user):
        if not self.selected_quotation_id:
            raise ApprovalError("Select the winning quotation before submitting.")
        problems = self.selection_problems()
        if problems:
            raise ApprovalError(" ".join(problems.values()))
        super().submit(user)

    def __str__(self):
        return f"{self.rfq_number} - {self.title}"


class RFQLine(AuditedModel):
    rfq = models.ForeignKey(RFQ, on_delete=models.CASCADE, related_name="lines")
    material = models.ForeignKey(Material, on_delete=models.PROTECT, related_name="+")
    quantity = models.DecimalField(
        max_digits=14, decimal_places=3,
        validators=[MinValueValidator(Decimal("0.001"))],
    )
    specification = models.CharField(max_length=200, blank=True)

    class Meta:
        unique_together = ("rfq", "material")

    def clean(self):
        if self.material_id and not self.material.is_active:
            raise ValidationError({"material": "This material is no longer active."})

    def __str__(self):
        return f"{self.material.name} ({self.quantity:,.3f} {self.material.unit.code})"


class RFQSupplier(AuditedModel):
    rfq = models.ForeignKey(RFQ, on_delete=models.CASCADE, related_name="invitations")
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="+")

    class Meta:
        unique_together = ("rfq", "supplier")
        verbose_name = "Invited supplier"

    def clean(self):
        if self.supplier_id and self.supplier.status != "active":
            raise ValidationError({"supplier": "This supplier is not active."})

    def __str__(self):
        return self.supplier.name


class Quotation(AuditedModel):
    rfq = models.ForeignKey(RFQ, on_delete=models.PROTECT, related_name="quotations")
    supplier = models.ForeignKey(
        Supplier, on_delete=models.PROTECT, related_name="quotations"
    )
    reference = models.CharField("Supplier's quotation number", max_length=50, blank=True)
    quotation_date = models.DateField(default=timezone.localdate)
    valid_until = models.DateField(null=True, blank=True)
    delivery_days = models.PositiveSmallIntegerField(
        default=0, help_text="Days to deliver after order."
    )
    payment_terms_days = models.PositiveSmallIntegerField(
        default=30, help_text="0 means cash on delivery."
    )
    quality_rating = models.PositiveSmallIntegerField(
        null=True, blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(5)],
        help_text="Your assessment, 1 (poor) to 5 (excellent).",
    )
    notes = models.TextField(blank=True)
    document = models.FileField(upload_to="quotations/", blank=True)

    class Meta:
        unique_together = ("rfq", "supplier")
        ordering = ["rfq", "supplier"]

    @property
    def total(self):
        return sum(
            (line.amount for line in self.lines.all()),
            Decimal("0"),
        )

    @property
    def is_complete(self):
        lines = list(self.lines.all())
        return (
            bool(lines)
            and all(line.unit_price is not None for line in lines)
            and len(lines) == self.rfq.lines.count()
        )

    def clean(self):
        errors = {}
        if self.rfq_id and self.supplier_id and self._state.adding:
            if self.rfq.status != "issued":
                errors["rfq"] = "Quotations can only be recorded while the RFQ is issued."
            elif not self.rfq.invitations.filter(supplier=self.supplier).exists():
                errors["supplier"] = "This supplier was not invited to quote."
        if (
            self.valid_until
            and self.quotation_date
            and self.valid_until < self.quotation_date
        ):
            errors["valid_until"] = "The validity date cannot be before the quotation date."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        adding = self._state.adding
        super().save(*args, **kwargs)
        if adding:
            for rfq_line in self.rfq.lines.all():
                QuotationLine.objects.get_or_create(
                    quotation=self, rfq_line=rfq_line,
                    defaults={
                        "created_by": self.created_by,
                        "updated_by": self.updated_by,
                    },
                )

    def __str__(self):
        return f"{self.supplier.name} - {self.rfq.rfq_number}"


class QuotationLine(AuditedModel):
    quotation = models.ForeignKey(
        Quotation, on_delete=models.CASCADE, related_name="lines"
    )
    rfq_line = models.ForeignKey(RFQLine, on_delete=models.PROTECT, related_name="+")
    unit_price = models.DecimalField(
        "Unit price (excluding VAT)", max_digits=14, decimal_places=2,
        null=True, blank=True, validators=[MinValueValidator(0)],
    )

    class Meta:
        unique_together = ("quotation", "rfq_line")

    @property
    def amount(self):
        if self.unit_price is None:
            return Decimal("0")
        return (self.rfq_line.quantity * self.unit_price).quantize(Decimal("0.01"))

    def __str__(self):
        return f"{self.rfq_line} @ {self.unit_price}"