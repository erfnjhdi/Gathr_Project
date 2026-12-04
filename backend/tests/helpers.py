from datetime import datetime, timedelta, timezone
from pathlib import Path

from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.data.models import Enrolment, User, Workshop
from app.domain import ids
from app.domain.enums import Role

BACKEND = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
PAID_UNTIL = datetime(2099, 1, 1, tzinfo=timezone.utc)  # test instructors are always subscribed


def alembic_config(url: str) -> Config:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def ensure_database(url: str) -> None:
    """Create the database named in `url` if missing (connects via the `postgres` db)."""
    parsed = make_url(url)
    admin = create_engine(parsed.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            exists = conn.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": parsed.database}
            )
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{parsed.database}"'))
    finally:
        admin.dispose()


def reset_schema(url: str) -> None:
    engine = create_engine(url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    engine.dispose()


def make_user(session: Session, role: Role = Role.student, email: str | None = None) -> User:
    user = User(
        id=ids.new_id(ids.USER),
        email=email or f"{ids.new_id('x')}@example.test",
        name="Test User",
        password_hash="x",
        role=role.value,
        subscription_active_until=PAID_UNTIL if role == Role.instructor else None,
    )
    session.add(user)
    session.flush()
    return user


def make_workshop(
    session: Session, instructor: User, seats: int = 2, waitlist: int | None = None
) -> Workshop:
    w = Workshop(
        id=ids.new_id(ids.WORKSHOP),
        instructor_id=instructor.id,
        title="Pottery",
        starts_at=NOW + timedelta(days=14),
        seats_total=seats,
    )
    if waitlist is not None:
        w.waitlist_capacity = waitlist
    session.add(w)
    session.flush()
    return w


def make_enrolment(
    session: Session, workshop: Workshop, student: User, status: str, seq: int | None = None
) -> Enrolment:
    e = Enrolment(
        id=ids.new_id(ids.ENROLMENT),
        workshop_id=workshop.id,
        student_id=student.id,
        status=status,
        waitlist_seq=seq,
        promotion_deadline=NOW + timedelta(hours=24) if status == "offered" else None,
    )
    session.add(e)
    session.flush()
    return e
