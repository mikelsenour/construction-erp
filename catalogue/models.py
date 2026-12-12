from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models

from core.models import AuditedModel
from core.numbering import next_document_number
from suppliers.models import Supplier


class Unit(models.Model):
    code = models.CharField(max_length=10, unique=True)
    name = models.CharField(max_length=50)

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} ({self.name})"


class MaterialCategory(models.Model):
    name = models.CharField(max_length=100, unique=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "Material categories"

    def __str__(self):
        return self.name
    is_safety = models.BooleanField(
        "Safety and first aid items", default=False,
        help_text="Items in this category are charged to the Health and safety budget.",
    )


class Material(AuditedModel):
    material_code = models.CharField(max_length=30, unique=True, editable=False)
    name = models.CharField(max_length=200)
    category = models.ForeignKey(
        MaterialCategory, on_delete=models.PROTECT, related_name="materials"
    )
    description = models.TextField("Description and technical specification", blank=True)
    unit = models.ForeignKey(Unit, on_delete=models.PROTECT, related_name="+")
    preferred_suppliers = models.ManyToManyField(
        Supplier, blank=True, related_name="preferred_for"
    )
    standard_rate = models.DecimalField(
        max_digits=14, decimal_places=2, default=0, validators=[MinValueValidator(0)]
    )
    latest_purchase_rate = models.DecimalField(
        max_digits=14, decimal_places=2, default=0, editable=False
    )
    minimum_stock_level = models.DecimalField(
        max_digits=14, decimal_places=3, default=0, validators=[MinValueValidator(0)]
    )
    reorder_level = models.DecimalField(
        "Reorder threshold", max_digits=14, decimal_places=3,
        default=0, validators=[MinValueValidator(0)],
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def clean(self):
        if self.reorder_level < self.minimum_stock_level:
            raise ValidationError(
                {"reorder_level": "The reorder threshold should not be below the minimum stock level."}
            )

    def save(self, *args, **kwargs):
        if not self.material_code:
            self.material_code = next_document_number("MAT")
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.material_code} - {self.name}"