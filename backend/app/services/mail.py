"""Email port (what the worker needs from a provider) and the message templates."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol


class SendError(Exception):
    """A failed send. `retryable` is False when a retry cannot help (bad address, bad request)."""

    def __init__(self, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class Mail:
    to: str
    subject: str
    body: str
    message_id: str  # stable per outbox row: a resend carries the same id
    idempotency_key: str


class EmailSender(Protocol):
    def send(self, mail: Mail) -> None:
        """Return only when the provider accepted the message. Raise SendError otherwise."""


def _when(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except ValueError:
        return iso


def _confirmation(p: dict[str, Any]) -> tuple[str, str]:
    t = p["workshop_title"]
    return f"You are in: {t}", f"Your seat for {t} is confirmed."


def _waitlisted(p: dict[str, Any]) -> tuple[str, str]:
    t = p["workshop_title"]
    return (
        f"You are on the waitlist: {t}",
        f"{t} is full. You are on the waitlist and we will email you if a seat opens.",
    )


def _offer(p: dict[str, Any]) -> tuple[str, str]:
    t = p["workshop_title"]
    return (
        f"A seat opened up: {t}",
        f"A seat is held for you in {t}. Confirm it before {_when(p['deadline'])} "
        "or it goes to the next person on the waitlist.",
    )


def _offer_expired(p: dict[str, Any]) -> tuple[str, str]:
    t = p["workshop_title"]
    return (
        f"Your seat offer expired: {t}",
        f"You did not confirm in time, so the seat in {t} was released.",
    )


def _cancel_receipt(p: dict[str, Any]) -> tuple[str, str]:
    t = p["workshop_title"]
    return f"Cancelled: {t}", f"Your enrolment in {t} was cancelled."


def _workshop_cancelled(p: dict[str, Any]) -> tuple[str, str]:
    t = p["workshop_title"]
    return (
        f"Workshop cancelled: {t}",
        f"{t} was cancelled by the instructor. Your enrolment is void.",
    )


def _seat_unfilled(p: dict[str, Any]) -> tuple[str, str]:
    t = p["workshop_title"]
    return (
        f"A seat is open: {t}",
        f"A seat in {t} was freed too close to the start to offer it to the waitlist.",
    )


TEMPLATES: dict[str, Callable[[dict[str, Any]], tuple[str, str]]] = {
    "enrolment_confirmation": _confirmation,
    "waitlist_joined": _waitlisted,
    "promotion_offer": _offer,
    "offer_expired": _offer_expired,
    "cancellation_receipt": _cancel_receipt,
    "workshop_cancelled": _workshop_cancelled,
    "seat_unfilled": _seat_unfilled,
}


def render(outbox_id: str, kind: str, recipient: str, payload: dict[str, Any]) -> Mail:
    """Build the message for one outbox row. A row that cannot be rendered never will."""
    template = TEMPLATES.get(kind)
    if template is None:
        raise SendError(f"no template for kind {kind!r}", retryable=False)
    try:
        subject, body = template(payload)
    except KeyError as exc:
        raise SendError(f"payload is missing {exc}", retryable=False) from exc
    return Mail(
        to=recipient,
        subject=" ".join(subject.split()),  # one line: a title must not inject headers
        body=body,
        message_id=f"<{outbox_id}@gathr.local>",
        idempotency_key=outbox_id,
    )
