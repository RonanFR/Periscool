.DEFAULT_GOAL := help

UV ?= uv

include make/setup.mk
include make/quality.mk
include make/database.mk
include make/app.mk

.PHONY: help
help:
	@printf '%s\n' \
		'Available targets:' \
		'  setup         Install project and development dependencies' \
		'  test          Run tests (optional: PYTEST_ARGS="...")' \
		'  lint          Check Python code with Ruff' \
		'  lint-fix      Apply Ruff lint fixes' \
		'  format-check  Check Python formatting without changing files' \
		'  format        Format Python files with Ruff' \
		'  type-check     Check Python types with mypy' \
		'  check         Run lint, format-check, typecheck, and tests' \
		'  db-upgrade    Apply Alembic migrations through head' \
		'  db-current    Show the current database revision' \
		'  db-history    Show Alembic migration history' \
		'  launch-app    Start the app and authenticated admin cockpit using ENV config'
