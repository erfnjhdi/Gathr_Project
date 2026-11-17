from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.error_handlers import install_error_handlers
from app.api.middleware import RequestIdMiddleware
from app.api.openapi import TAGS, install_openapi
from app.api.routers import admin, auth, enrolments, workshops
from app.core.config import get_settings

API_PREFIX = "/api"

DESCRIPTION = (
    "Gathr sells limited workshop seats and refills cancellations from an ordered waitlist.\n\n"
    "Errors use application/problem+json with a stable `type`. Enrolling and confirming require "
    "an `Idempotency-Key` header; replays return 200 with the original result."
)


def create_api() -> FastAPI:
    """The API. Built without reading settings so the contract can be exported anywhere."""
    api = FastAPI(
        title="Gathr API",
        version="1.0.0",
        description=DESCRIPTION,
        openapi_tags=TAGS,
        servers=[{"url": API_PREFIX}],
        debug=False,
    )
    for module in (auth, workshops, enrolments, admin):
        api.include_router(module.router)
    install_error_handlers(api)
    api.add_middleware(RequestIdMiddleware)
    install_openapi(api)
    return api


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    get_settings()  # fail loudly at startup if required env vars are missing
    yield


def create_app() -> FastAPI:
    app = FastAPI(lifespan=lifespan, debug=False, docs_url=None, redoc_url=None, openapi_url=None)
    install_error_handlers(app)  # paths outside /api get the same error shape
    app.add_middleware(RequestIdMiddleware)
    app.mount(API_PREFIX, create_api())
    return app


app = create_app()
