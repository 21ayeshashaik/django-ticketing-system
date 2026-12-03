from statistics import mean

from django.contrib.auth import authenticate, get_user_model, login, logout
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Count, Q
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from drf_spectacular.utils import extend_schema

from .models import (
    Comment,
    Notification,
    SLAPolicy,
    Team,
    Ticket,
    TicketAttachment,
    TicketCategory,
    UserProfile,
)
from .permissions import can_manage_ticket, is_admin, role_for, team_ids_for, ticket_queryset_for
from .serializers import (
    CommentSerializer,
    AnalyticsSerializer,
    AssignmentSerializer,
    EmptySerializer,
    LoginSerializer,
    NotificationSerializer,
    RegisterSerializer,
    SLAPolicySerializer,
    TeamSerializer,
    TicketSerializer,
    TicketAttachmentSerializer,
    TicketCategorySerializer,
    PriorityUpdateSerializer,
    StatusUpdateSerializer,
    TicketUpdateSerializer,
    UserSerializer,
)
from .services import (
    add_comment,
    assign_ticket,
    create_ticket,
    transition_ticket,
    update_priority,
    update_ticket_details,
)

User = get_user_model()


@method_decorator(csrf_protect, name="dispatch")
class RegisterAPIView(APIView):
    serializer_class = RegisterSerializer
    permission_classes = [AllowAny]

    @extend_schema(request=RegisterSerializer, responses={201: UserSerializer})
    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        login(request, user)
        return Response(UserSerializer(user).data, status=status.HTTP_201_CREATED)


@method_decorator(csrf_protect, name="dispatch")
class LoginAPIView(APIView):
    serializer_class = LoginSerializer
    permission_classes = [AllowAny]

    @extend_schema(request=LoginSerializer, responses=UserSerializer)
    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = authenticate(
            request,
            username=serializer.validated_data["username"],
            password=serializer.validated_data["password"],
        )
        if user is None:
            raise ValidationError({"detail": "Invalid username or password."})
        login(request, user)
        return Response(UserSerializer(user).data)


