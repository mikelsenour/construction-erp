from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.db.models import Max, Sum
from django.utils import timezone

from boq.models import BOQ
from core.models import ApprovableModel, ApprovalError, AuditedModel
from core.numbering import next_document_number
from projects.models import Project

PERCENT = dict(
    max_digits=5, decimal_places=2,
    validators=[MinValueValidator(0), MaxValueValidator(100)],
)


def money(value):
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _load(data, key):
    return Decimal(str((data or {}).get(key, "0")))


def _store(figures):
    return {key: str(value) for key, value in figures.items()}


class ClientContract(ApprovableModel):
    STATUS = [
        ("draft", "Draft"),
        ("submitted", "Submitted for approval"),
        ("approved", "In force"),
        ("rejected", "Rejected"),
        ("completed", "Completed"),
    ]
    approval_permission = "contracts.approve_clientcontract"

    contract_number = models.CharField(max_length=30, unique=True, editable=False)
    project = models.OneToOneField(
        Project, on_delete=models.PROTECT, related_name="client_contract"
    )
    contract_reference = models.CharField("Client's contract reference", max_length=100, blank=True)
    title = models.CharField(max_length=200)
    scope = models.TextField("Scope", blank=True)
    contract_sum = models.DecimalField(
        "Original contract sum (excl. VAT)", max_digits=15, decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    vat_percent = models.DecimalField("VAT percent", default=16, **PERCENT)
    retention_percent = models.DecimalField(
        default=10, help_text="Check against the signed contract.", **PERCENT
    )
    retention_limit_percent = models.DecimalField(
        "Retention limit (% of contract sum)", null=True, blank=True,
        help_text="Leave blank if the contract has no cap.", **PERCENT,
    )
    withholding_tax_percent = models.DecimalField(
        "Tax withheld by the client (%)", default=0,
        help_text="Confirm the rate with your accountant.", **PERCENT,
    )
    payment_terms_days = models.PositiveSmallIntegerField(default=30)
    defects_liability_months = models.PositiveSmallIntegerField(default=6)
    start_date = models.DateField()
    completion_date = models.DateField()
    signed_contract = models.FileField(upload_to="contracts/", blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="draft")

    class Meta:
        ordering = ["-created_at"]
        permissions = [("approve_clientcontract", "Can approve and reject client contracts")]

    @property
    def is_editable(self):
        return self.status in ("draft", "rejected")

    @property
    def variations_total(self):
        return sum(
            (v.amount for v in self.variations.filter(status="approved")), Decimal("0")
        )

    @property
    def revised_sum(self):
        return self.contract_sum + self.variations_total

    @property
    def time_extension_days(self):
        return sum(v.time_extension_days for v in self.variations.filter(status="approved"))

    @property
    def revised_completion_date(self):
        return self.completion_date + timedelta(days=self.time_extension_days)

    def clean(self):
        errors = {}
        if self.start_date and self.completion_date and self.completion_date < self.start_date:
            errors["completion_date"] = "Completion cannot be before the start date."
        if self.status in ("draft", "rejected") and self.project_id:
            if self.project.status not in ("awarded", "active"):
                errors["project"] = "Contracts need an awarded or active project."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self.contract_number:
            self.contract_number = next_document_number("CON")
        super().save(*args, **kwargs)

    def submit(self, user):
        if not self.signed_contract:
            raise ApprovalError("Upload the signed contract first.")
        super().submit(user)

    def approve(self, user, comment=""):
        with transaction.atomic():
            super().approve(user, comment)
            project = Project.objects.select_for_update().get(pk=self.project_id)
            project.contract_sum = self.contract_sum
            project.updated_by = user
            project.save(update_fields=["contract_sum", "updated_by", "updated_at"])

    def __str__(self):
        return f"{self.contract_number} - {self.project.project_number}"


class ContractObligation(AuditedModel):
    contract = models.ForeignKey(
        ClientContract, on_delete=models.CASCADE, related_name="obligations"
    )
    description = models.CharField(max_length=250)
    responsible = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.PROTECT, related_name="+",
    )
    due_date = models.DateField(null=True, blank=True)
    completed = models.BooleanField(default=False)
    notes = models.CharField(max_length=200, blank=True)

    def __str__(self):
        return self.description


