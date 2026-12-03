from django.core.management.base import BaseCommand

from tickets.tasks import scan_sla_deadlines


class Command(BaseCommand):
    help = "Create in-app notifications for approaching or breached SLA deadlines."

    def handle(self, *args, **options):
        created = scan_sla_deadlines()
        self.stdout.write(self.style.SUCCESS(f"Created {created} SLA notification(s)."))
