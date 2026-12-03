from datetime import timedelta

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from .models import (
    AuditLog,
    Comment,
    Notification,
    SLAPolicy,
    TeamMembership,
    Ticket,
    TicketHistory,
    UserProfile,
)
from .permissions import can_manage_ticket, is_admin, role_for

TRANSITIONS = {
    Ticket.Status.OPEN: {Ticket.Status.ASSIGNED, Ticket.Status.IN_PROGRESS, Ticket.Status.RESOLVED},
    Ticket.Status.ASSIGNED: {
        Ticket.Status.OPEN,
        Ticket.Status.IN_PROGRESS,
        Ticket.Status.PENDING_CUSTOMER,
        Ticket.Status.RESOLVED,
    },
    Ticket.Status.IN_PROGRESS: {
        Ticket.Status.PENDING_CUSTOMER,
        Ticket.Status.RESOLVED,
        Ticket.Status.ASSIGNED,
    },
    Ticket.Status.PENDING_CUSTOMER: {
        Ticket.Status.IN_PROGRESS,
        Ticket.Status.RESOLVED,
        Ticket.Status.ASSIGNED,
    },
    Ticket.Status.RESOLVED: {Ticket.Status.OPEN, Ticket.Status.CLOSED},
    Ticket.Status.CLOSED: set(),
}


def _record(ticket, actor, action, details):
    TicketHistory.objects.create(ticket=ticket, actor=actor, action=action, details=details)
    AuditLog.objects.create(
        actor=actor,
        content_type=ContentType.objects.get_for_model(ticket),
        object_id=str(ticket.pk),
        action=f"ticket.{action}",
        details={"ticket": ticket.ticket_number, **details},
    )


def _notify(recipient, ticket, event_type, message):
    if recipient and recipient.is_active:
        Notification.objects.create(
            recipient=recipient, ticket=ticket, event_type=event_type, message=message
        )
        if recipient.email:
            from django.conf import settings

            if getattr(settings, "NOTIFICATION_EMAILS_ENABLED", False):
                from .tasks import send_notification_email

                transaction.on_commit(
                    lambda: send_notification_email.delay(
                        f"SupportFlow: {event_type.replace('.', ' ')}",
                        message,
                        recipient.email,
                    )
                )


def _notify_ticket_participants(ticket, event_type, message, *, exclude=(), include_creator=True):
    recipients = set()
    if include_creator:
        recipients.add(ticket.created_by)
    if ticket.assigned_agent_id:
        recipients.add(ticket.assigned_agent)
    recipients.difference_update(exclude)
    for recipient in recipients:
        _notify(recipient, ticket, event_type, message)


@transaction.atomic
def create_ticket(*, actor, cleaned_data, attachment=None):
    ticket = Ticket(
        title=cleaned_data["title"],
        description=cleaned_data["description"],
        priority=cleaned_data["priority"],
        category=cleaned_data.get("category"),
        created_by=actor,
    )
    policy = SLAPolicy.objects.filter(priority=ticket.priority, is_active=True).first()
    now = timezone.now()
    if policy:
        ticket.sla_policy = policy
        ticket.first_response_due_at = now + timedelta(minutes=policy.first_response_minutes)
        ticket.resolution_due_at = now + timedelta(minutes=policy.resolution_minutes)
    ticket.save()
    _record(ticket, actor, "created", {"status": ticket.status, "priority": ticket.priority})
    if attachment:
        from .models import TicketAttachment

        TicketAttachment.objects.create(
            ticket=ticket,
            uploaded_by=actor,
            file=attachment,
            original_name=attachment.name.replace("\\", "/").rsplit("/", 1)[-1],
            size=attachment.size,
        )
    _notify_ticket_participants(
        ticket, "ticket.created", f"Ticket {ticket.ticket_number} was created.", exclude=(actor,)
    )
    from django.contrib.auth import get_user_model

    from .models import UserProfile

    support_users = get_user_model().objects.filter(
        is_active=True,
        profile__role__in=[UserProfile.Role.TEAM_LEAD, UserProfile.Role.ADMIN],
    ).exclude(pk=actor.pk)
    for recipient in support_users:
        _notify(
            recipient,
            ticket,
            "ticket.created",
            f"New ticket {ticket.ticket_number} is waiting for triage.",
        )
    return ticket


