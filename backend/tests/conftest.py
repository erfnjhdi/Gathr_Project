import os
from datetime import datetime, timedelta, timezone

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.api.deps import get_session
from app.core.config import Settings, get_settings
from app.domain.enums import Role
from app.main import create_api
from tests.api_helpers import auth, make_account
from tests.helpers import alembic_config, ensure_database, reset_schema

DEFAULT_TEST_URL = "postgresql+psycopg://gathr:gathr@localhost:5432/gathr_test"


@pytest.fixture(scope="session")
def test_db_url() -> str:
    """A throwaway database on the dev Postgres. Skips DB tests if Postgres is unreachable."""
    url = os.environ.get("TEST_DATABASE_URL", DEFAULT_TEST_URL)
    try:
        ensure_database(url)
    except Exception as exc:
        reason = f"Postgres not reachable ({exc.__class__.__name__}). Run `make db-up`."
        if os.environ.get("REQUIRE_DB"):
            pytest.fail(reason)
        pytest.skip(reason)
    return url


@pytest.fixture(scope="session")
def migration_db_url(test_db_url: str) -> str:
    """Separate database for tests that drop and rebuild the schema."""
    parsed = make_url(test_db_url)
    url = parsed.set(database=f"{parsed.database}_migrations").render_as_string(hide_password=False)
    ensure_database(url)
    return url


@pytest.fixture(scope="session")
def migrated_url(test_db_url: str) -> str:
    reset_schema(test_db_url)
    command.upgrade(alembic_config(test_db_url), "head")
    return test_db_url


@pytest.fixture(scope="session")
def engine(migrated_url: str):
    eng = create_engine(migrated_url)
    yield eng
    eng.dispose()


@pytest.fixture(autouse=True)
def _keep_test_logging(monkeypatch):
    """App startup must not replace the log handlers pytest installed (caplog, capsys)."""
    monkeypatch.setattr("app.main.configure_logging", lambda *args, **kwargs: None)


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,
        database_url="postgresql+psycopg://unused",
        jwt_secret="t" * 64,
        access_token_ttl_seconds=900,
        offer_window_hours=12,  # pinned, so a value in the shell environment cannot leak in
    )


@pytest.fixture
def client(engine, session, settings):
    """The real API app over the test database, with settings overridden."""
    api = create_api()

    def override_session():
        with Session(engine, expire_on_commit=False) as s:
            yield s

    api.dependency_overrides[get_session] = override_session
    api.dependency_overrides[get_settings] = lambda: settings
    with TestClient(api) as c:
        yield c


@pytest.fixture
def session(engine):
    """A session on an empty, fully migrated database."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE outbox, idempotency_keys, enrolments, workshops, users "
                "RESTART IDENTITY CASCADE"
            )
        )
    with Session(engine) as s:
        yield s
        s.rollback()


@pytest.fixture
def instructor_user(session):
    return make_account(session, Role.instructor)


@pytest.fixture
def instructor_headers(instructor_user, settings) -> dict:
    return auth(instructor_user, settings)


@pytest.fixture
def make_workshop_api(client, instructor_headers):
    """Creates a workshop through the API as the test's instructor."""

    def _make(seats: int = 2, waitlist: int = 2) -> str:
        r = client.post(
            "/workshops",
            json={
                "title": "Pottery",
                "starts_at": (datetime.now(timezone.utc) + timedelta(days=7)).isoformat(),
                "seats_total": seats,
                "waitlist_capacity": waitlist,
            },
            headers=instructor_headers,
        )
        assert r.status_code == 201, r.text
        return r.json()["id"]

    return _make


@pytest.fixture
def student_headers(session, settings):
    """A new student per call, so one test can use several."""

    def _make() -> dict:
        return auth(make_account(session, Role.student), settings)

    return _make
