"""A18: the current contract only adds to v1, and v1 clients and stored data keep working."""

import copy
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

from app.data.models import IdempotencyKey
from app.domain.enums import Role
from tests.api_helpers import auth, enrol, make_account, new_key
from tests.helpers import make_enrolment, make_user, make_workshop

BACKEND = Path(__file__).resolve().parents[1]


def parse(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))  # Python 3.10 rejects a bare Z


def load_checker():
    spec = importlib.util.spec_from_file_location(
        "contract_diff", BACKEND / "scripts/contract_diff.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


checker = load_checker()
V1 = json.loads((BACKEND / "contract/openapi_v1.json").read_text())
CURRENT = json.loads((BACKEND / ".." / "openapi.json").read_text())


# ---- the contract diff ----


def test_current_contract_only_adds_to_v1():
    result = checker.diff(V1, CURRENT)
    assert result["breaking"] == []
    assert any("new parameter instructor_id" in line for line in result["added"])
    assert any("promotion_deadline" in line for line in result["added"])


PLANNED = ("promotion_deadline", "instructor_id", "offer_window_hours", "subscription")


def test_the_additions_are_exactly_the_planned_ones():
    added = checker.diff(V1, CURRENT)["added"]
    assert all(any(name in a for name in PLANNED) for a in added), added


def test_the_new_request_fields_are_optional():
    create = CURRENT["components"]["schemas"]["WorkshopCreate"]
    assert "offer_window_hours" in create["properties"]
    assert "offer_window_hours" not in create["required"]  # a v1 client omits it
    assert (
        "offer_window_hours" not in CURRENT["components"]["schemas"]["WorkshopUpdate"]["properties"]
    )


def mutated(change) -> dict:
    spec = copy.deepcopy(CURRENT)
    change(spec)
    return checker.diff(V1, spec)["breaking"]


def test_checker_flags_a_removed_property():
    def change(s):
        del s["components"]["schemas"]["EnrolmentOut"]["properties"]["seats_remaining"]

    assert any("seats_remaining" in b for b in mutated(change))


def test_checker_flags_a_removed_operation():
    assert mutated(lambda s: s["paths"]["/workshops"].pop("get"))


def test_checker_flags_a_new_required_parameter():
    def change(s):
        for p in s["paths"]["/workshops"]["get"]["parameters"]:
            if p["name"] == "instructor_id":
                p["required"] = True

    assert any("instructor_id" in b for b in mutated(change))


def test_checker_flags_a_new_required_request_property():
    def change(s):
        schema = s["components"]["schemas"]["EnrolmentCreate"]
        schema["properties"]["note"] = {"type": "string"}
        schema["required"] = ["note"]

    assert any("note" in b for b in mutated(change))


def test_checker_flags_a_changed_type():
    def change(s):
        s["components"]["schemas"]["EnrolmentOut"]["properties"]["seats_remaining"]["type"] = (
            "string"
        )

    assert any("seats_remaining" in b for b in mutated(change))


def test_checker_flags_a_removed_response_status():
    assert mutated(lambda s: s["paths"]["/workshops/{workshop_id}"]["get"]["responses"].pop("404"))


def test_checker_flags_a_tighter_parameter():
    def change(s):
        for p in s["paths"]["/workshops"]["get"]["parameters"]:
            if p["name"] == "limit":
                p["schema"]["maximum"] = 50

    assert any("limit" in b for b in mutated(change))


# ---- behaviour of the additions ----


def test_instructor_filter_narrows_the_list(client, session):
    mine = make_user(session, Role.instructor)
    other = make_user(session, Role.instructor)
    a = make_workshop(session, mine)
    b = make_workshop(session, mine)
    c = make_workshop(session, other)
    soon = datetime.now(timezone.utc) + timedelta(days=1)
    a.starts_at, b.starts_at, c.starts_at = soon, soon + timedelta(days=1), soon
    session.commit()

    body = client.get(f"/workshops?instructor_id={mine.id}").json()
    assert [w["id"] for w in body["items"]] == [a.id, b.id]
    assert body["total"] == 2  # total follows the filter too
    assert {w["instructor_id"] for w in body["items"]} == {mine.id}


def test_filter_still_hides_unpublished(client, session):
    mine = make_user(session, Role.instructor)
    hidden = make_workshop(session, mine)
    hidden.status = "cancelled"
    session.commit()
    assert client.get(f"/workshops?instructor_id={mine.id}").json()["items"] == []


def test_filter_works_with_paging_and_sort(client, session):
    mine = make_user(session, Role.instructor)
    for _ in range(3):
        make_workshop(session, mine).starts_at = datetime.now(timezone.utc) + timedelta(days=2)
    session.commit()
    page = client.get(f"/workshops?instructor_id={mine.id}&limit=2&offset=2&sort=newest").json()
    assert len(page["items"]) == 1 and page["total"] == 3


def test_unknown_instructor_gives_an_empty_page_not_an_error(client):
    body = client.get("/workshops?instructor_id=usr_ffffffff").json()
    assert body["items"] == [] and body["total"] == 0


@pytest.mark.parametrize("bad", ["", "abc", "usr_", "wsp_1234", "usr_XYZ1", "x' OR '1'='1"])
def test_malformed_instructor_id_is_422(client, bad):
    assert client.get("/workshops", params={"instructor_id": bad}).status_code == 422


def test_listing_without_the_filter_is_unchanged(client, session):
    one, two = make_user(session, Role.instructor), make_user(session, Role.instructor)
    make_workshop(session, one).starts_at = datetime.now(timezone.utc) + timedelta(days=1)
    make_workshop(session, two).starts_at = datetime.now(timezone.utc) + timedelta(days=2)
    session.commit()
    assert client.get("/workshops").json()["total"] == 2


def offered_for(client, session, settings):
    """A student holding a seat offer: (headers, enrolment id, deadline set in the database)."""
    instructor = make_user(session, Role.instructor)
    workshop = make_workshop(session, instructor, seats=1, waitlist=2)
    workshop.starts_at = datetime.now(timezone.utc) + timedelta(days=14)
    student = make_account(session, Role.student)
    enrolment = make_enrolment(session, workshop, student, "offered", seq=1)
    enrolment.promotion_deadline = datetime.now(timezone.utc) + timedelta(hours=5)
    session.commit()
    return auth(student, settings), enrolment.id, enrolment.promotion_deadline


def test_an_offer_shows_its_deadline_on_every_read(client, session, settings):
    headers, eid, deadline = offered_for(client, session, settings)
    one = client.get(f"/enrolments/{eid}", headers=headers).json()
    many = client.get("/enrolments", headers=headers).json()["items"][0]
    for body in (one, many):
        assert parse(body["promotion_deadline"]) == deadline


def test_deadline_is_absent_unless_the_enrolment_is_offered(client, session, settings):
    instructor = make_user(session, Role.instructor)
    workshop = make_workshop(session, instructor, seats=5)
    workshop.starts_at = datetime.now(timezone.utc) + timedelta(days=14)
    session.commit()
    headers = auth(make_account(session, Role.student), settings)
    created = enrol(client, workshop.id, headers)
    assert created.status_code == 201
    assert created.json()["promotion_deadline"] is None
    eid = created.json()["id"]
    assert client.get(f"/enrolments/{eid}", headers=headers).json()["promotion_deadline"] is None
    cancelled = client.delete(f"/enrolments/{eid}", headers=headers).json()
    assert cancelled["promotion_deadline"] is None


def test_confirming_an_offer_clears_the_deadline(client, session, settings):
    headers, eid, _ = offered_for(client, session, settings)
    r = client.post(f"/enrolments/{eid}/confirmation", headers=new_key(headers))
    assert r.status_code == 201 and r.json()["status"] == "confirmed"
    assert r.json()["promotion_deadline"] is None


def test_cancelling_promotes_and_the_student_sees_the_deadline(client, session, settings):
    instructor = make_user(session, Role.instructor)
    workshop = make_workshop(session, instructor, seats=1, waitlist=2)
    workshop.starts_at = datetime.now(timezone.utc) + timedelta(days=14)
    session.commit()
    holder = auth(make_account(session, Role.student), settings)
    waiting = auth(make_account(session, Role.student), settings)
    h = enrol(client, workshop.id, holder).json()
    w = enrol(client, workshop.id, waiting, accept_waitlist=True).json()
    assert client.delete(f"/enrolments/{h['id']}", headers=holder).status_code == 200
    seen = client.get(f"/enrolments/{w['id']}", headers=waiting).json()
    assert seen["status"] == "offered"
    assert parse(seen["promotion_deadline"]) > datetime.now(timezone.utc)


def test_a_replay_stored_before_the_field_existed_still_works(client, session, settings):
    """Idempotency rows written by v1 have no promotion_deadline. Replaying them must not break."""
    instructor = make_user(session, Role.instructor)
    workshop = make_workshop(session, instructor, seats=3)
    workshop.starts_at = datetime.now(timezone.utc) + timedelta(days=14)
    session.commit()
    headers = auth(make_account(session, Role.student), settings)
    first = enrol(client, workshop.id, headers)
    assert first.status_code == 201

    session.expire_all()
    row = session.scalars(select(IdempotencyKey)).one()
    legacy = dict(row.response_body)
    legacy.pop("promotion_deadline")  # exactly what a v1 record looks like
    row.response_body = legacy
    session.commit()

    replay = enrol(client, workshop.id, headers)
    assert replay.status_code == 200
    assert replay.json()["id"] == first.json()["id"]
    assert replay.json()["promotion_deadline"] is None


def test_v1_response_shape_is_still_a_subset_of_v1_1(client, session, settings):
    """A v1 client that only knows the old fields can read a v1.1 response unchanged."""
    headers, eid, _ = offered_for(client, session, settings)
    body = client.get(f"/enrolments/{eid}", headers=headers).json()
    v1_fields = set(V1["components"]["schemas"]["EnrolmentOut"]["properties"])
    assert v1_fields <= set(body)
    assert set(body) - v1_fields == {"promotion_deadline"}
