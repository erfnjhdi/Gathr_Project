from fastapi import APIRouter

from app.api.deps import CurrentActor, SessionDep
from app.api.errors import R401, R403, R429, R500
from app.api.mappers import to_dead_outbox
from app.api.schemas import DeadOutboxList
from app.services.admin import AdminService

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get(
    "/outbox/dead",
    response_model=DeadOutboxList,
    summary="Emails that exhausted their retries (admin only)",
    description="The 100 most recent. A dead promotion offer has already been expired and "
    "its seat offered to the next student.",
    responses={**R401, **R403, **R429, **R500},
)
def list_dead_outbox(actor: CurrentActor, session: SessionDep) -> DeadOutboxList:
    return to_dead_outbox(AdminService(session).dead_outbox(actor))
