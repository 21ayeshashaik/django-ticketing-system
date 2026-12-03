from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from .models import (
    Comment,
    Notification,
    SLAPolicy,
    Team,
    TeamMembership,
    Ticket,
    TicketCategory,
    UserProfile,
)
from .services import create_ticket, transition_ticket
from .services import assign_ticket
from .tasks import scan_sla_deadlines

User = get_user_model()


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class SupportFlowTestCase(TestCase):
    def create_user(self, username, role=UserProfile.Role.CUSTOMER):
        user = User.objects.create_user(
            username=username, email=f"{username}@example.com", password="Safe-passphrase-749!"
        )
        user.profile.role = role
        user.profile.save()
        return user

    def create_ticket(self, owner=None, **kwargs):
        owner = owner or self.customer
        return Ticket.objects.create(
            title=kwargs.pop("title", "Cannot access my account"),
            description=kwargs.pop("description", "The sign-in page rejects my credentials."),
            created_by=owner,
            priority=kwargs.pop("priority", Ticket.Priority.MEDIUM),
            **kwargs,
        )

    def setUp(self):
        self.customer = self.create_user("customer")
        self.other_customer = self.create_user("other-customer")
        self.agent = self.create_user("agent", UserProfile.Role.AGENT)
        self.lead = self.create_user("lead", UserProfile.Role.TEAM_LEAD)
        self.admin = self.create_user("admin", UserProfile.Role.ADMIN)
        self.team = Team.objects.create(name="Customer care")
        TeamMembership.objects.create(team=self.team, user=self.lead, is_lead=True)
        TeamMembership.objects.create(team=self.team, user=self.agent)
        self.category = TicketCategory.objects.get(name="Technical")


