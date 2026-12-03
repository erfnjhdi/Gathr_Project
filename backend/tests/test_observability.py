"""A15: health probes, structured logs with request ids, and the production-only gates."""

import json
import logging

import pytest
import structlog
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.api import health
from app.api.deps import get_session
from app.core.config import Settings
from app.core.logging import configure_logging
from app.main import create_app
from tests.test_outbox import PERMANENT, Sender, add_row, dispatcher


@pytest.fixture
def root(engine):
    """The root app (health probes live here) over the test database."""
    app = create_app()

    def session():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_session] = session
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def json_logs(capsys):
    """Logging switched to JSON on stdout, restored afterwards."""
    saved = logging.getLogger().handlers[:], logging.getLogger().level
    configure_logging("INFO", json_logs=True)
    capsys.readouterr()

    def lines() -> list[dict]:
        out = capsys.readouterr().out
        return [json.loads(line) for line in out.splitlines() if line.startswith("{")]

    yield lines
    structlog.reset_defaults()
    structlog.contextvars.clear_contextvars()
    logging.getLogger().handlers[:], level = saved
    logging.getLogger().setLevel(level)


# ---- health ----


def test_healthz_needs_nothing(root):
    r = root.get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"}
    assert r.headers["X-Request-ID"].startswith("req_")


def test_healthz_survives_a_dead_database():
    app = create_app()

    def broken():
        raise OperationalError("select 1", {}, Exception("down"))
        yield  # pragma: no cover

    app.dependency_overrides[get_session] = broken
    with TestClient(app) as c:
        assert c.get("/healthz").status_code == 200


def test_readyz_is_ready_on_a_migrated_database(root):
    r = root.get("/readyz")
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "ready", "checks": {"database": "ok", "migrations": "ok"}}


def test_readyz_is_503_when_the_schema_is_behind(root, monkeypatch):
    monkeypatch.setattr(health, "head_revision", lambda: "9999")
    r = root.get("/readyz")
    assert r.status_code == 503
    assert r.json()["status"] == "not_ready"
    assert r.json()["checks"]["database"] == "ok"
    assert "expected 9999" in r.json()["checks"]["migrations"]


def test_readyz_is_503_without_leaking_when_the_database_is_down(caplog):
    app = create_app()

    class Dead:
        def execute(self, *_):
            raise OperationalError("select 1", {}, Exception("password=hunter2 host=10.0.0.5"))

    app.dependency_overrides[get_session] = lambda: Dead()
    with TestClient(app) as c:
        r = c.get("/readyz")
    assert r.status_code == 503
    assert r.json()["checks"] == {
        "database": "unreachable (OperationalError)",
        "migrations": "unknown",
    }
    assert "hunter2" not in r.text and "10.0.0.5" not in r.text


def test_probes_are_not_part_of_the_contract(root):
    assert root.get("/api/openapi.json").status_code == 200
    paths = root.get("/api/openapi.json").json()["paths"]
    assert "/healthz" not in paths and "/readyz" not in paths


# ---- logs ----


def test_every_request_is_logged_as_json_with_its_id(root, json_logs):
    r = root.get("/api/workshops?limit=3", headers={"Authorization": "Bearer secret-token"})
    access = [line for line in json_logs() if line["event"] == "request"]
    assert len(access) == 1
    line = access[0]
    assert line["request_id"] == r.headers["X-Request-ID"]
    assert (line["method"], line["path"], line["status"]) == ("GET", "/api/workshops", 200)
    assert line["level"] == "info" and line["logger"] == "gathr.access" and "timestamp" in line
    assert line["duration_ms"] >= 0
    assert "secret-token" not in json.dumps(line) and "limit=3" not in json.dumps(line)


def test_probe_polls_do_not_flood_the_info_log(root, json_logs):
    root.get("/healthz")
    root.get("/readyz")
    assert [x for x in json_logs() if x["event"] == "request"] == []