@transaction.atomic
def transition_ticket(*, ticket, actor, new_status):
    if new_status not in Ticket.Status.values:
        raise ValidationError({"status": "Select a valid status."})
    if new_status == ticket.status:
        return ticket
    customer_reopen = (
        role_for(actor) == "customer"
        and ticket.created_by_id == actor.id
        and ticket.status == Ticket.Status.RESOLVED
        and new_status == Ticket.Status.OPEN
    )
    if not can_manage_ticket(actor, ticket) and not customer_reopen:
        raise PermissionDenied("You do not have permission to change this ticket.")
    if new_status not in TRANSITIONS[ticket.status]:
        raise ValidationError({"status": f"Cannot move a ticket from {ticket.status} to {new_status}."})
    if new_status == Ticket.Status.OPEN and ticket.status == Ticket.Status.RESOLVED:
        if role_for(actor) != "customer" and not is_admin(actor):
            raise PermissionDenied("Only the requester or an administrator can reopen a resolved ticket.")
        if ticket.created_by_id != actor.id and not is_admin(actor):
            raise PermissionDenied("Only the requester can reopen this ticket.")
    old_status = ticket.status
    ticket.status = new_status
    if new_status == Ticket.Status.RESOLVED:
        ticket.resolved_at = timezone.now()
    elif old_status == Ticket.Status.RESOLVED:
        ticket.resolved_at = None
    ticket.save(update_fields=["status", "resolved_at", "updated_at"])
    _record(ticket, actor, "status_changed", {"from": old_status, "to": new_status})
    _notify_ticket_participants(
        ticket,
        "ticket.status",
        f"Ticket {ticket.ticket_number} changed to {new_status}.",
        exclude=(actor,),
    )
    return ticket


@transaction.atomic
def assign_ticket(*, ticket, actor, agent, team=None):
    if not (is_admin(actor) or role_for(actor) == "team_lead"):
        raise PermissionDenied("You do not have permission to assign this ticket.")
    if not is_admin(actor) and not can_manage_ticket(actor, ticket):
        raise PermissionDenied("You can only assign tickets in your team.")
    if agent and not agent.is_active:
        raise ValidationError({"assigned_agent": "The selected agent is inactive."})
    if agent and role_for(agent) not in [UserProfile.Role.AGENT, UserProfile.Role.TEAM_LEAD]:
        raise ValidationError({"assigned_agent": "Tickets can only be assigned to support staff."})
    if team and agent and not TeamMembership.objects.filter(team=team, user=agent).exists():
        raise ValidationError({"assigned_agent": "The agent must be a member of the selected team."})
    if role_for(actor) == UserProfile.Role.TEAM_LEAD:
        target_team = team or ticket.assigned_team
        if not target_team or not TeamMembership.objects.filter(
            team=target_team, user=actor, is_lead=True
        ).exists():
            raise PermissionDenied("You can only assign tickets in a team you lead.")
        if agent and not TeamMembership.objects.filter(team=target_team, user=agent).exists():
            raise ValidationError({"assigned_agent": "The agent must belong to your team."})
    old_agent_id = ticket.assigned_agent_id
    old_team_id = ticket.assigned_team_id
    old_status = ticket.status
    ticket.assigned_agent = agent
    ticket.assigned_team = team
    if ticket.status == Ticket.Status.OPEN and agent:
        ticket.status = Ticket.Status.ASSIGNED
    ticket.save(update_fields=["assigned_agent", "assigned_team", "status", "updated_at"])
    _record(
        ticket,
        actor,
        "assigned",
        {
            "from_agent_id": old_agent_id,
            "to_agent_id": ticket.assigned_agent_id,
            "from_team_id": old_team_id,
            "to_team_id": ticket.assigned_team_id,
            "status_from": old_status,
            "status_to": ticket.status,
        },
    )
    _notify(agent, ticket, "ticket.assigned", f"Ticket {ticket.ticket_number} was assigned to you.")
    _notify_ticket_participants(
        ticket,
        "ticket.assignment",
        f"Ticket {ticket.ticket_number} assignment was updated.",
        exclude=(actor, agent),
    )
    return ticket


