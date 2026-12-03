from datetime import timedelta

from celery import shared_task
from django.core.mail import send_mail
from django.utils import timezone

from .models import Notification, Ticket


@shared_task(autoretry_for=(Exception,), retry_backoff=True, max_retries=3)
def send_notification_email(subject, message, recipient_email):
    if not recipient_email:
        return "skipped"
    return send_mail(
        subject,
        message,
        None,
        [recipient_email],
        fail_silently=False,
    )


@shared_task
def scan_sla_deadlines():
    now = timezone.now()
    tickets = Ticket.objects.select_related("sla_policy", "created_by", "assigned_agent").filter(
        sla_policy__is_active=True
    ).exclude(status__in=[Ticket.Status.RESOLVED, Ticket.Status.CLOSED])
    created = 0
    for ticket in tickets.iterator():
        deadlines = []
        if not ticket.first_response_at and ticket.first_response_due_at:
            deadlines.append(("first-response", ticket.first_response_due_at))
        if ticket.resolution_due_at:
            deadlines.append(("resolution", ticket.resolution_due_at))
        recipients = {ticket.created_by}
        if ticket.assigned_agent_id:
            recipients.add(ticket.assigned_agent)
        for kind, deadline in deadlines:
            breached = deadline <= now
            warning_at = deadline - timedelta(minutes=ticket.sla_policy.warning_minutes)
            if not breached and warning_at > now:
                continue
            event_type = "sla.breach" if breached else "sla.warning"
            for recipient in recipients:
                key = f"{event_type}:{kind}:{ticket.pk}:{deadline.isoformat()}:{recipient.pk}"
                _, was_created = Notification.objects.get_or_create(
                    dedupe_key=key,
                    defaults={
                        "recipient": recipient,
                        "ticket": ticket,
                        "event_type": event_type,
                        "message": (
                            f"The {kind.replace('-', ' ')} SLA for {ticket.ticket_number} "
                            f"{'has been breached' if breached else 'is approaching'}."
                        ),
                    },
                )
                created += int(was_created)
    return created
