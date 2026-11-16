from fastapi import APIRouter, Depends

from app.api.deps import bearer, not_implemented
from app.api.errors import R401, R403, R429, R500
from app.api.schemas import DeadOutboxList

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get(
    "/outbox/dead",
    response_model=DeadOutboxList,
    summary="Emails that exhausted their retries (admin only)",
    responses={**R401, **R403, **R429, **R500},
)
def list_dead_outbox(_=Depends(bearer)) -> DeadOutboxList:
    not_implemented()
