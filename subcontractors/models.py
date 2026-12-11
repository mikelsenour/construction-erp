from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.db.models import Max, Sum
from django.utils import timezone

from core.models import ApprovableModel, ApprovalError, AuditedModel
from core.numbering import next_document_number
from projects.models import Project
from costcontrol.models import CostEntry


def money(value):
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class SubcontractError(Exception):
    pass

PERCENT = dict(
    max_digits=5, decimal_places=2,
    validators=[MinValueValidator(0), MaxValueValidator(100)],
)
RATING = dict(validators=[MinValueValidator(1), MaxValueValidator(5)])


class Subcontractor(AuditedModel):
    STATUS = [
        ("active", "Active"),
        ("suspended", "Suspended"),
        ("inactive", "Inactive"),
    ]

    subcontractor_number = models.CharField(max_length=30, unique=True, editable=False)
    name = models.CharField("Company name", max_length=200)
    trade = models.CharField("Trade specialisation", max_length=100)
    approved_categories = models.TextField("Approved work categories", blank=True)
    contact_person = models.CharField(max_length=150, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    address = models.TextField(blank=True)
    kra_pin = models.CharField("KRA PIN", max_length=20, blank=True)
    vat_registered = models.BooleanField(default=False)
    licence_number = models.CharField(max_length=60, blank=True)
    licence_expiry = models.DateField(null=True, blank=True)
    insurance_provider = models.CharField(max_length=100, blank=True)
    insurance_expiry = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="active")
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["name"]

    def save(self, *args, **kwargs):
        if not self.subcontractor_number:
            self.subcontractor_number = next_document_number("SUB")
        super().save(*args, **kwargs)

    def compliance_issues(self):
        today = timezone.localdate()
        issues = []
        if self.licence_expiry and self.licence_expiry < today:
            issues.append(f"Licence expired on {self.licence_expiry:%d %b %Y}")
        if self.insurance_expiry and self.insurance_expiry < today:
            issues.append(f"Insurance expired on {self.insurance_expiry:%d %b %Y}")
        if self.pk:
            for doc in self.documents.all():
                if doc.expiry_date and doc.expiry_date < today:
                    issues.append(
                        f"{doc.get_doc_type_display()} expired on {doc.expiry_date:%d %b %Y}"
                    )
        return issues

    @property
    def average_rating(self):
        ratings = [
            e.average
            for e in SubcontractorEvaluation.objects.filter(subcontract__subcontractor=self)
        ]
        if not ratings:
            return None
        return (sum(ratings) / len(ratings)).quantize(Decimal("0.1"))

    def __str__(self):
        return f"{self.subcontractor_number} - {self.name}"


class SubcontractorBankAccount(AuditedModel):
    subcontractor = models.ForeignKey(
        Subcontractor, on_delete=models.CASCADE, related_name="bank_accounts"
    )
    bank_name = models.CharField(max_length=150)
    branch = models.CharField(max_length=150, blank=True)
    account_name = models.CharField(max_length=200)
    account_number = models.CharField(max_length=50)
    mobile_money_number = models.CharField(max_length=30, blank=True)

    class Meta:
        verbose_name = "Subcontractor bank / payment detail"
        verbose_name_plural = "Subcontractor bank / payment details"

    def __str__(self):
        return f"{self.subcontractor.name} - {self.bank_name}"


class SubcontractorDocument(AuditedModel):
    TYPES = [
        ("registration", "Business registration"),
        ("tax", "Tax compliance certificate"),
        ("insurance", "Insurance certificate"),
        ("licence", "Licence"),
        ("safety", "Safety record"),
        ("other", "Other"),
    ]

    subcontractor = models.ForeignKey(
        Subcontractor, on_delete=models.CASCADE, related_name="documents"
    )
    doc_type = models.CharField("Type", max_length=15, choices=TYPES)
    title = models.CharField(max_length=150, blank=True)
    file = models.FileField(upload_to="subcontractor_docs/")
    expiry_date = models.DateField(null=True, blank=True)

    def __str__(self):
        return self.title or self.get_doc_type_display()