class ContractNotice(AuditedModel):
    DIRECTIONS = [("sent", "Sent"), ("received", "Received")]
    TYPES = [
        ("notice", "Notice"),
        ("letter", "Letter"),
        ("instruction", "Instruction"),
        ("claim", "Claim notice"),
        ("payment", "Payment notice"),
        ("other", "Other"),
    ]

    contract = models.ForeignKey(
        ClientContract, on_delete=models.CASCADE, related_name="notices"
    )
    notice_date = models.DateField(default=timezone.localdate)
    direction = models.CharField(max_length=10, choices=DIRECTIONS)
    notice_type = models.CharField(max_length=12, choices=TYPES, default="letter")
    subject = models.CharField(max_length=200)
    notes = models.TextField(blank=True)
    document = models.FileField(upload_to="contract_notices/", blank=True)
    response_due = models.DateField(null=True, blank=True)
    responded = models.BooleanField(default=False)

    class Meta:
        ordering = ["-notice_date"]

    def __str__(self):
        return f"{self.notice_date} {self.subject}"


class ClientVariation(ApprovableModel):
    SOURCES = [
        ("client", "Client"),
        ("consultant", "Architect / consultant"),
        ("contractor", "Contractor"),
        ("site", "Site conditions"),
        ("other", "Other"),
    ]
    STATUS = [
        ("draft", "Draft"),
        ("submitted", "Submitted for approval"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
    ]
    approval_permission = "contracts.approve_clientvariation"

    variation_number = models.CharField(max_length=30, unique=True, editable=False)
    contract = models.ForeignKey(
        ClientContract, on_delete=models.PROTECT, related_name="variations"
    )
    title = models.CharField(max_length=200)
    description = models.TextField()
    reason = models.TextField(blank=True)
    source = models.CharField("Requested by", max_length=12, choices=SOURCES, default="client")
    amount = models.DecimalField(
        "Price change (excl. VAT)", max_digits=15, decimal_places=2,
        help_text="Positive for additional work, negative for an omission.",
    )
    estimated_cost = models.DecimalField(
        "Our estimated cost", max_digits=15, decimal_places=2,
        default=0, validators=[MinValueValidator(0)],
    )
    time_extension_days = models.PositiveSmallIntegerField(
        default=0, help_text="Days added to the completion date."
    )
    client_approval_reference = models.CharField(max_length=100, blank=True)
    client_approval_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="draft")

    class Meta:
        ordering = ["-created_at"]
        permissions = [("approve_clientvariation", "Can approve and reject client variations")]

    @property
    def is_editable(self):
        return self.status in ("draft", "rejected")

    def clean(self):
        errors = {}
        if self.amount == 0:
            errors["amount"] = "The price change cannot be zero."
        if self.client_approval_date and self.client_approval_date > timezone.localdate():
            errors["client_approval_date"] = "The date cannot be in the future."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self.variation_number:
            self.variation_number = next_document_number("VAR")
        super().save(*args, **kwargs)

    def submit(self, user):
        problems = []
        if self.contract.status != "approved":
            problems.append("The contract is not in force.")
        if not self.client_approval_reference.strip() or not self.client_approval_date:
            problems.append("Record the client's approval reference and date first.")
        if problems:
            raise ApprovalError(" ".join(problems))
        super().submit(user)

    def approve(self, user, comment=""):
        with transaction.atomic():
            contract = ClientContract.objects.select_for_update().get(pk=self.contract_id)
            if contract.status != "approved":
                raise ApprovalError("The contract is not in force.")
            if contract.revised_sum + self.amount <= 0:
                raise ApprovalError(
                    "This variation would take the contract value to zero or below."
                )
            super().approve(user, comment)

    def __str__(self):
        return f"{self.variation_number} ({self.amount:,.2f})"


class VariationDocument(AuditedModel):
    variation = models.ForeignKey(
        ClientVariation, on_delete=models.CASCADE, related_name="documents"
    )
    file = models.FileField(upload_to="variations/")
    caption = models.CharField(max_length=150, blank=True)

    def __str__(self):
        return self.caption or f"Document {self.pk}"

