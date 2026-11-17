"""Runs the real service under 60 simultaneous enrolments (see scripts/concurrency_check.py)."""

import importlib.util
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import Settings

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "concurrency_check.py"


@pytest.fixture(scope="module")
def check(test_db_url):  # test_db_url skips (or fails with REQUIRE_DB) when Postgres is down
    spec = importlib.util.spec_from_file_location("concurrency_check", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_sixty_concurrent_enrolments_are_correct_with_the_lock(check):
    correct, report = check.run("protected")
    assert correct, report


def test_without_the_lock_the_same_run_breaks(check):
    """Proves the test above can fail: seats get oversold or requests error out."""
    correct, report = check.run("unprotected")
    assert not correct, report


def test_the_unsafe_switch_is_refused_in_production():
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            env="production",
            database_url="postgresql+psycopg://x",
            jwt_secret="t" * 64,
            unsafe_disable_workshop_lock=True,
        )
