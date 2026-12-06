.PHONY: lint lint-fix format-check format type-check test check
lint:
	$(UV) run ruff check .

lint-fix:
	$(UV) run ruff check --fix .

format-check:
	$(UV) run ruff format --check .

format:
	$(UV) run ruff format .

type-check:
	$(UV) run mypy src tests migrations

test:
	$(UV) run pytest $(PYTEST_ARGS)

check: lint format-check type-check test