@method_decorator(csrf_protect, name="dispatch")
class LogoutAPIView(APIView):
    serializer_class = EmptySerializer
    permission_classes = [IsAuthenticated]

    @extend_schema(request=EmptySerializer, responses={204: None})
    def post(self, request):
        logout(request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class TicketViewSet(viewsets.ModelViewSet):
    queryset = Ticket.objects.none()
    serializer_class = TicketSerializer
    permission_classes = [IsAuthenticated]
    filterset_fields = ["status", "priority", "category", "assigned_agent"]
    search_fields = ["ticket_number", "title", "description"]
    ordering_fields = ["created_at", "updated_at", "priority", "status"]
    ordering = ["-updated_at"]

    def get_serializer_class(self):
        if self.action in ["update", "partial_update"]:
            return TicketUpdateSerializer
        return TicketSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Ticket.objects.none()
        return ticket_queryset_for(self.request.user).select_related(
            "created_by", "assigned_agent", "assigned_team", "category"
        )

    def perform_create(self, serializer):
        try:
            ticket = create_ticket(actor=self.request.user, cleaned_data=serializer.validated_data)
        except DjangoValidationError as exc:
            raise ValidationError(getattr(exc, "message_dict", exc.messages)) from exc
        serializer.instance = ticket

    def update(self, request, *args, **kwargs):
        ticket = self.get_object()
        if not (
            is_admin(request.user)
            or can_manage_ticket(request.user, ticket)
            or (ticket.created_by_id == request.user.id and ticket.status == Ticket.Status.OPEN)
        ):
            raise PermissionDenied("You cannot edit this ticket.")
        return super().update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        ticket = self.get_object()
        if not (
            is_admin(request.user)
            or can_manage_ticket(request.user, ticket)
            or (ticket.created_by_id == request.user.id and ticket.status == Ticket.Status.OPEN)
        ):
            raise PermissionDenied("You cannot edit this ticket.")
        return super().partial_update(request, *args, **kwargs)

    def perform_update(self, serializer):
        try:
            update_ticket_details(
                ticket=serializer.instance,
                actor=self.request.user,
                changes=serializer.validated_data,
            )
        except DjangoValidationError as exc:
            raise ValidationError(getattr(exc, "message_dict", exc.messages)) from exc

    @action(detail=True, methods=["post"])
    @extend_schema(request=StatusUpdateSerializer, responses=TicketSerializer)
    def status(self, request, pk=None):
        ticket = self.get_object()
        new_status = request.data.get("status")
        try:
            transition_ticket(ticket=ticket, actor=request.user, new_status=new_status)
        except DjangoValidationError as exc:
            raise ValidationError(getattr(exc, "message_dict", exc.messages)) from exc
        return Response(self.get_serializer(ticket).data)

    @action(detail=True, methods=["post"])
    @extend_schema(request=PriorityUpdateSerializer, responses=TicketSerializer)
    def priority(self, request, pk=None):
        ticket = self.get_object()
        try:
            update_priority(
                ticket=ticket, actor=request.user, priority=request.data.get("priority")
            )
        except DjangoValidationError as exc:
            raise ValidationError(getattr(exc, "message_dict", exc.messages)) from exc
        return Response(self.get_serializer(ticket).data)

    @action(detail=True, methods=["post"])
    @extend_schema(request=AssignmentSerializer, responses=TicketSerializer)
    def assign(self, request, pk=None):
        ticket = self.get_object()
        if not (is_admin(request.user) or can_manage_ticket(request.user, ticket)):
            raise PermissionDenied("You cannot assign this ticket.")
        try:
            agent_value = request.data.get("assigned_agent")
            team_value = request.data.get("assigned_team")
            if agent_value and not str(agent_value).isdecimal():
                raise ValidationError({"assigned_agent": "Enter a valid user ID."})
            if team_value and not str(team_value).isdecimal():
                raise ValidationError({"assigned_team": "Enter a valid team ID."})
            agent = (
                User.objects.get(pk=agent_value)
                if agent_value
                else (None if "assigned_agent" in request.data else ticket.assigned_agent)
            )
            team = (
                Team.objects.get(pk=team_value)
                if team_value
                else (None if "assigned_team" in request.data else ticket.assigned_team)
            )
            if role_for(request.user) == UserProfile.Role.TEAM_LEAD:
                team_ids = team_ids_for(request.user)
                if team and team.id not in team_ids:
                    raise PermissionDenied("You can only assign tickets to your team.")
                if agent and not agent.team_memberships.filter(team_id__in=team_ids).exists():
                    raise PermissionDenied("The agent must belong to your team.")
            assign_ticket(ticket=ticket, actor=request.user, agent=agent, team=team)
        except (User.DoesNotExist, Team.DoesNotExist):
            raise ValidationError({"assignment": "The selected user or team does not exist."})
        except DjangoValidationError as exc:
            raise ValidationError(getattr(exc, "message_dict", exc.messages)) from exc
        return Response(self.get_serializer(ticket).data)

    @action(detail=True, methods=["get", "post"])
    @extend_schema(request=CommentSerializer, responses=CommentSerializer(many=True))
    def comments(self, request, pk=None):
        ticket = self.get_object()
        if request.method == "GET":
            comments = ticket.comments.select_related("author").order_by("created_at")
            if role_for(request.user) == UserProfile.Role.CUSTOMER:
                comments = comments.filter(is_internal=False)
            return Response(CommentSerializer(comments, many=True).data)
        serializer = CommentSerializer(data={**request.data, "ticket": ticket.pk})
        serializer.is_valid(raise_exception=True)
        try:
            comment = add_comment(
                ticket=ticket,
                actor=request.user,
                content=serializer.validated_data["content"],
                is_internal=bool(request.data.get("is_internal", False)),
            )
        except DjangoValidationError as exc:
            raise ValidationError(getattr(exc, "message_dict", exc.messages)) from exc
        return Response(CommentSerializer(comment).data, status=status.HTTP_201_CREATED)


class CommentViewSet(viewsets.ModelViewSet):
    queryset = Comment.objects.none()
    serializer_class = CommentSerializer
    permission_classes = [IsAuthenticated]
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Comment.objects.none()
        comments = Comment.objects.filter(
            ticket_id__in=ticket_queryset_for(self.request.user).values("pk")
        ).select_related("author", "ticket")
        if role_for(self.request.user) == UserProfile.Role.CUSTOMER:
            comments = comments.filter(is_internal=False)
        return comments

    def perform_create(self, serializer):
        ticket = serializer.validated_data["ticket"]
        try:
            comment = add_comment(
                ticket=ticket,
                actor=self.request.user,
                content=serializer.validated_data["content"],
                is_internal=bool(self.request.data.get("is_internal", False)),
            )
        except DjangoValidationError as exc:
            raise ValidationError(getattr(exc, "message_dict", exc.messages)) from exc
        serializer.instance = comment


class TicketAttachmentViewSet(viewsets.ModelViewSet):
    queryset = TicketAttachment.objects.none()
    serializer_class = TicketAttachmentSerializer
    permission_classes = [IsAuthenticated]
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return TicketAttachment.objects.none()
        attachments = TicketAttachment.objects.filter(
            ticket_id__in=ticket_queryset_for(self.request.user).values("pk")
        ).select_related("ticket", "uploaded_by")
        if role_for(self.request.user) == UserProfile.Role.CUSTOMER:
            attachments = attachments.filter(
                Q(comment__isnull=True) | Q(comment__is_internal=False)
            )
        return attachments

    def perform_create(self, serializer):
        ticket = serializer.validated_data["ticket"]
        if not (ticket.created_by_id == self.request.user.id or can_manage_ticket(self.request.user, ticket)):
            raise PermissionDenied("You cannot upload an attachment to this ticket.")
        file_obj = serializer.validated_data["file"]
        serializer.save(
            uploaded_by=self.request.user,
            original_name=file_obj.name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1],
            size=file_obj.size,
        )


