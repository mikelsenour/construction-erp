from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.utils import timezone

from catalogue.models import Material
from core.models import ApprovableModel, ApprovalError, AuditedModel, Company
from core.numbering import next_document_number
from requisitions.models import Requisition, RequisitionLine
from suppliers.models import Supplier


def money(value):
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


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

    def create_purchase_order(self, user):
        if not self.selected_quotation_id:
            raise ProcurementError("Only an RFQ with an approved award can become an order.")

        with transaction.atomic():
            rfq = RFQ.objects.select_for_update().get(pk=self.pk)
            if rfq.status != "approved" or not rfq.selected_quotation_id:
                raise ProcurementError(
                    "Only an RFQ with an approved award can become an order."
                )
            if rfq.purchase_orders.exclude(status="cancelled").exists():
                raise ProcurementError("A purchase order already exists for this RFQ.")

            quote = (
                Quotation.objects.select_related("supplier", "rfq")
                .prefetch_related("lines__rfq_line")
                .get(pk=rfq.selected_quotation_id)
            )
            if quote.rfq_id != rfq.pk:
                raise ProcurementError("Selected quotation does not belong to this RFQ.")
            if not quote.is_complete:
                raise ProcurementError("Selected quotation does not price every line.")

            po = PurchaseOrder.objects.create(
                supplier=quote.supplier,
                requisition=rfq.requisition,
                rfq=rfq,
                delivery_date=timezone.localdate() + timedelta(days=quote.delivery_days),
                payment_terms_days=quote.payment_terms_days,
                vat_percent=16 if quote.supplier.vat_registered else 0,
                created_by=user,
                updated_by=user,
            )

            req_lines = {}
            if rfq.requisition_id:
                req_lines = {
                    line.material_id: line
                    for line in rfq.requisition.lines.all()
                }

            for q_line in quote.lines.all():
                if q_line.unit_price is None:
                    raise ProcurementError("A quoted line is missing a unit price.")
                POLine.objects.create(
                    po=po,
                    material_id=q_line.rfq_line.material_id,
                    quantity=q_line.rfq_line.quantity,
                    unit_price=q_line.unit_price,
                    requisition_line=req_lines.get(q_line.rfq_line.material_id),
                    created_by=user,
                    updated_by=user,
                )

        return po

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
class PurchaseOrder(ApprovableModel):
    STATUS = [
        ("draft", "Draft"),
        ("submitted", "Submitted for approval"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
        ("issued", "Issued to supplier"),
        ("acknowledged", "Acknowledged by supplier"),
        ("partially_delivered", "Partially delivered"),
        ("completed", "Completed"),
        ("cancelled", "Cancelled"),
    ]
    CANCELLABLE = ("draft", "rejected", "approved", "issued", "acknowledged")
    approval_permission = "procurement.approve_purchaseorder"

    po_number = models.CharField(max_length=30, unique=True, editable=False)
    supplier = models.ForeignKey(
        Supplier, on_delete=models.PROTECT, related_name="purchase_orders"
    )
    requisition = models.ForeignKey(
        Requisition, null=True, blank=True,
        on_delete=models.PROTECT, related_name="purchase_orders",
    )
    rfq = models.ForeignKey(
        RFQ, null=True, blank=True,
        on_delete=models.PROTECT, related_name="purchase_orders",
    )
    delivery_store = models.ForeignKey(
        "inventory.Store", null=True, blank=True,
        on_delete=models.PROTECT, related_name="purchase_orders",
    )
    order_date = models.DateField(default=timezone.localdate)
    delivery_date = models.DateField("Expected delivery date")
    payment_terms_days = models.PositiveSmallIntegerField(
        default=30, help_text="0 means cash on delivery."
    )
    vat_percent = models.DecimalField(
        "VAT percent", max_digits=5, decimal_places=2, default=16,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    terms = models.TextField("Terms and notes", blank=True)
    status = models.CharField(max_length=20, choices=STATUS, default="draft")
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    issued_at = models.DateTimeField(null=True, blank=True, editable=False)
    acknowledged_at = models.DateTimeField(null=True, blank=True, editable=False)
    cancellation_reason = models.CharField(max_length=250, blank=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    cancelled_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Purchase order"
        permissions = [
            ("approve_purchaseorder", "Can approve and reject purchase orders"),
            ("issue_purchaseorder", "Can issue purchase orders to suppliers"),
            ("cancel_purchaseorder", "Can cancel purchase orders"),
        ]

    @property
    def is_editable(self):
        return self.status in ("draft", "rejected")

    @property
    def subtotal(self):
        return sum((line.amount for line in self.lines.all()), Decimal("0"))

    @property
    def vat_amount(self):
        return money(self.subtotal * self.vat_percent / 100)

    @property
    def total(self):
        return self.subtotal + self.vat_amount

    def clean(self):
        errors = {}
        if self.status in ("draft", "rejected"):
            if self.supplier_id:
                if self.supplier.status != "active":
                    errors["supplier"] = "This supplier is not active."
                if not self.supplier.vat_registered and self.vat_percent > 0:
                    errors["vat_percent"] = (
                        "This supplier is not VAT-registered. Set VAT to 0."
                    )
            if self.delivery_store_id and not self.delivery_store.is_active:
                errors["delivery_store"] = "This store is not active."
            if (
                self.delivery_date and self.order_date
                and self.delivery_date < self.order_date
            ):
                errors["delivery_date"] = "Delivery cannot be before the order date."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self.po_number:
            self.po_number = next_document_number("LPO")
        super().save(*args, **kwargs)

    # ---- the quotation rule
    def threshold_problems(self):
        company = Company.objects.first()
        threshold = company.quotation_threshold if company else Decimal("100000")
        if self.total < threshold:
            return []
        if not self.rfq_id:
            return [
                f"Orders of {threshold:,.2f} or more need an approved RFQ award."
            ]
        rfq = self.rfq
        if rfq.status != "approved" or not rfq.selected_quotation_id:
            return ["The RFQ award for this order has not been approved."]
        quote = rfq.selected_quotation
        problems = []
        if quote.supplier_id != self.supplier_id:
            problems.append(
                f"The supplier must be the RFQ winner ({quote.supplier.name})."
            )
        quoted = {
            q.rfq_line.material_id: q
            for q in quote.lines.select_related("rfq_line", "rfq_line__material")
        }
        for line in self.lines.select_related("material"):
            q_line = quoted.get(line.material_id)
            name = line.material.name
            if q_line is None:
                problems.append(f"{name} was not part of the RFQ.")
            elif line.quantity > q_line.rfq_line.quantity:
                problems.append(f"{name}: quantity is more than the RFQ quantity.")
            elif line.unit_price > q_line.unit_price:
                problems.append(f"{name}: price is higher than the quoted price.")
        return problems

    def _line_problems(self):
        problems = []
        for line in self.lines.select_related("material", "requisition_line"):
            if line.unit_price <= 0:
                problems.append(f"{line.material.name}: enter a price above zero.")
            rl = line.requisition_line
            if rl and line.quantity > rl.quantity - rl.ordered_quantity:
                problems.append(
                    f"{line.material.name}: more than is still to be ordered "
                    f"on the requisition ({rl.quantity - rl.ordered_quantity:,.3f})."
                )
        return problems

    def submit(self, user):
        problems = []
        if not self.delivery_store_id:
            problems.append("Choose the delivery store.")
        if not self.lines.exists():
            problems.append("Add at least one line.")
        else:
            problems += self._line_problems()
            problems += self.threshold_problems()
        if problems:
            raise ApprovalError(" ".join(problems))
        super().submit(user)

    def _adjust_ordered(self, user, sign):
        for line in self.lines.select_related("requisition_line"):
            if not line.requisition_line_id:
                continue
            rl = RequisitionLine.objects.select_for_update().get(pk=line.requisition_line_id)
            amount = line.quantity if sign > 0 else line.quantity - line.received_quantity
            rl.ordered_quantity = max(rl.ordered_quantity + sign * amount, Decimal("0"))
            rl.updated_by = user
            rl.save(update_fields=["ordered_quantity", "updated_by", "updated_at"])

    def approve(self, user, comment=""):
        with transaction.atomic():
            super().approve(user, comment)
            self._adjust_ordered(user, +1)

    # ---- later steps in the life of the order
    def issue(self, user):
        if self.status != "approved":
            raise ProcurementError("Only an approved order can be issued.")
        self.status = "issued"
        self.issued_by = user
        self.issued_at = timezone.now()
        self.updated_by = user
        self.save()

    def acknowledge(self, user):
        if self.status != "issued":
            raise ProcurementError("Only an issued order can be acknowledged.")
        self.status = "acknowledged"
        self.acknowledged_at = timezone.now()
        self.updated_by = user
        self.save()

    def cancel(self, user):
        with transaction.atomic():
            po = PurchaseOrder.objects.select_for_update().get(pk=self.pk)
            if po.status not in self.CANCELLABLE:
                raise ProcurementError("This order can no longer be cancelled.")
            if not po.cancellation_reason.strip():
                raise ProcurementError(
                    "Enter a cancellation reason and save the order, then cancel it."
                )
            if po.lines.filter(received_quantity__gt=0).exists():
                raise ProcurementError("Goods have already been received against this order.")
            if po.status in ("approved", "issued", "acknowledged"):
                po._adjust_ordered(user, -1)
            po.status = "cancelled"
            po.cancelled_by = user
            po.cancelled_at = timezone.now()
            po.updated_by = user
            po.save()

    def fill_from_requisition(self, user):
        if self.status != "draft":
            raise ProcurementError("Lines can only be filled while the order is a draft.")
        if not self.requisition_id:
            raise ProcurementError("Choose a requisition first.")
        if self.requisition.status not in ("approved", "partially_fulfilled"):
            raise ProcurementError("The requisition is not approved.")
        if self.lines.exists():
            raise ProcurementError("This order already has lines.")
        count = 0
        with transaction.atomic():
            for rl in self.requisition.lines.select_related("material"):
                if rl.to_order_quantity > 0:
                    POLine.objects.create(
                        po=self, material=rl.material, requisition_line=rl,
                        quantity=rl.to_order_quantity,
                        unit_price=rl.material.standard_rate,
                        created_by=user, updated_by=user,
                    )
                    count += 1
        if not count:
            raise ProcurementError("Everything on that requisition has been ordered.")

    def __str__(self):
        return f"{self.po_number} - {self.supplier.name}"


class POLine(AuditedModel):
    po = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, related_name="lines")
    material = models.ForeignKey(Material, on_delete=models.PROTECT, related_name="+")
    requisition_line = models.ForeignKey(
        RequisitionLine, null=True, blank=True,
        on_delete=models.PROTECT, related_name="po_lines",
    )
    quantity = models.DecimalField(
        max_digits=14, decimal_places=3,
        validators=[MinValueValidator(Decimal("0.001"))],
    )
    unit_price = models.DecimalField(
        "Unit price (excl. VAT)", max_digits=14, decimal_places=2,
        default=0, validators=[MinValueValidator(0)],
    )
    received_quantity = models.DecimalField(
        max_digits=14, decimal_places=3, default=0, editable=False
    )

    class Meta:
        unique_together = ("po", "material")

    @property
    def amount(self):
        return money(self.quantity * self.unit_price)

    def clean(self):
        if self.material_id and not self.material.is_active:
            raise ValidationError({"material": "This material is no longer active."})

    def __str__(self):
        return f"{self.material.name} x {self.quantity}"