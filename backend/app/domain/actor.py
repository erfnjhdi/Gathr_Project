from dataclasses import dataclass

from app.domain.enums import Role


@dataclass(frozen=True)
class Actor:
    """Who is acting. Passed into every service method; built only from a verified token."""

    id: str
    role: Role