class ClientApplication(ApprovableModel):
    STATUS = [
        ("draft", "Draft"),
        ("submitted", "Submitted for internal approval"),
        ("approved", "Approved, ready to send"),
        ("rejected", "Rejected internally"),
        ("sent", "Sent to client"),
        ("certified", "Certified"),
        ("client_rejected", "Rejected by client"),
    ]
    OPEN = ("draft", "submitted", "rejected", "approved", "sent")
    approval_permission = "contracts.approve_clientapplication"

    application_number = models.CharField(max_length=30, unique=True, editable=False)
    contract = models.ForeignKey(
        ClientContract, on_delete=models.PROTECT, related_name="applications"
    )
    boq = models.ForeignKey(
        "boq.BOQ", on_delete=models.PROTECT, related_name="+", editable=False
    )
    sequence = models.PositiveIntegerField(default=0, editable=False)
    period_end = models.DateField("Valuation date", default=timezone.localdate)
    other_deductions = models.DecimalField(
        max_digits=15, decimal_places=2, default=0, validators=[MinValueValidator(0)],
        help_text="For example advance recovery or penalties.",
    )
    deductions_note = models.CharField(max_length=200, blank=True)
    retention_release = models.DecimalField(
        max_digits=15, decimal_places=2, default=0, validators=[MinValueValidator(0)],
        help_text="Retention being released in this application.",
    )
    remarks = models.TextField(blank=True)
    status = models.CharField(max_length=16, choices=STATUS, default="draft")
    sent_date = models.DateField(null=True, blank=True, editable=False)
    certificate_number = models.CharField(max_length=60, blank=True)
    certificate_date = models.DateField(null=True, blank=True)
    client_comments = models.TextField(blank=True)
    claimed_figures = models.JSONField(default=dict, editable=False)
    certified_figures = models.JSONField(default=dict, editable=False)

    class Meta:
        ordering = ["contract", "sequence"]
        unique_together = ("contract", "sequence")
        verbose_name = "Interim payment application"
        permissions = [
            ("approve_clientapplication", "Can approve interim payment applications"),
            ("certify_clientapplication", "Can send applications and record certificates"),
        ]

    @property
    def is_editable(self):
        return self.status in ("draft", "rejected")

    def previous_certified(self):
        return (
            ClientApplication.objects.filter(contract_id=self.contract_id, status="certified")
            .exclude(pk=self.pk).order_by("-sequence").first()
        )

    def retention_held_before(self):
        total = Decimal("0")
        certified = ClientApplication.objects.filter(
            contract_id=self.contract_id, status="certified"
        ).exclude(pk=self.pk)
        for app in certified:
            total += _load(app.certified_figures, "retention_this_period")
            total -= _load(app.certified_figures, "retention_release")
        return total

    def compute(self, basis):
        contract = self.contract
        gross = Decimal("0")
        for line in self.boq_lines.select_related("boq_item"):
            qty = (line.claimed_quantity if basis == "claimed"
                   else line.certified_quantity or Decimal("0"))
            gross += money(qty * line.boq_item.rate)
        for vline in self.variation_lines.select_related("variation"):
            pct = (vline.claimed_percent if basis == "claimed"
                   else vline.certified_percent or Decimal("0"))
            gross += money(vline.variation.amount * pct / 100)

        previous = self.previous_certified()
        prev_gross = _load(previous.certified_figures, "gross_to_date") if previous else Decimal("0")
        prev_retention = _load(previous.certified_figures, "retention_to_date") if previous else Decimal("0")

        retention_to_date = money(gross * contract.retention_percent / 100)
        if contract.retention_limit_percent is not None:
            cap = money(contract.revised_sum * contract.retention_limit_percent / 100)
            retention_to_date = min(retention_to_date, cap)
        work = gross - prev_gross
        retention_this = retention_to_date - prev_retention
        base = work - self.other_deductions
        vat = money(base * contract.vat_percent / 100)
        wht = money(base * contract.withholding_tax_percent / 100)
        due = work - retention_this - self.other_deductions + self.retention_release + vat - wht
        return {
            "gross_to_date": gross,
            "work_this_period": work,
            "retention_to_date": retention_to_date,
            "retention_this_period": retention_this,
            "other_deductions": self.other_deductions,
            "retention_release": self.retention_release,
            "vat_amount": vat,
            "withholding_tax_amount": wht,
            "amount_due": due,
        }

    def figures(self, basis):
        if basis == "claimed":
            if self.status in ("approved", "sent", "certified", "client_rejected"):
                return {k: Decimal(v) for k, v in self.claimed_figures.items()}
            return self.compute("claimed")
        if self.status == "certified":
            return {k: Decimal(v) for k, v in self.certified_figures.items()}
        if self.status == "sent":
            return self.compute("certified")
        return None

    def _floors(self):
        previous = self.previous_certified()
        if not previous:
            return {}, {}
        quantities = {
            l.boq_item_id: l.certified_quantity or Decimal("0")
            for l in previous.boq_lines.all()
        }
        percents = {
            l.variation_id: l.certified_percent or Decimal("0")
            for l in previous.variation_lines.all()
        }
        return quantities, percents

    def claim_problems(self):
        problems = []
        floor_q, floor_p = self._floors()
        for line in self.boq_lines.select_related("boq_item"):
            item = line.boq_item
            if line.claimed_quantity > item.quantity:
                problems.append(
                    f"{item.item_number}: more than the BOQ quantity "
                    f"({item.quantity:,.3f}). Extra work needs a variation."
                )
            if line.claimed_quantity < floor_q.get(item.pk, Decimal("0")):
                problems.append(
                    f"{item.item_number}: below the {floor_q[item.pk]:,.3f} already certified."
                )
        for vline in self.variation_lines.select_related("variation"):
            if vline.claimed_percent < floor_p.get(vline.variation_id, Decimal("0")):
                problems.append(
                    f"{vline.variation.variation_number}: below the percentage already certified."
                )
        held = self.retention_held_before()
        if self.retention_release > held:
            problems.append(f"Only {held:,.2f} of retention is held.")
        figures = self.compute("claimed")
        if figures["amount_due"] < 0:
            problems.append("The deductions are more than the value due.")
        if (
            figures["work_this_period"] == 0
            and self.retention_release == 0
            and self.other_deductions == 0
        ):
            problems.append("There is nothing to claim: no new work and no retention release.")
        return problems[:12]

    def clean(self):
        errors = {}
        if self.contract_id:
            if self.contract.status != "approved":
                errors["contract"] = "The contract is not in force."
            elif self._state.adding:
                if ClientApplication.objects.filter(
                    contract=self.contract, status__in=self.OPEN
                ).exists():
                    errors["contract"] = (
                        "There is already an open application. Finish it first."
                    )
                elif not self._basis_boq():
                    errors["contract"] = (
                        "The project needs an approved BOQ before valuations can start."
                    )
        if self.period_end and self.period_end > timezone.localdate():
            errors["period_end"] = "The valuation date cannot be in the future."
        if errors:
            raise ValidationError(errors)

    def _basis_boq(self):
        previous = (
            ClientApplication.objects.filter(contract_id=self.contract_id)
            .exclude(status="client_rejected").order_by("-sequence").first()
        )
        if previous:
            return previous.boq
        return BOQ.objects.filter(
            project_id=self.contract.project_id, status="approved"
        ).first()

    def save(self, *args, **kwargs):
        if not self._state.adding:
            return super().save(*args, **kwargs)
        with transaction.atomic():
            ClientContract.objects.select_for_update().get(pk=self.contract_id)
            last = ClientApplication.objects.filter(
                contract_id=self.contract_id
            ).aggregate(m=Max("sequence"))["m"] or 0
            self.sequence = last + 1
            self.application_number = next_document_number("IPC")
            self.boq = self._basis_boq()
            super().save(*args, **kwargs)
            floor_q, floor_p = self._floors()
            for section in self.boq.sections.all():
                for item in section.items.all():
                    ApplicationBOQLine.objects.create(
                        application=self, boq_item=item,
                        claimed_quantity=floor_q.get(item.pk, Decimal("0")),
                        created_by=self.created_by, updated_by=self.updated_by,
                    )
            for variation in self.contract.variations.filter(status="approved"):
                ApplicationVariationLine.objects.create(
                    application=self, variation=variation,
                    claimed_percent=floor_p.get(variation.pk, Decimal("0")),
                    created_by=self.created_by, updated_by=self.updated_by,
                )

    # ---- internal approval
    def submit(self, user):
        problems = self.claim_problems()
        if problems:
            raise ApprovalError(" ".join(problems))
        super().submit(user)

    def approve(self, user, comment=""):
        with transaction.atomic():
            problems = self.claim_problems()
            if problems:
                raise ApprovalError(" ".join(problems))
            self.claimed_figures = _store(self.compute("claimed"))
            super().approve(user, comment)

    # ---- steps with the client
    def mark_sent(self, user):
        if self.status != "approved":
            raise ApprovalError("Only an approved application can be sent to the client.")
        with transaction.atomic():
            for line in self.boq_lines.all():
                if line.certified_quantity is None:
                    line.certified_quantity = line.claimed_quantity
                    line.save(update_fields=["certified_quantity", "updated_at"])
            for vline in self.variation_lines.all():
                if vline.certified_percent is None:
                    vline.certified_percent = vline.claimed_percent
                    vline.save(update_fields=["certified_percent", "updated_at"])
            self.status = "sent"
            self.sent_date = timezone.localdate()
            self.updated_by = user
            self.save()

    def certify(self, user):
        problems = []
        if self.status != "sent":
            raise ApprovalError("Only an application sent to the client can be certified.")
        if not self.certificate_number.strip() or not self.certificate_date:
            problems.append("Enter the certificate number and date, and save first.")
        floor_q, floor_p = self._floors()
        for line in self.boq_lines.select_related("boq_item"):
            name = line.boq_item.item_number
            certified = line.certified_quantity
            if certified is None or certified > line.claimed_quantity:
                problems.append(f"{name}: certified quantity must not exceed the claim.")
            elif certified < floor_q.get(line.boq_item_id, Decimal("0")):
                problems.append(f"{name}: below the quantity certified before.")
        for vline in self.variation_lines.select_related("variation"):
            name = vline.variation.variation_number
            certified = vline.certified_percent
            if certified is None or certified > vline.claimed_percent:
                problems.append(f"{name}: certified percent must not exceed the claim.")
            elif certified < floor_p.get(vline.variation_id, Decimal("0")):
                problems.append(f"{name}: below the percentage certified before.")
        if not problems:
            figures = self.compute("certified")
            if figures["amount_due"] < 0:
                problems.append("The amount due would be negative.")
        if problems:
            raise ApprovalError(" ".join(problems[:12]))
        with transaction.atomic():
            ClientContract.objects.select_for_update().get(pk=self.contract_id)
            self.certified_figures = _store(self.compute("certified"))
            self.status = "certified"
            self.updated_by = user
            self.save()

    def client_reject(self, user):
        if self.status != "sent":
            raise ApprovalError("Only an application sent to the client can be rejected.")
        if not self.client_comments.strip():
            raise ApprovalError("Enter the client's reasons in the comments and save first.")
        self.status = "client_rejected"
        self.updated_by = user
        self.save()

    def __str__(self):
        return f"{self.application_number} (No. {self.sequence})"
    def raise_invoice(self, user):
        if self.status != "certified":
            raise ApprovalError("Only a certified application can be invoiced.")
        if ClientInvoice.objects.filter(application=self).exists():
            raise ApprovalError("This certificate has already been invoiced.")
        f = self.figures("certified")
        invoice = ClientInvoice(
            contract=self.contract,
            application=self,
            invoice_type="certificate",
            invoice_date=timezone.localdate(),
            description=(
                f"Interim payment certificate {self.certificate_number} "
                f"({self.application_number})"
            ),
            net_amount=f["work_this_period"] - f["other_deductions"],
            vat_amount=f["vat_amount"],
            withholding_tax_amount=f["withholding_tax_amount"],
            amount=f["amount_due"],
            figures=_store(f),
            created_by=user,
            updated_by=user,
        )
        invoice.save()
        return invoice


