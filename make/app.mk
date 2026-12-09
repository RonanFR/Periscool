ENV ?= config/dev.env

.PHONY: launch-app launch-cockpit

launch-cockpit:
	@$(UV) run python -m periscool.web.admin_cockpit

launch-app:
	@set -e; \
	set -a; . "$(ENV)"; set +a; \
	: "$${PERISCOOL_DB_PASSWORD:?Set PERISCOOL_DB_PASSWORD}"; \
	docker compose --env-file "$(ENV)" -f compose.yaml up -d --wait --wait-timeout 60 db; \
	DATABASE_URL="$$( $(UV) run python -c 'import os; from sqlalchemy.engine import URL; print(URL.create("postgresql+psycopg", username=os.environ["PERISCOOL_DB_USER"], password=os.environ["PERISCOOL_DB_PASSWORD"], host=os.environ["PERISCOOL_HOST"], port=int(os.environ["PERISCOOL_DB_PORT"]), database=os.environ["PERISCOOL_DB_NAME"]).render_as_string(hide_password=False))' )"; \
	export DATABASE_URL; \
	$(UV) run alembic upgrade head; \
	exec $(UV) run uvicorn periscool.web.student_forms:app --host "$$PERISCOOL_HOST" --no-access-log
