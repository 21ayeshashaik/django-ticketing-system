# SupportFlow

SupportFlow is a Django-based customer support workspace for managing customer requests, agent queues, team assignments, SLA deadlines, and support analytics. It upgrades the original ticket app while retaining its Django user table and existing ticket records.

## Features

- Customer, Support Agent, Team Lead, and Administrator roles with server-side, object-level ticket access rules.
- Customer registration, session login/logout, password change, and Django password reset.
- Role-aware dashboards, searchable and filterable ticket queues, sorting, and pagination.
- Ticket assignment, priority and status workflow, customer reopening of resolved tickets, comments, staff-only internal notes, and activity history.
- Private file attachments validated by extension, size, and basic file signature; downloads require ticket access.
- Team membership and management, in-app notifications, SLA policy defaults, deadline indicators, and breach/warning generation.
- Staff analytics for ticket volume, category and priority distribution, first response, resolution time, and SLA compliance.
- Django REST Framework API with session authentication, filtering, pagination, role-scoped queries, and OpenAPI/Swagger documentation.
- SQLite for a no-service local setup; PostgreSQL, Redis, and Celery configuration for deployment and background monitoring.

## Architecture

The existing `tickets` Django app remains the domain boundary to avoid breaking its installed migrations and existing data. The domain is organized into focused modules:

- `tickets/models.py` — user profiles, teams, tickets, SLA policies, attachments, history, notifications, and audit records.
- `tickets/permissions.py` — reusable role and ticket-scope rules.
- `tickets/services.py` — transactional workflow operations and event recording.
- `tickets/views.py` and `tickets/templates/` — server-rendered, responsive application.
- `tickets/api.py`, `tickets/serializers.py`, and `tickets/api_urls.py` — REST API.
- `tickets/tasks.py` — asynchronous email helper and SLA deadline scanner.
- `ticket_system/settings.py` — environment-aware SQLite/PostgreSQL, security, static asset, API, and Celery configuration.

Roles live on a one-to-one `UserProfile` rather than a new custom user model. This preserves current `auth_user` IDs and password hashes and avoids a risky custom-user migration after the original migrations have already been applied.

## Database design and migration safety

The additive migration adds `UserProfile`, `Team`, `TeamMembership`, `TicketCategory`, `SLAPolicy`, `TicketAttachment`, `TicketHistory`, `Notification`, and `AuditLog`, and extends the existing ticket/comment tables. It does not drop existing user or ticket tables.

On migration:

- Existing users remain in `auth_user`; existing superusers receive the Administrator profile, and other existing accounts receive the Customer profile by default.
- Existing tickets and comments are retained. Existing tickets receive a stable `SF-000001`-style public identifier and retain their status, priority, creator, and description.
- Initial categories and priority-based elapsed-time SLA policies are seeded idempotently.
- Ticket requester and comment author deletion behavior changes to `PROTECT`, helping prevent accidental loss of support history.

**Back up the database before applying migrations.** For SQLite, stop the app and copy the file first:

```powershell
Copy-Item .\db.sqlite3 .\db.sqlite3.backup
python manage.py migrate
```

For production, rehearse the migration against a recent database copy and verify user, ticket, and comment counts before cutover. The migration was exercised against a disposable copy of the repository database; the original working database was not changed during validation.

## Technology

- Python 3.10+
- Django 4.2+ (tested here with Django 6.0.11)
- Django REST Framework, django-filter, drf-spectacular
- SQLite locally; PostgreSQL through `DATABASE_URL`
- Celery and Redis for periodic SLA checks and optional asynchronous notification email
- WhiteNoise for collected static assets
- Chart.js for dashboard visualizations

Install dependencies from [requirements.txt](requirements.txt).

## Local setup (Windows PowerShell)

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

Open `http://127.0.0.1:8000/`. The project defaults to local SQLite and Django’s console email backend. The first superuser is an Administrator. Administrators can create users, change roles, and assign team membership from **User management**; teams, categories, and SLA policies can also be maintained in Django admin.

The project intentionally does not load `.env` files. Set environment variables in the process environment or your deployment platform.

## Environment configuration

| Variable | Purpose | Local default |
|---|---|---|
| `DJANGO_DEBUG` | Django debug mode; set to `False` in production | `True` |
| `DJANGO_SECRET_KEY` | Secret key; required when debug is disabled | Local-only development key |
| `DJANGO_ALLOWED_HOSTS` | Comma-separated allowed hostnames | `localhost,127.0.0.1,[::1],testserver` |
| `DATABASE_URL` | PostgreSQL URL, e.g. `postgresql://user:pass@localhost:5432/supportflow` | SQLite |
| `SQLITE_PATH` | Optional SQLite file override | `db.sqlite3` |
| `DB_CONN_MAX_AGE` | PostgreSQL connection persistence seconds | `60` |
| `DB_SSLMODE` | PostgreSQL SSL mode | `prefer` |
| `CSRF_TRUSTED_ORIGINS` | Comma-separated HTTPS origins in production | Empty |
| `DJANGO_EMAIL_BACKEND` | Email backend | Django console backend |
| `EMAIL_HOST`, `EMAIL_PORT` | SMTP server settings | `localhost`, `25` |
| `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` | SMTP credentials | Empty |
| `EMAIL_USE_TLS` | Enable SMTP STARTTLS | `False` |
| `DEFAULT_FROM_EMAIL` | Sender address | `SupportFlow <support@localhost>` |
| `CELERY_BROKER_URL` | Redis broker URL | `redis://localhost:6379/0` |
| `NOTIFICATION_EMAILS_ENABLED` | Queue email for in-app notifications | `False` |

