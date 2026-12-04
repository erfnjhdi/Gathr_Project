"""Contract conformance: Schemathesis fires generated requests at the running service.

python scripts/conformance_check.py [--examples 40]

It starts the real service on a throwaway database with rate limits off, then runs
Schemathesis once per caller (anonymous, student, instructor, admin) so every route is
exercised with a token it can accept and with ones it must refuse. It checks status codes,
response bodies and content types against openapi.json, and that nothing ever returns a 5xx.
Exit code 0 means every run passed.
"""

import argparse
import os
import secrets
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

import httpx  # noqa: E402
from alembic import command  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.core.security import create_access_token  # noqa: E402
from app.data.models import Enrolment, Outbox, User, Workshop  # noqa: E402
from app.domain import ids  # noqa: E402
from app.domain.actor import Actor  # noqa: E402
from app.domain.enums import Role  # noqa: E402
from tests.helpers import alembic_config, ensure_database, reset_schema  # noqa: E402

DB_URL = "postgresql+psycopg://gathr:gathr@localhost:5432/gathr_conformance"
JWT_SECRET = secrets.token_urlsafe(48)
SCHEMATHESIS = Path(sys.executable).parent / "schemathesis"
CHECKS = ",".join(
    [
        "not_a_server_error",
        "status_code_conformance",
        "content_type_conformance",
        "response_headers_conformance",
        "response_schema_conformance",
        "negative_data_rejection",
        "positive_data_acceptance",
        "missing_required_header",
        "unsupported_method",
        "allow_header_conformance",
        "use_after_free",
        "ensure_resource_availability",
        "ignored_auth",
    ]
)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def prepare_database() -> dict[str, str | None]:
    """A fresh schema with one user per role and a little data. Returns a token per caller."""
    ensure_database(DB_URL)
    reset_schema(DB_URL)
    command.upgrade(alembic_config(DB_URL), "head")
    engine = create_engine(DB_URL)
    tokens: dict[str, str | None] = {"anonymous": None}
    with Session(engine) as s:
        users = {}
        for role in Role:
            user = User(
                id=ids.new_id(ids.USER),
                email=f"{role.value}@example.com",
                name=role.value.title(),
                password_hash="x",
                role=role.value,
                subscription_active_until=(
                    datetime.now(timezone.utc) + timedelta(days=30)
                    if role == Role.instructor
                    else None
                ),
            )
            s.add(user)
            users[role] = user
            tokens[role.value] = create_access_token(
                Actor(user.id, role), secret=JWT_SECRET, algorithm="HS256", ttl_seconds=3600
            )
        s.flush()
        workshop = Workshop(
            id=ids.new_id(ids.WORKSHOP),
            instructor_id=users[Role.instructor].id,
            title="Conformance",
            starts_at=datetime.now(timezone.utc) + timedelta(days=7),
            seats_total=3,
            waitlist_capacity=3,
        )
        s.add(workshop)
        s.flush()
        s.add(
            Enrolment(
                id=ids.new_id(ids.ENROLMENT),
                workshop_id=workshop.id,
                student_id=users[Role.student].id,
                status="confirmed",
            )
        )
        s.add(
            Outbox(
                id=ids.new_id(ids.OUTBOX),
                kind="promotion_offer",
                recipient="student@example.com",
                payload={},
                status="dead",
                attempts=5,
                last_error="mailgun 500",
            )
        )
        s.commit()
    engine.dispose()
    return tokens


def start_server(port: int) -> subprocess.Popen:
    env = {
        **os.environ,
        "DATABASE_URL": DB_URL,
        "JWT_SECRET": JWT_SECRET,
        "ENV": "development",
        "LOG_LEVEL": "WARNING",
        "RATE_LIMIT_ENABLED": "false",  # the contract is checked, not the limiter
    }
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=BACKEND,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(100):
        try:
            if httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=1).status_code == 200:
                return proc
        except httpx.HTTPError:
            time.sleep(0.1)
    proc.terminate()
    raise RuntimeError("service did not start")


def run_schemathesis(base: str, caller: str, token: str | None, examples: int) -> int:
    cmd = [
        str(SCHEMATHESIS),
        "run",
        str(BACKEND.parent / "openapi.json"),
        "--url",
        base,
        "--checks",
        "all",
        # No stateful chains: DELETE here cancels (the record stays readable) and a repeated
        # Idempotency-Key is a deliberate 422. Those flows have their own test suites.
        "--phases",
        "examples,coverage,fuzzing",
        "--max-examples",
        str(examples),
        "--seed",
        "387",
        "--no-color",
    ]
    if token:
        cmd += ["--header", f"Authorization: Bearer {token}"]
    print(f"\n=== schemathesis as {caller} ===", flush=True)
    return subprocess.run(cmd, cwd=BACKEND).returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--examples", type=int, default=40, help="generated cases per operation")
    args = parser.parse_args()

    tokens = prepare_database()
    port = free_port()
    server = start_server(port)
    base = f"http://127.0.0.1:{port}/api"
    try:
        codes = {c: run_schemathesis(base, c, t, args.examples) for c, t in tokens.items()}
    finally:
        server.terminate()
        server.wait(timeout=10)
    print(
        "\nSummary:", ", ".join(f"{c}={'pass' if rc == 0 else 'FAIL'}" for c, rc in codes.items())
    )
    return 0 if all(rc == 0 for rc in codes.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
