.PHONY: db-upgrade db-current db-history
db-upgrade:
	$(UV) run alembic upgrade head

db-current:
	$(UV) run alembic current

db-history:
	$(UV) run alembic history
