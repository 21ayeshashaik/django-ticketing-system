from django.contrib import admin

from .models import (
    AuditLog,
    Comment,
    Notification,
    SLAPolicy,
    Team,
    TeamMembership,
    Ticket,
    TicketAttachment,
    TicketCategory,
    TicketHistory,
    UserProfile,
)


def is_support_admin(user):
    if user.is_superuser:
        return True
    try:
        return user.profile.role == "admin"
    except UserProfile.DoesNotExist:
        return False


class SupportFlowModelAdmin(admin.ModelAdmin):
    def has_module_permission(self, request):
        return is_support_admin(request.user)

    def has_view_permission(self, request, obj=None):
        return is_support_admin(request.user)

    def has_add_permission(self, request):
        return is_support_admin(request.user)

    def has_change_permission(self, request, obj=None):
        return is_support_admin(request.user)

    def has_delete_permission(self, request, obj=None):
        return is_support_admin(request.user)


class ReadOnlySupportAdmin(SupportFlowModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Ticket)
class TicketAdmin(ReadOnlySupportAdmin):
    list_display = (
        "ticket_number",
        "title",
        "status",
        "priority",
        "created_by",
        "assigned_agent",
        "assigned_team",
        "created_at",
    )
    list_filter = ("status", "priority", "category", "assigned_team")
    search_fields = ("ticket_number", "title", "description", "created_by__username")
    readonly_fields = ("ticket_number", "created_at", "updated_at")


@admin.register(UserProfile)
class UserProfileAdmin(ReadOnlySupportAdmin):
    list_display = ("user", "role", "phone", "updated_at")
    list_filter = ("role",)
    search_fields = ("user__username", "user__email")


@admin.register(Team)
class TeamAdmin(SupportFlowModelAdmin):
    list_display = ("name", "is_active", "created_at")
    list_filter = ("is_active",)


admin.site.register(TeamMembership, SupportFlowModelAdmin)
admin.site.register(TicketCategory, SupportFlowModelAdmin)
admin.site.register(SLAPolicy, SupportFlowModelAdmin)
admin.site.register(Comment, ReadOnlySupportAdmin)
admin.site.register(TicketAttachment, SupportFlowModelAdmin)
admin.site.register(TicketHistory, ReadOnlySupportAdmin)
admin.site.register(Notification, SupportFlowModelAdmin)


@admin.register(AuditLog)
class AuditLogAdmin(SupportFlowModelAdmin):
    list_display = ("actor", "action", "content_type", "object_id", "created_at")
    list_filter = ("action", "content_type")
    readonly_fields = ("actor", "content_type", "object_id", "action", "details", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