class ApplicationBOQLine(AuditedModel):
    application = models.ForeignKey(
        ClientApplication, on_delete=models.CASCADE, related_name="boq_lines"
    )
    boq_item = models.ForeignKey("boq.BOQItem", on_delete=models.PROTECT, related_name="+")
    claimed_quantity = models.DecimalField(
        "Claimed (cumulative)", max_digits=14, decimal_places=3,
        default=0, validators=[MinValueValidator(0)],
    )
    certified_quantity = models.DecimalField(
        "Certified (cumulative)", max_digits=14, decimal_places=3,
        null=True, blank=True, validators=[MinValueValidator(0)],
    )

    class Meta:
        unique_together = ("application", "boq_item")
        ordering = ["boq_item__section__sort_order", "boq_item__sort_order", "id"]

    @property
    def previous_quantity(self):
        previous = self.application.previous_certified()
        if not previous:
            return Decimal("0")
        line = previous.boq_lines.filter(boq_item=self.boq_item).first()
        return (line.certified_quantity or Decimal("0")) if line else Decimal("0")

    @property
    def claimed_value(self):
        return money(self.claimed_quantity * self.boq_item.rate)

    @property
    def site_progress(self):
        from planning.models import Activity

        activity = Activity.objects.filter(boq_item=self.boq_item).first()
        return activity.completed_quantity if activity else None

    def __str__(self):
        return f"{self.boq_item.item_number}: {self.claimed_quantity}"


