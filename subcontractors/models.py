from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.db.models import Max
from django.utils import timezone

from core.models import ApprovableModel, ApprovalError, AuditedModel
from core.numbering import next_document_number
from projects.models import Project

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
    status = models.CharField(max_length=12, choices=STATUS, default="draft")

    class Meta:
        ordering = ["-created_at"]
        permissions = [("approve_subcontract", "Can approve and reject subcontracts")]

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