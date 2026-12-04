"""Concurrency proof: 60 students enrol at the same instant in a 10-seat workshop.

python scripts/concurrency_check.py --mode protected     # row lock on (normal behaviour)
python scripts/concurrency_check.py --mode unprotected   # row lock off, shows the race

It starts the real service (uvicorn) on a throwaway database, sends 60 simultaneous HTTP
requests, then checks both the HTTP answers and the database. Exit code 0 means the run
behaved as expected for the mode: correct in protected mode, broken in unprotected mode.
"""

import argparse
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

import httpx  # noqa: E402
from alembic import command  # noqa: E402
from sqlalchemy import create_engine, func, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.core.security import create_access_token  # noqa: E402
from app.data.models import Enrolment, User, Workshop  # noqa: E402
from app.domain import ids  # noqa: E402
from app.domain.actor import Actor  # noqa: E402
from app.domain.enums import Role  # noqa: E402
from tests.helpers import alembic_config, ensure_database, reset_schema  # noqa: E402

STUDENTS = 60
SEATS = 10
WAITLIST = 10
DB_URL = "postgresql+psycopg://gathr:gathr@localhost:5432/gathr_concurrency"
JWT_SECRET = secrets.token_urlsafe(48)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def prepare_database() -> tuple[str, list[str]]:
    """Fresh schema, one instructor, a workshop, and 60 students. Returns (workshop, tokens)."""
    ensure_database(DB_URL)
    reset_schema(DB_URL)
    command.upgrade(alembic_config(DB_URL), "head")
    engine = create_engine(DB_URL)
    tokens: list[str] = []
    with Session(engine) as s:
        instructor = User(
            id=ids.new_id(ids.USER),
            email="instructor@example.com",
            name="Instructor",
            password_hash="x",
            role=Role.instructor.value,
            subscription_active_until=datetime.now(timezone.utc) + timedelta(days=30),
        )
        s.add(instructor)
        s.flush()
        workshop = Workshop(
            id=ids.new_id(ids.WORKSHOP),
            instructor_id=instructor.id,
            title="Concurrency demo",
            starts_at=datetime.now(timezone.utc) + timedelta(days=7),
            seats_total=SEATS,
            waitlist_capacity=WAITLIST,
        )
        s.add(workshop)
        for i in range(STUDENTS):
            student = User(
                id=ids.new_id(ids.USER),
                email=f"student{i}@example.com",
                name=f"Student {i}",
                password_hash="x",
                role=Role.student.value,
            )
            s.add(student)
            # Tokens are minted directly: the point here is enrolment, not login speed.
            tokens.append(
                create_access_token(
                    Actor(student.id, Role.student),
                    secret=JWT_SECRET,
                    algorithm="HS256",
                    ttl_seconds=900,
                )
            )
        s.commit()
        workshop_id = workshop.id
    engine.dispose()
    return workshop_id, tokens


def start_server(port: int, unprotected: bool) -> subprocess.Popen:
    env = {
        **os.environ,
        "DATABASE_URL": DB_URL,
        "JWT_SECRET": JWT_SECRET,
        "ENV": "development",
        "LOG_LEVEL": "WARNING",
    }
    if unprotected:
        env["UNSAFE_DISABLE_WORKSHOP_LOCK"] = "true"
    else:
        env.pop("UNSAFE_DISABLE_WORKSHOP_LOCK", None)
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
    base = f"http://127.0.0.1:{port}/api"
    for _ in range(100):
        try:
            if httpx.get(f"{base}/workshops", timeout=1).status_code == 200:
                return proc
        except httpx.HTTPError:
            time.sleep(0.1)
    proc.terminate()
    raise RuntimeError("service did not start")