class ApplicationVariationLine(AuditedModel):
    application = models.ForeignKey(
        ClientApplication, on_delete=models.CASCADE, related_name="variation_lines"
    )
    variation = models.ForeignKey(ClientVariation, on_delete=models.PROTECT, related_name="+")
    claimed_percent = models.DecimalField(
        "Claimed % (cumulative)", default=0, **PERCENT
    )
    certified_percent = models.DecimalField(
        "Certified % (cumulative)", null=True, blank=True, **PERCENT
    )

    class Meta:
        unique_together = ("application", "variation")

    def __str__(self):
        return f"{self.variation.variation_number}: {self.claimed_percent}%"

class ClientInvoice(AuditedModel):
    TYPES = [
        ("certificate", "From a payment certificate"),
        ("manual", "Manual invoice"),
    ]

    invoice_number = models.CharField(max_length=30, unique=True, editable=False)
    contract = models.ForeignKey(
        ClientContract, on_delete=models.PROTECT, related_name="invoices"
    )
    application = models.OneToOneField(
        ClientApplication, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="invoice",
    )
    invoice_type = models.CharField(
        max_length=12, choices=TYPES, default="manual", editable=False
    )
    invoice_date = models.DateField(default=timezone.localdate)
    due_date = models.DateField(
        null=True, blank=True,
        help_text="Leave blank to use the contract's payment terms.",
    )
    description = models.CharField(max_length=250)
    net_amount = models.DecimalField(
        "Taxable value (excl. VAT)", max_digits=15, decimal_places=2,
        validators=[MinValueValidator(0)],
    )
    vat_amount = models.DecimalField(max_digits=15, decimal_places=2, default=0, editable=False)
    withholding_tax_amount = models.DecimalField(
        max_digits=15, decimal_places=2, default=0, editable=False
    )
    amount = models.DecimalField(
        "Total due from the client", max_digits=15, decimal_places=2,
        default=0, editable=False,
    )
    figures = models.JSONField(default=dict, editable=False)

    class Meta:
        ordering = ["-invoice_date", "-id"]
        permissions = [
            ("raise_clientinvoice", "Can raise invoices from payment certificates"),
        ]

    @property
    def client(self):
        return self.contract.project.client

    @property
    def receipts_total(self):
        total = self.receipts.aggregate(t=Sum("amount"))["t"]
        return total or Decimal("0")

    @property
    def credits_total(self):
        total = self.credit_notes.filter(status="approved").aggregate(t=Sum("amount"))["t"]
        return total or Decimal("0")

    @property
    def balance(self):
        return self.amount - self.receipts_total - self.credits_total

    @property
    def days_overdue(self):
        if self.balance <= 0 or self.due_date is None:
            return 0
        return max((timezone.localdate() - self.due_date).days, 0)

    @property
    def payment_status(self):
        if self.balance <= 0:
            return "Paid"
        if self.days_overdue > 0:
            return "Overdue"
        return "Part paid" if self.receipts_total > 0 else "Unpaid"

    def clean(self):
        errors = {}
        if self._state.adding:
            if self.contract_id and self.contract.status != "approved":
                errors["contract"] = "The contract is not in force."
            if self.net_amount is not None and self.net_amount <= 0:
                errors["net_amount"] = "The amount must be above zero."
        if self.invoice_date and self.invoice_date > timezone.localdate():
            errors["invoice_date"] = "The invoice date cannot be in the future."
        if self.due_date and self.invoice_date and self.due_date < self.invoice_date:
            errors["due_date"] = "The due date cannot be before the invoice date."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("Invoices cannot be changed. Issue a credit note instead.")
        self.invoice_number = next_document_number("INV")
        if not self.due_date:
            self.due_date = self.invoice_date + timedelta(days=self.contract.payment_terms_days)
        if self.invoice_type == "manual":
            self.vat_amount = money(self.net_amount * self.contract.vat_percent / 100)
            self.withholding_tax_amount = Decimal("0")
            self.amount = self.net_amount + self.vat_amount
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Invoices cannot be deleted.")

    def __str__(self):
        return f"{self.invoice_number} ({self.amount:,.2f})"


