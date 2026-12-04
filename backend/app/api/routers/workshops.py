from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response

from app.api.deps import (
    CurrentActor,
    EnrolmentSvc,
    IdempotencyKey,
    SessionDep,
    SettingsDep,
    WorkshopId,
    limit_enrol,
)
from app.api.errors import R400, R401, R403, R404, R413, R422, R429, R500, problem_response
from app.api.mappers import to_enrolment_out, to_roster, to_workshop_out
from app.api.schemas import (
    USER_ID_PATTERN,
    EnrolmentCreate,
    EnrolmentOut,
    Roster,
    WorkshopCreate,
    WorkshopList,
    WorkshopOut,
    WorkshopUpdate,
)
from app.domain.enums import WorkshopSort
from app.services.idempotency import Replay
from app.services.workshops import WorkshopService

router = APIRouter(prefix="/workshops", tags=["workshops"])


@router.get(
    "",
    response_model=WorkshopList,
    summary="List published workshops (public)",
    responses={**R422, **R429, **R500},
)
def list_workshops(
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    sort: Annotated[
        WorkshopSort,
        Query(
            description="starts_at: soonest first (default). newest: most recently created first."
        ),
    ] = WorkshopSort.starts_at,
    instructor_id: Annotated[
        str | None,
        Query(
            pattern=USER_ID_PATTERN,
            description="Added in v1.1. Only workshops of this instructor.",
            examples=["usr_91ac"],
        ),
    ] = None,
) -> WorkshopList:
    views, total = WorkshopService(session).list_published(limit, offset, sort, instructor_id)
    return WorkshopList(
        items=[to_workshop_out(v) for v in views], total=total, limit=limit, offset=offset
    )


@router.post(
    "",
    response_model=WorkshopOut,
    status_code=201,
    summary="Create a workshop (instructor only)",
    description="Needs an active subscription (403 otherwise). offer_window_hours sets how long "
    "a promoted student has to confirm a seat. It is chosen here and cannot be edited later.",
    responses={**R400, **R401, **R403, **R413, **R422, **R429, **R500},
)
def create_workshop(
    body: WorkshopCreate, actor: CurrentActor, session: SessionDep, settings: SettingsDep
) -> WorkshopOut:
    view = WorkshopService(session, default_offer_window_hours=settings.offer_window_hours).create(
        actor,
        body.title,
        body.starts_at,
        body.seats_total,
        body.waitlist_capacity,
        body.offer_window_hours,
    )
    return to_workshop_out(view)


@router.get(
    "/{workshop_id}",
    response_model=WorkshopOut,
    summary="Workshop detail with seat and waitlist counts (public)",
    responses={**R404, **R422, **R429, **R500},
)
def get_workshop(workshop_id: WorkshopId, session: SessionDep) -> WorkshopOut:
    return to_workshop_out(WorkshopService(session).get(workshop_id))


@router.patch(
    "/{workshop_id}",
    response_model=WorkshopOut,
    summary="Update a workshop (owning instructor only)",
    description="Title and waitlist capacity only. Lowering the capacity below the current "
    "waitlist never removes anyone; it only blocks new joins. The offer window is fixed at "
    "creation, so sending offer_window_hours is a 422. Needs an active subscription (403 "
    "otherwise). 409 workshop_closed if cancelled.",
    responses={
        409: problem_response("workshop_closed."),
        **R400,
        **R401,
        **R403,
        **R404,
        **R413,
        **R422,
        **R429,
        **R500,
    },
)
def update_workshop(
    workshop_id: WorkshopId, body: WorkshopUpdate, actor: CurrentActor, session: SessionDep
) -> WorkshopOut:
    view = WorkshopService(session).update(actor, workshop_id, body.title, body.waitlist_capacity)
    return to_workshop_out(view)


@router.delete(
    "/{workshop_id}",
    response_model=WorkshopOut,
    summary="Cancel a workshop (owning instructor only)",
    description="Cancels every active enrolment and queues cancellation emails. "
    "Returns the workshop with status cancelled. Repeating the call changes nothing.",
    responses={**R401, **R403, **R404, **R422, **R429, **R500},
)
def cancel_workshop(
    workshop_id: WorkshopId, actor: CurrentActor, session: SessionDep, request: Request
) -> WorkshopOut:
    view = WorkshopService(session).cancel(actor, workshop_id, request.state.request_id)
    return to_workshop_out(view)


@router.get(
    "/{workshop_id}/enrolments",
    response_model=Roster,
    summary="Roster (owning instructor only)",
    description="Confirmed and offered students first, then the waitlist in order.",
    responses={**R401, **R403, **R404, **R422, **R429, **R500},
)
def get_roster(workshop_id: WorkshopId, actor: CurrentActor, session: SessionDep) -> Roster:
    return to_roster(WorkshopService(session).roster(actor, workshop_id))


@router.post(
    "/{workshop_id}/enrolments",
    response_model=EnrolmentOut,
    status_code=201,
    dependencies=[Depends(limit_enrol)],
    summary="Enrol, or join the waitlist if the workshop is full",
    description="Student only. Requires Idempotency-Key. 201 on first success, 200 with the "
    "original representation on an idempotent replay. Three distinct 409 conflicts, told apart "
    "by the problem type: workshop_full, waitlist_full, already_enrolled. A cancelled or "
    "already started workshop returns 409 workshop_closed.",
    responses={
        200: {"model": EnrolmentOut, "description": "Idempotent replay of an earlier success."},
        409: problem_response("workshop_full, waitlist_full, already_enrolled or workshop_closed."),
        **R400,
        **R401,
        **R403,
        **R404,
        **R413,
        **R422,
        **R429,
        **R500,
    },
)
def enrol(
    workshop_id: WorkshopId,
    body: EnrolmentCreate,
    idempotency_key: IdempotencyKey,
    actor: CurrentActor,
    service: EnrolmentSvc,
    request: Request,
    response: Response,
) -> EnrolmentOut:
    result = service.enrol(
        actor, workshop_id, body.accept_waitlist, request.state.request_id, idempotency_key
    )
    if isinstance(result, Replay):
        response.status_code = 200
        return EnrolmentOut.model_validate(result.body)
    return to_enrolment_out(result)