@transaction.atomic
def update_priority(*, ticket, actor, priority):
    if not can_manage_ticket(actor, ticket):
        raise PermissionDenied("You do not have permission to change this ticket.")
    if priority not in Ticket.Priority.values:
        raise ValidationError({"priority": "Select a valid priority."})
    old_priority = ticket.priority
    if old_priority == priority:
        return ticket
    policy = SLAPolicy.objects.filter(priority=priority, is_active=True).first()
    now = timezone.now()
    ticket.priority = priority
    ticket.sla_policy = policy
    ticket.first_response_due_at = (
        now + timedelta(minutes=policy.first_response_minutes) if policy else None
    )
    ticket.resolution_due_at = now + timedelta(minutes=policy.resolution_minutes) if policy else None
    ticket.save(
        update_fields=[
            "priority",
            "sla_policy",
            "first_response_due_at",
            "resolution_due_at",
            "updated_at",
        ]
    )
    _record(ticket, actor, "priority_changed", {"from": old_priority, "to": priority})
    _notify_ticket_participants(
        ticket,
        "ticket.priority",
        f"Ticket {ticket.ticket_number} priority changed to {priority}.",
        exclude=(actor,),
    )
    return ticket


@transaction.atomic
def update_ticket_details(*, ticket, actor, changes):
    if not (is_admin(actor) or can_manage_ticket(actor, ticket) or ticket.created_by_id == actor.id):
        raise PermissionDenied("You do not have permission to edit this ticket.")
    if ticket.created_by_id == actor.id and not is_admin(actor):
        if ticket.status != Ticket.Status.OPEN:
            raise PermissionDenied("Customers can only edit open tickets.")
        if set(changes) - {"title", "description", "category"}:
            raise PermissionDenied("Customers may only edit ticket details.")
    if changes.get("category") and not changes["category"].is_active:
        raise ValidationError({"category": "This category is inactive."})
    for key, value in changes.items():
        setattr(ticket, key, value)
    ticket.save(update_fields=[*changes.keys(), "updated_at"])
    _record(ticket, actor, "details_updated", {"fields": sorted(changes)})
    return ticket


@transaction.atomic
def add_comment(*, ticket, actor, content, is_internal=False, attachment=None):
    if not can_manage_ticket(actor, ticket) and ticket.created_by_id != actor.id:
        raise PermissionDenied("You do not have permission to comment on this ticket.")
    if is_internal and not can_manage_ticket(actor, ticket):
        raise PermissionDenied("Only support staff can add internal notes.")
    comment = Comment.objects.create(
        ticket=ticket, author=actor, content=content, is_internal=is_internal
    )
    if not ticket.first_response_at and actor != ticket.created_by and not is_internal:
        ticket.first_response_at = timezone.now()
        ticket.save(update_fields=["first_response_at", "updated_at"])
    _record(
        ticket,
        actor,
        "internal_note" if is_internal else "comment_added",
        {"comment_id": comment.pk},
    )
    if attachment:
        from .models import TicketAttachment

        TicketAttachment.objects.create(
            ticket=ticket,
            comment=comment,
            uploaded_by=actor,
            file=attachment,
            original_name=attachment.name.replace("\\", "/").rsplit("/", 1)[-1],
            size=attachment.size,
        )
    if is_internal:
        if ticket.assigned_agent and ticket.assigned_agent != actor:
            _notify(
                ticket.assigned_agent,
                ticket,
                "ticket.internal_note",
                f"An internal note was added to {ticket.ticket_number}.",
            )
    else:
        _notify_ticket_participants(
            ticket, "ticket.comment", f"A new comment was added to {ticket.ticket_number}.", exclude=(actor,)
        )
    return comment
