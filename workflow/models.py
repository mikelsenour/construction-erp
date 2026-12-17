from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from core.models import AuditedModel
from core.numbering import next_document_number
from planning.models import Activity
from projects.models import Project


class Notification(models.Model):
    CATEGORIES = [
        ("task", "Task"), ("approval", "Approval"), ("overdue", "Overdue"),
        ("stock", "Stock"), ("finance", "Finance"), ("safety", "Safety"),
        ("compliance", "Compliance"), ("general", "General"),
    ]
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications"
    )
    category = models.CharField(max_length=12, choices=CATEGORIES, default="general")
    title = models.CharField(max_length=200)
    message = models.TextField(blank=True)
    link = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)
    dedupe_key = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "dedupe_key"], condition=~Q(dedupe_key=""),
                name="unique_notification_per_key",
            )
        ]
        permissions = [("run_alerts", "Can run the alert checks")]

    @property
    def is_read(self):
        return self.read_at is not None

    def __str__(self):
        return self.title


class MessageTemplate(models.Model):
    code = models.CharField(
        max_length=30, unique=True,
        help_text="'default', or an alert category: task, approval, overdue, stock, finance, safety, compliance.",
    )
    subject = models.CharField(max_length=200, help_text="You can use {title}, {message}, {link}, {user}.")
    body = models.TextField(help_text="You can use {title}, {message}, {link}, {user}.")
    active = models.BooleanField(default=True)

    def __str__(self):
        return self.code


class OutboundMessage(models.Model):
    CHANNELS = [("email", "Email"), ("sms", "SMS")]
    STATUS = [
        ("queued", "Queued"), ("sent", "Sent"), ("failed", "Failed"),
        ("logged", "Logged only (no SMS provider)"),
    ]
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+",
    )
    channel = models.CharField(max_length=5, choices=CHANNELS)
    recipient = models.CharField(max_length=150)
    subject = models.CharField(max_length=200, blank=True)
    body = models.TextField()
    status = models.CharField(max_length=7, choices=STATUS, default="queued")
    attempts = models.PositiveSmallIntegerField(default=0)
    error = models.CharField(max_length=250, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    dedupe_key = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["channel", "recipient", "dedupe_key"], condition=~Q(dedupe_key=""),
                name="unique_message_per_key",
            )
        ]
        permissions = [("send_messages", "Can send queued messages")]

    def __str__(self):
        return f"{self.get_channel_display()} to {self.recipient}"


class TaskError(Exception):
    pass


class Task(AuditedModel):
    PRIORITY = [("low", "Low"), ("normal", "Normal"), ("high", "High"), ("urgent", "Urgent")]
    STATUS = [
        ("open", "Open"), ("in_progress", "In progress"),
        ("done", "Done"), ("cancelled", "Cancelled"),
    ]

    task_number = models.CharField(max_length=30, unique=True, editable=False)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    project = models.ForeignKey(Project, null=True, blank=True, on_delete=models.PROTECT, related_name="tasks")
    activity = models.ForeignKey(Activity, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="tasks_assigned_to"
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="tasks_assigned_by",
    )
    priority = models.CharField(max_length=8, choices=PRIORITY, default="normal")
    due_date = models.DateField()
    status = models.CharField(max_length=12, choices=STATUS, default="open", editable=False)
    completed_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["due_date", "-id"]
        permissions = [("manage_all_tasks", "Can see and manage everyone's tasks")]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._loaded_assignee = self.assigned_to_id

    @property
    def is_overdue(self):
        return self.status in ("open", "in_progress") and self.due_date < timezone.localdate()

    def clean(self):
        errors = {}
        if self._state.adding and self.due_date and self.due_date < timezone.localdate():
            errors["due_date"] = "The due date cannot be in the past."
        if self.activity_id and self.project_id and self.activity.project_id != self.project_id:
            errors["activity"] = "This activity belongs to another project."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        from .notify import notify

        adding = self._state.adding
        if not self.task_number:
            self.task_number = next_document_number("TSK")
        super().save(*args, **kwargs)
        if adding or self.assigned_to_id != self._loaded_assignee:
            notify(
                self.assigned_to, f"New task: {self.title}",
                f"{self.task_number}, due {self.due_date:%d %b %Y}, priority {self.get_priority_display()}.",
                reverse("admin:workflow_task_change", args=[self.pk]), "task",
                f"task-assigned:{self.pk}:{self.assigned_to_id}",
            )
        self._loaded_assignee = self.assigned_to_id

    def _check(self, user):
        allowed = (
            user.is_superuser or user.pk in (self.assigned_to_id, self.assigned_by_id)
            or user.has_perm("workflow.manage_all_tasks")
        )
        if not allowed:
            raise TaskError("Only the person it is assigned to, or who assigned it, can change this task.")

    def start(self, user):
        self._check(user)
        if self.status != "open":
            raise TaskError("Only an open task can be started.")
        self.status = "in_progress"
        self.updated_by = user
        self.save()

    def complete(self, user):
        from .notify import notify

        self._check(user)
        if self.status not in ("open", "in_progress"):
            raise TaskError("This task is already finished.")
        self.status = "done"
        self.completed_at = timezone.now()
        self.updated_by = user
        self.save()
        if self.assigned_by_id and self.assigned_by_id != user.pk:
            notify(
                self.assigned_by, f"Task completed: {self.title}",
                f"{self.task_number} was completed by {user.get_full_name() or user.username}.",
                reverse("admin:workflow_task_change", args=[self.pk]), "task",
                f"task-done:{self.pk}",
            )

    def cancel(self, user):
        self._check(user)
        if self.status not in ("open", "in_progress"):
            raise TaskError("This task is already finished.")
        self.status = "cancelled"
        self.updated_by = user
        self.save()

    def __str__(self):
        return f"{self.task_number} - {self.title}"


class TaskComment(AuditedModel):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="comments")
    text = models.TextField()

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return self.text[:50]


class TaskAttachment(AuditedModel):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="attachments")
    file = models.FileField(upload_to="task_files/")
    caption = models.CharField(max_length=150, blank=True)

    def __str__(self):
        return self.caption or f"Attachment {self.pk}"