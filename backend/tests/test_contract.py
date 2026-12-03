import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.main import create_api

COMMITTED = Path(__file__).resolve().parents[2] / "openapi.json"

PUBLIC = {
    ("get", "/workshops"),
    ("get", "/workshops/{workshop_id}"),
    ("post", "/auth/signup"),
    ("post", "/auth/token"),
}
IDEMPOTENT = {
    ("post", "/workshops/{workshop_id}/enrolments"),
    ("post", "/enrolments/{enrolment_id}/confirmation"),
}


@pytest.fixture(scope="module")
def spec() -> dict:
    return create_api().openapi()


def operations(spec: dict):
    for path, item in spec["paths"].items():
        for method, op in item.items():
            yield method, path, op


def test_committed_openapi_is_current(spec):
    assert json.loads(COMMITTED.read_text()) == spec


def test_openapi_31(spec):
    assert spec["openapi"].startswith("3.1")


def test_errors_use_problem_json(spec):
    for method, path, op in operations(spec):
        errors = {s: r for s, r in op["responses"].items() if not s.startswith("2")}
        assert errors, f"{method} {path} documents no error responses"
        for status, response in errors.items():
            assert list(response["content"]) == ["application/problem+json"], (method, path, status)
            ref = response["content"]["application/problem+json"]["schema"]["$ref"]
            assert ref.endswith("/Problem")


def test_default_fastapi_validation_shape_is_gone(spec):
    assert "HTTPValidationError" not in spec["components"]["schemas"]


def test_every_operation_documents_422_or_has_no_input(spec):
    for method, path, op in operations(spec):
        has_input = op.get("parameters") or op.get("requestBody")
        if has_input:
            assert "422" in op["responses"], (method, path)


def test_security_matches_public_surface(spec):
    for method, path, op in operations(spec):
        secured = bool(op.get("security"))
        assert secured != ((method, path) in PUBLIC), (method, path)
    assert spec["components"]["securitySchemes"]["bearerAuth"]["scheme"] == "bearer"


def test_idempotency_key_required_exactly_where_expected(spec):
    for method, path, op in operations(spec):
        header = [p for p in op.get("parameters", []) if p["name"] == "Idempotency-Key"]
        if (method, path) in IDEMPOTENT:
            assert header and header[0]["required"], (method, path)
            assert {"200", "201"} <= set(op["responses"])
        else:
            assert not header, (method, path)


def test_enrol_body_carries_only_consent(spec):
    props = spec["components"]["schemas"]["EnrolmentCreate"]["properties"]
    assert set(props) == {"accept_waitlist"}


def test_waitlist_capacity_bounds(spec):
    prop = spec["components"]["schemas"]["WorkshopCreate"]["properties"]["waitlist_capacity"]
    assert (prop["minimum"], prop["maximum"], prop["default"]) == (0, 20, 10)


def test_v1_1_additions_are_optional(spec):
    # The backward-compatible change (plan A18): both additions must stay optional.
    enrolment = spec["components"]["schemas"]["EnrolmentOut"]
    assert "promotion_deadline" in enrolment["properties"]
    assert "promotion_deadline" not in enrolment["required"]
    params = {p["name"]: p for p in spec["paths"]["/workshops"]["get"]["parameters"]}
    assert params["instructor_id"]["required"] is False


def test_missing_required_env_fails_loudly(monkeypatch):
    for var in ("DATABASE_URL", "JWT_SECRET"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None)  # ignore the developer's real .env
    missing = {e["loc"][0] for e in exc.value.errors()}
    assert {"database_url", "jwt_secret"} <= missing


def test_short_jwt_secret_rejected(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://x")
    monkeypatch.setenv("JWT_SECRET", "too-short")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)
