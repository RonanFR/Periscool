ENV ?= config/dev.env

.PHONY: launch-app launch-cockpit

launch-cockpit:
	@$(UV) run python -m periscool.web.admin_cockpit

launch-app: SHELL := /bin/bash
launch-app:
	@set -e; \
	set -a; . "$(ENV)"; set +a; \
	: "$${PERISCOOL_DB_PASSWORD:?Set PERISCOOL_DB_PASSWORD}"; \
	docker compose --env-file "$(ENV)" -f compose.yaml up -d --wait --wait-timeout 60 db; \
	DATABASE_URL="$$( $(UV) run python -c 'import os; from sqlalchemy.engine import URL; print(URL.create("postgresql+psycopg", username=os.environ["PERISCOOL_DB_USER"], password=os.environ["PERISCOOL_DB_PASSWORD"], host=os.environ["PERISCOOL_HOST"], port=int(os.environ["PERISCOOL_DB_PORT"]), database=os.environ["PERISCOOL_DB_NAME"]).render_as_string(hide_password=False))' )"; \
	export DATABASE_URL; \
	$(UV) run alembic upgrade head; \
	if [ -z "$${PERISCOOL_COCKPIT_SECRET:-}" ]; then \
		PERISCOOL_COCKPIT_SECRET="$$( $(UV) run python -c 'import secrets; print(secrets.token_urlsafe(48))' )"; \
	fi; \
	export PERISCOOL_COCKPIT_SECRET; \
	$(UV) run uvicorn periscool.web.student_forms:app --host "$$PERISCOOL_HOST" --no-access-log & \
	api_pid=$$!; \
	$(UV) run python -m periscool.web.admin_cockpit & \
	cockpit_pid=$$!; \
	cleanup() { \
		trap - EXIT; \
		kill "$$api_pid" "$$cockpit_pid" 2>/dev/null || true; \
		wait "$$api_pid" "$$cockpit_pid" 2>/dev/null || true; \
	}; \
	trap cleanup EXIT; \
	trap 'exit 130' INT; \
	trap 'exit 143' TERM; \
	wait -n "$$api_pid" "$$cockpit_pid"