class RegistrationAndTicketWorkflowTests(SupportFlowTestCase):
    def test_registration_creates_customer_and_login_works(self):
        response = self.client.post(
            reverse("signup"),
            {
                "username": "new-customer",
                "first_name": "New",
                "last_name": "Customer",
                "email": "new@example.com",
                "password1": "Uncommon-Password-984!",
                "password2": "Uncommon-Password-984!",
            },
        )
        self.assertRedirects(response, reverse("dashboard"))
        user = User.objects.get(username="new-customer")
        self.assertEqual(user.profile.role, UserProfile.Role.CUSTOMER)
        self.assertTrue(self.client.session.get("_auth_user_id"))

    def test_customer_can_create_ticket_and_receives_sla_deadlines(self):
        self.client.force_login(self.customer)
        response = self.client.post(
            reverse("create_ticket"),
            {
                "title": "Payment page failed",
                "description": "The payment page showed an error.",
                "category": self.category.pk,
                "priority": Ticket.Priority.HIGH,
            },
        )
        ticket = Ticket.objects.get(title="Payment page failed")
        self.assertRedirects(response, reverse("ticket_detail", args=[ticket.pk]))
        self.assertEqual(ticket.created_by, self.customer)
        self.assertEqual(ticket.ticket_number, f"SF-{ticket.pk:06d}")
        self.assertIsNotNone(ticket.sla_policy)
        self.assertGreater(ticket.resolution_due_at, timezone.now())
        self.assertTrue(ticket.history.filter(action="created").exists())
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.admin, event_type="ticket.created", ticket=ticket
            ).exists()
        )

    def test_customer_cannot_view_another_customers_ticket(self):
        private_ticket = self.create_ticket(owner=self.other_customer)
        self.client.force_login(self.customer)
        response = self.client.get(reverse("ticket_detail", args=[private_ticket.pk]))
        self.assertEqual(response.status_code, 404)
        response = self.client.get(reverse("tickets"))
        self.assertNotContains(response, private_ticket.ticket_number)

    def test_customer_can_reopen_own_resolved_ticket_only(self):
        own_ticket = self.create_ticket(status=Ticket.Status.RESOLVED)
        own_ticket.resolved_at = timezone.now()
        own_ticket.save(update_fields=["resolved_at"])
        self.client.force_login(self.customer)
        response = self.client.post(
            reverse("ticket_detail", args=[own_ticket.pk]), {"action": "reopen"}
        )
        own_ticket.refresh_from_db()
        self.assertRedirects(response, reverse("ticket_detail", args=[own_ticket.pk]))
        self.assertEqual(own_ticket.status, Ticket.Status.OPEN)
        self.assertIsNone(own_ticket.resolved_at)
        self.assertTrue(
            own_ticket.history.filter(action="status_changed", details__to="Open").exists()
        )

    def test_assigned_agent_can_change_status_and_unassigned_agent_cannot(self):
        assigned = self.create_ticket(assigned_agent=self.agent, assigned_team=self.team)
        unassigned = self.create_ticket(title="A different request")
        transition_ticket(ticket=assigned, actor=self.agent, new_status=Ticket.Status.IN_PROGRESS)
        self.assertEqual(assigned.status, Ticket.Status.IN_PROGRESS)
        with self.assertRaises(PermissionDenied):
            transition_ticket(ticket=unassigned, actor=self.agent, new_status=Ticket.Status.IN_PROGRESS)
        self.client.force_login(self.agent)
        response = self.client.get(reverse("ticket_detail", args=[unassigned.pk]))
        self.assertEqual(response.status_code, 404)

    def test_internal_notes_are_not_visible_to_customers(self):
        ticket = self.create_ticket()
        Comment.objects.create(
            ticket=ticket, author=self.agent, content="Private escalation notes", is_internal=True
        )
        self.client.force_login(self.customer)
        response = self.client.get(reverse("ticket_detail", args=[ticket.pk]))
        self.assertNotContains(response, "Private escalation notes")

    def test_internal_note_attachments_are_not_downloadable_by_customers(self):
        ticket = self.create_ticket()
        note = Comment.objects.create(
            ticket=ticket, author=self.agent, content="Private note", is_internal=True
        )
        from .models import TicketAttachment

        attachment = TicketAttachment.objects.create(
            ticket=ticket,
            comment=note,
            uploaded_by=self.agent,
            file="ticket_attachments/private.pdf",
            original_name="private.pdf",
            size=12,
        )
        self.client.force_login(self.customer)
        response = self.client.get(reverse("attachment_download", args=[attachment.pk]))
        self.assertEqual(response.status_code, 404)

    def test_team_lead_can_assign_only_within_their_team(self):
        ticket = self.create_ticket(assigned_team=self.team)
        assign_ticket(ticket=ticket, actor=self.lead, agent=self.agent, team=self.team)
        self.assertEqual(ticket.assigned_agent, self.agent)
        outsider = self.create_user("outsider", UserProfile.Role.AGENT)
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            assign_ticket(ticket=ticket, actor=self.lead, agent=outsider, team=self.team)

    def test_admin_can_change_roles_and_manage_users(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse("users"),
            {"action": "role", "user_id": self.customer.pk, "role": UserProfile.Role.AGENT},
        )
        self.assertRedirects(response, reverse("users"))
        self.customer.profile.refresh_from_db()
        self.assertEqual(self.customer.profile.role, UserProfile.Role.AGENT)
        self.assertContains(self.client.get("/admin/"), "Ticket")

    def test_upload_validation_rejects_misleading_file_extension(self):
        self.client.force_login(self.customer)
        response = self.client.post(
            reverse("create_ticket"),
            {
                "title": "Unsafe upload",
                "description": "Testing attachment validation.",
                "category": self.category.pk,
                "priority": Ticket.Priority.LOW,
                "attachment": SimpleUploadedFile("script.pdf", b"<script>alert(1)</script>"),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Ticket.objects.filter(title="Unsafe upload").exists())


class RoleScopedAPITests(SupportFlowTestCase):
    def test_customer_api_list_and_detail_are_scoped(self):
        own = self.create_ticket()
        private = self.create_ticket(owner=self.other_customer, title="Private ticket")
        client = APIClient()
        client.force_authenticate(self.customer)
        response = client.get("/api/tickets/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["id"] for item in response.data["results"]], [own.pk])
        self.assertEqual(client.get(f"/api/tickets/{private.pk}/").status_code, 404)

    def test_api_denies_customer_status_changes_and_internal_notes(self):
        ticket = self.create_ticket()
        client = APIClient()
        client.force_authenticate(self.customer)
        response = client.post(
            f"/api/tickets/{ticket.pk}/status/",
            {"status": Ticket.Status.IN_PROGRESS},
            format="json",
        )
        self.assertEqual(response.status_code, 403)
        response = client.post(
            f"/api/tickets/{ticket.pk}/comments/",
            {"content": "not for customers", "is_internal": True},
            format="json",
        )
        self.assertEqual(response.status_code, 403)

    def test_api_registration_uses_django_password_validators(self):
        client = APIClient()
        response = client.post(
            "/api/auth/register/",
            {"username": "weak", "password": "password", "email": "weak@example.com"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        client = APIClient(enforce_csrf_checks=True)
        response = client.post(
            "/api/auth/register/",
            {
                "username": "csrf-customer",
                "password": "Uncommon-Api-Password-659!",
                "email": "csrf@example.com",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 403)
        client = APIClient()
        response = client.post(
            "/api/auth/register/",
            {
                "username": "api-customer",
                "password": "Uncommon-Api-Password-659!",
                "email": "api@example.com",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(User.objects.get(username="api-customer").profile.role, UserProfile.Role.CUSTOMER)


class SLAMonitoringTests(SupportFlowTestCase):
    def test_sla_scan_creates_one_warning_per_ticket_and_deadline(self):
        ticket = create_ticket(
            actor=self.customer,
            cleaned_data={
                "title": "SLA scan test",
                "description": "Check warning generation.",
                "priority": Ticket.Priority.URGENT,
                "category": self.category,
            },
        )
        policy = SLAPolicy.objects.get(priority=Ticket.Priority.URGENT)
        due_at = timezone.now() + timedelta(minutes=policy.warning_minutes - 1)
        ticket.first_response_due_at = due_at
        ticket.resolution_due_at = due_at
        ticket.save(update_fields=["first_response_due_at", "resolution_due_at"])
        created_first = scan_sla_deadlines()
        created_second = scan_sla_deadlines()
        self.assertGreater(created_first, 0)
        self.assertEqual(created_second, 0)
        self.assertTrue(
            Notification.objects.filter(ticket=ticket, event_type="sla.warning").exists()
        )
