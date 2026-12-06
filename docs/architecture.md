# Periscool architecture

## Status

Agreed target architecture. Implementation is incremental; this document
does not imply that these components already exist.

## Scope

Support approximately 500 children, with:
- A parent website for activity preferences and availability.
- A Taipy administration interface.
- An activity-allocation solver.

## Technology choices

- FastAPI serves parent pages, handles submissions, and exposes the admin API.
- Jinja2 renders parent forms; no separate frontend application is required.
- Taipy provides the administration interface.
- PostgreSQL stores school records, configuration, and parent answers.
- SQLAlchemy manages database access; Alembic manages schema migrations.
- Docker Compose deploys the application on a single server.

## Deployment

Run separate services for:
1. PostgreSQL.
2. FastAPI and Jinja2.
3. Taipy.

Provide HTTPS and routing through a reverse proxy, unless the hosting
platform already provides them.

Parents access FastAPI directly through HTTPS routing.
The Taipy server calls authenticated FastAPI endpoints.
FastAPI owns application database reads and writes.

Do not expose PostgreSQL publicly. Persist its data in a volume and
maintain separate, restorable backups.

This deployment does not provide high availability: all services depend
on the same server.

## Application boundaries

- web/: FastAPI routes, parent templates, static assets, and Taipy UI.
- services/: Shared business rules and application workflows.
- db/: SQLAlchemy models and database session management.
- solver/: Optimization logic, independent of web presentation.
- cli/: Command-line entry points.
- Repository-level migrations/: Alembic migrations.

Keep routes and UI callbacks thin. Enforce business rules in services,
not independently in each interface.

Do not add further services or containers without a concrete need.

## School data and parent answers

Use one database with separate tables for imported school records and
parent answers.

Imported school records include stable child identifiers, names,
classes, and baseline canteen attendance by period and weekday.
Periods are identified by school year and period number together;
period numbers start at 1 and are contiguous within each year (there 
are typically 2 or 3 periods each year).

Parent answers include:
- One activity ranking per child and school year, shared across that year's periods.
- Only selected activities; unranked activities are not desired.
- Availability overrides by period and weekday.

Effective availability uses a parent override when present, otherwise
the school baseline. An explicit "not attending" value is different
from the absence of an override.

School-data imports must not silently erase parent answers. Changes
that invalidate existing answers must be surfaced for resolution.

## Parent forms and editing

Each child has one persistent, personalized form accessed through a
private link. Available activity choices depend on eligibility.

Parents explicitly save their answers. They may submit changes only
while an administrator has enabled parent editing.

Administrators may edit any child's form, including when parent editing
is disabled.

Enforce editing permissions and eligibility on the server. Detect
stale submissions to prevent silent overwrites, and record who changed
answers and when.

For the first parent-form increment, the school year is embedded in the
private URL. Only the year activated by an administrator is accessible;
changing the active year invalidates access through the previous year's
URLs. All configured activities are shown until per-student activity
eligibility is modeled.

## Security and operations

Private links are bearer credentials: anyone possessing a link can
access its form.

Use unguessable, revocable tokens; store token hashes rather than raw
tokens. Avoid recording tokens in application and proxy logs.
Redact parent-link paths in reverse-proxy logs as well as application
access logs.

Require authenticated administrative access and authenticated
Taipy-to-API requests. Internal networking is not authorization.

Use HTTPS, appropriate CSRF protection for browser submissions, and
secrets supplied outside source control and container images.

Run schema migrations as a controlled deployment step. Test database
backup restoration.

## Initial administration scope

- Import and validate school CSV files.
- Configure periods, activities, and eligibility.
- Enable or disable parent editing.
- Generate and revoke private links.
- View and edit any child's form.
- View and export responses.

Automated email delivery and solver integration are deferred.