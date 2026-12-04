from collections.abc import Iterator
from datetime import timedelta
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Path, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.api.schemas import ENROLMENT_ID_PATTERN, USER_ID_PATTERN, WORKSHOP_ID_PATTERN
from app.core.config import Settings, get_settings
from app.core.ratelimit import RateLimiter
from app.core.security import decode_access_token
from app.data.session import get_session_factory
from app.domain.actor import Actor
from app.domain.errors import Unauthorized
from app.services.enrolments import EnrolmentService
from app.services.promotion import OfferPolicy

# Declares the bearer scheme in the contract and extracts the token.
bearer = HTTPBearer(auto_error=False, scheme_name="bearerAuth", bearerFormat="JWT")


def get_session() -> Iterator[Session]:
    """One session per request. Services commit explicitly; anything uncommitted is rolled back."""
    with get_session_factory()() as session:
        yield session


def get_current_actor(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Actor:
    """Verified token to Actor. The only way an identity enters the service layer."""
    if credentials is None:
        raise Unauthorized("Missing bearer token.")
    return decode_access_token(
        credentials.credentials, secret=settings.jwt_secret, algorithm=settings.jwt_algorithm
    )


SessionDep = Annotated[Session, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
CurrentActor = Annotated[Actor, Depends(get_current_actor)]


RATE_WINDOW_SECONDS = 60


def _enforce(request: Request, settings: Settings, name: str, per_minute: int, key: str) -> None:
    """Raises RateLimited (a 429 problem) when `key` has used up its budget for `name`."""
    if not settings.rate_limit_enabled:
        return
    # One set of counters per app instance, so separate apps (and tests) never share budgets.
    limiters: dict[str, RateLimiter] = request.app.state.limiters
    limiter = limiters.get(name) or limiters.setdefault(
        name, RateLimiter(per_minute, RATE_WINDOW_SECONDS)
    )
    limiter.check(key)


def _client_ip(request: Request) -> str:
    # Behind a proxy this is the proxy unless uvicorn is told to trust forwarded headers.
    return request.client.host if request.client else "unknown"


def limit_login(request: Request, settings: SettingsDep) -> None:
    _enforce(request, settings, "login", settings.rate_limit_login_per_minute, _client_ip(request))


def limit_signup(request: Request, settings: SettingsDep) -> None:
    _enforce(
        request, settings, "signup", settings.rate_limit_signup_per_minute, _client_ip(request)
    )


def limit_enrol(request: Request, settings: SettingsDep, actor: CurrentActor) -> None:
    """Runs after authentication, so only a real user's own budget is spent."""
    _enforce(request, settings, "enrol", settings.rate_limit_enrol_per_minute, actor.id)


def get_enrolment_service(session: SessionDep, settings: SettingsDep) -> EnrolmentService:
    return EnrolmentService(
        session,
        lock_workshop=not settings.unsafe_disable_workshop_lock,
        policy=OfferPolicy(floor=timedelta(minutes=settings.offer_floor_minutes)),
    )


EnrolmentSvc = Annotated[EnrolmentService, Depends(get_enrolment_service)]

IdempotencyKey = Annotated[
    str,
    Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=255,
        pattern=r"^[\x20-\x7e]+$",  # printable ASCII
        description="Client-generated unique key. A retry with the same key and body replays "
        "the original result instead of repeating the operation.",
        examples=["8c1f2e40-5b9a-4d2c-91ab-7e0d3f6a1b22"],
    ),
]

WorkshopId = Annotated[str, Path(pattern=WORKSHOP_ID_PATTERN, examples=["wsp_7f3a"])]
EnrolmentId = Annotated[str, Path(pattern=ENROLMENT_ID_PATTERN, examples=["enr_4b91"])]
UserId = Annotated[str, Path(pattern=USER_ID_PATTERN, examples=["usr_91ac"])]


def not_implemented() -> None:
    """Stub body for endpoints not built yet. Replaced by service calls in later steps."""
    raise HTTPException(status_code=501, detail="Not implemented yet")
