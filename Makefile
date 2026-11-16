PY := .venv/bin/python
BACKEND := backend

.PHONY: venv lint format test openapi openapi-check run

venv:
	python3 -m venv .venv
	$(PY) -m pip install -r $(BACKEND)/requirements-dev.txt

lint:
	cd $(BACKEND) && ../.venv/bin/ruff check .

format:
	cd $(BACKEND) && ../.venv/bin/ruff format . && ../.venv/bin/ruff check --fix .

test:
	cd $(BACKEND) && ../.venv/bin/pytest -q

openapi:
	cd $(BACKEND) && ../.venv/bin/python scripts/export_openapi.py

openapi-check:
	cd $(BACKEND) && ../.venv/bin/python scripts/export_openapi.py --check

run:
	cd $(BACKEND) && ../.venv/bin/uvicorn app.main:app --reload
