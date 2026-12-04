from fastapi import APIRouter

from app.api.deps import CurrentActor, SessionDep, UserId
from app.api.errors import R400, R401, R403, R404, R413, R422, R429, R500
from app.api.mappers import to_subscription_out
from app.api.schemas import SubscriptionOut, SubscriptionUpdate
from app.services.billing import BillingService

router = APIRouter(tags=["billing"])


@router.get(
    "/subscription",
    response_model=SubscriptionOut,
    summary="My subscription (instructor only)",
    description="Instructors need an active subscription to create and edit workshops. "
    "Cancelling workshops, reading rosters and everything students do never depend on it.",
    responses={**R401, **R403, **R429, **R500},
)
def my_subscription(actor: CurrentActor, session: SessionDep) -> SubscriptionOut:
    return to_subscription_out(BillingService(session).status(actor))


@router.put(
    "/admin/instructors/{instructor_id}/subscription",
    response_model=SubscriptionOut,
    summary="Record an instructor's subscription (admin only)",
    description="Sets the time until which the instructor may create and edit workshops. "
    "Repeating the same call changes nothing, and a time in the past ends the subscription. "
    "Billing is only recorded here: no payment is processed. 404 if the id is not an instructor.",
    responses={**R400, **R401, **R403, **R404, **R413, **R422, **R429, **R500},
)
def set_subscription(
    instructor_id: UserId, body: SubscriptionUpdate, actor: CurrentActor, session: SessionDep
) -> SubscriptionOut:
    view = BillingService(session).set_active_until(actor, instructor_id, body.active_until)
    return to_subscription_out(view)