class ClientReceipt(AuditedModel):
    METHODS = [
        ("bank", "Bank transfer"),
        ("cheque", "Cheque"),
        ("mobile", "Mobile money"),
        ("cash", "Cash"),
    ]

    receipt_number = models.CharField(max_length=30, unique=True, editable=False)
    invoice = models.ForeignKey(ClientInvoice, on_delete=models.PROTECT, related_name="receipts")
    receipt_date = models.DateField(default=timezone.localdate)
    amount = models.DecimalField(
        max_digits=15, decimal_places=2,
        help_text="Use a minus sign to correct an earlier receipt, for example a bounced cheque.",
    )
    method = models.CharField(max_length=10, choices=METHODS, default="bank")
    reference = models.CharField(max_length=60, blank=True)
    notes = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-receipt_date", "-id"]

    def _bounds_problem(self, invoice):
        new_total = invoice.receipts_total + self.amount
        limit = invoice.amount - invoice.credits_total
        if new_total > limit:
            return f"This would receive more than is owed (balance {invoice.balance:,.2f})."
        if new_total < 0:
            return "This would take the total received below zero."
        return None

    def clean(self):
        errors = {}
        if self.amount == 0:
            errors["amount"] = "The amount cannot be zero."
        if self.receipt_date and self.receipt_date > timezone.localdate():
            errors["receipt_date"] = "The date cannot be in the future."
        if self.invoice_id and self._state.adding and self.amount != 0:
            problem = self._bounds_problem(self.invoice)
            if problem:
                errors["amount"] = problem
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("Receipts cannot be changed. Record a correcting entry instead.")
        with transaction.atomic():
            invoice = ClientInvoice.objects.select_for_update().get(pk=self.invoice_id)
            problem = self._bounds_problem(invoice)
            if problem:
                raise ValidationError(problem)
            self.receipt_number = next_document_number("RCT")
            super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Receipts cannot be deleted.")

    def __str__(self):
        return f"{self.receipt_number} ({self.amount:,.2f})"


