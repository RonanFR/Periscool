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
- `make launch-app` starts the app using `config/dev.env` by default. Set
  `ENV` to another config-file path to use different settings.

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
The form-editing switch is closed by default. The authenticated
administrator interface for managing links, the active year, and the editing
switch is not implemented yet. Until activity eligibility is modeled, the
form displays all configured activities. Configure the reverse proxy not to
record student-form link paths, which contain bearer credentials.
