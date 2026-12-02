from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models

from clients.models import Client
from core.models import AuditedModel
from core.numbering import next_document_number


class Project(AuditedModel):
    TYPES = [
        ("residential", "Residential"),
        ("commercial", "Commercial"),
        ("institutional", "Institutional"),
        ("industrial", "Industrial"),
        ("civil", "Civil works"),
    ]
    STATUS = [
        ("proposed", "Proposed"),
        ("tendering", "Tendering"),
        ("awarded", "Awarded"),
        ("active", "Active"),
        ("suspended", "Suspended"),
        ("completed", "Completed"),
        ("cancelled", "Cancelled"),
    ]

    project_number = models.CharField(max_length=30, unique=True, editable=False)
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    client = models.ForeignKey(
        Client, on_delete=models.PROTECT, related_name="projects"
    )
    contract_reference = models.CharField(max_length=100, blank=True)
    site_address = models.TextField("Site address and location", blank=True)
    project_type = models.CharField(max_length=20, choices=TYPES)
    project_manager = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True, blank=True,
        on_delete=models.PROTECT,
        related_name="managed_projects",
    )
    contract_sum = models.DecimalField(
        "Original contract sum", max_digits=15, decimal_places=2,
        default=0, validators=[MinValueValidator(0)],
    )
    approved_budget = models.DecimalField(
        max_digits=15, decimal_places=2,
        default=0, validators=[MinValueValidator(0)],
    )
    planned_start = models.DateField(null=True, blank=True)
    planned_completion = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=15, choices=STATUS, default="proposed")

    class Meta:
        ordering = ["-created_at"]

    def clean(self):
        if (
            self.planned_start
            and self.planned_completion
            and self.planned_completion < self.planned_start
        ):
            raise ValidationError(
                {"planned_completion": "Completion date cannot be before the start date."}
            )

    def save(self, *args, **kwargs):
        if not self.project_number:
            self.project_number = next_document_number("PRJ")
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.project_number} - {self.name}"


class ProjectMember(models.Model):
    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="members"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    position = models.CharField(max_length=100, blank=True)

    class Meta:
        unique_together = ("project", "user")

    def __str__(self):
        return f"{self.user} on {self.project.project_number}"