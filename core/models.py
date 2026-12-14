from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db import models, transaction
from django.utils import timezone
from simple_history.models import HistoricalRecords


class AuditedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    history = HistoricalRecords(inherit=True)

    class Meta:
        abstract = True


class ApprovalError(Exception):
    pass


class ApprovalLog(models.Model):
    ACTIONS = [
        ("submitted", "Submitted"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
    ]

    content_type = models.ForeignKey(ContentType, on_delete=models.PROTECT)
    object_id = models.PositiveBigIntegerField()
    action = models.CharField(max_length=10, choices=ACTIONS)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    comment = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        indexes = [models.Index(fields=["content_type", "object_id"])]

    def __str__(self):
        return f"{self.action} by {self.user} at {self.created_at:%Y-%m-%d %H:%M}"


class ApprovableModel(AuditedModel):
    """Base for documents that go through approval.

    The model using it must have a `status` field whose choices include
    draft, submitted, approved and rejected, and must set
    `approval_permission`, e.g. "boq.approve_boq".
    """

    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    submitted_at = models.DateTimeField(null=True, blank=True, editable=False)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    decided_at = models.DateTimeField(null=True, blank=True, editable=False)
    decision_comment = models.TextField(blank=True, editable=False)

    approval_permission = None
    submit_from = ("draft", "rejected")

    class Meta:
        abstract = True

    def _record(self, action, user, comment=""):
        ApprovalLog.objects.create(
            content_type=ContentType.objects.get_for_model(self),
            object_id=self.pk,
            action=action,
            user=user,
            comment=comment,
        )

    def _check_can_decide(self, user):
        perm = self.approval_permission
        if not perm or not user.has_perm(perm):
            raise ApprovalError("You do not have permission to approve this document type.")
        if self.status != "submitted":
            raise ApprovalError("Only a submitted document can be approved or rejected.")
        allow_self = getattr(settings, "ALLOW_SELF_APPROVAL", False)
        if self.submitted_by_id == user.id and not allow_self:
            raise ApprovalError("You cannot approve or reject a document you submitted yourself.")

    @transaction.atomic
    def submit(self, user):
        if self.status not in self.submit_from:
            raise ApprovalError("This document cannot be submitted in its current state.")
        self.status = "submitted"
        self.submitted_by = user
        self.submitted_at = timezone.now()
        self.decided_by = None
        self.decided_at = None
        self.decision_comment = ""
        self.updated_by = user
        self.save()
        self._record("submitted", user)

    @transaction.atomic
    def approve(self, user, comment=""):
        self._check_can_decide(user)
        self.status = "approved"
        self.decided_by = user
        self.decided_at = timezone.now()
        self.decision_comment = comment
        self.updated_by = user
        self.save()
        self._record("approved", user, comment)

    @transaction.atomic
    def reject(self, user, comment=""):
        self._check_can_decide(user)
        if not comment.strip():
            raise ApprovalError("A reason is required when rejecting.")
        self.status = "rejected"
        self.decided_by = user
        self.decided_at = timezone.now()
        self.decision_comment = comment
        self.updated_by = user
        self.save()
        self._record("rejected", user, comment)


class Company(AuditedModel):
    MONTHS = [
        (1, "January"), (2, "February"), (3, "March"), (4, "April"),
        (5, "May"), (6, "June"), (7, "July"), (8, "August"),
        (9, "September"), (10, "October"), (11, "November"), (12, "December"),
    ]

    name = models.CharField(max_length=200)
    logo = models.ImageField(upload_to="company/", blank=True)
    registration_number = models.CharField(max_length=100, blank=True)
    kra_pin = models.CharField("KRA PIN", max_length=20, blank=True)
    vat_number = models.CharField(max_length=50, blank=True)
    physical_address = models.TextField(blank=True)
    postal_address = models.CharField(max_length=200, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    website = models.URLField(blank=True)
    currency_code = models.CharField(max_length=3, default="KES")
    financial_year_start_month = models.PositiveSmallIntegerField(
        choices=MONTHS, default=1
    )
    quotation_threshold = models.DecimalField(
        "Quotation required from order value of",
        max_digits=14, decimal_places=2, default=100000,
        help_text="Purchases at or above this value need a quotation comparison.",
    )
    minimum_quotations = models.PositiveSmallIntegerField(
        default=3,
        help_text="Fewer complete quotations than this need a written explanation.",
    )

    class Meta:
        verbose_name = "Company profile"
        verbose_name_plural = "Company profile"

    def __str__(self):
        return self.name
    standard_hours_per_day = models.PositiveSmallIntegerField(default=8)
    working_days_per_month = models.PositiveSmallIntegerField(
        default=26, help_text="Used to price overtime for monthly-salaried staff."
    )


class DocumentSequence(models.Model):
    code = models.CharField(max_length=10, unique=True)
    name = models.CharField(max_length=100)
    prefix = models.CharField(max_length=10)
    next_number = models.PositiveIntegerField(default=1)
    padding = models.PositiveSmallIntegerField(default=4)
    include_year = models.BooleanField(default=True)
    reset_yearly = models.BooleanField(default=True)
    last_year = models.PositiveSmallIntegerField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} - {self.name}"