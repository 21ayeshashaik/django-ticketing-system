import uuid

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator
from django.db import models
from django.utils import timezone


class UserProfile(models.Model):
    class Role(models.TextChoices):
        CUSTOMER = "customer", "Customer"
        AGENT = "agent", "Support Agent"
        TEAM_LEAD = "team_lead", "Team Lead"
        ADMIN = "admin", "Administrator"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile"
    )
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.CUSTOMER)
    phone = models.CharField(max_length=30, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        if self.user_id and not self.user.is_superuser:
            previous_role = None
            if not self._state.adding:
                previous_role = (
                    type(self).objects.filter(pk=self.pk)
                    .values_list("role", flat=True)
                    .first()
                )
            if self.role == self.Role.ADMIN:
                self.user.is_staff = True
                self.user.save(update_fields=["is_staff"])
            elif previous_role == self.Role.ADMIN:
                self.user.is_staff = False
                self.user.save(update_fields=["is_staff"])
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.user} ({self.get_role_display()})"


class Team(models.Model):
    name = models.CharField(max_length=120, unique=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class TeamMembership(models.Model):
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="team_memberships"
    )
    is_lead = models.BooleanField(default=False)
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["team", "user"], name="unique_team_membership")
        ]

    def clean(self):
        super().clean()
        if self.user_id:
            role = self.user.profile.role
            if role not in [UserProfile.Role.AGENT, UserProfile.Role.TEAM_LEAD]:
                raise ValidationError({"user": "Only support agents and team leads can join teams."})
            if self.is_lead and role != UserProfile.Role.TEAM_LEAD:
                raise ValidationError({"is_lead": "Only a team lead account can lead a team."})

    def __str__(self):
        return f"{self.user} — {self.team}"


class TicketCategory(models.Model):
    name = models.CharField(max_length=100, unique=True)
    description = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "ticket categories"

    def __str__(self):
        return self.name


class SLAPolicy(models.Model):
    class Priority(models.TextChoices):
        LOW = "Low", "Low"
        MEDIUM = "Medium", "Medium"
        HIGH = "High", "High"
        URGENT = "Urgent", "Urgent"

    name = models.CharField(max_length=100)
    priority = models.CharField(max_length=10, choices=Priority.choices, unique=True)
    first_response_minutes = models.PositiveIntegerField(default=1440)
    resolution_minutes = models.PositiveIntegerField(default=4320)
    warning_minutes = models.PositiveIntegerField(default=60)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["priority"]

    def __str__(self):
        return f"{self.name} ({self.get_priority_display()})"


class Ticket(models.Model):
    class Status(models.TextChoices):
        OPEN = "Open", "Open"
        ASSIGNED = "Assigned", "Assigned"
        IN_PROGRESS = "In Progress", "In Progress"
        PENDING_CUSTOMER = "Pending Customer", "Pending Customer"
        RESOLVED = "Resolved", "Resolved"
        CLOSED = "Closed", "Closed"

    class Priority(models.TextChoices):
        LOW = "Low", "Low"
        MEDIUM = "Medium", "Medium"
        HIGH = "High", "High"
        URGENT = "Urgent", "Urgent"

    ticket_number = models.CharField(max_length=20, unique=True, editable=False)
    title = models.CharField(max_length=200)
    description = models.TextField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_tickets"
    )
    assigned_agent = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="assigned_tickets",
        null=True,
        blank=True,
    )
    assigned_team = models.ForeignKey(
        Team, on_delete=models.SET_NULL, related_name="tickets", null=True, blank=True
    )
    category = models.ForeignKey(
        TicketCategory, on_delete=models.SET_NULL, related_name="tickets", null=True, blank=True
    )
    sla_policy = models.ForeignKey(
        SLAPolicy, on_delete=models.SET_NULL, related_name="tickets", null=True, blank=True
    )
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.OPEN)
    priority = models.CharField(max_length=10, choices=Priority.choices, default=Priority.MEDIUM)
    first_response_due_at = models.DateTimeField(null=True, blank=True)
    resolution_due_at = models.DateTimeField(null=True, blank=True)
    first_response_at = models.DateTimeField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        indexes = [
            models.Index(fields=["status", "priority"], name="ticket_status_priority_idx"),
            models.Index(fields=["assigned_agent", "status"], name="ticket_agent_status_idx"),
            models.Index(fields=["assigned_team", "status"], name="ticket_team_status_idx"),
            models.Index(fields=["-created_at"], name="ticket_created_idx"),
        ]

    def save(self, *args, **kwargs):
        if self.pk is None:
            self.ticket_number = f"NEW-{uuid.uuid4().hex}"
            super().save(*args, **kwargs)
            self.ticket_number = f"SF-{self.pk:06d}"
            return super().save(update_fields=["ticket_number"])
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.ticket_number or 'New ticket'} — {self.title}"


