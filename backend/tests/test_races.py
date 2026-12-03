"""A16b: races between real requests. The workshop row lock must leave one consistent outcome.

`slow_first_write` holds the first transaction open while it owns the lock, so the others
really queue behind it instead of slipping through before anyone overlaps.
"""

import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import func, select

from app.data.models import Enrolment, Outbox
from app.data.repositories import OutboxRepository
from tests.api_helpers import enrol, new_key
from tests.test_cancel_confirm_api import cancel, confirm


def fire(*calls, start_delays=None):
    """Run the callables at the same moment (optionally staggered) and return their results."""
    barrier = threading.Barrier(len(calls))
    delays = start_delays or [0] * len(calls)

    def run(call, delay):
        barrier.wait()
        time.sleep(delay)
        return call()

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        futures = [pool.submit(run, c, d) for c, d in zip(calls, delays, strict=True)]
        return [f.result() for f in futures]


def slow_first_write(monkeypatch, seconds: float = 0.25) -> None:
    original = OutboxRepository.add
    state = {"first": True}

    def slow(self, row):
        if state["first"]:
            state["first"] = False
            time.sleep(seconds)
        return original(self, row)

    monkeypatch.setattr(OutboxRepository, "add", slow)


def tally(session, workshop_id) -> Counter:
    session.expire_all()
    rows = session.scalars(select(Enrolment.status).where(Enrolment.workshop_id == workshop_id))
    return Counter(rows)


def outbox_count(session, kind) -> int:
    session.expire_all()
    return session.scalar(select(func.count()).select_from(Outbox).where(Outbox.kind == kind))


def problem_types(responses) -> Counter:
    return Counter(r.json()["type"] for r in responses if r.status_code >= 400)


# ---- race 2: the last waitlist slot ----


def test_only_one_student_gets_the_last_waitlist_slot(
    client, session, make_workshop_api, student_headers, monkeypatch
):
    wid = make_workshop_api(seats=1, waitlist=1)
    assert enrol(client, wid, student_headers(), accept_waitlist=False).status_code == 201
    slow_first_write(monkeypatch)
    racers = [student_headers() for _ in range(8)]

    results = fire(*[lambda h=h: enrol(client, wid, h, accept_waitlist=True) for h in racers])

    assert Counter(r.status_code for r in results) == {201: 1, 409: 7}
    assert problem_types(results) == {"waitlist_full": 7}
    assert tally(session, wid) == {"confirmed": 1, "waitlisted": 1}


def test_a_last_seat_and_a_short_waitlist_are_shared_out_exactly(
    client, session, make_workshop_api, student_headers, monkeypatch
):
    wid = make_workshop_api(seats=1, waitlist=3)
    slow_first_write(monkeypatch)
    racers = [student_headers() for _ in range(7)]

    results = fire(*[lambda h=h: enrol(client, wid, h, accept_waitlist=True) for h in racers])

    ok = [r.json() for r in results if r.status_code == 201]
    assert Counter(r["status"] for r in ok) == {"confirmed": 1, "waitlisted": 3}
    assert sorted(r["waitlist_position"] for r in ok if r["status"] == "waitlisted") == [1, 2, 3]
    assert problem_types(results) == {"waitlist_full": 3}
    assert tally(session, wid) == {"confirmed": 1, "waitlisted": 3}


def test_the_same_student_racing_themselves_gets_one_place(
    client, session, make_workshop_api, student_headers, monkeypatch
):
    wid = make_workshop_api(seats=5)
    headers = student_headers()
    slow_first_write(monkeypatch)

    results = fire(*[lambda: enrol(client, wid, new_key(headers), accept_waitlist=False)] * 6)

    assert Counter(r.status_code for r in results) == {201: 1, 409: 5}
    assert problem_types(results) == {"already_enrolled": 5}
    assert tally(session, wid) == {"confirmed": 1}


# ---- race 3: a cancellation against new enrolments ----


def full_with_waiting_head(client, make_workshop_api, student_headers):
    """One seat held by `holder`, `head` first on the waitlist."""
    wid = make_workshop_api(seats=1, waitlist=2)
    holder, head = student_headers(), student_headers()
    held = enrol(client, wid, holder, accept_waitlist=False).json()["id"]
    waiting = enrol(client, wid, head, accept_waitlist=True).json()["id"]
    return wid, holder, held, waiting


@pytest.mark.parametrize("cancel_starts_after", [0, 0.1, 0.3])
def test_a_freed_seat_reaches_the_waitlist_head_exactly_once(
    client, session, make_workshop_api, student_headers, monkeypatch, cancel_starts_after
):
    wid, holder, held, waiting = full_with_waiting_head(client, make_workshop_api, student_headers)
    newcomers = [student_headers() for _ in range(4)]
    slow_first_write(monkeypatch)

    calls = [lambda: cancel(client, held, holder)]
    calls += [lambda h=h: enrol(client, wid, h, accept_waitlist=True) for h in newcomers]
    results = fire(*calls, start_delays=[cancel_starts_after] + [0] * len(newcomers))

    assert results[0].status_code == 200
    session.expire_all()
    assert session.get(Enrolment, waiting).status == "offered"  # the head, not a newcomer
    counts = tally(session, wid)
    assert counts["offered"] == 1 and counts["confirmed"] == 0  # nobody jumped the queue
    assert counts["cancelled"] == 1
    assert counts["waitlisted"] <= 2  # the waitlist never went over its capacity
    assert outbox_count(session, "promotion_offer") == 1  # one offer, one email
    seats_left = client.get(f"/workshops/{wid}").json()["seats_remaining"]
    assert seats_left == 0


def test_two_cancellations_of_one_enrolment_promote_once(
    client, session, make_workshop_api, student_headers, instructor_headers, monkeypatch
):
    wid, holder, held, waiting = full_with_waiting_head(client, make_workshop_api, student_headers)
    slow_first_write(monkeypatch)

    results = fire(
        lambda: cancel(client, held, holder),
        lambda: cancel(client, held, instructor_headers),
        lambda: cancel(client, held, holder),
    )

    assert [r.status_code for r in results] == [200, 200, 200]
    assert tally(session, wid) == {"cancelled": 1, "offered": 1}
    assert outbox_count(session, "promotion_offer") == 1
    assert outbox_count(session, "cancellation_receipt") == 1


def test_confirming_an_offer_while_cancelling_it_leaves_one_consistent_state(
    client, session, make_workshop_api, student_headers, monkeypatch
):
    wid = make_workshop_api(seats=1, waitlist=3)
    holder, first, second = student_headers(), student_headers(), student_headers()
    held = enrol(client, wid, holder, accept_waitlist=False).json()["id"]
    offered = enrol(client, wid, first, accept_waitlist=True).json()["id"]
    next_in_line = enrol(client, wid, second, accept_waitlist=True).json()["id"]
    cancel(client, held, holder)  # `first` now holds an offer
    slow_first_write(monkeypatch)

    confirmed, cancelled = fire(
        lambda: confirm(client, offered, first), lambda: cancel(client, offered, first)
    )

    assert cancelled.status_code == 200
    assert confirmed.status_code in (201, 409)  # won the lock first, or found it cancelled
    session.expire_all()
    assert session.get(Enrolment, offered).status == "cancelled"  # cancel wins either way
    assert session.get(Enrolment, next_in_line).status == "offered"  # and frees the seat
    counts = tally(session, wid)
    assert counts["confirmed"] + counts["offered"] == 1  # one seat, one holder
