from django.urls import path

from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("tickets/", views.ticket_list, name="tickets"),
    path("create/", views.create_ticket_view, name="create_ticket"),
    path("ticket/<int:pk>/", views.ticket_detail, name="ticket_detail"),
    path("ticket/<int:pk>/edit/", views.edit_ticket, name="ticket_edit"),
    path("attachments/<int:pk>/", views.attachment_download, name="attachment_download"),
    path("signup/", views.signup, name="signup"),
    path("notifications/", views.notifications, name="notifications"),
    path("notifications/<int:pk>/read/", views.mark_notification_read, name="notification_read"),
    path("profile/", views.profile_settings, name="profile"),
    path("teams/", views.team_list, name="teams"),
    path("users/", views.user_management, name="users"),
    path("sla/", views.sla_overview, name="sla"),
    path("analytics/", views.analytics, name="analytics"),
]