class Comment(models.Model):
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="comments")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="ticket_comments"
    )
    content = models.TextField()
    is_internal = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at"]
        indexes = [models.Index(fields=["ticket", "created_at"], name="comment_ticket_date_idx")]

    def __str__(self):
        return f"Comment by {self.author} on {self.ticket}"


def validate_attachment_file(file_obj):
    if file_obj.size > 10 * 1024 * 1024:
        raise ValidationError("Attachments must be 10 MB or smaller.")
    extension = file_obj.name.rsplit(".", 1)[-1].lower() if "." in file_obj.name else ""
    allowed_extensions = {"pdf", "png", "jpg", "jpeg", "txt"}
    if extension not in allowed_extensions:
        raise ValidationError("Allowed attachments: PDF, PNG, JPG, JPEG, or TXT.")
    head = file_obj.read(16)
    file_obj.seek(0)
    if extension == "pdf" and not head.startswith(b"%PDF-"):
        raise ValidationError("The uploaded file does not appear to be a valid PDF.")
    if extension == "png" and not head.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValidationError("The uploaded file does not appear to be a valid PNG image.")
    if extension in {"jpg", "jpeg"} and not head.startswith(b"\xff\xd8\xff"):
        raise ValidationError("The uploaded file does not appear to be a valid JPEG image.")
    if extension == "txt" and b"\x00" in head:
        raise ValidationError("Text attachments cannot contain binary data.")


class TicketAttachment(models.Model):
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="attachments")
    comment = models.ForeignKey(
        Comment, on_delete=models.CASCADE, related_name="attachments", null=True, blank=True
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="ticket_attachments"
    )
    file = models.FileField(
        upload_to="ticket_attachments/%Y/%m/",
        validators=[
            FileExtensionValidator(allowed_extensions=["pdf", "png", "jpg", "jpeg", "txt"]),
            validate_attachment_file,
        ],
    )
    original_name = models.CharField(max_length=255)
    size = models.PositiveBigIntegerField()
    uploaded_at = models.DateTimeField(auto_now_add=True)

    def clean(self):
        super().clean()
        if self.file:
            validate_attachment_file(self.file)
        if self.file and self.file.name.replace("\\", "/").rsplit("/", 1)[-1] != self.file.name:
            raise ValidationError({"file": "The uploaded filename is invalid."})

    def __str__(self):
        return self.original_name


class TicketHistory(models.Model):
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="history")
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="ticket_history"
    )
    action = models.CharField(max_length=40)
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name_plural = "ticket histories"
        indexes = [models.Index(fields=["ticket", "-created_at"], name="history_ticket_date_idx")]

    def __str__(self):
        return f"{self.ticket} — {self.action}"


class Notification(models.Model):
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications"
    )
    ticket = models.ForeignKey(
        Ticket, on_delete=models.CASCADE, related_name="notifications", null=True, blank=True
    )
    event_type = models.CharField(max_length=40)
    message = models.CharField(max_length=255)
    dedupe_key = models.CharField(max_length=180, unique=True, null=True, blank=True)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["recipient", "is_read", "-created_at"], name="notification_user_read_idx")
        ]

    def mark_read(self):
        if not self.is_read:
            self.is_read = True
            self.read_at = timezone.now()
            self.save(update_fields=["is_read", "read_at"])

    def __str__(self):
        return f"{self.recipient}: {self.message}"


class AuditLog(models.Model):
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, related_name="audit_events", null=True
    )
    content_type = models.ForeignKey(ContentType, on_delete=models.SET_NULL, null=True, blank=True)
    object_id = models.CharField(max_length=64, blank=True)
    target = GenericForeignKey("content_type", "object_id")
    action = models.CharField(max_length=60)
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["-created_at"], name="audit_created_idx")]

    def __str__(self):
        return f"{self.actor or 'System'} — {self.action}"
