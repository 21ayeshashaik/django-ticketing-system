from .models import TeamMembership, UserProfile


def role_for(user):
    if not user.is_authenticated:
        return None
    if user.is_superuser:
        return UserProfile.Role.ADMIN
    try:
        return user.profile.role
    except UserProfile.DoesNotExist:
        return UserProfile.Role.CUSTOMER


def team_ids_for(user):
    memberships = TeamMembership.objects.filter(user=user)
    if role_for(user) == UserProfile.Role.TEAM_LEAD:
        memberships = memberships.filter(is_lead=True)
    return memberships.values_list("team_id", flat=True)


def is_admin(user):
    return role_for(user) == UserProfile.Role.ADMIN


def can_view_ticket(user, ticket):
    role = role_for(user)
    if role == UserProfile.Role.ADMIN:
        return True
    if role == UserProfile.Role.CUSTOMER:
        return ticket.created_by_id == user.id
    if role == UserProfile.Role.AGENT:
        return ticket.assigned_agent_id == user.id
    if role == UserProfile.Role.TEAM_LEAD:
        return ticket.assigned_team_id in team_ids_for(user)
    return False


def can_manage_ticket(user, ticket):
    role = role_for(user)
    if role == UserProfile.Role.ADMIN:
        return True
    if role == UserProfile.Role.AGENT:
        return ticket.assigned_agent_id == user.id
    if role == UserProfile.Role.TEAM_LEAD:
        return ticket.assigned_team_id in team_ids_for(user)
    return False


def ticket_queryset_for(user, queryset=None):
    from .models import Ticket

    queryset = queryset if queryset is not None else Ticket.objects.all()
    role = role_for(user)
    if role == UserProfile.Role.ADMIN:
        return queryset
    if role == UserProfile.Role.AGENT:
        return queryset.filter(assigned_agent=user)
    if role == UserProfile.Role.TEAM_LEAD:
        return queryset.filter(assigned_team_id__in=team_ids_for(user))
    return queryset.filter(created_by=user)
