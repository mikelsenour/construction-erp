from django.db import models

from core.models import AuditedModel
from core.numbering import next_document_number


class Client(AuditedModel):
    TYPES = [
        ("individual", "Individual"),
        ("company", "Company"),
        ("institution", "Institution"),
        ("government", "Government"),
    ]
    STATUS = [
        ("active", "Active"),
        ("inactive", "Inactive"),
    ]

    client_number = models.CharField(max_length=30, unique=True, editable=False)
    name = models.CharField("Client / registered name", max_length=200)
    client_type = models.CharField(max_length=20, choices=TYPES, default="company")
    contact_person = models.CharField(max_length=150, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    postal_address = models.CharField(max_length=200, blank=True)
    billing_address = models.TextField(blank=True)
    kra_pin = models.CharField("KRA PIN", max_length=20, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="active")
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["name"]

    def save(self, *args, **kwargs):
        if not self.client_number:
            self.client_number = next_document_number("CLT")
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.client_number} - {self.name}"