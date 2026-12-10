# Periscool architecture

## Status

Agreed target architecture. Implementation is incremental; this document
does not imply that these components already exist.

## Scope

Support approximately 500 children, with:
- A website for student activity preferences and availability.
- A Taipy administration interface.
- An activity-allocation solver.

## Technology choices

- FastAPI serves student forms, handles submissions, and exposes the admin API.
- Jinja2 renders student forms; no separate frontend application is required.
- Taipy provides the administration interface.
- PostgreSQL stores school records, configuration, and student-form answers.
- SQLAlchemy manages database access; Alembic manages schema migrations.
- Docker Compose deploys the application on a single server.

## Deployment

Run separate services for:
1. PostgreSQL.
2. FastAPI and Jinja2.
3. Taipy.

Provide HTTPS and routing through a reverse proxy, unless the hosting
platform already provides them.

Students and parents access FastAPI directly through HTTPS routing.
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

## School data and student-form answers

Use one database with separate tables for imported school records and
student-form answers.

Imported school records include stable child identifiers, names,
classes, and baseline canteen attendance by period and weekday.
Periods are identified by school year and period number together;
period numbers start at 1 and are contiguous within each year (there 
are typically 2 or 3 periods each year).

Parent answers include:
- One activity ranking per child and school year, shared across that year's periods.
- Only selected activities; unranked activities are not desired.
- Availability overrides by period and weekday.

Effective availability uses a form override when present, otherwise
the school baseline. If no school baseline is recorded for a weekday,
availability defaults to available until one is supplied. The current
implementation shares each weekday's school baseline across periods;
form overrides remain specific to a period and weekday. An explicit
override is different from the absence of one, even when it matches the
current default.

School-data imports must not silently erase student-form answers. Changes
that invalidate existing answers must be surfaced for resolution.

Student first and last names are separate display fields. Their trimmed,
case-folded pair is unique; manually distinguish genuine homonyms. CSV imports
match this pair and upsert records. Each import type has its own template:
students/classes, canteen attendance, activity rankings, and availability
overrides. Repeated keys use the last row with a warning. Omitted records are
never deleted. Validate and preview the entire file before an atomic commit.

Activity catalogues and form-editing settings belong to a school year. New
years start closed and unconfigured, and are created separately from activation.
Past-year answers can be viewed and exported but not edited. Historical
configuration with existing forms or answers is read-only. Student deletion is
the explicit exception: confirmed deletion removes that student's related data
across all years and reports its irreversible impact beforehand.

## Student forms and editing

Each child has a personalized form per school year, accessed through a
private link. Available activity choices depend on eligibility.

The student or parent completing the form explicitly saves their answers.
They may submit changes only while an administrator has enabled form editing.

Administrators may edit any child's form, including when form editing is
disabled.

Enforce editing permissions and eligibility on the server. Detect
stale submissions to prevent silent overwrites. Store only current answers;
submission history is not retained.

Each private token is bound to a child and school year, which is not part of
the URL. The active school year is shared application configuration, separate
from the student-form editing switch. Only the year activated by an
administrator is accessible, and links are issued and revoked for that year.
Changing the active year suspends other
years' links without revoking them; unrevoked links work again if their year is
reactivated. Replacing a link revokes its predecessor for that child and year.
All configured activities are shown until per-student activity eligibility is
modeled.

## Security and operations

Student-form links are bearer credentials: anyone possessing a link can
access its form.

Use unguessable, revocable tokens; store token hashes rather than raw
tokens. Avoid recording tokens in application and proxy logs.
Redact student-form link paths in reverse-proxy logs as well as application
access logs.

Require authenticated administrative access and authenticated
Taipy-to-API requests. Internal networking is not authorization. Local accounts
are provisioned by a command, with no public registration. Passwords are hashed;
opaque sessions expire and are revoked on logout, password reset, or account
disablement. FastAPI authorizes every administrator read and write.

The Taipy transport binds HTTP and WebSocket state identifiers to authenticated
HttpOnly browser-session cookies; client-supplied identifiers cannot select
another session. A small version-bound adapter guards these entry points before
Taipy accesses state. The supported Taipy minor version is constrained, and
upgrades require transport-isolation regression tests. Browser forms have CSRF
tokens; allowed browser/WebSocket origins are explicit. API bearer tokens are
supplied by the Taipy server, not stored in bound UI variables.
During the initial WebSocket identification, replace Taipy's browser-stored
identifier with the authenticated cookie's scope, so a previous login's cached
identifier cannot block a new session. Subsequent messages and HTTP requests
still reject identifiers belonging to another session.
If Flask's signed session is missing while the administrator cookie remains
valid, initialize a new CSRF token before rendering forms; form submissions
still require that token. Taipy callback wrappers must expose explicit event
parameters because Taipy 4.1 dispatches using the wrapper's positional argument
count rather than its decorated signature.
Cockpit tables rebuild their column metadata when bound data changes: empty
list columns initially infer numeric types, which must not persist when text
such as ISO dates, names, or availability labels is loaded.

Use HTTPS, appropriate CSRF protection for browser submissions, and
secrets supplied outside source control and container images.

Run schema migrations as a controlled deployment step. Test database
backup restoration.

## Initial administration scope

- Import and validate school CSV files.
- Configure periods, activities, and eligibility.
- Enable or disable student-form editing.
- Generate and revoke private links.
- View and edit any child's form.
- View and export responses.

Automated email delivery and solver integration are deferred.