class TicketCategoryViewSet(viewsets.ModelViewSet):
    serializer_class = TicketCategorySerializer
    permission_classes = [IsAuthenticated]
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        categories = TicketCategory.objects.all()
        return categories if is_admin(self.request.user) else categories.filter(is_active=True)

    def create(self, request, *args, **kwargs):
        if not is_admin(request.user):
            raise PermissionDenied("Only administrators can manage categories.")
        return super().create(request, *args, **kwargs)


class SLAPolicyViewSet(viewsets.ModelViewSet):
    serializer_class = SLAPolicySerializer
    permission_classes = [IsAuthenticated]
    http_method_names = ["get", "post", "put", "patch", "head", "options"]

    def get_queryset(self):
        return SLAPolicy.objects.all() if is_admin(self.request.user) else SLAPolicy.objects.filter(is_active=True)

    def create(self, request, *args, **kwargs):
        if not is_admin(request.user):
            raise PermissionDenied("Only administrators can manage SLA policies.")
        return super().create(request, *args, **kwargs)

    def update(self, request, *args, **kwargs):
        if not is_admin(request.user):
            raise PermissionDenied("Only administrators can manage SLA policies.")
        return super().update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        if not is_admin(request.user):
            raise PermissionDenied("Only administrators can manage SLA policies.")
        return super().partial_update(request, *args, **kwargs)


class TeamViewSet(viewsets.ModelViewSet):
    serializer_class = TeamSerializer
    permission_classes = [IsAuthenticated]
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        teams = Team.objects.all()
        if role_for(self.request.user) == UserProfile.Role.TEAM_LEAD:
            return teams.filter(id__in=team_ids_for(self.request.user))
        if not is_admin(self.request.user):
            return teams.none()
        return teams

    def create(self, request, *args, **kwargs):
        if not is_admin(request.user):
            raise PermissionDenied("Only administrators can create teams.")
        return super().create(request, *args, **kwargs)


class UserViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = User.objects.none()
    serializer_class = UserSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return User.objects.none()
        if is_admin(self.request.user):
            return User.objects.all().select_related("profile")
        return User.objects.filter(pk=self.request.user.pk).select_related("profile")


class NotificationViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Notification.objects.none()
    serializer_class = NotificationSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Notification.objects.none()
        return Notification.objects.filter(recipient=self.request.user)

    @action(detail=True, methods=["post"])
    def mark_read(self, request, pk=None):
        notification = self.get_object()
        notification.mark_read()
        return Response(self.get_serializer(notification).data)


class AnalyticsAPIView(APIView):
    serializer_class = AnalyticsSerializer
    permission_classes = [IsAuthenticated]

    @extend_schema(responses=AnalyticsSerializer)
    def get(self, request):
        role = role_for(request.user)
        if role not in [UserProfile.Role.ADMIN, UserProfile.Role.TEAM_LEAD]:
            raise PermissionDenied("Analytics are available to team leads and administrators.")
        queryset = ticket_queryset_for(request.user)
        resolved = list(
            queryset.filter(resolved_at__isnull=False).only("created_at", "resolved_at")
        )
        responded = list(
            queryset.filter(first_response_at__isnull=False).only(
                "created_at", "first_response_at"
            )
        )
        sla_records = list(
            queryset.filter(
                resolved_at__isnull=False, resolution_due_at__isnull=False
            ).values_list("resolved_at", "resolution_due_at")
        )
        return Response(
            {
                "total": queryset.count(),
                "open": queryset.exclude(
                    status__in=[Ticket.Status.RESOLVED, Ticket.Status.CLOSED]
                ).count(),
                "resolved": queryset.filter(status=Ticket.Status.RESOLVED).count(),
                "average_resolution_hours": (
                    round(
                        mean(
                            (item.resolved_at - item.created_at).total_seconds() / 3600
                            for item in resolved
                        ),
                        1,
                    )
                    if resolved
                    else None
                ),
                "average_first_response_minutes": (
                    round(
                        mean(
                            (item.first_response_at - item.created_at).total_seconds() / 60
                            for item in responded
                        ),
                        1,
                    )
                    if responded
                    else None
                ),
                "sla_compliance_percent": (
                    round(
                        sum(resolved_at <= due_at for resolved_at, due_at in sla_records)
                        * 100
                        / len(sla_records),
                        1,
                    )
                    if sla_records
                    else None
                ),
                "by_priority": list(
                    queryset.values("priority").annotate(total=Count("id")).order_by("priority")
                ),
                "by_category": list(
                    queryset.values("category__name")
                    .annotate(total=Count("id"))
                    .order_by("category__name")
                ),
            }
        )
