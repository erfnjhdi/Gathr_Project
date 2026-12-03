"""A8: a retry with the same Idempotency-Key replays the first result."""

import time
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import func, select

from app.data.models import Enrolment, IdempotencyKey, Outbox
from app.data.repositories import IdempotencyRepository, OutboxRepository
from tests.api_helpers import enrol, new_key, problem
from tests.test_cancel_confirm_api import cancel


def count(session, model) -> int:
    session.expire_all()
    return session.scalar(select(func.count()).select_from(model))


# ---- enrol ----


def test_a_retry_replays_the_original_result_with_200(
    client, session, make_workshop_api, student_headers
):
    wid = make_workshop_api()
    headers = student_headers()
    first = enrol(client, wid, headers)
    second = enrol(client, wid, headers)
    assert (first.status_code, second.status_code) == (201, 200)
    assert second.json() == first.json()  # same enrolment, same body
    assert count(session, Enrolment) == 1
    assert count(session, Outbox) == 1  # no second email either


def test_a_replay_is_the_stored_response_even_after_things_changed(
    client, make_workshop_api, student_headers
):
    wid = make_workshop_api(seats=1)
    headers = student_headers()
    first = enrol(client, wid, headers)
    problem(enrol(client, wid, student_headers()), 409, "workshop_full")  # now full
    replay = enrol(client, wid, headers)
    assert replay.status_code == 200 and replay.json() == first.json()


def test_a_replay_still_works_after_the_enrolment_was_cancelled(
    client, make_workshop_api, student_headers
):
    wid = make_workshop_api()
    headers = student_headers()
    first = enrol(client, wid, headers)
    cancel(client, first.json()["id"], headers)
    replay = enrol(client, wid, headers)
    assert replay.status_code == 200 and replay.json() == first.json()  # the original answer


def test_the_same_key_with_a_different_body_is_rejected(
    client, session, make_workshop_api, student_headers
):
    wid = make_workshop_api(seats=1)
    headers = student_headers()
    enrol(client, wid, headers, accept_waitlist=False)
    problem(enrol(client, wid, headers, accept_waitlist=True), 422, "idempotency_key_reuse")
    assert count(session, Enrolment) == 1


def test_the_same_key_for_a_different_workshop_is_rejected(
    client, session, make_workshop_api, student_headers
):
    a, b = make_workshop_api(), make_workshop_api()
    headers = student_headers()
    assert enrol(client, a, headers).status_code == 201
    problem(enrol(client, b, headers), 422, "idempotency_key_reuse")
    assert count(session, Enrolment) == 1


def test_a_new_key_is_a_new_attempt(client, make_workshop_api, student_headers):
    wid = make_workshop_api()
    headers = student_headers()
    enrol(client, wid, headers)
    problem(enrol(client, wid, new_key(headers)), 409, "already_enrolled")


def test_two_users_may_use_the_same_key_without_seeing_each_other(
    client, session, make_workshop_api, student_headers
):
    wid = make_workshop_api(seats=2)
    a, b = student_headers(), student_headers()
    assert a["Idempotency-Key"] == b["Idempotency-Key"]
    ra, rb = enrol(client, wid, a), enrol(client, wid, b)
    assert (ra.status_code, rb.status_code) == (201, 201)  # no collision, no replay
    assert ra.json()["id"] != rb.json()["id"]
    assert enrol(client, wid, b).json()["id"] == rb.json()["id"]  # b replays b's own result
    assert count(session, IdempotencyKey) == 2


def test_failed_requests_are_not_remembered(client, session, make_workshop_api, student_headers):
    wid = make_workshop_api(seats=1)
    holder = student_headers()
    held = enrol(client, wid, holder)
    waiting = student_headers()
    problem(enrol(client, wid, waiting), 409, "workshop_full")
    assert count(session, IdempotencyKey) == 1  # only the success was stored

    cancel(client, held.json()["id"], holder)
    retry = enrol(client, wid, waiting)  # same key, now there is a seat
    assert retry.status_code == 201


