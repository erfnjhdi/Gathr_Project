# bash for `pipefail`: a failing check piped into tee must still fail the target.
SHELL := /bin/bash
PY := .venv/bin/python
BACKEND := backend
ALEMBIC := cd $(BACKEND) && ../.venv/bin/alembic

.PHONY: venv lint format test openapi openapi-check run db-up db-down db-reset migrate migrate-check seed concurrency run-unsafe worker worker-once sweep mail-up mail-down up down logs conformance contract-diff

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

# Fails if the contract changed in a way that could break a v1 client. Saves the diff as evidence.
contract-diff:
	set -o pipefail; cd $(BACKEND) && ../.venv/bin/python scripts/contract_diff.py | tee ../evidence/contract_diff.txt

run:
	cd $(BACKEND) && ../.venv/bin/uvicorn app.main:app --reload

# The whole stack in containers: api, worker, database, MailHog.
up:
	docker compose up -d --build --wait

down:
	docker compose down

logs:
	docker compose logs -f api worker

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
	set -o pipefail; cd $(BACKEND) && ../.venv/bin/python scripts/concurrency_check.py --mode protected | tee ../evidence/concurrency_protected.txt
	set -o pipefail; cd $(BACKEND) && ../.venv/bin/python scripts/concurrency_check.py --mode unprotected | tee ../evidence/concurrency_unprotected.txt

# Schemathesis against the running service, once per caller. Saves the output as evidence.
conformance:
	mkdir -p evidence
	set -o pipefail; cd $(BACKEND) && ../.venv/bin/python scripts/conformance_check.py | tee ../evidence/conformance.txt

# Demo only: the same service with the workshop row lock OFF, on port 8001. Run the demo
# page's concurrency scenarios against http://127.0.0.1:8001/demo/ to watch them fail.
run-unsafe:
	cd $(BACKEND) && UNSAFE_DISABLE_WORKSHOP_LOCK=true ../.venv/bin/uvicorn app.main:app --port 8001

# Background worker: sends queued emails and expires overdue seat offers. Leave it running.
worker:
	cd $(BACKEND) && ../.venv/bin/python -m app.worker.main

# One tick of the email dispatcher and of the sweep, then exit.
worker-once:
	cd $(BACKEND) && ../.venv/bin/python -m app.worker.main --once

# Only the offer sweep, one tick.
sweep:
	cd $(BACKEND) && ../.venv/bin/python -m app.worker.sweeper --once

# MailHog catches the emails in development. Inbox: http://127.0.0.1:8025
mail-up:
	docker compose up -d mailhog

mail-down:
	docker compose stop mailhog
