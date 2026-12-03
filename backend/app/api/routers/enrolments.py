from typing import Annotated

from fastapi import APIRouter, Query, Request, Response

from app.api.deps import CurrentActor, EnrolmentId, EnrolmentSvc, IdempotencyKey
from app.api.errors import R401, R403, R404, R422, R429, R500, problem_response
from app.api.mappers import to_enrolment_out
from app.api.schemas import WORKSHOP_ID_PATTERN, EnrolmentList, EnrolmentOut
from app.services.idempotency import Replay

router = APIRouter(prefix="/enrolments", tags=["enrolments"])


@router.get(
    "",
    response_model=EnrolmentList,
    summary="List the caller's own enrolments",
    description="Students only. Never includes anyone else's enrolments.",
    responses={**R401, **R403, **R422, **R429, **R500},
)
def list_my_enrolments(
    actor: CurrentActor,
    service: EnrolmentSvc,
    workshop_id: Annotated[str | None, Query(pattern=WORKSHOP_ID_PATTERN)] = None,
) -> EnrolmentList:
    return EnrolmentList(items=[to_enrolment_out(v) for v in service.list_mine(actor, workshop_id)])


@router.get(
    "/{enrolment_id}",
    response_model=EnrolmentOut,
    summary="Read one of the caller's own enrolments",
    description="Students only. Someone else's id is 404, the same as an unknown id.",
    responses={**R401, **R403, **R404, **R422, **R429, **R500},
)
def get_enrolment(
    enrolment_id: EnrolmentId, actor: CurrentActor, service: EnrolmentSvc
) -> EnrolmentOut:
    return to_enrolment_out(service.get(actor, enrolment_id))


@router.post(
    "/{enrolment_id}/confirmation",
    response_model=EnrolmentOut,
    status_code=201,
    summary="Accept a promoted seat offer",
    description="Owner only. Requires Idempotency-Key. 201 on first success, 200 on replay. "
    "409 offer_not_available if the enrolment is not offered or the deadline has passed.",
    responses={
        200: {"model": EnrolmentOut, "description": "Idempotent replay of an earlier success."},
        409: problem_response("offer_not_available."),
        **R401,
        **R403,
        **R404,
        **R422,
        **R429,
        **R500,
    },
)
def confirm_offer(
    enrolment_id: EnrolmentId,
    idempotency_key: IdempotencyKey,
    actor: CurrentActor,
    service: EnrolmentSvc,
    request: Request,
    response: Response,
) -> EnrolmentOut:
    result = service.confirm(actor, enrolment_id, request.state.request_id, idempotency_key)
    if isinstance(result, Replay):
        response.status_code = 200
        return EnrolmentOut.model_validate(result.body)
    return to_enrolment_out(result)


@router.delete(
    "/{enrolment_id}",
    response_model=EnrolmentOut,
    summary="Cancel an enrolment",
    description="Owner, or the instructor who owns the workshop. Frees the seat and promotes the "
    "head of the waitlist. Returns the enrolment with status cancelled. Repeating the call "
    "changes nothing. 409 workshop_closed once the workshop has started.",
    responses={
        409: problem_response("workshop_closed."),
        **R401,
        **R403,
        **R404,
        **R422,
        **R429,
        **R500,
    },
)
def cancel_enrolment(
    enrolment_id: EnrolmentId, actor: CurrentActor, service: EnrolmentSvc, request: Request
) -> EnrolmentOut:
    return to_enrolment_out(service.cancel(actor, enrolment_id, request.state.request_id))
