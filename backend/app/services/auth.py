from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import create_access_token, hash_password, verify_password
from app.data.models import User
from app.data.repositories import UserRepository
from app.domain import ids
from app.domain.actor import Actor
from app.domain.enums import Role
from app.domain.errors import EmailTaken, InvalidCredentials


@dataclass(frozen=True)
class AccessToken:
    access_token: str
    expires_in: int


@lru_cache
def _dummy_hash() -> str:
    return hash_password("not-a-real-password")


class AuthService:
    def __init__(self, session: Session, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.users = UserRepository(session)

    def signup(self, email: str, name: str, password: str) -> User:
        """Public signup. Always a student; the role is never taken from the caller."""
        email = email.strip().lower()
        if self.users.get_by_email(email):
            raise EmailTaken("That email is already registered.")
        user = User(
            id=ids.new_id(ids.USER),
            email=email,
            name=name.strip(),
            password_hash=hash_password(password),
            role=Role.student.value,
        )
        try:
            self.users.add(user)
            self.session.commit()
        except IntegrityError:
            # Lost a race with a concurrent signup for the same email; the unique index decided.
            self.session.rollback()
            raise EmailTaken("That email is already registered.") from None
        return user

    def login(self, email: str, password: str, now: datetime | None = None) -> AccessToken:
        user = self.users.get_by_email(email.strip().lower())
        # Verify against a dummy hash when the user is unknown, so timing does not reveal
        # which emails exist. Both failures return the same error.
        stored = user.password_hash if user else _dummy_hash()
        if not verify_password(password, stored) or user is None:
            raise InvalidCredentials("Wrong email or password.")
        token = create_access_token(
            Actor(id=user.id, role=Role(user.role)),
            secret=self.settings.jwt_secret,
            algorithm=self.settings.jwt_algorithm,
            ttl_seconds=self.settings.access_token_ttl_seconds,
            now=now,
        )
        return AccessToken(token, self.settings.access_token_ttl_seconds)
