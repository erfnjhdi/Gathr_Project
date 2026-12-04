from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from app.api import health
from app.api.error_handlers import install_error_handlers
from app.api.middleware import BodyLimitMiddleware, RequestIdMiddleware
from app.api.openapi import TAGS, install_openapi
from app.api.routers import admin, auth, billing, enrolments, workshops
from app.core.config import get_settings
from app.core.logging import configure_logging

API_PREFIX = "/api"
REPO_ROOT = Path(__file__).resolve().parents[2]
DEMO_DIR = REPO_ROOT / "frontend"
EVIDENCE_DIR = REPO_ROOT / "evidence"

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
    api.state.limiters = {}  # rate limit counters, see api/deps.py
    for module in (auth, workshops, enrolments, billing, admin):
        api.include_router(module.router)
    install_error_handlers(api)
    api.add_middleware(BodyLimitMiddleware)  # inside the request id layer, so 413s carry the id
    api.add_middleware(RequestIdMiddleware)
    install_openapi(api)
    return api


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()  # fail loudly at startup if required env vars are missing
    configure_logging(settings.log_level, settings.log_json)
    yield


def demo_console_enabled() -> bool:
    """The demo console and test evidence are a development tool, never served in production."""
    try:
        return get_settings().env != "production"
    except ValidationError:  # settings missing: startup will fail loudly, tests keep the demo
        return True


def create_app() -> FastAPI:
    app = FastAPI(lifespan=lifespan, debug=False, docs_url=None, redoc_url=None, openapi_url=None)
    install_error_handlers(app)  # paths outside /api get the same error shape
    app.add_middleware(RequestIdMiddleware)
    app.include_router(health.router)
    app.mount(API_PREFIX, create_api())
    if not demo_console_enabled():
        return app
    # Demo console and saved evidence, same origin as the API (so no CORS needed).
    if EVIDENCE_DIR.is_dir():
        app.mount("/demo/evidence", StaticFiles(directory=EVIDENCE_DIR), name="evidence")
    if (DEMO_DIR / "index.html").is_file():
        app.mount("/demo", StaticFiles(directory=DEMO_DIR, html=True), name="demo")

        @app.get("/", include_in_schema=False)
        def root() -> RedirectResponse:
            return RedirectResponse("/demo/")

    return app


app = create_app()
