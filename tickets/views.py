import calendar
from datetime import timedelta
from statistics import mean

from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.decorators import login_required
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .forms import (
    AssignmentForm,
    CommentForm,
    ProfileForm,
    RegistrationForm,
    StaffUserCreateForm,
    StatusForm,
    TeamMembershipForm,
    TeamForm,
    TicketEditForm,
    TicketForm,
    UserRoleForm,
)
from .models import (
    AuditLog,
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
from .permissions import can_manage_ticket, is_admin, role_for, team_ids_for, ticket_queryset_for
from .services import (
    add_comment,
    assign_ticket,
    create_ticket,
    transition_ticket,
    update_ticket_details,
    update_priority,
)

User = get_user_model()
SORT_OPTIONS = {
    "updated": "-updated_at",
    "created": "-created_at",
    "priority": "priority",
    "oldest": "created_at",
}


def _dashboard_context(user):
    role = role_for(user)
    queryset = ticket_queryset_for(user).select_related(
        "created_by", "assigned_agent", "assigned_team", "category"
    )
    context = {
        "role": role,
        "recent_tickets": queryset[:8],
        "total_count": queryset.count(),
        "open_count": queryset.exclude(
            status__in=[Ticket.Status.RESOLVED, Ticket.Status.CLOSED]
        ).count(),
        "resolved_count": queryset.filter(status=Ticket.Status.RESOLVED).count(),
    }
    completed_durations = [
        (resolved_at - created_at).total_seconds() / 3600
        for created_at, resolved_at in queryset.filter(resolved_at__isnull=False).values_list(
            "created_at", "resolved_at"
        )
    ]
    context["average_resolution_hours"] = (
        round(mean(completed_durations), 1) if completed_durations else None
    )
    first_response_durations = [
        (first_response_at - created_at).total_seconds() / 60
        for created_at, first_response_at in queryset.filter(
            first_response_at__isnull=False
        ).values_list("created_at", "first_response_at")
    ]
    context["average_first_response_minutes"] = (
        round(mean(first_response_durations), 1) if first_response_durations else None
    )
    completed_sla = list(
        queryset.filter(
            resolved_at__isnull=False, resolution_due_at__isnull=False
        ).values_list("resolved_at", "resolution_due_at")
    )
    context["sla_compliance"] = (
        round(
            sum(resolved_at <= due_at for resolved_at, due_at in completed_sla)
            * 100
            / len(completed_sla),
            1,
        )
        if completed_sla
        else None
    )
    if role == UserProfile.Role.CUSTOMER:
        context["total_count"] = queryset.count()
    elif role == UserProfile.Role.AGENT:
        context["assigned_count"] = queryset.count()
        context["pending_count"] = queryset.filter(status=Ticket.Status.PENDING_CUSTOMER).count()
        context["high_priority_count"] = queryset.filter(
            priority__in=[Ticket.Priority.HIGH, Ticket.Priority.URGENT]
        ).count()
        context["workload"] = Ticket.objects.filter(assigned_agent=user).exclude(
            status__in=[Ticket.Status.RESOLVED, Ticket.Status.CLOSED]
        ).count()
    elif role == UserProfile.Role.TEAM_LEAD:
        team_ids = team_ids_for(user)
        team_tickets = Ticket.objects.filter(assigned_team_id__in=team_ids)
        context["team_count"] = team_ids.count()
        context["unassigned_count"] = team_tickets.filter(assigned_agent__isnull=True).count()
        context["sla_breaches"] = team_tickets.filter(
            resolution_due_at__lt=timezone.now()
        ).exclude(status__in=[Ticket.Status.RESOLVED, Ticket.Status.CLOSED]).count()
        context["agent_workload"] = (
            User.objects.filter(team_memberships__team_id__in=team_ids)
            .annotate(
                active_tickets=Count(
                    "assigned_tickets",
                    filter=~Q(
                        assigned_tickets__status__in=[
                            Ticket.Status.RESOLVED,
                            Ticket.Status.CLOSED,
                        ]
                    ),
                )
            )
            .distinct()
        )
    else:
        all_tickets = Ticket.objects.all()
        context.update(
            {
                "total_count": all_tickets.count(),
                "user_count": User.objects.count(),
                "agent_count": UserProfile.objects.filter(
                    role__in=[UserProfile.Role.AGENT, UserProfile.Role.TEAM_LEAD]
                ).count(),
                "priority_chart": list(
                    all_tickets.values("priority").annotate(total=Count("id")).order_by("priority")
                ),
                "category_chart": list(
                    all_tickets.values("category__name")
                    .annotate(total=Count("id"))
                    .order_by("category__name")
                ),
            }
        )
        monthly = []
        today = timezone.localdate()
        for offset in range(5, -1, -1):
            month = today.month - offset
            year = today.year
            while month <= 0:
                month += 12
                year -= 1
            monthly.append(
                {
                    "label": f"{calendar.month_abbr[month]} {year}",
                    "total": all_tickets.filter(created_at__year=year, created_at__month=month).count(),
                }
            )
        context["monthly_chart"] = monthly
    return context


@login_required
def dashboard(request):
    return render(request, "dashboard.html", _dashboard_context(request.user))


@login_required
def ticket_list(request):
    tickets = ticket_queryset_for(request.user).select_related(
        "created_by", "assigned_agent", "assigned_team", "category"
    )
    query = request.GET.get("q", "").strip()
    status_filter = request.GET.get("status", "")
    priority_filter = request.GET.get("priority", "")
    category_filter = request.GET.get("category", "")
    agent_filter = request.GET.get("agent", "")
    if query:
        tickets = tickets.filter(
            Q(ticket_number__icontains=query)
            | Q(title__icontains=query)
            | Q(description__icontains=query)
        )
    if status_filter in Ticket.Status.values:
        tickets = tickets.filter(status=status_filter)
    if priority_filter in Ticket.Priority.values:
        tickets = tickets.filter(priority=priority_filter)
    if category_filter.isdigit():
        tickets = tickets.filter(category_id=category_filter)
    if agent_filter.isdigit() and role_for(request.user) != UserProfile.Role.CUSTOMER:
        tickets = tickets.filter(assigned_agent_id=agent_filter)
    sort = request.GET.get("sort", "updated")
    tickets = tickets.order_by(SORT_OPTIONS.get(sort, "-updated_at"))
    page_obj = Paginator(tickets, 15).get_page(request.GET.get("page"))
    query_params = request.GET.copy()
    query_params.pop("page", None)
    return render(
        request,
        "ticket_list.html",
        {
            "page_obj": page_obj,
            "tickets": page_obj.object_list,
            "categories": TicketCategory.objects.filter(is_active=True),
            "agents": User.objects.filter(
                profile__role__in=[UserProfile.Role.AGENT, UserProfile.Role.TEAM_LEAD]
            ).order_by("username"),
            "statuses": Ticket.Status.choices,
            "priorities": Ticket.Priority.choices,
            "filters": request.GET,
            "show_staff_filters": role_for(request.user) != UserProfile.Role.CUSTOMER,
            "filter_query": query_params.urlencode(),
        },
    )


@login_required
def ticket_detail(request, pk):
    ticket = get_object_or_404(ticket_queryset_for(request.user), pk=pk)
    staff = can_manage_ticket(request.user, ticket)
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "comment":
                form = CommentForm(request.POST, request.FILES, staff=staff)
                if form.is_valid():
                    add_comment(
                        ticket=ticket,
                        actor=request.user,
                        content=form.cleaned_data["content"],
                        is_internal=form.cleaned_data.get("is_internal", False),
                        attachment=form.cleaned_data.get("attachment"),
                    )
                    messages.success(request, "Your update was added.")
                    return redirect("ticket_detail", pk=pk)
            elif action == "status" and staff:
                form = StatusForm(request.POST)
                if form.is_valid():
                    transition_ticket(ticket=ticket, actor=request.user, new_status=form.cleaned_data["status"])
                    messages.success(request, "Ticket status updated.")
                    return redirect("ticket_detail", pk=pk)
            elif action == "reopen":
                transition_ticket(ticket=ticket, actor=request.user, new_status=Ticket.Status.OPEN)
                messages.success(request, "Ticket reopened.")
                return redirect("ticket_detail", pk=pk)
            elif action == "priority" and staff:
                from .forms import PriorityForm

                form = PriorityForm(request.POST)
                if form.is_valid():
                    update_priority(
                        ticket=ticket, actor=request.user, priority=form.cleaned_data["priority"]
                    )
                    messages.success(request, "Ticket priority updated.")
                    return redirect("ticket_detail", pk=pk)
            elif action == "assign" and (is_admin(request.user) or staff):
                if role_for(request.user) != UserProfile.Role.TEAM_LEAD and not is_admin(request.user):
                    raise PermissionDenied("Only team leads and administrators can assign tickets.")
                form = AssignmentForm(request.POST)
                if form.is_valid():
                    agent = form.cleaned_data["assigned_agent"]
                    team = form.cleaned_data["assigned_team"]
                    if role_for(request.user) == UserProfile.Role.TEAM_LEAD:
                        if team and team.id not in team_ids_for(request.user):
                            raise PermissionDenied("You can only assign tickets to your own team.")
                        if agent and not TeamMembership.objects.filter(
                            user=agent, team_id__in=team_ids_for(request.user)
                        ).exists():
                            raise PermissionDenied("The agent must belong to one of your teams.")
                    assign_ticket(ticket=ticket, actor=request.user, agent=agent, team=team)
                    messages.success(request, "Ticket assignment updated.")
                    return redirect("ticket_detail", pk=pk)
            elif action == "edit" and (
                is_admin(request.user)
                or (ticket.created_by_id == request.user.id and ticket.status == Ticket.Status.OPEN)
            ):
                form = TicketEditForm(request.POST, instance=ticket)
                if form.is_valid():
                    update_ticket_details(
                        ticket=ticket, actor=request.user, changes=form.cleaned_data
                    )
                    messages.success(request, "Ticket details updated.")
                    return redirect("ticket_detail", pk=pk)
            else:
                raise PermissionDenied("You cannot perform that action.")
        except (PermissionDenied, ValidationError) as exc:
            messages.error(request, "; ".join(getattr(exc, "messages", [str(exc)])))
        if "form" not in locals():
            form = CommentForm(staff=staff)
    else:
        form = CommentForm(staff=staff)

    comments = ticket.comments.select_related("author").prefetch_related("attachments")
    if not staff:
        comments = comments.filter(is_internal=False)
    can_reopen = (
        ticket.status == Ticket.Status.RESOLVED
        and (ticket.created_by_id == request.user.id or is_admin(request.user))
    )
    return render(
        request,
        "ticket_detail.html",
        {
            "ticket": ticket,
            "comments": comments,
            "form": form,
            "staff": staff,
            "can_reopen": can_reopen,
            "can_edit": is_admin(request.user)
            or (ticket.created_by_id == request.user.id and ticket.status == Ticket.Status.OPEN),
            "assignment_form": AssignmentForm(
                initial={"assigned_agent": ticket.assigned_agent, "assigned_team": ticket.assigned_team}
            ),
            "status_choices": Ticket.Status.choices,
            "priority_choices": Ticket.Priority.choices,
            "history": (
                ticket.history.select_related("actor")
                if staff
                else ticket.history.exclude(action="internal_note").select_related("actor")
            )[:25],
            "can_assign": is_admin(request.user)
            or role_for(request.user) == UserProfile.Role.TEAM_LEAD,
            "sla_overdue": bool(
                ticket.resolution_due_at
                and ticket.resolution_due_at < timezone.now()
                and ticket.status not in [Ticket.Status.RESOLVED, Ticket.Status.CLOSED]
            ),
        },
    )


@login_required
def create_ticket_view(request):
    if request.method == "POST":
        form = TicketForm(request.POST, request.FILES)
        if form.is_valid():
            ticket = create_ticket(
                actor=request.user,
                cleaned_data=form.cleaned_data,
                attachment=form.cleaned_data.get("attachment"),
            )
            messages.success(request, f"Ticket {ticket.ticket_number} created.")
            return redirect("ticket_detail", pk=ticket.pk)
    else:
        form = TicketForm()
    return render(request, "create_ticket.html", {"form": form})


@login_required
def edit_ticket(request, pk):
    ticket = get_object_or_404(ticket_queryset_for(request.user), pk=pk)
    if not (
        is_admin(request.user)
        or (ticket.created_by_id == request.user.id and ticket.status == Ticket.Status.OPEN)
    ):
        raise PermissionDenied
    form = TicketEditForm(request.POST or None, instance=ticket)
    if request.method == "POST" and form.is_valid():
        update_ticket_details(ticket=ticket, actor=request.user, changes=form.cleaned_data)
        messages.success(request, "Ticket details updated.")
        return redirect("ticket_detail", pk=pk)
    return render(request, "ticket_edit.html", {"form": form, "ticket": ticket})


def signup(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    form = RegistrationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user)
        messages.success(request, "Your customer account is ready.")
        return redirect("dashboard")
    return render(request, "registration/signup.html", {"form": form})


@login_required
def notifications(request):
    page_obj = Paginator(request.user.notifications.all(), 20).get_page(
        request.GET.get("page")
    )
    return render(request, "notifications.html", {"page_obj": page_obj})


@login_required
@require_POST
def mark_notification_read(request, pk):
    notification = get_object_or_404(Notification, pk=pk, recipient=request.user)
    notification.mark_read()
    if notification.ticket_id:
        return redirect("ticket_detail", pk=notification.ticket_id)
    return redirect("notifications")


@login_required
def profile_settings(request):
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    form = ProfileForm(request.POST or None, instance=profile, user=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Profile updated.")
        return redirect("profile")
    return render(request, "profile.html", {"form": form})


@login_required
def team_list(request):
    if role_for(request.user) not in [UserProfile.Role.ADMIN, UserProfile.Role.TEAM_LEAD]:
        raise PermissionDenied
    from django.db.models import Count

    teams = Team.objects.annotate(
        member_count=Count("memberships", distinct=True),
        active_ticket_count=Count(
            "tickets",
            filter=~Q(tickets__status__in=[Ticket.Status.RESOLVED, Ticket.Status.CLOSED]),
            distinct=True,
        ),
    )
    if role_for(request.user) == UserProfile.Role.TEAM_LEAD:
        teams = teams.filter(id__in=team_ids_for(request.user))
    form = TeamForm(request.POST or None)
    if request.method == "POST":
        if not is_admin(request.user):
            raise PermissionDenied
        if form.is_valid():
            form.save()
            messages.success(request, "Team created.")
            return redirect("teams")
    return render(request, "teams.html", {"teams": teams, "form": form, "can_create": is_admin(request.user)})


@login_required
def user_management(request):
    if not is_admin(request.user):
        raise PermissionDenied
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "create":
            form = StaffUserCreateForm(request.POST)
            if form.is_valid():
                member = form.save()
                AuditLog.objects.create(
                    actor=request.user,
                    content_type=ContentType.objects.get_for_model(member),
                    object_id=str(member.pk),
                    action="user.created",
                    details={"user_id": member.pk, "role": member.profile.role},
                )
                messages.success(request, "User account created.")
                return redirect("users")
        elif action == "role":
            target_user_id = request.POST.get("user_id", "")
            if not target_user_id.isdecimal():
                raise Http404
            profile = get_object_or_404(UserProfile, user_id=target_user_id)
            form = UserRoleForm(request.POST, instance=profile)
            if form.is_valid():
                if (
                    profile.user_id == request.user.id
                    and form.cleaned_data["role"] != UserProfile.Role.ADMIN
                ):
                    form.add_error("role", "You cannot remove your own administrator access.")
                else:
                    remaining_admins = UserProfile.objects.filter(
                        role=UserProfile.Role.ADMIN
                    ).exclude(pk=profile.pk).count()
                    if (
                        profile.role == UserProfile.Role.ADMIN
                        and form.cleaned_data["role"] != UserProfile.Role.ADMIN
                        and not remaining_admins
                    ):
                        form.add_error("role", "At least one administrator must remain.")
                    else:
                        previous_role = profile.role
                        form.save()
                        AuditLog.objects.create(
                            actor=request.user,
                            content_type=ContentType.objects.get_for_model(profile),
                            object_id=str(profile.pk),
                            action="user.role_changed",
                            details={
                                "user_id": profile.user_id,
                                "from": previous_role,
                                "to": profile.role,
                            },
                        )
                        messages.success(request, "User role updated.")
                        return redirect("users")
        elif action == "membership":
            form = TeamMembershipForm(request.POST)
            if form.is_valid():
                membership = form.save()
                AuditLog.objects.create(
                    actor=request.user,
                    content_type=ContentType.objects.get_for_model(membership),
                    object_id=str(membership.pk),
                    action="team.membership_added",
                    details={"user_id": membership.user_id, "team_id": membership.team_id},
                )
                messages.success(request, "Team membership added.")
                return redirect("users")
        elif action == "account_status":
            target_user_id = request.POST.get("user_id", "")
            if not target_user_id.isdecimal():
                raise Http404
            member = get_object_or_404(User, pk=target_user_id)
            active = request.POST.get("active") == "true"
            if member.is_superuser or (member.pk == request.user.pk and not active):
                raise PermissionDenied("This account cannot be disabled from this screen.")
            if not active and member.profile.role == UserProfile.Role.ADMIN:
                admins = UserProfile.objects.filter(
                    role=UserProfile.Role.ADMIN, user__is_active=True
                ).count()
                if admins <= 1:
                    raise PermissionDenied("At least one administrator must remain active.")
            member.is_active = active
            member.save(update_fields=["is_active"])
            AuditLog.objects.create(
                actor=request.user,
                content_type=ContentType.objects.get_for_model(member),
                object_id=str(member.pk),
                action="user.activated" if active else "user.deactivated",
                details={"user_id": member.pk},
            )
            messages.success(request, "User account status updated.")
            return redirect("users")
        elif action == "remove_membership":
            membership_id = request.POST.get("membership_id", "")
            if not membership_id.isdecimal():
                raise Http404
            membership = get_object_or_404(TeamMembership, pk=membership_id)
            AuditLog.objects.create(
                actor=request.user,
                content_type=ContentType.objects.get_for_model(membership),
                object_id=str(membership.pk),
                action="team.membership_removed",
                details={"user_id": membership.user_id, "team_id": membership.team_id},
            )
            membership.delete()
            messages.success(request, "Team membership removed.")
            return redirect("users")
        else:
            raise PermissionDenied
        create_form = form if action == "create" else StaffUserCreateForm()
        role_form = form if action == "role" else UserRoleForm()
        membership_form = form if action == "membership" else TeamMembershipForm()
    else:
        create_form = StaffUserCreateForm()
        role_form = UserRoleForm()
        membership_form = TeamMembershipForm()
    users = User.objects.select_related("profile").prefetch_related("team_memberships__team").order_by(
        "username"
    )
    return render(
        request,
        "users.html",
        {
            "users": users,
            "create_form": create_form,
            "role_form": role_form,
            "membership_form": membership_form,
            "memberships": TeamMembership.objects.select_related("team", "user").order_by(
                "team__name", "user__username"
            ),
            "role_choices": UserProfile.Role.choices,
        },
    )


@login_required
def sla_overview(request):
    if role_for(request.user) == UserProfile.Role.CUSTOMER:
        raise PermissionDenied
    tickets = ticket_queryset_for(request.user).filter(
        resolution_due_at__isnull=False
    ).exclude(status__in=[Ticket.Status.RESOLVED, Ticket.Status.CLOSED])
    return render(
        request,
        "sla.html",
        {
            "tickets": tickets.select_related("assigned_team", "assigned_agent").order_by(
                "resolution_due_at"
            ),
            "policies": SLAPolicy.objects.filter(is_active=True),
            "now": timezone.now(),
        },
    )


@login_required
def attachment_download(request, pk):
    attachments = TicketAttachment.objects.filter(
        ticket_id__in=ticket_queryset_for(request.user).values("pk")
    )
    if role_for(request.user) == UserProfile.Role.CUSTOMER:
        attachments = attachments.filter(Q(comment__isnull=True) | Q(comment__is_internal=False))
    attachment = get_object_or_404(attachments, pk=pk)
    if not attachment.file:
        raise Http404
    return FileResponse(attachment.file.open("rb"), as_attachment=True, filename=attachment.original_name)


@login_required
def analytics(request):
    if role_for(request.user) not in [UserProfile.Role.ADMIN, UserProfile.Role.TEAM_LEAD]:
        raise PermissionDenied
    return render(request, "analytics.html", _dashboard_context(request.user))
