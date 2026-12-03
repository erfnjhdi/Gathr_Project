"""Outbox dispatcher: sends the emails the API queued, outside any request.

Per row: claim (committed, so no lock is held while sending), send, then mark the result.
A crash after the claim leaves the row in_flight; a later tick reclaims it. Delivery is
at least once, and every send carries a key derived from the row id so the provider can
drop a duplicate. Retries: a few quick tenacity attempts per delivery, then the row is
rescheduled with exponential backoff, and after `max_attempts` it goes dead.
"""

import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import structlog
from sqlalchemy.orm import Session
from tenacity import (
    Retrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)

from app.data.repositories import OutboxRepository
from app.services.mail import EmailSender, Mail, SendError, render
from app.services.promotion import OfferPolicy, PromotionService

log = logging.getLogger("gathr.outbox")

PROMOTION_OFFER = "promotion_offer"
MAX_ERROR_CHARS = 500


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class RetryPolicy:
    send_attempts: int = 3  # quick tries inside one delivery
    send_wait_base: float = 0.5  # seconds, doubled each try
    send_wait_max: float = 4.0
    max_attempts: int = 5  # deliveries before the row is dead
    backoff_base: timedelta = timedelta(seconds=30)
    backoff_max: timedelta = timedelta(hours=1)
    claim_timeout: timedelta = timedelta(minutes=2)  # in_flight older than this is abandoned


@dataclass(frozen=True)
class Claimed:
    """Plain copy of a claimed row, safe to use after the claiming transaction ends."""

    id: str
    kind: str
    recipient: str
    payload: dict[str, Any]
    attempts: int
    enrolment_id: str | None
    request_id: str | None


@dataclass(frozen=True)
class DispatchResult:
    sent: int = 0
    retried: int = 0
    dead: int = 0
    reclaimed: int = 0


class OutboxDispatcher:
    def __init__(
        self,
        session_factory: Callable[[], Session],
        sender: EmailSender,
        policy: RetryPolicy | None = None,
        offer_policy: OfferPolicy | None = None,
        clock: Callable[[], datetime] = utcnow,
        sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
        batch_size: int = 20,
    ) -> None:
        self.session_factory = session_factory
        self.sender = sender
        self.policy = policy or RetryPolicy()
        self.offer_policy = offer_policy or OfferPolicy()
        self.clock = clock
        self.sleep = sleep
        self.rng = rng or random.Random()
        self.batch_size = batch_size

    # ---- one tick ----

    def run_once(self) -> DispatchResult:
        reclaimed = self.reclaim_stale()
        sent = retried = dead = 0
        try:
            for claimed in self.claim_batch():
                outcome = self._deliver(claimed)
                sent += outcome == "sent"
                retried += outcome == "retry"
                dead += outcome == "dead"
        finally:
            structlog.contextvars.clear_contextvars()
        return DispatchResult(sent, retried, dead, reclaimed)

    def reclaim_stale(self) -> int:
        """Take back rows a crashed worker left in_flight. Safe to call at boot and every tick."""
        with self.session_factory() as session:
            count = OutboxRepository(session).reclaim_stale(
                self.clock() - self.policy.claim_timeout
            )
            session.commit()
        if count:
            log.warning("reclaimed %s outbox rows left in flight", count)
        return count

    def claim_batch(self) -> list[Claimed]:
        with self.session_factory() as session:
            rows = OutboxRepository(session).claim_due(self.clock(), self.batch_size)
            claimed = [
                Claimed(
                    r.id,
                    r.kind,
                    r.recipient,
                    dict(r.payload),
                    r.attempts,
                    r.enrolment_id,
                    r.request_id,
                )
                for r in rows
            ]
            session.commit()  # the claim is visible to others, and no lock is held while sending
        return claimed

    # ---- one row ----

    def _deliver(self, c: Claimed) -> str:
        # Lines logged for this email carry the request id of the request that queued it.
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(outbox_id=c.id, request_id=c.request_id)
        if c.attempts >= self.policy.max_attempts:  # keeps crashing the worker: stop retrying
            return self._fail(c, SendError("retry budget exhausted", retryable=False))
        try:
            self._send_with_retry(render(c.id, c.kind, c.recipient, c.payload))
        except SendError as err:
            return self._fail(c, err)
        except Exception as exc:  # a provider bug must not kill the loop
            log.exception("unexpected error sending outbox %s", c.id)
            return self._fail(c, SendError(f"unexpected {type(exc).__name__}", retryable=True))
        with self.session_factory() as session:
            if not OutboxRepository(session).mark_sent(c.id, self.clock()):
                log.warning("outbox %s was reclaimed while sending; it may be sent again", c.id)
            session.commit()
        return "sent"

    def _send_with_retry(self, mail: Mail) -> None:
        retrying = Retrying(
            retry=retry_if_exception(lambda e: isinstance(e, SendError) and e.retryable),
            stop=stop_after_attempt(self.policy.send_attempts),
            wait=wait_exponential_jitter(
                multiplier=self.policy.send_wait_base, max=self.policy.send_wait_max
            ),
            sleep=self.sleep,
            reraise=True,
        )
        retrying(self.sender.send, mail)

    def _fail(self, c: Claimed, err: SendError) -> str:
        attempts = c.attempts + 1
        error = str(err)[:MAX_ERROR_CHARS]
        if err.retryable and attempts < self.policy.max_attempts:
            delay = min(self.policy.backoff_max, self.policy.backoff_base * 2 ** (attempts - 1))
            next_at = self.clock() + delay * self.rng.uniform(0.5, 1.0)  # jitter
            with self.session_factory() as session:
                OutboxRepository(session).mark_retry(c.id, attempts, next_at, error)
                session.commit()
            log.warning(
                "outbox %s failed (attempt %s), retry at %s: %s", c.id, attempts, next_at, error
            )
            return "retry"

        log.error(
            "ALERT outbox email is dead id=%s kind=%s attempts=%s request_id=%s error=%s",
            c.id,
            c.kind,
            attempts,
            c.request_id,
            error,
        )
        # Compensate first: if we crash before marking dead, the row is reclaimed and this
        # runs again, and expiring an offer twice is a no-op.
        try:
            self._compensate(c)
        except Exception:
            log.exception("compensation failed for outbox %s; it will be retried", c.id)
            return "stuck"
        with self.session_factory() as session:
            OutboxRepository(session).mark_dead(c.id, attempts, error)
            session.commit()
        return "dead"

    def _compensate(self, c: Claimed) -> None:
        """A seat offer the student never heard about must not block the seat."""
        if c.kind != PROMOTION_OFFER or c.enrolment_id is None:
            return
        with self.session_factory() as session:
            PromotionService(
                session, policy=self.offer_policy, clock=self.clock
            ).expire_offer_and_promote(
                c.payload["workshop_id"],
                c.enrolment_id,
                require_expired=False,
                notify_student=False,  # they never saw the offer
                request_id=c.request_id,
            )
