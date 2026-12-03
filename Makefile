PY := .venv/bin/python
BACKEND := backend
ALEMBIC := cd $(BACKEND) && ../.venv/bin/alembic

.PHONY: venv lint format test openapi openapi-check run db-up db-down db-reset migrate migrate-check seed concurrency run-unsafe worker sweep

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

db-up:
	docker compose up -d --wait db

db-down:
	docker compose stop db

# Wipes all data in the dev database.
db-reset:
	docker compose down -v db
	docker compose up -d --wait db
	$(MAKE) migrate

migrate:
	$(ALEMBIC) upgrade head

# Fails if the models and the migrations disagree.
migrate-check:
	$(ALEMBIC) check

seed:
	cd $(BACKEND) && ../.venv/bin/python scripts/seed.py

# 60 simultaneous enrolments, with and without the row lock. Saves the output as evidence.
concurrency:
	mkdir -p evidence
	cd $(BACKEND) && ../.venv/bin/python scripts/concurrency_check.py --mode protected | tee ../evidence/concurrency_protected.txt
	cd $(BACKEND) && ../.venv/bin/python scripts/concurrency_check.py --mode unprotected | tee ../evidence/concurrency_unprotected.txt

# Demo only: the same service with the workshop row lock OFF, on port 8001. Run the demo
# page's concurrency scenarios against http://127.0.0.1:8001/demo/ to watch them fail.
run-unsafe:
	cd $(BACKEND) && UNSAFE_DISABLE_WORKSHOP_LOCK=true ../.venv/bin/uvicorn app.main:app --port 8001

# Expires overdue seat offers and promotes the next waitlisted student. Loops every 30 s.
worker:
	cd $(BACKEND) && ../.venv/bin/python -m app.worker.sweeper

# One sweep tick, then exit.
sweep:
	cd $(BACKEND) && ../.venv/bin/python -m app.worker.sweeper --once
