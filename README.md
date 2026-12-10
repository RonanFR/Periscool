# Periscool
Lunchtime &amp; extracurricular activity optimizer for primary schools

## Development commands

Run `make` or `make help` to list the available commands. They require GNU
Make and [uv](https://docs.astral.sh/uv/), and are grouped under `make/`.

- `make setup` installs the project and development dependencies.
- `make test` runs the tests; pass options with, for example,
  `make test PYTEST_ARGS="tests/unit -q"`.
- `make lint` checks Python code with Ruff; `make lint-fix` applies available
  safe lint fixes. `make format-check` checks formatting without changing files,
  while `make format` applies formatting. Review changes made by fix commands.
- `make type-check` runs mypy on `src`, `tests`, and `migrations`. With mypy's
  defaults, fully unannotated function bodies are not type-checked.
- `make check` runs the lint, formatting, and type checks and the tests.
- `make db-upgrade` applies migrations, `make db-current` shows the current
  database revision, and `make db-history` lists migration history. Set
  `DATABASE_URL` as described below before commands that connect to the database.
- `make launch-app` starts the student-form app and authenticated admin
  cockpit using `config/dev.env` by default. Set `ENV` to another config-file
  path to use different settings.
- `make launch-cockpit` starts only the French Taipy administrator interface
  on `http://127.0.0.1:5000`; use it when the API is already running.

## Local development with Docker Compose

The `compose.yaml` setup is for local development only, not production. It runs
PostgreSQL in a container and the student-form server on the host. Docker
Engine and Docker Compose with support for `up --wait` are required.

The non-secret development settings are in `config/dev.env`. By default,
`make launch-app` loads this file and passes it to Compose. To use a different
set of settings, pass its path, for example `make launch-app ENV=config/test.env`.
Config-file assignments must be compatible with both a POSIX shell and
Compose. Keep the host bound to loopback unless you intend to expose the
database and server. The password is supplied separately and must not be
added to the config file. The selected file's values take precedence over
matching variables already set in the shell; when invoking Compose directly,
shell variables take precedence over the file.

In Bash, supply a password without putting it in shell history:

```sh
read -rs -p "Local database password: " PERISCOOL_DB_PASSWORD; echo
export PERISCOOL_DB_PASSWORD
make launch-app
```

`make launch-app` waits for PostgreSQL, constructs a local `DATABASE_URL`,
applies migrations, and starts the server at `http://127.0.0.1:8000` by
default. It ignores any existing `DATABASE_URL`. The default database binding
is `127.0.0.1:55432`; an occupied port causes startup to fail. The password is
available to the container environment, so use a separate development-only
password and no real school data. Keep the database name, user, and password
consistent across restarts: PostgreSQL applies them only when initializing an
empty data volume.
Changing these settings does not rename an existing database or user or change
their password. Earlier local startup connected to `periscool_dev` instead of
Compose's `periscool_db_dev`; if you created that separate database, back it
up and migrate any data you need.

Stop the server with Ctrl+C. The database continues running; stop it in the
same environment with:

```sh
docker compose --env-file config/dev.env -f compose.yaml stop db
```

Its named volume persists across container restarts and removal.
Removing the volume deletes the local database; volumes are not backups.
If you previously ran PostgreSQL 19 with a volume mounted at
`/var/lib/postgresql/data`, its actual data may be in an anonymous volume.
Back it up and migrate it before recreating that container; the current mount
at `/var/lib/postgresql` does not automatically transfer that data.

## Database setup

PostgreSQL is a separate server: SQLAlchemy defines tables in
`src/periscool/db/models/`, while `src/periscool/db/session.py` configures
connections and sessions. Alembic migrations create and update the schema;
starting the application does not create tables automatically.

1. Install and start PostgreSQL. Create an empty database and a dedicated
   login role that owns it (using a PostgreSQL administrator account), for
   example:

   ```sql
   CREATE ROLE periscool LOGIN;
   CREATE DATABASE periscool OWNER periscool;
   ```

   Set a password with `psql`'s `\password periscool`, and configure PostgreSQL
   authentication as needed. Do not expose PostgreSQL publicly.
2. Install dependencies with `uv sync`. Supply `DATABASE_URL` securely in
   your environment or deployment secret manager. Its format is
   `postgresql+psycopg://USER:PASSWORD@HOST:5432/DATABASE`. URL-encode
   special characters in the username and password. Do not commit credentials
   or place real passwords in shell history.
3. From the repository root, initialize the **empty** database:

   ```sh
   uv run alembic upgrade head
   ```

   The initial migration represents the existing ORM models. Do not run it
   against an existing, independently created schema without planning how to
   reconcile that schema first.

The prototype migration history has been replaced with a new initial revision.
Databases using earlier revisions cannot be upgraded automatically; use a
fresh empty development database or reconcile the existing database separately.
Do not use `alembic stamp` unless its schema actually matches the revision.

When models change, generate and review a migration with
`uv run alembic revision --autogenerate -m "describe change"`, then apply it
with `uv run alembic upgrade head` as a controlled deployment step. Back up
the database and test restoration; migrations are not backups.

Application code can create one engine and session factory at startup, and
use a short-lived transaction for each unit of work:

```python
from periscool.db.session import create_db_engine, create_session_factory

engine = create_db_engine()
sessions = create_session_factory(engine)

with sessions.begin() as session:
    # Read or write ORM objects using session.
    ...

engine.dispose()  # at application shutdown
```

The transaction commits on success and rolls back on an exception. Engine
creation does not itself connect to PostgreSQL; connection errors appear when
the first connection is acquired.

## Student form

The initial student form is served by FastAPI and Jinja2. Apply database
migrations before starting it. If you already applied the previous development
schema, recreate the development database first; the initial migration was reset.

```sh
uv run alembic upgrade head
uv run uvicorn periscool.web.student_forms:app --host 0.0.0.0 --no-access-log
```

The student or a parent can complete the form using a private link of the form
`/forms/{private_token}`. Each token is bound to one student and school year;
old year-bearing links must be replaced. Only the school year set with
`set_active_school_year()` in `periscool.services.school_settings` is
accessible, and links can be generated or revoked only for that year. Switching
years suspends links for the previous year without revoking them; they work
again if that year is reactivated, unless individually revoked or replaced.
The form-editing switch is closed by default for each year. The administrator
cockpit manages links, the active year, and that year's editing switch. Until
activity eligibility is modeled, the form displays all activities configured
for its year. Configure the reverse proxy not to
record student-form link paths, which contain bearer credentials.

## Administrator cockpit

Apply `uv run alembic upgrade head` to the existing database before launching.
The cockpit migration preserves answers and copies the former shared activity
catalogue into every configured year, remapping references. It requires an
online database connection. Duplicate case-insensitive student or activity
names must be manually disambiguated first; existing activities require at least
one configured school year. Downgrading a populated year-specific catalogue
would lose meaning and is rejected: restore a backup instead.

With `DATABASE_URL` configured securely as above, provision an administrator:

```sh
uv run periscool admin-account admin
```

The command prompts for a password and confirmation without echoing either.
Passwords must contain at least 12 characters. Running it again resets the
password and revokes existing sessions. To disable access:

```sh
uv run periscool admin-account admin --disable
```

Provision an administrator account before logging in. `make launch-app` starts
both the API (`http://127.0.0.1:8000`) and the cockpit
(`http://127.0.0.1:5000`). For local development, it generates a temporary
cockpit signing secret if `PERISCOOL_COCKPIT_SECRET` is unset; set that variable
explicitly when you need a stable secret across restarts. To run only the
cockpit separately, start the API first and set a secret:

```sh
export PERISCOOL_COCKPIT_SECRET="$(uv run python -c 'import secrets; print(secrets.token_urlsafe(48))')"
make launch-cockpit
```

Supply a persistent, random secret through deployment secret management in
production; do not commit it. Local defaults:

| Variable | Default |
| --- | --- |
| `PERISCOOL_API_URL` | `http://127.0.0.1:8000` |
| `PERISCOOL_COCKPIT_ORIGIN` | `http://127.0.0.1:5000` |
| `PERISCOOL_FORM_ORIGIN` | `http://127.0.0.1:8000` |

The API URL is reachable from the Taipy server; the form origin is reachable
from parents. In production use HTTPS for both public origins, keep the API
private or protect its public administrative endpoints, and configure proxy
routing to the existing services. The cockpit binds loopback on port 5000.
HTTP cookies are permitted only for local loopback development. Sessions expire
after eight hours. Failed logins are bounded per account and source address;
the source-address limiter is process-local. Use a single API process for this
initial deployment. The cockpit deliberately supports the tested Taipy 4.1
minor series; retest HTTP/WebSocket isolation before upgrading.

In the student list, click a row to select it, choose a year, and click
“Ouvrir l’élève sélectionné”. Click a selected row again to deselect it.
Multiple rows can be selected for deletion, but only one can be opened.

To test a parent form from an empty database:

1. Log in, create a school year, and select it.
2. Add periods starting at 1 and activities with their durations; save.
3. Confirm activation of that year.
4. Add students manually or import students/classes, then canteen attendance.
5. Open an individual student, enable parent editing for the active year, and
   create the private link. Link replacement revokes its predecessor.
6. Fill and save the parent form; inspect or edit answers in the advanced
   section. Administrators can edit active-year answers even when parent editing
   is closed.

### Separate CSV imports and exports

Download templates from each import page. Use UTF-8 (a BOM is accepted), comma
or semicolon separators, and the exact headers:

| Import | Headers |
| --- | --- |
| Students/classes | `prenom,nom,classe` |
| Canteen attendance | `prenom,nom,lundi,mardi,jeudi,vendredi` |
| Activity rankings | `prenom,nom,activite,rang` |
| Availability overrides | `prenom,nom,periode,jour,disponibilite` |

The school-data imports are directly accessible; the two answer imports are
advanced features, restricted to the active year. Names are trimmed and matched
case-insensitively as a first/last pair, while preserving display spelling.
The pair is unique: add a distinguishing suffix for real homonyms. Renaming
an existing student should be done manually, not by importing a different name.
Classes use their names as identifiers.

Only students/classes imports create students. Other imports reject unknown
students. Canteen values are `oui`, `non`, or `inconnu` (an empty cell also means
unknown). Override values are `oui`, `non`, or `heritage`; `heritage` explicitly
clears that override. Days are `lundi`, `mardi`, `jeudi`, and `vendredi`.
Rankings merge supplied activities into current answers; the final ranks must
be unique and contiguous starting at 1.

Repeated keys use the last row, with row-number warnings in the preview.
Each confirmed import is atomic; omission never deletes data. Uploads are
limited to 2 MiB and 10,000 data rows. Preview confirmations expire after
15 minutes, are bound to the file/account, and reject changed data. Restarting
the API also invalidates outstanding confirmations. Explicit overrides survive
school-baseline changes; stale manual answers are rejected rather than
overwritten.

Separate exports are available for school records and selected-year answers,
including past years in read-only mode. Spreadsheet-sensitive text cells are
escaped with an apostrophe; the importer reverses this escape for round trips.
Selected students can be deleted only after reviewing and confirming the impact
across **all years**. This permanently removes their answers and private links.