def fire(base: str, workshop_id: str, tokens: list[str]) -> list[tuple[int, str]]:
    """All requests are released together by a barrier. Returns (status, problem type or '')."""
    barrier = threading.Barrier(len(tokens))

    def one(i: int) -> tuple[int, str]:
        with httpx.Client(timeout=60) as client:
            client.get(f"{base}/workshops/{workshop_id}")  # open the connection first
            barrier.wait()
            r = client.post(
                f"{base}/workshops/{workshop_id}/enrolments",
                json={"accept_waitlist": True},
                headers={"Authorization": f"Bearer {tokens[i]}", "Idempotency-Key": f"key-{i:04d}"},
            )
        body = r.json() if r.headers.get("content-type", "").startswith("application/") else {}
        return r.status_code, body.get("type", "") if r.status_code >= 400 else body.get(
            "status", ""
        )

    with ThreadPoolExecutor(max_workers=len(tokens)) as pool:
        return list(pool.map(one, range(len(tokens))))


def database_counts(workshop_id: str) -> dict:
    engine = create_engine(DB_URL)
    with Session(engine) as s:
        by_status = dict(
            s.execute(
                select(Enrolment.status, func.count())
                .where(Enrolment.workshop_id == workshop_id)
                .group_by(Enrolment.status)
            ).all()
        )
    engine.dispose()
    return by_status


def run(mode: str) -> tuple[bool, str]:
    """Returns (correct, report). `correct` is whether the system behaved correctly."""
    unprotected = mode == "unprotected"
    workshop_id, tokens = prepare_database()
    port = free_port()
    proc = start_server(port, unprotected)
    base = f"http://127.0.0.1:{port}/api"
    try:
        started = time.perf_counter()
        results = fire(base, workshop_id, tokens)
        elapsed = time.perf_counter() - started
    finally:
        proc.terminate()
        proc.wait(timeout=10)

    http = Counter(results)
    db = database_counts(workshop_id)
    confirmed = db.get("confirmed", 0)
    waitlisted = db.get("waitlisted", 0)
    created = [r for r in results if r[0] == 201]
    rejected_409 = [r for r in results if r[0] == 409]
    server_errors = [r for r in results if r[0] >= 500]

    checks = {
        f"exactly {SEATS} confirmed in the database": confirmed == SEATS,
        f"exactly {WAITLIST} waitlisted in the database": waitlisted == WAITLIST,
        f"{STUDENTS - SEATS - WAITLIST} rejected with 409": len(rejected_409)
        == STUDENTS - SEATS - WAITLIST,
        "every 409 is waitlist_full or workshop_full": all(
            r[1] in ("waitlist_full", "workshop_full") for r in rejected_409
        ),
        "no server errors": not server_errors,
        "HTTP 201 count matches the database": len(created) == confirmed + waitlisted,
        "never more confirmed than seats": confirmed <= SEATS,
    }
    correct = all(checks.values())

    lines = [
        f"Concurrency check, mode: {mode.upper()} "
        f"({'workshop row lock OFF' if unprotected else 'workshop row lock ON'})",
        f"Date: {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
        f"Setup: {STUDENTS} students, {SEATS} seats, waitlist capacity {WAITLIST}, "
        f"all {STUDENTS} requests released at once",
        f"Elapsed: {elapsed:.2f}s",
        "",
        "HTTP results (status, type):",
        *[f"  {k}: {v}" for k, v in sorted(http.items(), key=lambda kv: str(kv[0]))],
        "",
        f"Database: {dict(sorted(db.items()))}",
        "",
        "Checks:",
        *[f"  [{'PASS' if ok else 'FAIL'}] {name}" for name, ok in checks.items()],
        "",
        f"RESULT: {'CORRECT' if correct else 'INCORRECT'} "
        f"({'expected' if correct != unprotected else 'UNEXPECTED'} for this mode)",
    ]
    return correct, "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["protected", "unprotected"], default="protected")
    args = parser.parse_args()
    correct, report = run(args.mode)
    print(report)
    # Protected must be correct. Unprotected must show a failure, otherwise the test proves nothing.
    expected = correct if args.mode == "protected" else not correct
    return 0 if expected else 1


if __name__ == "__main__":
    sys.exit(main())
