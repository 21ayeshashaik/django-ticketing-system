from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .api import (
    AnalyticsAPIView,
    CommentViewSet,
    LoginAPIView,
    LogoutAPIView,
    NotificationViewSet,
    RegisterAPIView,
    SLAPolicyViewSet,
    TeamViewSet,
    TicketViewSet,
    TicketAttachmentViewSet,
    TicketCategoryViewSet,
    UserViewSet,
)

router = DefaultRouter()
router.register("tickets", TicketViewSet, basename="api-ticket")
router.register("comments", CommentViewSet, basename="api-comment")
router.register("attachments", TicketAttachmentViewSet, basename="api-attachment")
router.register("categories", TicketCategoryViewSet, basename="api-category")
router.register("teams", TeamViewSet, basename="api-team")
router.register("sla-policies", SLAPolicyViewSet, basename="api-sla-policy")
router.register("users", UserViewSet, basename="api-user")
router.register("notifications", NotificationViewSet, basename="api-notification")

urlpatterns = [
    path("auth/register/", RegisterAPIView.as_view(), name="api-register"),
    path("auth/login/", LoginAPIView.as_view(), name="api-login"),
    path("auth/logout/", LogoutAPIView.as_view(), name="api-logout"),
    path("analytics/", AnalyticsAPIView.as_view(), name="api-analytics"),
    path("", include(router.urls)),
]