class Subcontract(ApprovableModel):
    STATUS = [
        ("draft", "Draft"),
        ("submitted", "Submitted for approval"),
        ("approved", "Approved (active)"),
        ("rejected", "Rejected"),
        ("completed", "Completed"),
        ("terminated", "Terminated"),
    ]
    approval_permission = "subcontractors.approve_subcontract"

    subcontract_number = models.CharField(max_length=30, unique=True, editable=False)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="subcontracts")
    subcontractor = models.ForeignKey(
        Subcontractor, on_delete=models.PROTECT, related_name="subcontracts"
    )
    title = models.CharField(max_length=200)
    scope = models.TextField("Scope of work")
    contract_amount = models.DecimalField(
        "Contract amount (excl. VAT)", max_digits=15, decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    retention_percent = models.DecimalField(
        default=10, help_text="Check against the signed agreement.", **PERCENT
    )
    vat_percent = models.DecimalField("VAT percent", default=16, **PERCENT)
    withholding_tax_percent = models.DecimalField(
        default=0, help_text="Confirm the rate with your accountant.", **PERCENT
    )
    payment_terms_days = models.PositiveSmallIntegerField(default=30)
    start_date = models.DateField()
    completion_date = models.DateField()
    signed_agreement = models.FileField(upload_to="subcontracts/", blank=True)
    closure_note = models.CharField(
        "Reason for termination or closing note", max_length=250, blank=True
    )
    status = models.CharField(max_length=12, choices=STATUS, default="draft")

    class Meta:
        ordering = ["-created_at"]
        permissions = [
            ("approve_subcontract", "Can approve and reject subcontracts"),
            ("close_subcontract", "Can complete or terminate subcontracts"),
        ]

    @property
    def is_editable(self):
        return self.status in ("draft", "rejected")

    @property
    def milestones_total(self):
        return sum(
            (m.amount for m in self.milestones.filter(is_variation=False)), Decimal("0")
        )

    @property
    def variations_total(self):
        return sum(
            (v.amount for v in self.variations.filter(status="approved")), Decimal("0")
        )

    @property
    def revised_amount(self):
        return self.contract_amount + self.variations_total

    def clean(self):
        errors = {}
        if self.start_date and self.completion_date and self.completion_date < self.start_date:
            errors["completion_date"] = "Completion cannot be before the start date."
        if self.status in ("draft", "rejected"):
            if self.project_id and self.project.status not in ("awarded", "active"):
                errors["project"] = "Subcontracts need an awarded or active project."
            if self.subcontractor_id:
                if self.subcontractor.status != "active":
                    errors["subcontractor"] = "This subcontractor is not active."
                elif self.vat_percent > 0 and not self.subcontractor.vat_registered:
                    errors["vat_percent"] = (
                        "This subcontractor is not VAT-registered. Set VAT to 0."
                    )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self.subcontract_number:
            self.subcontract_number = next_document_number("SCT")
        super().save(*args, **kwargs)

    def submit(self, user):
        problems = []
        problems += [f"Compliance: {i}." for i in self.subcontractor.compliance_issues()]
        if not self.signed_agreement:
            problems.append("Upload the signed agreement.")
        if not self.milestones.exists():
            problems.append("Add the payment milestones.")
        elif self.milestones_total != self.contract_amount:
            problems.append(
                f"The milestones add up to {self.milestones_total:,.2f} but the contract "
                f"amount is {self.contract_amount:,.2f}."
            )
        if problems:
            raise ApprovalError(" ".join(problems))
        super().submit(user)

    def __str__(self):
        return f"{self.subcontract_number} - {self.subcontractor.name}"
    @property
    def certified_total(self):
        return sum(
            (a.amount_payable for a in self.applications.filter(status="approved")),
            Decimal("0"),
        )

    @property
    def paid_total(self):
        total = SubcontractPayment.objects.filter(
            application__subcontract=self
        ).aggregate(t=Sum("amount"))["t"]
        return total or Decimal("0")

    @property
    def outstanding_balance(self):
        return self.certified_total - self.paid_total

    @property
    def retention_held(self):
        return sum(
            (a.retention_this_period - a.retention_released
             for a in self.applications.filter(status="approved")),
            Decimal("0"),
        )

    def open_applications(self):
        return self.applications.filter(status__in=("draft", "submitted", "rejected"))

    def complete(self, user):
        if self.status != "approved":
            raise SubcontractError("Only an active subcontract can be completed.")
        if self.open_applications().exists():
            raise SubcontractError("Finish or remove the open payment application first.")
        last = self.applications.filter(status="approved").order_by("-sequence").first()
        if last is None:
            raise SubcontractError("No valuation has been certified yet.")
        done = {l.milestone_id: l.cumulative_percent for l in last.lines.all()}
        short = [m.description for m in self.milestones.all() if done.get(m.pk, 0) < 100]
        if short:
            raise SubcontractError("Not yet valued at 100%: " + "; ".join(short))
        self.status = "completed"
        self.updated_by = user
        self.save()

    def terminate(self, user):
        if self.status != "approved":
            raise SubcontractError("Only an active subcontract can be terminated.")
        if not self.closure_note.strip():
            raise SubcontractError("Enter the reason in the closing note and save first.")
        if self.open_applications().exists():
            raise SubcontractError("Finish or remove the open payment application first.")
        self.status = "terminated"
        self.updated_by = user
        self.save()


class SubcontractVariation(ApprovableModel):
    STATUS = [
        ("draft", "Draft"),
        ("submitted", "Submitted for approval"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
    ]
    approval_permission = "subcontractors.approve_subcontractvariation"

    variation_number = models.CharField(max_length=30, unique=True, editable=False)
    subcontract = models.ForeignKey(
        Subcontract, on_delete=models.PROTECT, related_name="variations"
    )
    description = models.CharField(max_length=250)
    reason = models.TextField(blank=True)
    amount = models.DecimalField(
        "Amount (excl. VAT)", max_digits=15, decimal_places=2,
        help_text="Positive for extra work, negative for an omission.",
    )
    status = models.CharField(max_length=10, choices=STATUS, default="draft")

    class Meta:
        ordering = ["-created_at"]
        permissions = [
            ("approve_subcontractvariation", "Can approve and reject subcontract variations"),
        ]

    @property
    def is_editable(self):
        return self.status in ("draft", "rejected")

    def clean(self):
        if self.amount == 0:
            raise ValidationError({"amount": "The amount cannot be zero."})

    def save(self, *args, **kwargs):
        if not self.variation_number:
            self.variation_number = next_document_number("SVR")
        super().save(*args, **kwargs)

    def submit(self, user):
        if self.subcontract.status != "approved":
            raise ApprovalError("Variations can only be added to an approved subcontract.")
        super().submit(user)

    def approve(self, user, comment=""):
        with transaction.atomic():
            contract = Subcontract.objects.select_for_update().get(pk=self.subcontract_id)
            if contract.status != "approved":
                raise ApprovalError("The subcontract is not active.")
            if contract.revised_amount + self.amount <= 0:
                raise ApprovalError(
                    "This variation would take the subcontract value to zero or below."
                )
            super().approve(user, comment)
            last = contract.milestones.aggregate(m=Max("sort_order"))["m"] or 0
            SubcontractMilestone.objects.create(
                subcontract=contract,
                description=f"{self.variation_number}: {self.description}"[:200],
                amount=self.amount,
                sort_order=last + 10,
                is_variation=True,
                variation=self,
                created_by=user,
                updated_by=user,
            )

    def __str__(self):
        return f"{self.variation_number} ({self.amount:,.2f})"


class SubcontractMilestone(AuditedModel):
    subcontract = models.ForeignKey(
        Subcontract, on_delete=models.CASCADE, related_name="milestones"
    )
    description = models.CharField(max_length=200)
    due_date = models.DateField(null=True, blank=True)
    amount = models.DecimalField("Amount (excl. VAT)", max_digits=15, decimal_places=2)
    sort_order = models.PositiveIntegerField(default=0)
    is_variation = models.BooleanField(default=False, editable=False)
    variation = models.ForeignKey(
        SubcontractVariation, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )

    class Meta:
        ordering = ["sort_order", "id"]

    def clean(self):
        if not self.is_variation and self.amount is not None and self.amount <= 0:
            raise ValidationError({"amount": "The amount must be above zero."})

    def __str__(self):
        return f"{self.description} ({self.amount:,.2f})"


class SubcontractorEvaluation(AuditedModel):
    subcontract = models.ForeignKey(
        Subcontract, on_delete=models.PROTECT, related_name="evaluations"
    )
    evaluation_date = models.DateField(default=timezone.localdate)
    quality_rating = models.PositiveSmallIntegerField(**RATING)
    timeliness_rating = models.PositiveSmallIntegerField(**RATING)
    safety_rating = models.PositiveSmallIntegerField(**RATING)
    cooperation_rating = models.PositiveSmallIntegerField(**RATING)
    comments = models.TextField(blank=True)

    class Meta:
        ordering = ["-evaluation_date"]

    @property
    def average(self):
        total = (
            self.quality_rating + self.timeliness_rating
            + self.safety_rating + self.cooperation_rating
        )
        return Decimal(total) / 4

    def __str__(self):
        return f"{self.subcontract} - {self.evaluation_date}"
FIGURE_FIELDS = (
    "gross_to_date", "work_this_period", "retention_this_period",
    "vat_amount", "withholding_tax_amount", "amount_payable", "cost_amount",
)


class SubcontractApplication(ApprovableModel):
    STATUS = [
        ("draft", "Draft"),
        ("submitted", "Submitted for approval"),
        ("approved", "Certified"),
        ("rejected", "Rejected"),
    ]
    approval_permission = "subcontractors.approve_subcontractapplication"

    application_number = models.CharField(max_length=30, unique=True, editable=False)
    subcontract = models.ForeignKey(
        Subcontract, on_delete=models.PROTECT, related_name="applications"
    )
    sequence = models.PositiveIntegerField(default=0, editable=False)
    period_end = models.DateField("Valuation date", default=timezone.localdate)
    invoice_number = models.CharField("Subcontractor's invoice number", max_length=60, blank=True)
    invoice_date = models.DateField(null=True, blank=True)
    deductions = models.DecimalField(
        "Deductions this period", max_digits=15, decimal_places=2,
        default=0, validators=[MinValueValidator(0)],
        help_text="For example materials supplied by us, or penalties.",
    )
    deductions_note = models.CharField(max_length=200, blank=True)
    retention_released = models.DecimalField(
        max_digits=15, decimal_places=2, default=0, validators=[MinValueValidator(0)],
        help_text="Only after the subcontract is completed.",
    )
    remarks = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="draft")

    # figures frozen when the application is certified
    gross_to_date = models.DecimalField(max_digits=15, decimal_places=2, default=0, editable=False)
    work_this_period = models.DecimalField(max_digits=15, decimal_places=2, default=0, editable=False)
    retention_this_period = models.DecimalField(max_digits=15, decimal_places=2, default=0, editable=False)
    vat_amount = models.DecimalField(max_digits=15, decimal_places=2, default=0, editable=False)
    withholding_tax_amount = models.DecimalField(max_digits=15, decimal_places=2, default=0, editable=False)
    amount_payable = models.DecimalField(max_digits=15, decimal_places=2, default=0, editable=False)
    cost_amount = models.DecimalField(max_digits=15, decimal_places=2, default=0, editable=False)
    cost_entry = models.ForeignKey(
        "costcontrol.CostEntry", null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )

    class Meta:
        ordering = ["subcontract", "sequence"]
        unique_together = ("subcontract", "sequence")
        verbose_name = "Subcontract payment application"
        permissions = [
            ("approve_subcontractapplication", "Can certify subcontract payment applications"),
        ]

    @property
    def is_editable(self):
        return self.status in ("draft", "rejected")

    def previous_approved(self):
        return (
            SubcontractApplication.objects.filter(
                subcontract_id=self.subcontract_id, status="approved"
            ).exclude(pk=self.pk).order_by("-sequence").first()
        )

    def retention_held_before(self):
        approved = SubcontractApplication.objects.filter(
            subcontract_id=self.subcontract_id, status="approved"
        ).exclude(pk=self.pk)
        return sum(
            (a.retention_this_period - a.retention_released for a in approved),
            Decimal("0"),
        )

    def compute(self):
        sub = self.subcontract
        gross = sum(
            (money(l.milestone.amount * l.cumulative_percent / 100)
             for l in self.lines.select_related("milestone")),
            Decimal("0"),
        )
        previous = self.previous_approved()
        work = gross - (previous.gross_to_date if previous else Decimal("0"))
        retention = money(work * sub.retention_percent / 100)
        base = work - self.deductions
        vat = money(base * sub.vat_percent / 100)
        wht = money(base * sub.withholding_tax_percent / 100)
        payable = work - retention - self.deductions + self.retention_released + vat - wht
        return {
            "gross_to_date": gross,
            "work_this_period": work,
            "retention_this_period": retention,
            "vat_amount": vat,
            "withholding_tax_amount": wht,
            "amount_payable": payable,
            "cost_amount": base,
        }

    def figures(self):
        if self.status == "approved":
            return {name: getattr(self, name) for name in FIGURE_FIELDS}
        return self.compute()

    def problems(self):
        problems = []
        sub = self.subcontract
        previous = self.previous_approved()
        floor = {}
        if previous:
            floor = {l.milestone_id: l.cumulative_percent for l in previous.lines.all()}
        for line in self.lines.select_related("milestone"):
            minimum = floor.get(line.milestone_id, Decimal("0"))
            if line.cumulative_percent < minimum:
                problems.append(
                    f"{line.milestone.description}: cannot be below the "
                    f"{minimum}% already certified."
                )
        if self.retention_released > 0:
            if sub.status != "completed":
                problems.append("Retention can be released only after the subcontract is completed.")
            held = self.retention_held_before()
            if self.retention_released > held:
                problems.append(f"Only {held:,.2f} of retention is held.")
        figures = self.compute()
        if figures["amount_payable"] < 0:
            problems.append("The deductions are more than the value due.")
        if (
            figures["work_this_period"] == 0
            and self.retention_released == 0
            and self.deductions == 0
        ):
            problems.append("There is nothing to certify: no new work and no retention release.")
        return problems

    def clean(self):
        errors = {}
        if self.subcontract_id:
            if self.subcontract.status not in ("approved", "completed", "terminated"):
                errors["subcontract"] = "The subcontract is not active."
            elif self._state.adding and SubcontractApplication.objects.filter(
                subcontract=self.subcontract,
                status__in=("draft", "submitted", "rejected"),
            ).exists():
                errors["subcontract"] = (
                    "There is already an open application. Finish or remove it first."
                )
        if self.period_end and self.period_end > timezone.localdate():
            errors["period_end"] = "The valuation date cannot be in the future."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            return super().save(*args, **kwargs)
        with transaction.atomic():
            Subcontract.objects.select_for_update().get(pk=self.subcontract_id)
            last = SubcontractApplication.objects.filter(
                subcontract_id=self.subcontract_id
            ).aggregate(m=Max("sequence"))["m"] or 0
            self.sequence = last + 1
            self.application_number = next_document_number("SPA")
            super().save(*args, **kwargs)
            previous = self.previous_approved()
            floor = {}
            if previous:
                floor = {l.milestone_id: l.cumulative_percent for l in previous.lines.all()}
            for milestone in self.subcontract.milestones.all():
                ApplicationLine.objects.create(
                    application=self, milestone=milestone,
                    cumulative_percent=floor.get(milestone.pk, Decimal("0")),
                    created_by=self.created_by, updated_by=self.updated_by,
                )

    def submit(self, user):
        problems = self.problems()
        if problems:
            raise ApprovalError(" ".join(problems))
        super().submit(user)

    def approve(self, user, comment=""):
        with transaction.atomic():
            sub = Subcontract.objects.select_for_update().get(pk=self.subcontract_id)
            problems = self.problems()
            if problems:
                raise ApprovalError(" ".join(problems))
            figures = self.compute()
            for name, value in figures.items():
                setattr(self, name, value)
            super().approve(user, comment)
            if figures["cost_amount"] != 0:
                entry = CostEntry.objects.create(
                    project=sub.project,
                    category="subcontract",
                    entry_date=min(self.period_end, timezone.localdate()),
                    description=f"{sub.subcontractor.name}: {self.application_number}",
                    reference=self.application_number,
                    amount=figures["cost_amount"],
                    created_by=user,
                    updated_by=user,
                )
                self.cost_entry = entry
                self.save(update_fields=["cost_entry", "updated_at"])

    @property
    def paid_total(self):
        total = self.payments.aggregate(t=Sum("amount"))["t"]
        return total or Decimal("0")

    @property
    def balance(self):
        return self.amount_payable - self.paid_total

    @property
    def payment_status(self):
        if self.status != "approved":
            return "-"
        if self.paid_total <= 0:
            return "Unpaid"
        return "Paid" if self.balance <= 0 else "Part paid"

    def __str__(self):
        return f"{self.application_number} (No. {self.sequence})"


class ApplicationLine(AuditedModel):
    application = models.ForeignKey(
        SubcontractApplication, on_delete=models.CASCADE, related_name="lines"
    )
    milestone = models.ForeignKey(
        SubcontractMilestone, on_delete=models.PROTECT, related_name="+"
    )
    cumulative_percent = models.DecimalField(
        "Cumulative % complete", max_digits=5, decimal_places=2, default=0,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )

    class Meta:
        unique_together = ("application", "milestone")

    @property
    def previous_percent(self):
        previous = self.application.previous_approved()
        if not previous:
            return Decimal("0")
        line = previous.lines.filter(milestone=self.milestone).first()
        return line.cumulative_percent if line else Decimal("0")

    @property
    def value_to_date(self):
        return money(self.milestone.amount * self.cumulative_percent / 100)

    def clean(self):
        if self.application_id and self.cumulative_percent < self.previous_percent:
            raise ValidationError({
                "cumulative_percent": f"Cannot be below the {self.previous_percent}% already certified."
            })

    def __str__(self):
        return f"{self.milestone.description}: {self.cumulative_percent}%"


class SubcontractPayment(AuditedModel):
    METHODS = [
        ("bank", "Bank transfer"),
        ("cheque", "Cheque"),
        ("mobile", "Mobile money"),
        ("cash", "Cash"),
    ]

    application = models.ForeignKey(
        SubcontractApplication, on_delete=models.PROTECT, related_name="payments"
    )
    payment_date = models.DateField(default=timezone.localdate)
    amount = models.DecimalField(
        max_digits=15, decimal_places=2,
        help_text="Use a minus sign to correct an earlier payment.",
    )
    method = models.CharField(max_length=10, choices=METHODS, default="bank")
    reference = models.CharField("Payment reference", max_length=60, blank=True)
    notes = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-payment_date", "-id"]

    def _bounds_problem(self, application):
        new_total = application.paid_total + self.amount
        if new_total > application.amount_payable:
            return f"This would pay more than the amount payable ({application.amount_payable:,.2f})."
        if new_total < 0:
            return "This would take the total paid below zero."
        return None

    def clean(self):
        errors = {}
        if self.amount == 0:
            errors["amount"] = "The amount cannot be zero."
        if self.payment_date and self.payment_date > timezone.localdate():
            errors["payment_date"] = "The date cannot be in the future."
        if self.application_id:
            if self.application.status != "approved":
                errors["application"] = "Only a certified application can be paid."
            elif self._state.adding and self.amount != 0:
                problem = self._bounds_problem(self.application)
                if problem:
                    errors["amount"] = problem
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("Payments cannot be changed. Record a correcting entry instead.")
        with transaction.atomic():
            application = SubcontractApplication.objects.select_for_update().get(
                pk=self.application_id
            )
            problem = self._bounds_problem(application)
            if problem:
                raise ValidationError(problem)
            super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Payments cannot be deleted.")

    def __str__(self):
        return f"{self.payment_date} {self.amount:,.2f}"