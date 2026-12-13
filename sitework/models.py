from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.utils import timezone

from core.models import ApprovableModel, ApprovalError, AuditedModel
from core.numbering import next_document_number
from planning.models import Activity
from projects.models import Project


class SiteDiary(ApprovableModel):
    WEATHER = [
        ("sunny", "Sunny"),
        ("cloudy", "Cloudy"),
        ("light_rain", "Light rain"),
        ("heavy_rain", "Heavy rain"),
        ("windy", "Windy"),
        ("other", "Other"),
    ]
    STATUS = [
        ("draft", "Draft"),
        ("submitted", "Submitted for approval"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
    ]
    approval_permission = "sitework.approve_sitediary"

    diary_number = models.CharField(max_length=30, unique=True, editable=False)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="diaries")
    diary_date = models.DateField(default=timezone.localdate)
    reported_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.PROTECT, related_name="+",
        help_text="Leave blank to use yourself.",
    )
    weather = models.CharField(max_length=12, choices=WEATHER, default="sunny")
    activities_summary = models.TextField("Site activities performed", blank=True)
    visitors_inspections = models.TextField("Visitors and inspections", blank=True)
    delays = models.TextField("Delays, disruptions and reasons", blank=True)
    instructions = models.TextField("Instructions received and issued", blank=True)
    remarks = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="draft")

    class Meta:
        ordering = ["-diary_date"]
        unique_together = ("project", "diary_date")
        verbose_name = "Daily site diary"
        verbose_name_plural = "Daily site diaries"
        permissions = [("approve_sitediary", "Can approve and reject site diaries")]

    @property
    def is_editable(self):
        return self.status in ("draft", "rejected")

    def clean(self):
        errors = {}
        if self.status in ("draft", "rejected"):
            if self.project_id and self.project.status != "active":
                errors["project"] = "Diaries can only be kept for active projects."
            if self.diary_date and self.diary_date > timezone.localdate():
                errors["diary_date"] = "The diary date cannot be in the future."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self.diary_number:
            self.diary_number = next_document_number("DSD")
        super().save(*args, **kwargs)

    def progress_problems(self):
        problems = []
        for line in self.progress_lines.select_related("activity"):
            activity = line.activity
            if activity.project_id != self.project_id:
                problems.append(f"{activity.code} belongs to another project.")
            elif activity.actual_finish:
                problems.append(f"{activity.code} is already marked complete.")
            elif (
                activity.planned_quantity > 0
                and activity.completed_quantity + line.quantity_done
                > activity.planned_quantity
            ):
                problems.append(
                    f"{activity.code} {activity.name}: this would take completed work "
                    f"above the planned {activity.planned_quantity:,.3f}. "
                    f"Revise the plan first."
                )

            from quality.models import InspectionRequest

            latest = InspectionRequest.objects.filter(
                activity=activity, hold_point=True
            ).order_by("-id").first()
            if latest and latest.status != "approved":
                problems.append(
                    f"{activity.code}: hold-point inspection {latest.request_number} "
                    f"is not approved."
                )
        return problems

    def submit(self, user):
        problems = []
        if not self.activities_summary.strip():
            problems.append("Describe the site activities performed.")
        problems += self.progress_problems()
        if problems:
            raise ApprovalError(" ".join(problems))
        super().submit(user)

    def approve(self, user, comment=""):
        with transaction.atomic():
            problems = self.progress_problems()
            if problems:
                raise ApprovalError(" ".join(problems))
            super().approve(user, comment)
            for line in self.progress_lines.all():
                activity = Activity.objects.select_for_update().get(pk=line.activity_id)
                if activity.project_id != self.project_id:
                    raise ApprovalError(f"{activity.code} belongs to another project.")
                if activity.actual_finish:
                    raise ApprovalError(f"{activity.code} is already marked complete.")
                new_total = activity.completed_quantity + line.quantity_done
                if activity.planned_quantity > 0 and new_total > activity.planned_quantity:
                    raise ApprovalError(
                        f"{activity.code}: completed work would exceed the planned quantity."
                    )
                activity.completed_quantity = new_total
                if activity.actual_start is None:
                    activity.actual_start = self.diary_date
                if line.mark_complete:
                    activity.actual_finish = self.diary_date
                activity.updated_by = user
                activity.save(
                    update_fields=[
                        "completed_quantity", "actual_start", "actual_finish",
                        "updated_by", "updated_at",
                    ]
                )

    def __str__(self):
        return f"{self.diary_number} - {self.project.project_number} - {self.diary_date}"


class DiaryProgressLine(AuditedModel):
    diary = models.ForeignKey(
        SiteDiary, on_delete=models.CASCADE, related_name="progress_lines"
    )
    activity = models.ForeignKey(Activity, on_delete=models.PROTECT, related_name="+")
    location = models.CharField("Work location", max_length=100, blank=True)
    quantity_done = models.DecimalField(
        "Quantity done today", max_digits=14, decimal_places=3,
        default=0, validators=[MinValueValidator(0)],
    )
    mark_complete = models.BooleanField("Activity finished", default=False)
    remarks = models.CharField(max_length=200, blank=True)

    class Meta:
        unique_together = ("diary", "activity")

    def clean(self):
        if self.diary_id and self.activity_id:
            if self.activity.project_id != self.diary.project_id:
                raise ValidationError(
                    {"activity": "This activity belongs to another project."}
                )

    def __str__(self):
        return f"{self.activity.code}: {self.quantity_done}"


class DiaryLabourLine(AuditedModel):
    diary = models.ForeignKey(
        SiteDiary, on_delete=models.CASCADE, related_name="labour_lines"
    )
    trade = models.CharField(max_length=60)
    workers = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)])
    hours_each = models.DecimalField(
        max_digits=4, decimal_places=1, default=8,
        validators=[MinValueValidator(0), MaxValueValidator(24)],
    )
    is_subcontract = models.BooleanField("Subcontract workers", default=False)

    def __str__(self):
        return f"{self.workers} x {self.trade}"


class DiaryEquipmentLine(AuditedModel):
    diary = models.ForeignKey(
        SiteDiary, on_delete=models.CASCADE, related_name="equipment_lines"
    )
    equipment = models.CharField(max_length=100)
    hours_used = models.DecimalField(
        max_digits=5, decimal_places=1, default=0,
        validators=[MinValueValidator(0), MaxValueValidator(24)],
    )
    remarks = models.CharField(max_length=150, blank=True)

    def __str__(self):
        return f"{self.equipment} ({self.hours_used} h)"


class DiaryPhoto(AuditedModel):
    diary = models.ForeignKey(
        SiteDiary, on_delete=models.CASCADE, related_name="photos"
    )
    image = models.ImageField(upload_to="diary_photos/")
    caption = models.CharField(max_length=150, blank=True)

    def __str__(self):
        return self.caption or f"Photo {self.pk}"