from app.data.models import User
from app.data.repositories import UserRepository
from app.domain.actor import Actor
from app.domain.errors import Unauthorized


def load_current_user(users: UserRepository, actor: Actor) -> User:
    """Re-check the token's identity against the database before a privileged action.

    A token stays valid until it expires, so a deleted user or a changed role is caught here.
    """
    user = users.get(actor.id)
    if user is None or user.role != actor.role.value:
        raise Unauthorized("Token no longer matches an active account.")
    return user
