"""FastAPI application factories for Admin Control, Media Viewer, and unified test mode."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes_admin import create_admin_router
from app.api.routes_public import create_public_router
from app.security import LocalFlixSecurityMiddleware, register_security_handlers
from app.services.server_service import LocalFlixState

STATIC_DIR = Path(__file__).resolve().parent / "static"


def _attach_static_and_pwa(app: FastAPI) -> None:
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/manifest.json", include_in_schema=False)
    async def pwa_manifest() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "manifest.json",
            media_type="application/manifest+json; charset=utf-8",
        )

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> FileResponse:
        return FileResponse(STATIC_DIR / "icon.svg", media_type="image/svg+xml")


def _register_error_handlers(app: FastAPI) -> None:
    register_security_handlers(app)

    @app.exception_handler(404)
    async def _not_found(request: Request, exc) -> Response:  # type: ignore[no-untyped-def]
        detail = getattr(exc, "detail", "Resource not found.")
        if request.url.path.startswith("/api/") or request.url.path.startswith("/stream/"):
            return JSONResponse(status_code=404, content={"detail": detail})
        return JSONResponse(status_code=404, content={"detail": detail})


def create_admin_app(state: LocalFlixState) -> FastAPI:
    """Create the loopback-only Admin Control FastAPI app."""
    app = FastAPI(title="LocalFlix Admin", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.localflix = state
    _register_error_handlers(app)
    app.add_middleware(
        LocalFlixSecurityMiddleware,
        host_validator=state.host_validator,
        allow_admin_routes=True,
    )
    _attach_static_and_pwa(app)
    app.include_router(create_admin_router(state))

    @app.get("/", include_in_schema=False)
    async def root_to_admin() -> RedirectResponse:
        return RedirectResponse(url="/admin", status_code=302)

    return app


def create_media_app(state: LocalFlixState) -> FastAPI:
    """Create the LAN Media Viewer FastAPI app (no admin routes exposed)."""
    app = FastAPI(title="LocalFlix Viewer", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.localflix = state
    _register_error_handlers(app)
    app.add_middleware(
        LocalFlixSecurityMiddleware,
        host_validator=state.host_validator,
        allow_admin_routes=False,
    )
    _attach_static_and_pwa(app)
    app.include_router(create_public_router(state))
    return app


def create_app(state: LocalFlixState | None = None) -> FastAPI:
    """Create a unified FastAPI app (both admin and viewer routers with strict middleware)."""
    shared_state = state or LocalFlixState()
    app = FastAPI(title="LocalFlix", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.localflix = shared_state
    _register_error_handlers(app)
    app.add_middleware(
        LocalFlixSecurityMiddleware,
        host_validator=shared_state.host_validator,
        allow_admin_routes=True,
    )
    _attach_static_and_pwa(app)
    app.include_router(create_admin_router(shared_state))
    app.include_router(create_public_router(shared_state))
    return app