def test_an_error_line_carries_the_same_request_id_as_the_response(json_logs):
    app = create_app()

    def boom():
        raise RuntimeError("kaboom")

    app.add_api_route("/boom", boom)
    with TestClient(app, raise_server_exceptions=False) as c:
        r = c.get("/boom")
    assert r.status_code == 500
    rid = r.headers["X-Request-ID"]
    lines = [line for line in json_logs() if line.get("request_id") == rid]
    assert {line["event"] for line in lines} >= {"request"}
    assert next(line for line in lines if line["event"] == "request")["status"] == 500
    assert any(line["level"] == "error" for line in lines)


def test_plain_stdlib_logging_gets_the_same_format(json_logs):
    structlog.contextvars.bind_contextvars(request_id="req_abcdef12")
    logging.getLogger("gathr.somewhere").warning("hello %s", "world")
    (line,) = [x for x in json_logs() if x["event"] == "hello world"]
    assert line["request_id"] == "req_abcdef12"
    assert line["level"] == "warning" and line["logger"] == "gathr.somewhere"


def test_exceptions_are_logged_in_one_json_line(json_logs):
    try:
        raise ValueError("bad thing")
    except ValueError:
        logging.getLogger("gathr.x").exception("it broke")
    (line,) = [x for x in json_logs() if x["event"] == "it broke"]
    assert "ValueError: bad thing" in line["exception"]


def test_worker_logs_carry_the_request_id_that_queued_the_email(engine, session, json_logs):
    row = add_row(session, kind="no_such_kind", request_id="req_fromapi01")
    dispatcher(engine, Sender()).run_once()
    alerts = [x for x in json_logs() if "ALERT" in x["event"]]
    assert len(alerts) == 1
    assert alerts[0]["request_id"] == "req_fromapi01" and alerts[0]["outbox_id"] == row.id
    assert alerts[0]["level"] == "error"


def test_the_worker_does_not_leak_one_emails_context_into_the_next_line(engine, session, json_logs):
    add_row(session, request_id="req_fromapi02")
    dispatcher(engine, Sender()).run_once()
    json_logs()
    logging.getLogger("gathr.worker").info("between ticks")
    (line,) = [x for x in json_logs() if x["event"] == "between ticks"]
    assert "request_id" not in line and "outbox_id" not in line


def test_a_permanent_failure_does_not_log_the_error_twice(engine, session, json_logs):
    add_row(session)
    dispatcher(engine, Sender([PERMANENT])).run_once()
    assert len([x for x in json_logs() if "ALERT" in x["event"]]) == 1


def test_startup_configures_logging_from_settings(monkeypatch):
    seen = []
    monkeypatch.setattr(
        "app.main.configure_logging", lambda level, json: seen.append((level, json))
    )
    monkeypatch.setattr(
        "app.main.get_settings",
        lambda: Settings(
            _env_file=None,
            database_url="postgresql+psycopg://unused",
            jwt_secret="t" * 64,
            log_level="warning",
            log_json=True,
        ),
    )
    with TestClient(create_app()):
        pass
    assert seen == [("WARNING", True)]


# ---- gates ----


def production(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.main.get_settings",
        lambda: Settings(
            _env_file=None,
            database_url="postgresql+psycopg://unused",
            jwt_secret="t" * 64,
            env="production",
        ),
    )


def test_the_demo_console_is_not_served_in_production(monkeypatch):
    production(monkeypatch)
    with TestClient(create_app(), raise_server_exceptions=False) as c:
        assert c.get("/demo/").status_code == 404
        assert c.get("/demo/evidence/concurrency_protected.txt").status_code == 404
        assert c.get("/healthz").status_code == 200
        assert c.get("/api/workshops/wsp_0000abcd").status_code in (404, 500)


def test_the_demo_console_is_served_in_development():
    with TestClient(create_app()) as c:
        assert c.get("/demo/").status_code == 200
