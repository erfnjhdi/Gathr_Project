"""Idempotency keys: a retry with the same key and request replays the first result.

Keys are scoped to the caller. The key row is written in the same transaction as the
operation, so a crash can never consume a seat without recording the key (or the reverse).
"""

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.data.repositories import IdempotencyRepository
from app.domain.errors import IdempotencyKeyReuse


@dataclass(frozen=True)
class Replay:
    """The stored response of an earlier identical request. Returned with 200, not 201."""

    body: dict[str, Any]


def fingerprint(**parts: Any) -> str:
    """Stable hash of what the request asked for (operation, target and body)."""
    canonical = json.dumps(parts, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


class IdempotencyGuard:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.keys = IdempotencyRepository(session)

    def find(self, user_id: str, key: str, fp: str) -> Replay | None:
        """The stored result for this key, None if unused, or an error if the request differs."""
        row = self.keys.get(user_id, key)
        if row is None:
            return None
        if row.fingerprint != fp:
            raise IdempotencyKeyReuse("This Idempotency-Key was used for a different request.")
        return Replay(dict(row.response_body))

    def save(
        self, user_id: str, key: str, fp: str, status: int, body: dict[str, Any]
    ) -> Replay | None:
        """Store the result inside the caller's transaction.

        If an identical request committed first (a race that the workshop lock did not
        serialize), our whole transaction is rolled back and that result is replayed.
        """
        try:
            self.keys.add(user_id, key, fp, status, body)
        except IntegrityError:
            self.session.rollback()
            replay = self.find(user_id, key, fp)
            self.session.rollback()  # release the connection
            if replay is None:
                raise
            return replay
        return None
