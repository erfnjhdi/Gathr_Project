from sqlalchemy.orm import Session

from app.data.models import Outbox
from app.data.repositories import OutboxRepository, UserRepository
from app.domain import authz
from app.domain.actor import Actor
from app.domain.enums import Role
from app.services.identity import load_current_user

DEAD_LIST_LIMIT = 100


class AdminService:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.users = UserRepository(session)
        self.outbox = OutboxRepository(session)

    def dead_outbox(self, actor: Actor) -> list[Outbox]:
        """Emails that ran out of retries, newest first (admin only)."""
        authz.require_role(actor, Role.admin)
        load_current_user(self.users, actor)
        rows = self.outbox.list_dead(DEAD_LIST_LIMIT)
        self.session.expunge_all()  # plain loaded rows, nothing left to lazy-load
        self.session.rollback()  # read only: release the connection
        return rows
