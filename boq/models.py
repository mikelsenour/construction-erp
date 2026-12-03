from decimal import ROUND_HALF_UP, Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.db.models import Sum

from core.models import ApprovableModel, AuditedModel
from core.numbering import next_document_number
from projects.models import Project

ZERO = Decimal("0")


def money(value):
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


PERCENT = dict(
    max_digits=5,
    decimal_places=2,
    validators=[MinValueValidator(0), MaxValueValidator(100)],
)


class BOQ(ApprovableModel):
    STATUS = [
        ("draft", "Draft"),
        ("submitted", "Submitted for approval"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
        ("superseded", "Superseded"),
    ]
    approval_permission = "boq.approve_boq"

    boq_number = models.CharField(max_length=30, unique=True, editable=False)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="boqs")
    revision = models.PositiveSmallIntegerField(default=1)
    title = models.CharField(max_length=200)
    status = models.CharField(max_length=12, choices=STATUS, default="draft")
    discount_percent = models.DecimalField(default=0, **PERCENT)
    contingency_percent = models.DecimalField(default=0, **PERCENT)
    vat_percent = models.DecimalField("VAT percent", default=16, **PERCENT)

    class Meta:
        verbose_name = "Bill of quantities"
        verbose_name_plural = "Bills of quantities"
        ordering = ["project", "revision"]
        unique_together = ("project", "revision")
        permissions = [("approve_boq", "Can approve and reject BOQs")]

    def save(self, *args, **kwargs):
        if not self.boq_number:
            self.boq_number = next_document_number("BOQ")
        super().save(*args, **kwargs)
        if self.status == "approved":
            # Only one approved revision per project at a time
            others = BOQ.objects.filter(
                project=self.project, status="approved"
            ).exclude(pk=self.pk)
            for other in others:
                other.status = "superseded"
                other.updated_by = self.updated_by
                other.save()

    @transaction.atomic
    def create_revision(self, user):
        """Copy this BOQ into a new draft revision."""
        latest = BOQ.objects.filter(project=self.project).aggregate(
            m=models.Max("revision")
        )["m"]
        new = BOQ.objects.create(
            project=self.project,
            revision=latest + 1,
            title=self.title,
            status="draft",
            discount_percent=self.discount_percent,
            contingency_percent=self.contingency_percent,
            vat_percent=self.vat_percent,
            created_by=user,
            updated_by=user,
        )
        for section in self.sections.all():
            new_section = BOQSection.objects.create(
                boq=new,
                number=section.number,
                title=section.title,
                sort_order=section.sort_order,
                created_by=user,
                updated_by=user,
            )
            for item in section.items.all():
                BOQItem.objects.create(
                    section=new_section,
                    item_number=item.item_number,
                    description=item.description,
                    unit=item.unit,
                    quantity=item.quantity,
                    rate=item.rate,
                    is_provisional=item.is_provisional,
                    sort_order=item.sort_order,
                    created_by=user,
                    updated_by=user,
                )
        return new

    def __str__(self):
        return f"{self.boq_number} - {self.project.project_number} Rev {self.revision}"

    # ----- totals -----
    def _sum(self, **filters):
        if not self.pk:
            return ZERO
        total = BOQItem.objects.filter(section__boq=self, **filters).aggregate(
            t=Sum("amount")
        )["t"]
        return total or ZERO

    @property
    def measured_total(self):
        return self._sum(is_provisional=False)

    @property
    def provisional_total(self):
        return self._sum(is_provisional=True)

    @property
    def subtotal(self):
        return self.measured_total + self.provisional_total

    @property
    def discount_amount(self):
        return money(self.subtotal * self.discount_percent / 100)

    @property
    def contingency_amount(self):
        return money(
            (self.subtotal - self.discount_amount) * self.contingency_percent / 100
        )

    @property
    def total_before_vat(self):
        return self.subtotal - self.discount_amount + self.contingency_amount

    @property
    def vat_amount(self):
        return money(self.total_before_vat * self.vat_percent / 100)

    @property
    def grand_total(self):
        return self.total_before_vat + self.vat_amount


class BOQSection(AuditedModel):
    boq = models.ForeignKey(BOQ, on_delete=models.CASCADE, related_name="sections")
    number = models.CharField(max_length=10)
    title = models.CharField(max_length=200)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]
        unique_together = ("boq", "number")

    @property
    def total(self):
        if not self.pk:
            return ZERO
        return self.items.aggregate(t=Sum("amount"))["t"] or ZERO

    def __str__(self):
        return f"{self.number} {self.title}"
    @property
    def is_editable(self):
        return self.status in ("draft", "rejected")


class BOQItem(AuditedModel):
    section = models.ForeignKey(
        BOQSection, on_delete=models.CASCADE, related_name="items"
    )
    item_number = models.CharField(max_length=20)
    description = models.TextField()
    unit = models.CharField(max_length=20)
    quantity = models.DecimalField(
        max_digits=14, decimal_places=3, default=0, validators=[MinValueValidator(0)]
    )
    rate = models.DecimalField(
        max_digits=14, decimal_places=2, default=0, validators=[MinValueValidator(0)]
    )
    amount = models.DecimalField(
        max_digits=16, decimal_places=2, default=0, editable=False
    )
    is_provisional = models.BooleanField("Provisional sum", default=False)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def save(self, *args, **kwargs):
        self.amount = money(self.quantity * self.rate)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.item_number} {self.description[:40]}"