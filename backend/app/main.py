"""FastAPI application factory."""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import jwt
import polars as pl
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import TimeoutError as PoolTimeout
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import __version__
from app.config import get_settings
from app.data.frames import BusyError, DataError
from app.routers import analyst, auth, charts, datasets, health, reports, workspaces
from app.security import decode_token
from app.services.redaction import redact_text
from app.services.storage import StorageError

log = logging.getLogger("datapilot")

SPA_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
    "font-src 'self' data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; "
    "form-action 'self'"
)
MAX_BODY_BYTES = 256 * 1024
UPLOAD_OVERHEAD = 64 * 1024  # multipart boundaries and the other form fields
_UPLOAD_PATH = re.compile(r"/api/workspaces/[0-9a-fA-F-]{36}/datasets/?")


def _is_upload(request: Request) -> bool:
    """A dataset upload by someone with a valid access token. Everything else gets the small body limit, so
    strangers cannot make the server receive large files. (Membership is checked by the route.)"""
    if request.method != "POST" or not _UPLOAD_PATH.fullmatch(request.url.path):
        return False
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer":
        return False
    try:
        decode_token(token, "access")
    except jwt.PyJWTError:
        return False
    return True


class RedactingFilter(logging.Filter):
    """Last line of defence: scrub tokens, API keys and passwords from every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        cleaned = redact_text(message)
        if cleaned != message:
            record.msg, record.args = cleaned, None
        return True


def _run_migrations() -> None:
    from alembic import command
    from alembic.config import Config

    backend_dir = Path(__file__).resolve().parent.parent
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    command.upgrade(cfg, "head")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    if settings.run_migrations_on_start:
        _run_migrations()
    worker = None
    if settings.embedded_worker and settings.app_env != "test":
        from app.jobs import Worker

        worker = Worker()
        worker.start()
    log.info(
        "%s %s started (env=%s, embedded_worker=%s)",
        settings.app_name,
        __version__,
        settings.app_env,
        worker is not None,
    )
    try:
        yield
    finally:
        if worker is not None:
            worker.stop()


def create_app() -> FastAPI:
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, RedactingFilter) for f in handler.filters):
            handler.addFilter(RedactingFilter())
    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        lifespan=lifespan,
        docs_url=None if settings.is_production else "/api/docs",
        redoc_url=None,
        openapi_url=None if settings.is_production else "/api/openapi.json",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-DP-Client"],
        expose_headers=["Content-Disposition", "X-Altered-Cells"],
        max_age=600,
    )

    @app.middleware("http")
    async def guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        request_id = uuid.uuid4().hex[:12]
        length = request.headers.get("content-length")
        allowed = MAX_BODY_BYTES
        if _is_upload(request):
            allowed = settings.max_upload_bytes + UPLOAD_OVERHEAD
        if length and (not length.isdigit() or int(length) > allowed):
            limit = f" Files can be at most {settings.max_upload_mb} MB." if allowed > MAX_BODY_BYTES else ""
            return JSONResponse({"detail": f"Request body too large.{limit}"}, status_code=413)
        if (
            request.method in ("POST", "PUT", "PATCH")
            and not length
            and request.headers.get("transfer-encoding")
        ):
            return JSONResponse({"detail": "Content-Length is required."}, status_code=411)
        try:
            response = await call_next(request)
        except Exception:
            log.exception("unhandled error (request %s)", request_id)
            response = JSONResponse(
                {"detail": "Internal server error", "request_id": request_id}, status_code=500
            )
        response.headers["X-Request-ID"] = request_id
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        response.headers.setdefault("Content-Security-Policy", SPA_CSP)
        if settings.is_production:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            {"loc": [str(p) for p in e.get("loc", [])], "msg": e.get("msg", ""), "type": e.get("type", "")}
            for e in exc.errors()
        ]
        first = errors[0] if errors else {"msg": "Invalid request"}
        field = ".".join(x for x in first.get("loc", [])[1:] if x) if errors else ""
        message = f"{field}: {first['msg']}" if field else first["msg"]
        return JSONResponse({"detail": message, "errors": errors}, status_code=422)

    @app.exception_handler(DataError)
    async def data_error(request: Request, exc: DataError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(BusyError)
    async def busy(request: Request, exc: BusyError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=503, headers={"Retry-After": "10"})

    @app.exception_handler(PoolTimeout)
    async def pool_timeout(request: Request, exc: PoolTimeout) -> JSONResponse:
        log.error("no database connection became free in time")
        return JSONResponse(
            {"detail": "The server is busy. Try again in a moment."},
            status_code=503,
            headers={"Retry-After": "10"},
        )

    @app.exception_handler(StorageError)
    async def storage_error(request: Request, exc: StorageError) -> JSONResponse:
        log.error("storage error: %s", exc)
        return JSONResponse(
            {"detail": "The stored file could not be read. Please try again."}, status_code=503
        )

    @app.exception_handler(pl.exceptions.PolarsError)
    async def polars_error(request: Request, exc: Exception) -> JSONResponse:
        log.error("data engine error on %s: %s", request.url.path, type(exc).__name__)
        return JSONResponse({"detail": "This could not be calculated for this data."}, status_code=422)

    for module in (auth, workspaces, datasets, charts, analyst, reports, health):
        app.include_router(module.router)

    dist = Path(settings.frontend_dist).resolve() if settings.frontend_dist else None
    if dist and (dist / "index.html").exists():
        if (dist / "assets").exists():
            app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")
        index = dist / "index.html"

        @app.exception_handler(StarletteHTTPException)
        async def spa_fallback(request: Request, exc: StarletteHTTPException) -> Response:
            path = request.url.path
            if exc.status_code == 404 and request.method in ("GET", "HEAD") and not path.startswith("/api"):
                candidate = (dist / path.lstrip("/")).resolve()
                if candidate.is_file() and candidate.is_relative_to(dist):
                    return FileResponse(candidate)
                return FileResponse(index, headers={"Cache-Control": "no-cache"})
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)
    else:

        @app.get("/", include_in_schema=False)
        def root() -> dict[str, str]:
            return {"name": settings.app_name, "api": "/api", "docs": "/api/docs"}

    @app.get("/api", include_in_schema=False)
    def api_root() -> dict[str, str]:
        return {"name": settings.app_name, "version": __version__}

    return app


def get_app() -> FastAPI:
    return create_app()
