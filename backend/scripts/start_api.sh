#!/bin/sh
# Container entrypoint for the API: bring the schema to the latest migration, then serve.
set -e
alembic upgrade head
exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --no-access-log
