import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError

from app.api.health import router as health_router
from app.api.auth import router as auth_router
from app.api.patients import router as patients_router
from app.api.hospital import router as hospital_router
from app.api.insurance import router as insurance_router
from app.api.documents import router as documents_router
from app.api.knowledge import router as knowledge_router
from app.api.agents import router as agents_router
from app.api.insurer import router as insurer_router
from app.api.discharge import router as discharge_router
from app.core.config import get_settings
from app.core.logging import configure_logging

settings = get_settings()
configure_logging(settings.log_level)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings.validate_for_startup()  # fail fast on a weak JWT secret or unsafe production settings
    logger.info("backend_started", extra={"environment": settings.app_env})
    yield


# Interactive API docs are a development aid; production does not publish the API schema.
_docs = {} if not settings.is_production else {"docs_url": None, "redoc_url": None, "openapi_url": None}
app = FastAPI(title="Health Insurance Management API", version="1.0.0", lifespan=lifespan, **_docs)

# A client-supplied request ID is reused only if it is short and plain; anything else is replaced.
REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}")

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",  # responses carry patient data; never cache them
}
access_logger = logging.getLogger("app.access")


@app.exception_handler(IntegrityError)
async def integrity_conflict(request: Request, exc: IntegrityError) -> JSONResponse:
    """A unique or foreign-key constraint rejected the write: a client conflict, not a server error."""
    logger.warning("integrity_conflict", extra={"path": request.url.path})
    return JSONResponse(status_code=409, content={"detail": "The request conflicts with an existing record"})


@app.middleware("http")
async def request_context(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    """Tag each request with an ID, add security headers and write one structured access-log line.

    Unhandled errors are logged with the request ID and answered with a generic 500, so no
    stack trace or internal detail reaches the client."""
    supplied = request.headers.get("X-Request-ID", "")
    request_id = supplied if REQUEST_ID_PATTERN.fullmatch(supplied) else uuid.uuid4().hex
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("unhandled_error", extra={"request_id": request_id, "path": request.url.path})
        response = JSONResponse(status_code=500, content={"detail": "Internal server error", "request_id": request_id})
    for header, value in SECURITY_HEADERS.items():
        response.headers.setdefault(header, value)
    response.headers["X-Request-ID"] = request_id
    access_logger.info("request", extra={"request_id": request_id, "method": request.method, "path": request.url.path,
                                         "status": response.status_code, "duration_ms": round((time.perf_counter() - started) * 1000, 1)})
    return response

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.backend_cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)
app.include_router(health_router, prefix="/api/v1")
app.include_router(auth_router, prefix="/api/v1")
app.include_router(patients_router, prefix="/api/v1")
app.include_router(hospital_router, prefix="/api/v1")
app.include_router(insurance_router, prefix="/api/v1")
app.include_router(documents_router, prefix="/api/v1")
app.include_router(knowledge_router, prefix="/api/v1")
app.include_router(agents_router, prefix="/api/v1")
app.include_router(insurer_router, prefix="/api/v1")
app.include_router(discharge_router, prefix="/api/v1")

