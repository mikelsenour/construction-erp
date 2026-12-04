from django.db import models

from core.models import AuditedModel
from core.numbering import next_document_number


class Supplier(AuditedModel):
    CATEGORIES = [
        ("materials", "Building materials"),
        ("hardware", "Hardware and tools"),
        ("plant_hire", "Plant and equipment hire"),
        ("transport", "Transport and haulage"),
        ("fuel", "Fuel and lubricants"),
        ("services", "Professional or other services"),
        ("other", "Other"),
    ]
    STATUS = [
        ("active", "Active"),
        ("on_hold", "On hold"),
        ("inactive", "Inactive"),
    ]

    supplier_number = models.CharField(max_length=30, unique=True, editable=False)
    name = models.CharField("Supplier / business name", max_length=200)
    category = models.CharField(max_length=20, choices=CATEGORIES, default="materials")
    supplies = models.TextField("Materials or services supplied", blank=True)
    contact_person = models.CharField(max_length=150, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    address = models.TextField(blank=True)
    kra_pin = models.CharField("KRA PIN", max_length=20, blank=True)
    vat_registered = models.BooleanField(default=False)
    payment_terms_days = models.PositiveSmallIntegerField(
        default=30, help_text="Days to pay after invoice. 0 means cash on delivery."
    )
    status = models.CharField(max_length=10, choices=STATUS, default="active")
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["name"]

    def save(self, *args, **kwargs):
        if not self.supplier_number:
            self.supplier_number = next_document_number("SUP")
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.supplier_number} - {self.name}"


class SupplierBankAccount(AuditedModel):
    supplier = models.ForeignKey(
        Supplier, on_delete=models.CASCADE, related_name="bank_accounts"
    )
    bank_name = models.CharField(max_length=150)
    branch = models.CharField(max_length=150, blank=True)
    account_name = models.CharField(max_length=200)
    account_number = models.CharField(max_length=50)
    mobile_money_number = models.CharField(max_length=30, blank=True)

    class Meta:
        verbose_name = "Supplier bank / payment detail"
        verbose_name_plural = "Supplier bank / payment details"

    def __str__(self):
        return f"{self.supplier.name} - {self.bank_name}"