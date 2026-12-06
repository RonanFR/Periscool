.PHONY: run
run:
	$(UV) run uvicorn periscool.web.parent_forms:app --host 0.0.0.0 --no-access-log
