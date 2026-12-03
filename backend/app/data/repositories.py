"""Data access. No business rules here; services decide, repositories fetch and store."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import and_, delete, func, select, update
from sqlalchemy.orm import Session

from app.data.models import Enrolment, IdempotencyKey, Outbox, User, Workshop
from app.domain.enums import EnrolmentStatus, WorkshopSort, WorkshopStatus

ACTIVE_STATUSES = (
    EnrolmentStatus.confirmed.value,
    EnrolmentStatus.waitlisted.value,
    EnrolmentStatus.offered.value,
)


@dataclass(frozen=True)
class SeatCounts:
    confirmed: int = 0
    offered: int = 0
    waitlisted: int = 0


class UserRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, user: User) -> User:
        self.session.add(user)
        self.session.flush()
        return user

    def get(self, user_id: str) -> User | None:
        return self.session.get(User, user_id)

    def get_by_email(self, email: str) -> User | None:
        return self.session.scalar(select(User).where(User.email == email.lower()))


class WorkshopRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, workshop: Workshop) -> Workshop:
        self.session.add(workshop)
        self.session.flush()
        return workshop

    def get(self, workshop_id: str) -> Workshop | None:
        return self.session.get(Workshop, workshop_id)

    def get_for_update(self, workshop_id: str) -> Workshop | None:
        """Locks the workshop row until the transaction ends. The per-workshop mutex.

        Must run in the same session and transaction as the dependent writes.
        """
        return self.session.scalar(
            select(Workshop)
            .where(Workshop.id == workshop_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    def list_published(
        self,
        limit: int,
        offset: int,
        sort: WorkshopSort = WorkshopSort.starts_at,
        instructor_id: str | None = None,
    ) -> tuple[list[Workshop], int]:
        published = Workshop.status == WorkshopStatus.published.value
        if instructor_id is not None:
            published = and_(published, Workshop.instructor_id == instructor_id)
        total = self.session.scalar(select(func.count()).select_from(Workshop).where(published))
        if sort == WorkshopSort.newest:
            order = (Workshop.created_at.desc(), Workshop.id.desc())
        else:
            order = (Workshop.starts_at, Workshop.id)
        rows = self.session.scalars(
            select(Workshop).where(published).order_by(*order).limit(limit).offset(offset)
        ).all()
        return list(rows), total or 0

    def allocate_waitlist_seq(self, workshop: Workshop) -> int:
        """Next waitlist number. Only call while holding the workshop lock (race-free, gapless)."""
        workshop.waitlist_seq_counter += 1
        self.session.flush()
        return workshop.waitlist_seq_counter


class EnrolmentRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, enrolment: Enrolment) -> Enrolment:
        self.session.add(enrolment)
        self.session.flush()
        return enrolment

    def get(self, enrolment_id: str) -> Enrolment | None:
        return self.session.get(Enrolment, enrolment_id)

    def counts(self, workshop_id: str) -> SeatCounts:
        rows = dict(
            self.session.execute(
                select(Enrolment.status, func.count())
                .where(Enrolment.workshop_id == workshop_id)
                .group_by(Enrolment.status)
            ).all()
        )
        return SeatCounts(
            confirmed=rows.get(EnrolmentStatus.confirmed.value, 0),
            offered=rows.get(EnrolmentStatus.offered.value, 0),
            waitlisted=rows.get(EnrolmentStatus.waitlisted.value, 0),
        )

    def counts_many(self, workshop_ids: list[str]) -> dict[str, SeatCounts]:
        """Seat counts for several workshops in one query (avoids one query per row)."""
        if not workshop_ids:
            return {}
        rows = self.session.execute(
            select(Enrolment.workshop_id, Enrolment.status, func.count())
            .where(Enrolment.workshop_id.in_(workshop_ids))
            .group_by(Enrolment.workshop_id, Enrolment.status)
        ).all()
        by_status: dict[str, dict[str, int]] = {}
        for workshop_id, status, n in rows:
            by_status.setdefault(workshop_id, {})[status] = n
        return {
            wid: SeatCounts(
                confirmed=by_status.get(wid, {}).get(EnrolmentStatus.confirmed.value, 0),
                offered=by_status.get(wid, {}).get(EnrolmentStatus.offered.value, 0),
                waitlisted=by_status.get(wid, {}).get(EnrolmentStatus.waitlisted.value, 0),
            )
            for wid in workshop_ids
        }

    def active_for_student(self, workshop_id: str, student_id: str) -> Enrolment | None:
        return self.session.scalar(
            select(Enrolment).where(
                Enrolment.workshop_id == workshop_id,
                Enrolment.student_id == student_id,
                Enrolment.status.in_(
                    [
                        EnrolmentStatus.confirmed.value,
                        EnrolmentStatus.waitlisted.value,
                        EnrolmentStatus.offered.value,
                    ]
                ),
            )
        )

    def list_for_student(self, student_id: str, workshop_id: str | None = None) -> list[Enrolment]:
        query = select(Enrolment).where(Enrolment.student_id == student_id)
        if workshop_id:
            query = query.where(Enrolment.workshop_id == workshop_id)
        return list(self.session.scalars(query.order_by(Enrolment.created_at, Enrolment.id)).all())

    def active_with_students(self, workshop_id: str) -> list[tuple[Enrolment, User]]:
        """Confirmed, offered and waitlisted enrolments with their students, oldest first."""
        rows = self.session.execute(
            select(Enrolment, User)
            .join(User, User.id == Enrolment.student_id)
            .where(
                Enrolment.workshop_id == workshop_id,
                Enrolment.status.in_(ACTIVE_STATUSES),
            )
            .order_by(Enrolment.created_at, Enrolment.id)
        ).all()
        return [(e, u) for e, u in rows]

    def list_for_workshop(self, workshop_id: str) -> list[Enrolment]:
        return list(
            self.session.scalars(
                select(Enrolment)
                .where(Enrolment.workshop_id == workshop_id)
                .order_by(Enrolment.created_at, Enrolment.id)
            ).all()
        )

    def waitlist_head(self, workshop_id: str) -> Enrolment | None:
        """The longest-waiting student (lowest waitlist_seq)."""
        return self.session.scalar(
            select(Enrolment)
            .where(
                Enrolment.workshop_id == workshop_id,
                Enrolment.status == EnrolmentStatus.waitlisted.value,
            )
            .order_by(Enrolment.waitlist_seq)
            .limit(1)
        )

    def waitlist_position(self, workshop_id: str, waitlist_seq: int) -> int:
        """Derived at read time, never stored: 1 + waiting students ahead of this one."""
        ahead = self.session.scalar(
            select(func.count())
            .select_from(Enrolment)
            .where(
                Enrolment.workshop_id == workshop_id,
                Enrolment.status == EnrolmentStatus.waitlisted.value,
                Enrolment.waitlist_seq < waitlist_seq,
            )
        )
        return (ahead or 0) + 1

    def expired_offer_ids(self, now: datetime) -> list[tuple[str, str]]:
        """(workshop_id, enrolment_id) of offers past deadline. Callers re-check under lock."""
        rows = self.session.execute(
            select(Enrolment.workshop_id, Enrolment.id)
            .where(
                Enrolment.status == EnrolmentStatus.offered.value,
                Enrolment.promotion_deadline <= now,
            )
            .order_by(Enrolment.promotion_deadline)
        ).all()
        return [(w, e) for w, e in rows]

    def delete(self, enrolment: Enrolment) -> None:
        self.session.delete(enrolment)
        self.session.flush()


class OutboxRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, row: Outbox) -> Outbox:
        """Call inside the same transaction as the change it announces."""
        self.session.add(row)
        self.session.flush()
        return row

    def claim_due(self, now: datetime, limit: int) -> list[Outbox]:
        """Move due pending rows to in_flight. SKIP LOCKED gives each worker different rows."""
        rows = list(
            self.session.scalars(
                select(Outbox)
                .where(Outbox.status == "pending", Outbox.next_attempt_at <= now)
                .order_by(Outbox.next_attempt_at, Outbox.id)
                .limit(limit)
                .with_for_update(skip_locked=True)
            ).all()
        )
        for row in rows:
            row.status = "in_flight"
            row.claimed_at = now
        self.session.flush()
        return rows

    def _finish(self, outbox_id: str, **values: Any) -> bool:
        """Update a row only while it is still in_flight (it may have been reclaimed meanwhile)."""
        result = self.session.execute(
            update(Outbox)
            .where(Outbox.id == outbox_id, Outbox.status == "in_flight")
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        return bool(result.rowcount)

    def mark_sent(self, outbox_id: str, now: datetime) -> bool:
        return self._finish(outbox_id, status="sent", sent_at=now, last_error=None)

    def mark_retry(
        self, outbox_id: str, attempts: int, next_attempt_at: datetime, error: str
    ) -> bool:
        return self._finish(
            outbox_id,
            status="pending",
            attempts=attempts,
            next_attempt_at=next_attempt_at,
            last_error=error,
        )

    def mark_dead(self, outbox_id: str, attempts: int, error: str) -> bool:
        return self._finish(outbox_id, status="dead", attempts=attempts, last_error=error)

    def reclaim_stale(self, cutoff: datetime) -> int:
        """Rows left in_flight by a crashed worker go back to pending. Counts as an attempt."""
        result = self.session.execute(
            update(Outbox)
            .where(Outbox.status == "in_flight", Outbox.claimed_at < cutoff)
            .values(status="pending", claimed_at=None, attempts=Outbox.attempts + 1)
            .execution_options(synchronize_session=False)
        )
        return result.rowcount or 0

    def list_dead(self, limit: int) -> list[Outbox]:
        return list(
            self.session.scalars(
                select(Outbox)
                .where(Outbox.status == "dead")
                .order_by(Outbox.created_at.desc(), Outbox.id.desc())
                .limit(limit)
            ).all()
        )


class IdempotencyRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, user_id: str, key: str) -> IdempotencyKey | None:
        return self.session.get(IdempotencyKey, (user_id, key))

    def add(
        self,
        user_id: str,
        key: str,
        fingerprint: str,
        response_status: int,
        response_body: dict[str, Any],
    ) -> IdempotencyKey:
        row = IdempotencyKey(
            user_id=user_id,
            key=key,
            fingerprint=fingerprint,
            response_status=response_status,
            response_body=response_body,
        )
        self.session.add(row)
        self.session.flush()
        return row

    def purge_older_than(self, cutoff: datetime) -> int:
        result = self.session.execute(
            delete(IdempotencyKey).where(IdempotencyKey.created_at < cutoff)
        )
        return result.rowcount or 0