def slow_first_write(monkeypatch, seconds: float = 0.4) -> None:
    """Hold the first request inside its transaction (workshop lock held) so the rest queue up."""
    original = OutboxRepository.add
    state = {"first": True}

    def slow(self, row):
        if state["first"]:
            state["first"] = False
            time.sleep(seconds)
        return original(self, row)

    monkeypatch.setattr(OutboxRepository, "add", slow)


def test_concurrent_identical_requests_make_one_enrolment(
    client, session, make_workshop_api, student_headers, monkeypatch
):
    wid = make_workshop_api(seats=5)
    headers = student_headers()
    slow_first_write(monkeypatch)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: enrol(client, wid, headers), range(8)))
    codes = sorted(r.status_code for r in results)
    assert codes == [200] * 7 + [201], codes
    assert len({r.json()["id"] for r in results}) == 1
    assert count(session, Enrolment) == 1
    assert count(session, Outbox) == 1


def test_losing_a_race_to_a_different_request_rolls_everything_back(
    client, session, make_workshop_api, student_headers, monkeypatch
):
    """Key stored by a request we could not see yet: our enrolment must not survive."""
    a, b = make_workshop_api(), make_workshop_api()
    headers = student_headers()
    assert enrol(client, a, headers).status_code == 201

    real_get = IdempotencyRepository.get
    calls = {"n": 0}

    def blind_once(self, user_id, key):
        calls["n"] += 1
        return None if calls["n"] == 1 else real_get(self, user_id, key)

    monkeypatch.setattr(IdempotencyRepository, "get", blind_once)
    problem(enrol(client, b, headers), 422, "idempotency_key_reuse")
    monkeypatch.undo()
    assert count(session, Enrolment) == 1  # the attempt on workshop b left nothing behind
    assert count(session, Outbox) == 1


# ---- confirm ----


def make_offer(client, make_workshop_api, student_headers):
    """One seat; the holder cancels, so the first waiting student holds an offer."""
    wid = make_workshop_api(seats=1, waitlist=2)
    holder, second = student_headers(), student_headers()
    held = enrol(client, wid, holder)
    waiting = enrol(client, wid, second, accept_waitlist=True)
    cancel(client, held.json()["id"], holder)
    return second, waiting.json()["id"]


def test_confirming_twice_with_the_same_key_replays(
    client, session, make_workshop_api, student_headers
):
    second, eid = make_offer(client, make_workshop_api, student_headers)
    headers = new_key(second)
    first = client.post(f"/enrolments/{eid}/confirmation", headers=headers)
    again = client.post(f"/enrolments/{eid}/confirmation", headers=headers)
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json() == first.json() and first.json()["status"] == "confirmed"
    session.expire_all()
    kinds = session.scalars(select(Outbox.kind)).all()
    assert kinds.count("enrolment_confirmation") == 2  # holder, then once for second


def test_a_key_used_to_enrol_cannot_be_reused_to_confirm(
    client, make_workshop_api, student_headers
):
    second, eid = make_offer(client, make_workshop_api, student_headers)
    # `second` still carries the key it enrolled with
    r = client.post(f"/enrolments/{eid}/confirmation", headers=second)
    problem(r, 422, "idempotency_key_reuse")


def test_concurrent_identical_confirmations_confirm_once(
    client, session, make_workshop_api, student_headers, monkeypatch
):
    second, eid = make_offer(client, make_workshop_api, student_headers)
    headers = new_key(second)
    slow_first_write(monkeypatch)
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(
            pool.map(
                lambda _: client.post(f"/enrolments/{eid}/confirmation", headers=headers),
                range(6),
            )
        )
    assert sorted(r.status_code for r in results) == [200] * 5 + [201]
    assert len({r.json()["id"] for r in results}) == 1
    session.expire_all()
    kinds = session.scalars(select(Outbox.kind)).all()
    assert kinds.count("enrolment_confirmation") == 2


def test_confirm_replay_is_per_user(client, make_workshop_api, student_headers):
    second, eid = make_offer(client, make_workshop_api, student_headers)
    headers = new_key(second)
    client.post(f"/enrolments/{eid}/confirmation", headers=headers)
    other = {**student_headers(), "Idempotency-Key": headers["Idempotency-Key"]}
    # another student presenting the same key learns nothing: it is just their own 404
    problem(client.post(f"/enrolments/{eid}/confirmation", headers=other), 404, "not_found")
