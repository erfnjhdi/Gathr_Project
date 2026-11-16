from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect

from tests.helpers import alembic_config, reset_schema


def columns(url: str, table: str) -> set[str]:
    engine = create_engine(url)
    try:
        return {c["name"] for c in inspect(engine).get_columns(table)}
    finally:
        engine.dispose()


def test_at_least_two_ordered_migrations():
    scripts = ScriptDirectory.from_config(alembic_config("postgresql+psycopg://unused"))
    chain = [r.revision for r in reversed(list(scripts.walk_revisions()))]
    assert chain == ["0001", "0002"]
    assert scripts.get_revision("0002").down_revision == "0001"


def test_upgrade_in_steps_then_downgrade_and_back(migration_db_url):
    url = migration_db_url
    cfg = alembic_config(url)
    reset_schema(url)

    command.upgrade(cfg, "0001")
    assert "waitlist_capacity" not in columns(url, "workshops")
    assert "waitlist_seq" not in columns(url, "enrolments")

    command.upgrade(cfg, "head")
    assert {"waitlist_capacity", "waitlist_seq_counter"} <= columns(url, "workshops")
    assert {"waitlist_seq", "promoted_at", "promotion_deadline"} <= columns(url, "enrolments")

    command.downgrade(cfg, "0001")
    assert "waitlist_capacity" not in columns(url, "workshops")

    command.upgrade(cfg, "head")
    assert "waitlist_capacity" in columns(url, "workshops")


def test_models_match_migrations(migration_db_url):
    cfg = alembic_config(migration_db_url)
    reset_schema(migration_db_url)
    command.upgrade(cfg, "head")
    command.check(cfg)  # raises if autogenerate would produce any change
