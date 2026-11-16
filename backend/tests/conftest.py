import os

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.api.deps import get_session
from app.core.config import Settings, get_settings
from app.main import create_api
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


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,
        database_url="postgresql+psycopg://unused",
        jwt_secret="t" * 64,
        access_token_ttl_seconds=900,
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