class ClientCreditNote(ApprovableModel):
    STATUS = [
        ("draft", "Draft"),
        ("submitted", "Submitted for approval"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
    ]
    approval_permission = "contracts.approve_clientcreditnote"

    credit_number = models.CharField(max_length=30, unique=True, editable=False)
    invoice = models.ForeignKey(ClientInvoice, on_delete=models.PROTECT, related_name="credit_notes")
    credit_date = models.DateField(default=timezone.localdate)
    amount = models.DecimalField(
        max_digits=15, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))]
    )
    reason = models.TextField()
    status = models.CharField(max_length=10, choices=STATUS, default="draft")

    class Meta:
        ordering = ["-created_at"]
        permissions = [
            ("approve_clientcreditnote", "Can approve and reject credit notes"),
        ]

    @property
    def is_editable(self):
        return self.status in ("draft", "rejected")

    def clean(self):
        errors = {}
        if self.credit_date and self.credit_date > timezone.localdate():
            errors["credit_date"] = "The date cannot be in the future."
        if self.invoice_id and self.amount and self.status in ("draft", "rejected"):
            if self.amount > self.invoice.balance:
                errors["amount"] = (
                    f"More than the invoice balance ({self.invoice.balance:,.2f})."
                )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self.credit_number:
            self.credit_number = next_document_number("CRN")
        super().save(*args, **kwargs)

    def submit(self, user):
        if self.amount > self.invoice.balance:
            raise ApprovalError(
                f"The credit is more than the invoice balance ({self.invoice.balance:,.2f})."
            )
        super().submit(user)

    def approve(self, user, comment=""):
        with transaction.atomic():
            invoice = ClientInvoice.objects.select_for_update().get(pk=self.invoice_id)
            if self.amount > invoice.balance:
                raise ApprovalError(
                    f"The credit is more than the invoice balance ({invoice.balance:,.2f})."
                )
            super().approve(user, comment)

    def __str__(self):
        return f"{self.credit_number} ({self.amount:,.2f})"