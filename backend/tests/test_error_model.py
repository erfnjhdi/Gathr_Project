import logging

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.api.deps import get_session
from app.api.errors import Problem
from app.main import create_api, create_app

JSON = {"content-type": "application/json"}


def assert_problem(r, status: int, type_: str) -> Problem:
    assert r.status_code == status, r.text
    assert r.headers["content-type"].startswith("application/problem+json")
    p = Problem.model_validate(r.json())
    assert p.type.value == type_
    assert p.request_id == r.headers["X-Request-ID"]
    return p


@pytest.fixture
def api_client():
    """No database needed: these tests only exercise routing, parsing and error handling."""
    with TestClient(create_api(), raise_server_exceptions=False) as c:
        yield c


def test_validation_error_is_problem_json(api_client):
    r = api_client.post("/auth/token", json={"email": "a@example.com"})
    p = assert_problem(r, 422, "validation_error")
    assert "body.password" in p.detail


def test_validation_detail_never_echoes_the_submitted_value(api_client):
    secret = "pw-1234"  # too short, so this field fails validation
    r = api_client.post("/auth/signup", json={"email": "bad", "name": "x", "password": secret})
    assert_problem(r, 422, "validation_error")
    assert secret not in r.text


def test_malformed_json_is_400(api_client):
    r = api_client.post("/auth/token", content='{"email": ', headers=JSON)
    assert_problem(r, 400, "bad_request")


def test_unknown_path_is_404_problem(api_client):
    assert_problem(api_client.get("/nope"), 404, "not_found")


def test_wrong_method_is_405_with_allow_header(api_client):
    r = api_client.put("/workshops")
    assert_problem(r, 405, "bad_request")
    assert "GET" in r.headers["allow"]


def test_405_lists_every_method_the_path_accepts(api_client):
    r = api_client.put("/workshops/wsp_0000abcd/enrolments")
    assert_problem(r, 405, "bad_request")
    assert {"GET", "POST"} <= set(r.headers["allow"].replace(" ", "").split(","))


def test_not_implemented_uses_the_same_shape():
    from app.api.deps import not_implemented

    api = create_api()
    api.add_api_route("/stub", not_implemented)  # no real endpoint is a stub any more
    with TestClient(api, raise_server_exceptions=False) as c:
        assert_problem(c.get("/stub"), 501, "not_implemented")


def test_paths_outside_the_api_prefix_use_the_same_shape():
    with TestClient(create_app(), raise_server_exceptions=False) as c:
        assert_problem(c.get("/elsewhere"), 404, "not_found")


def test_safe_client_request_id_is_echoed_in_errors(api_client):
    r = api_client.get("/nope", headers={"X-Request-ID": "client-trace-12345"})
    assert r.headers["X-Request-ID"] == "client-trace-12345"
    assert r.json()["request_id"] == "client-trace-12345"


def test_unexpected_error_is_generic_500_and_logged(caplog):
    api = create_api()

    @api.get("/boom")
    def boom():
        raise RuntimeError("secret internal detail /etc/passwd")

    with TestClient(api, raise_server_exceptions=False) as c, caplog.at_level(logging.ERROR):
        r = c.get("/boom")
    p = assert_problem(r, 500, "internal_error")
    assert "secret" not in r.text and "Traceback" not in r.text and "RuntimeError" not in r.text
    assert p.detail == "An unexpected error occurred."
    # the real cause is in the log, tied to the same request id
    assert any(p.request_id in rec.getMessage() for rec in caplog.records)
    assert any(rec.exc_info for rec in caplog.records)


def test_database_down_is_503_with_retry_after():
    api = create_api()

    def broken_session():
        raise OperationalError("SELECT 1", {}, Exception("connection refused host=10.0.0.5"))
        yield

    api.dependency_overrides[get_session] = broken_session
    with TestClient(api, raise_server_exceptions=False) as c:
        r = c.get("/workshops")
    p = assert_problem(r, 503, "internal_error")
    assert r.headers["retry-after"] == "5"
    assert "10.0.0.5" not in r.text and "refused" not in p.detail


def test_debug_mode_is_off():
    assert create_api().debug is False
    assert create_app().debug is False


def test_request_id_matches_when_the_api_is_mounted_under_the_root_app():
    """The real deployed app nests the API, so both layers have the middleware."""
    with TestClient(create_app(), raise_server_exceptions=False) as c:
        r = c.get("/api/workshops/wsp_0000abcd")
        assert_problem(r, 404, "not_found")  # also asserts body id == header id
        r = c.get("/api/nope", headers={"X-Request-ID": "client-trace-98765"})
        assert r.headers["X-Request-ID"] == "client-trace-98765"
        assert r.json()["request_id"] == "client-trace-98765"
