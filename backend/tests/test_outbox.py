"""The outbox dispatcher: claiming, retries, dead letters, compensation, crash safety."""

import logging
import threading
from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.data.models import Enrolment, Outbox
from app.data.repositories import OutboxRepository
from app.domain import ids
from app.domain.enums import Role
from app.services.mail import Mail, SendError
from app.services.outbox import OutboxDispatcher, RetryPolicy
from app.services.promotion import PromotionService
from tests.helpers import NOW, make_enrolment, make_user, make_workshop

PAYLOAD = {"workshop_title": "Pottery", "workshop_id": "wsp_aaaa"}
TRANSIENT = SendError("provider down", retryable=True)
PERMANENT = SendError("bad address", retryable=False)


class Crash(BaseException):
    """Simulates the process dying: not an Exception, so nothing handles it."""


class Sender:
    """Records what it sends. `script` is consumed one item per call: an error or None."""

    def __init__(self, script=()):
        self.script = list(script)
        self.calls: list[Mail] = []
        self.accepted: dict[str, Mail] = {}  # what a provider that dedupes on the key keeps

    def send(self, mail: Mail) -> None:
        self.calls.append(mail)
        if self.script:
            item = self.script.pop(0)
            if item is not None:
                raise item
        self.accepted.setdefault(mail.idempotency_key, mail)


def at(moment):
    return lambda: moment


def dispatcher(engine, sender, now=NOW, **kw) -> OutboxDispatcher:
    kw.setdefault("sleep", lambda s: None)
    return OutboxDispatcher(lambda: Session(engine), sender, clock=at(now), **kw)


def add_row(session, kind="enrolment_confirmation", **kw) -> Outbox:
    row = Outbox(
        id=ids.new_id(ids.OUTBOX),
        kind=kind,
        recipient="a@example.com",
        payload=kw.pop("payload", PAYLOAD),
        next_attempt_at=kw.pop("next_attempt_at", NOW - timedelta(seconds=1)),
        **kw,
    )
    session.add(row)
    session.commit()
    return row


def reload(session, row) -> Outbox:
    session.expire_all()
    return session.get(Outbox, row.id)


# ---- the happy path ----


def test_a_pending_email_is_sent_and_marked_sent(engine, session):
    row = add_row(session)
    sender = Sender()
    result = dispatcher(engine, sender).run_once()
    assert (result.sent, result.retried, result.dead) == (1, 0, 0)
    assert [m.to for m in sender.calls] == ["a@example.com"]
    assert sender.calls[0].idempotency_key == row.id  # the provider-side key is the row id
    done = reload(session, row)
    assert (done.status, done.sent_at) == ("sent", NOW)


def test_sent_and_future_rows_are_not_picked_up(engine, session):
    add_row(session, status="sent")
    add_row(session, next_attempt_at=NOW + timedelta(minutes=5))
    sender = Sender()
    assert dispatcher(engine, sender).run_once().sent == 0
    assert sender.calls == []


def test_claiming_commits_in_flight_so_no_lock_is_held_while_sending(engine, session):
    row = add_row(session)
    claimed = dispatcher(engine, Sender()).claim_batch()
    assert [c.id for c in claimed] == [row.id]
    row = reload(session, row)
    assert (row.status, row.claimed_at) == ("in_flight", NOW)
    with Session(engine) as other:  # a second connection can lock the row: nothing holds it
        assert OutboxRepository(other).claim_due(NOW, 10) == []