When `DJANGO_DEBUG=False`, set a strong `DJANGO_SECRET_KEY`, real `DJANGO_ALLOWED_HOSTS`, HTTPS, and suitable `CSRF_TRUSTED_ORIGINS`. Secure cookies, SSL redirection, HSTS, content-type protection, and production static storage are configured for that mode. Review TLS/proxy and HSTS settings for the actual deployment topology before exposure.

To use PostgreSQL in PowerShell:

```powershell
$env:DATABASE_URL = "postgresql://supportflow:your-password@localhost:5432/supportflow"
python manage.py migrate
```

The same Django migrations support both SQLite and PostgreSQL. Do not put database credentials or production secrets in source control.

## Authentication and roles

- **Customer:** sees and comments on their own tickets; can reopen their own resolved requests.
- **Support Agent:** sees assigned tickets and can update status, priority, replies, and internal notes.
- **Team Lead:** sees tickets assigned to their teams and can manage assignments for their team.
- **Administrator:** system-wide ticket visibility, user/role/team management, configuration, audit records, and analytics.

Roles and assignment checks are enforced in the views, API querysets, and shared workflow services. Hiding a link in the UI is not treated as authorization. Public registration creates Customer accounts only.

## Ticket workflow and SLA behavior

Statuses are Open, Assigned, In Progress, Pending Customer, Resolved, and Closed. Priorities are Low, Medium, High, and Urgent. Status changes are checked against allowed transitions and recorded in ticket history and audit logs.

Default SLA targets are elapsed-time targets (not business hours): Low 8h/48h, Medium 4h/24h, High 1h/8h, and Urgent 15m/4h for first response/resolution. Administrators can change targets and warning windows. Configure the schedule below for periodic in-app warning/breach notifications. Holiday calendars, business hours, escalation policies, and external malware scanning are not implemented.

## REST API

All API routes are under `/api/` and use Django session authentication. Authenticated write requests require CSRF protection.

- `POST /api/auth/register/`, `POST /api/auth/login/`, `POST /api/auth/logout/`
- `/api/users/`, `/api/teams/`, `/api/categories/`, `/api/sla-policies/`
- `/api/tickets/` with search, filters, ordering, and pagination
- `/api/tickets/{id}/status/`, `/priority/`, `/assign/`, `/comments/`
- `/api/comments/`, `/api/attachments/`, `/api/notifications/`, `/api/analytics/`
- `GET /api/schema/` — OpenAPI schema
- `GET /api/docs/` — Swagger UI

Most list endpoints use page-number pagination. Ticket and comment querysets are scoped to the current user’s role. API errors use an `errors` and `status` response envelope. Use the Swagger UI to inspect request and response schemas.

## Background processing and email

Without Redis, use SQLite and run the SLA scanner on demand:

```powershell
python manage.py monitor_sla
```

With Redis available, start Celery worker and beat in separate processes (use Linux/WSL or a supported deployment environment for Celery workers):

```sh
celery -A ticket_system worker -l info
celery -A ticket_system beat -l info
```

Set `CELERY_BROKER_URL` and `NOTIFICATION_EMAILS_ENABLED=True` to queue notification email. Configure SMTP variables separately. The default local email backend prints messages to the console; email delivery is not enabled by default.

## Static assets and screenshots

The responsive templates and stylesheet are in `tickets/templates/` and `tickets/static/tickets/app.css`. Dashboard charts load Chart.js from a CDN, so chart rendering requires a network connection.

![SupportFlow administrator dashboard](tickets/static/tickets/supportflow-dashboard.png)

For production static assets:

```powershell
python manage.py collectstatic --noinput
```

WhiteNoise serves collected static files. User uploads remain in private local storage and are only served through an access-checked download view; production deployments should use durable private storage and backups.

## Tests and checks

```powershell
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test tickets
python manage.py spectacular --validate
```

Tests cover registration, ticket creation, customer isolation, assignment and workflow permissions, internal-note visibility, attachment validation, API authorization/CSRF/password validation, and idempotent SLA warnings.

## Deployment notes and limitations

- Set `DJANGO_DEBUG=False`, secret/host/CSRF/database/email variables, and HTTPS options before production.
- Provision PostgreSQL and Redis separately. Redis/Celery are optional for local use; scheduled SLA notifications require Celery beat or periodic `monitor_sla` runs.
- Run migrations and `collectstatic`; run the WSGI application with a production server such as Waitress or a Linux WSGI server.
- Configure persistent, private media storage and backups. Current upload validation restricts file types, basic signatures, and size; it is not a malware scanner.
- SLA calculations use elapsed time in UTC, not working schedules or holidays.
- Authentication uses Django sessions. Token/JWT authentication, email verification, invitation expiry, and API throttling are not configured.
- The app is kept in a single Django domain app for migration continuity; further app extraction can be done incrementally after the migration baseline is established.
