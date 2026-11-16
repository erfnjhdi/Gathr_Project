"""Dev seed data. Public signup only creates students, so privileged users come from here."""

from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.data.models import User
from app.data.repositories import UserRepository
from app.domain import ids
from app.domain.enums import Role

SEED_USERS = [
    ("admin@gathr.example.com", "Gathr Admin", Role.admin),
    ("instructor@gathr.example.com", "Ines Instructor", Role.instructor),
    ("student1@gathr.example.com", "Sam Student", Role.student),
    ("student2@gathr.example.com", "Sky Student", Role.student),
]


def seed_users(session: Session, password: str) -> list[str]:
    """Create any missing seed users. Safe to run repeatedly. Returns the emails created."""
    users = UserRepository(session)
    password_hash = hash_password(password)
    created = []
    for email, name, role in SEED_USERS:
        if users.get_by_email(email):
            continue
        users.add(
            User(
                id=ids.new_id(ids.USER),
                email=email,
                name=name,
                password_hash=password_hash,
                role=role.value,
            )
        )
        created.append(email)
    return created