def test_two_dispatchers_never_send_the_same_row(engine, session):
    ids_ = {add_row(session).id for _ in range(30)}
    sent_by: list[list[str]] = [[], []]
    barrier = threading.Barrier(2)

    def work(n):
        sender = Sender()
        d = dispatcher(engine, sender, batch_size=4)
        barrier.wait()
        while d.run_once().sent:
            pass
        sent_by[n] = [m.idempotency_key for m in sender.calls]

    threads = [threading.Thread(target=work, args=(n,)) for n in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    everything = sent_by[0] + sent_by[1]
    assert sorted(everything) == sorted(ids_)  # each row exactly once
    assert sent_by[0] and sent_by[1]  # and the work really was shared


# ---- retries ----


def test_quick_retries_inside_one_delivery_do_not_count_as_an_attempt(engine, session):
    row = add_row(session)
    sender, sleeps = Sender([TRANSIENT, TRANSIENT, None]), []
    result = dispatcher(engine, sender, sleep=sleeps.append).run_once()
    assert result.sent == 1 and len(sender.calls) == 3
    assert len(sleeps) == 2 and all(0 < s <= 4 for s in sleeps)  # backoff between tries
    assert reload(session, row).attempts == 0


def test_a_failed_delivery_is_rescheduled_with_backoff(engine, session):
    row = add_row(session)
    sender = Sender([TRANSIENT] * 3)  # all quick tries fail
    result = dispatcher(engine, sender).run_once()
    assert (result.sent, result.retried) == (0, 1)
    row = reload(session, row)
    assert (row.status, row.attempts) == ("pending", 1)
    assert NOW + timedelta(seconds=15) <= row.next_attempt_at <= NOW + timedelta(seconds=30)
    assert "provider down" in row.last_error


def test_backoff_grows_and_the_email_dies_after_max_attempts(engine, session, caplog):
    row = add_row(session)
    policy = RetryPolicy(max_attempts=3, send_attempts=1)
    sender, delays, now = Sender([TRANSIENT] * 10), [], NOW
    for _ in range(3):
        dispatcher(engine, sender, now=now, policy=policy).run_once()
        current = reload(session, row)
        if current.status == "pending":
            delays.append(current.next_attempt_at - now)
        now += timedelta(hours=2)
    assert delays[1] > delays[0]  # exponential
    final = reload(session, row)
    assert (final.status, final.attempts) == ("dead", 3)
    assert len(sender.calls) == 3  # never tried again once dead
    assert dispatcher(engine, sender, now=now, policy=policy).run_once().sent == 0


def test_a_permanent_error_is_dead_at_once_and_raises_an_alert(engine, session, caplog):
    row = add_row(session)
    sender = Sender([PERMANENT])
    with caplog.at_level(logging.ERROR, logger="gathr.outbox"):
        result = dispatcher(engine, sender).run_once()
    assert (result.dead, len(sender.calls)) == (1, 1)  # no retry
    assert reload(session, row).status == "dead"
    alerts = [r for r in caplog.records if r.levelno == logging.ERROR and "ALERT" in r.message]
    assert len(alerts) == 1 and row.id in alerts[0].message


def test_an_unrenderable_row_is_dead_without_calling_the_provider(engine, session):
    row = add_row(session, kind="no_such_kind")
    sender = Sender()
    assert dispatcher(engine, sender).run_once().dead == 1
    assert sender.calls == []
    assert "no template" in reload(session, row).last_error


def test_an_unexpected_provider_bug_does_not_kill_the_loop(engine, session):
    first, second = add_row(session), add_row(session)
    sender = Sender([RuntimeError("boom")])  # only the first send blows up
    result = dispatcher(engine, sender, policy=RetryPolicy(send_attempts=1)).run_once()
    assert (result.retried, result.sent) == (1, 1)
    assert {reload(session, first).status, reload(session, second).status} == {"pending", "sent"}


# ---- compensation ----


def offer_world(session, deadline_in=timedelta(hours=10)):
    """`offered` holds a seat offer and has a promotion_offer email queued; `waiting` is next."""
    workshop = make_workshop(session, make_user(session, Role.instructor), seats=1, waitlist=5)
    offered = make_enrolment(session, workshop, make_user(session), "offered")
    offered.promotion_deadline = NOW + deadline_in
    waiting = make_enrolment(session, workshop, make_user(session), "waitlisted", seq=1)
    session.commit()
    row = add_row(
        session,
        kind="promotion_offer",
        enrolment_id=offered.id,
        payload={
            "workshop_id": workshop.id,
            "workshop_title": "Pottery",
            "deadline": "2026-11-21T00:00:00+00:00",
        },
    )
    return workshop, offered, waiting, row


def statuses(session, *enrolments):
    session.expire_all()
    return [session.get(Enrolment, e.id).status for e in enrolments]


def test_a_dead_offer_email_expires_the_offer_and_promotes_the_next_student(engine, session):
    workshop, offered, waiting, row = offer_world(session)
    dispatcher(engine, Sender([PERMANENT])).run_once()
    assert statuses(session, offered, waiting) == ["expired", "offered"]  # before the deadline!
    assert reload(session, row).status == "dead"
    session.expire_all()
    kinds = session.scalars(select(Outbox.kind).where(Outbox.status == "pending")).all()
    assert kinds == ["promotion_offer"]  # the next student's offer; the one who never saw
    # the first offer is not told it expired


def test_the_new_offer_email_is_sent_on_the_next_tick(engine, session):
    workshop, offered, waiting, row = offer_world(session)
    sender = Sender([PERMANENT])
    dispatcher(engine, sender).run_once()
    # the new row is stamped with the database clock, so tick again at a later time
    dispatcher(engine, sender, now=NOW + timedelta(days=30)).run_once()
    session.expire_all()
    assert session.get(Enrolment, waiting.id).status == "offered"
    assert [m.subject for m in sender.calls][1:] == ["A seat opened up: Pottery"]
    assert len(sender.calls) == 2  # the dead one, then only the next student's


def test_other_dead_emails_do_not_touch_enrolments(engine, session):
    workshop = make_workshop(session, make_user(session, Role.instructor))
    enrolment = make_enrolment(session, workshop, make_user(session), "confirmed")
    session.commit()
    add_row(session, kind="enrolment_confirmation", enrolment_id=enrolment.id)
    assert dispatcher(engine, Sender([PERMANENT])).run_once().dead == 1
    assert statuses(session, enrolment) == ["confirmed"]


def test_compensation_does_nothing_if_the_student_already_confirmed(engine, session):
    workshop, offered, waiting, row = offer_world(session)
    offered.status = "confirmed"
    session.commit()
    dispatcher(engine, Sender([PERMANENT])).run_once()
    assert statuses(session, offered, waiting) == ["confirmed", "waitlisted"]
    assert reload(session, row).status == "dead"


def test_if_compensation_fails_the_row_is_not_lost(engine, session, monkeypatch):
    workshop, offered, waiting, row = offer_world(session)
    real = PromotionService.expire_offer_and_promote

    def broken(self, *a, **kw):
        raise RuntimeError("db hiccup")

    monkeypatch.setattr(PromotionService, "expire_offer_and_promote", broken)
    dispatcher(engine, Sender([PERMANENT])).run_once()
    assert reload(session, row).status == "in_flight"  # not dead: nothing compensated yet
    assert statuses(session, offered) == ["offered"]

    monkeypatch.setattr(PromotionService, "expire_offer_and_promote", real)
    later = NOW + timedelta(minutes=10)  # past the claim timeout: the row is reclaimed
    dispatcher(engine, Sender([PERMANENT]), now=later).run_once()
    assert reload(session, row).status == "dead"
    assert statuses(session, offered, waiting) == ["expired", "offered"]


# ---- crashes ----


def test_rows_abandoned_by_a_crashed_worker_are_reclaimed(engine, session):
    stale = add_row(session, status="in_flight", claimed_at=NOW - timedelta(minutes=10))
    fresh = add_row(session, status="in_flight", claimed_at=NOW - timedelta(seconds=10))
    assert dispatcher(engine, Sender()).reclaim_stale() == 1
    assert (reload(session, stale).status, reload(session, stale).attempts) == ("pending", 1)
    assert reload(session, fresh).status == "in_flight"  # still being sent by a live worker


def test_a_crash_mid_send_loses_no_email(engine, session):
    row = add_row(session)
    with pytest.raises(Crash):
        dispatcher(engine, Sender([Crash()])).run_once()
    assert reload(session, row).status == "in_flight"

    sender = Sender()
    later = NOW + timedelta(minutes=10)
    result = dispatcher(engine, sender, now=later).run_once()  # the next worker boots
    assert (result.reclaimed, result.sent) == (1, 1)
    assert reload(session, row).status == "sent"


def test_a_crash_after_sending_does_not_double_send_at_the_provider(engine, session, monkeypatch):
    row = add_row(session)
    provider = Sender()
    real = OutboxRepository.mark_sent
    state = {"crash": True}

    def crash_once(self, outbox_id, now):
        if state["crash"]:
            state["crash"] = False
            raise Crash()
        return real(self, outbox_id, now)

    monkeypatch.setattr(OutboxRepository, "mark_sent", crash_once)
    with pytest.raises(Crash):
        dispatcher(engine, provider).run_once()  # the provider accepted it, then we died
    dispatcher(engine, provider, now=NOW + timedelta(minutes=10)).run_once()

    assert len(provider.calls) == 2  # we did send twice ...
    assert {m.idempotency_key for m in provider.calls} == {row.id}  # ... with the same key
    assert len(provider.accepted) == 1  # so the provider keeps one
    assert reload(session, row).status == "sent"


def test_a_row_that_keeps_crashing_the_worker_eventually_dies(engine, session):
    row = add_row(session, attempts=5)  # reclaimed five times already
    sender = Sender()
    assert dispatcher(engine, sender).run_once().dead == 1
    assert sender.calls == []
    assert reload(session, row).status == "dead"
