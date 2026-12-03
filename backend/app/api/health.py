"""Liveness and readiness probes, on the root app (outside /api and the contract)."""

import logging
from pathlib import Path

from alembic.script import ScriptDirectory
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.deps import get_session

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"

log = logging.getLogger("gathr.health")
router = APIRouter(include_in_schema=False)


@router.get("/healthz")
def healthz() -> dict[str, str]:
    """Is the process up. Touches nothing else, so a database outage never restarts the API."""
    return {"status": "ok"}


def head_revision() -> str | None:
    return ScriptDirectory(str(MIGRATIONS_DIR)).get_current_head()


@router.get("/readyz")
def readyz(session: Session = Depends(get_session)) -> JSONResponse:
    """Can it serve traffic: the database answers and the schema is at the latest migration."""
    checks = {"database": "ok", "migrations": "unknown"}
    try:
        session.execute(text("SELECT 1"))
    except Exception as exc:  # the detail stays in the logs, not in the response
        checks["database"] = f"unreachable ({type(exc).__name__})"
        log.warning("readiness check: database unreachable", exc_info=exc)
    else:
        try:
            current = session.execute(text("SELECT version_num FROM alembic_version")).scalar()
        except Exception:
            current = None  # never migrated
        head = head_revision()
        checks["migrations"] = "ok" if current == head else f"at {current}, expected {head}"
    ready = all(v == "ok" for v in checks.values())
    body = {"status": "ready" if ready else "not_ready", "checks": checks}
    return JSONResponse(body, status_code=200 if ready else 503)
