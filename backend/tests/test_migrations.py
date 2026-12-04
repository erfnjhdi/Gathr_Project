from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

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
    assert chain == ["0001", "0002", "0003"]
    assert scripts.get_revision("0002").down_revision == "0001"
    assert scripts.get_revision("0003").down_revision == "0002"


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


def test_0003_keeps_existing_instructors_and_workshops_working(migration_db_url):
    url = migration_db_url
    cfg = alembic_config(url)
    reset_schema(url)
    command.upgrade(cfg, "0002")
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users (id, email, name, password_hash, role) VALUES "
                    "('usr_aaaa', 'i@example.com', 'I', 'x', 'instructor'), "
                    "('usr_bbbb', 's@example.com', 'S', 'x', 'student')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO workshops (id, instructor_id, title, starts_at, seats_total) "
                    "VALUES ('wsp_aaaa', 'usr_aaaa', 'Old', now() + interval '7 days', 3)"
                )
            )
        command.upgrade(cfg, "head")
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO workshops (id, instructor_id, title, starts_at, seats_total) "
                    "VALUES ('wsp_bbbb', 'usr_aaaa', 'New', now() + interval '7 days', 3)"
                )
            )
            days_left = dict(
                conn.execute(
                    text(
                        "SELECT id, extract(day FROM subscription_active_until - now()) FROM users"
                    )
                ).all()
            )
            windows = dict(conn.execute(text("SELECT id, offer_window_hours FROM workshops")).all())
        assert float(days_left["usr_aaaa"]) >= 29  # existing instructor: 30 days from the upgrade
        assert days_left["usr_bbbb"] is None  # students have no subscription
        assert windows == {"wsp_aaaa": 24, "wsp_bbbb": 12}  # old keeps 24, new defaults to 12
    finally:
        engine.dispose()

    command.downgrade(cfg, "0002")
    assert "offer_window_hours" not in columns(url, "workshops")
    assert "subscription_active_until" not in columns(url, "users")


def test_models_match_migrations(migration_db_url):
    cfg = alembic_config(migration_db_url)
    reset_schema(migration_db_url)
    command.upgrade(cfg, "head")
    command.check(cfg)  # raises if autogenerate would produce any change
