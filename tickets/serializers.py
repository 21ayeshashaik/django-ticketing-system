from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from .models import (
    Comment,
    Notification,
    SLAPolicy,
    Team,
    Ticket,
    TicketAttachment,
    TicketCategory,
    UserProfile,
    validate_attachment_file,
)

User = get_user_model()


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, min_length=8)

    class Meta:
        model = User
        fields = ["id", "username", "email", "password", "first_name", "last_name"]
        read_only_fields = ["id"]

    def validate(self, attrs):
        candidate = User(username=attrs.get("username", ""), email=attrs.get("email", ""))
        try:
            validate_password(attrs["password"], user=candidate)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"password": exc.messages}) from exc
        return attrs

    def create(self, validated_data):
        return User.objects.create_user(**validated_data)


class LoginSerializer(serializers.Serializer):
    username = serializers.CharField()
    password = serializers.CharField(write_only=True)


class EmptySerializer(serializers.Serializer):
    pass


class StatusUpdateSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=Ticket.Status.choices)


class PriorityUpdateSerializer(serializers.Serializer):
    priority = serializers.ChoiceField(choices=Ticket.Priority.choices)


class AssignmentSerializer(serializers.Serializer):
    assigned_agent = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.filter(is_active=True), required=False, allow_null=True
    )
    assigned_team = serializers.PrimaryKeyRelatedField(
        queryset=Team.objects.filter(is_active=True), required=False, allow_null=True
    )


class AnalyticsSerializer(serializers.Serializer):
    total = serializers.IntegerField()
    open = serializers.IntegerField()
    resolved = serializers.IntegerField()
    average_resolution_hours = serializers.FloatField(allow_null=True)
    average_first_response_minutes = serializers.FloatField(allow_null=True)
    sla_compliance_percent = serializers.FloatField(allow_null=True)
    by_priority = serializers.ListField(child=serializers.DictField())
    by_category = serializers.ListField(child=serializers.DictField())


class UserSerializer(serializers.ModelSerializer):
    role = serializers.CharField(source="profile.role", read_only=True)

    class Meta:
        model = User
        fields = ["id", "username", "email", "first_name", "last_name", "role"]
        read_only_fields = fields


class TicketCategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = TicketCategory
        fields = ["id", "name", "description", "is_active"]


class SLAPolicySerializer(serializers.ModelSerializer):
    class Meta:
        model = SLAPolicy
        fields = [
            "id",
            "name",
            "priority",
            "first_response_minutes",
            "resolution_minutes",
            "warning_minutes",
            "is_active",
        ]


class TicketAttachmentSerializer(serializers.ModelSerializer):
    file = serializers.FileField(
        write_only=True,
        validators=[validate_attachment_file],
    )
    ticket = serializers.PrimaryKeyRelatedField(queryset=Ticket.objects.all())
    download_url = serializers.SerializerMethodField()

    class Meta:
        model = TicketAttachment
        fields = [
            "id",
            "ticket",
            "comment",
            "file",
            "original_name",
            "size",
            "uploaded_at",
            "download_url",
        ]
        read_only_fields = ["id", "comment", "original_name", "size", "uploaded_at"]

    def get_download_url(self, attachment) -> str:
        from django.urls import reverse

        return reverse("attachment_download", args=[attachment.pk])

    def validate_file(self, file_obj):
        if file_obj.size > 10 * 1024 * 1024:
            raise serializers.ValidationError("Attachments must be 10 MB or smaller.")
        return file_obj


class TicketSerializer(serializers.ModelSerializer):
    created_by = UserSerializer(read_only=True)
    assigned_agent = UserSerializer(read_only=True)
    category_name = serializers.CharField(source="category.name", read_only=True)
    comments_count = serializers.SerializerMethodField()

    class Meta:
        model = Ticket
        fields = [
            "id",
            "ticket_number",
            "title",
            "description",
            "category",
            "category_name",
            "priority",
            "status",
            "created_by",
            "assigned_agent",
            "assigned_team",
            "created_at",
            "updated_at",
            "first_response_due_at",
            "resolution_due_at",
            "resolved_at",
            "comments_count",
        ]
        read_only_fields = [
            "id",
            "ticket_number",
            "status",
            "created_by",
            "assigned_agent",
            "assigned_team",
            "created_at",
            "updated_at",
            "first_response_due_at",
            "resolution_due_at",
            "resolved_at",
            "comments_count",
        ]

    def validate_category(self, category):
        if category and not category.is_active:
            raise serializers.ValidationError("This category is inactive.")
        return category

    def get_comments_count(self, ticket) -> int:
        comments = ticket.comments.all()
        request = self.context.get("request")
        if request and request.user.is_authenticated:
            try:
                if request.user.profile.role == UserProfile.Role.CUSTOMER:
                    comments = comments.filter(is_internal=False)
            except UserProfile.DoesNotExist:
                comments = comments.filter(is_internal=False)
        return comments.count()


class TicketUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Ticket
        fields = ["title", "description", "category"]


class CommentSerializer(serializers.ModelSerializer):
    author = UserSerializer(read_only=True)
    ticket = serializers.PrimaryKeyRelatedField(queryset=Ticket.objects.all())

    class Meta:
        model = Comment
        fields = ["id", "ticket", "author", "content", "is_internal", "created_at"]
        read_only_fields = ["id", "author", "is_internal", "created_at"]


class TeamSerializer(serializers.ModelSerializer):
    member_count = serializers.IntegerField(source="memberships.count", read_only=True)

    class Meta:
        model = Team
        fields = ["id", "name", "description", "is_active", "member_count", "created_at"]
        read_only_fields = ["id", "member_count", "created_at"]


class NotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notification
        fields = ["id", "ticket", "event_type", "message", "is_read", "created_at", "read_at"]
        read_only_fields = fields
