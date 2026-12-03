from fastapi import APIRouter, Depends

from app.api.deps import SessionDep, SettingsDep, limit_login, limit_signup
from app.api.errors import R400, R413, R422, R429, R500, problem_response
from app.api.schemas import SignupRequest, TokenRequest, TokenResponse, UserOut
from app.services.auth import AuthService

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/signup",
    response_model=UserOut,
    status_code=201,
    dependencies=[Depends(limit_signup)],
    summary="Create a student account",
    description="Public signup always creates a student. Instructors and admins are provisioned "
    "out of band; a role field is never accepted.",
    responses={
        409: problem_response("Email already registered (type email_taken)."),
        **R400,
        **R413,
        **R422,
        **R429,
        **R500,
    },
)
def signup(body: SignupRequest, session: SessionDep, settings: SettingsDep) -> UserOut:
    user = AuthService(session, settings).signup(body.email, body.name, body.password)
    return UserOut.model_validate(user, from_attributes=True)


@router.post(
    "/token",
    response_model=TokenResponse,
    dependencies=[Depends(limit_login)],
    summary="Exchange credentials for a JWT",
    responses={
        401: problem_response("Wrong email or password (type invalid_credentials)."),
        **R400,
        **R413,
        **R422,
        **R429,
        **R500,
    },
)
def issue_token(body: TokenRequest, session: SessionDep, settings: SettingsDep) -> TokenResponse:
    result = AuthService(session, settings).login(body.email, body.password)
    return TokenResponse(access_token=result.access_token, expires_in=result.expires_in)
