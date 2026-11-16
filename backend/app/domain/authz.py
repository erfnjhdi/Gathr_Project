"""Ownership checks against the specific row being touched (not just the role claim)."""

from app.domain.actor import Actor
from app.domain.enums import Role
from app.domain.errors import Forbidden, NotFound


def require_role(actor: Actor, *roles: Role) -> None:
    if actor.role not in roles:
        raise Forbidden("Your role may not perform this action.")


def assert_can_manage_workshop(actor: Actor, workshop_instructor_id: str) -> None:
    """Only the owning instructor. Anyone else gets 404 so existence is not confirmed."""
    if actor.role != Role.instructor or actor.id != workshop_instructor_id:
        raise NotFound("Workshop not found.")


def assert_can_access_enrolment(
    actor: Actor, enrolment_student_id: str, workshop_instructor_id: str, *, allow_instructor: bool
) -> None:
    """The owning student, or (when allowed) the instructor who owns the workshop.

    A foreign id is reported as NotFound, never Forbidden (IDOR defense).
    """
    if actor.id == enrolment_student_id:
        return
    if allow_instructor and actor.role == Role.instructor and actor.id == workshop_instructor_id:
        return
    raise NotFound("Enrolment not found.")
