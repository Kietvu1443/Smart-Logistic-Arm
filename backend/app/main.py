"""Phase 5A API application."""

import os
from pathlib import Path
from uuid import UUID

from alembic.script import ScriptDirectory
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from starlette.exceptions import HTTPException

from .api import auth, catalog, inspection_history, inspections, measurement, sorting
from .auth import Database, LoginLimiter, new_token, passwords
from .database import session_factory
from .qr_contract import DEFAULT_QR_HOSTNAME, validate_hostname


def error_response(request: Request, status: int, code: str, headers=None) -> JSONResponse:
    document = {"code": code}
    key = request.headers.get("Idempotency-Key")
    if key and len(key) <= 36:
        try:
            document["operation_id"] = str(UUID(key))
        except ValueError:
            pass
    return JSONResponse(document, status, headers=headers)


def create_app(*, sessions=None, login_limiter=None, qr_hostname=None) -> FastAPI:
    app = FastAPI(title="Kilo-Arm API", version="1")
    app.state.sessions = sessions if sessions is not None else session_factory()
    app.state.login_limiter = login_limiter if login_limiter is not None else LoginLimiter()
    app.state.dummy_hash = passwords.hash(new_token("SESSION"))
    app.state.qr_hostname = validate_hostname(
        qr_hostname if qr_hostname is not None else os.environ.get("KILO_QR_HOSTNAME", DEFAULT_QR_HOSTNAME)
    )
    migrations = Path(__file__).resolve().parents[1] / "migrations"
    head = ScriptDirectory(str(migrations)).get_current_head()

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError):
        malformed = any(item["type"] == "json_invalid" for item in error.errors())
        return error_response(request, 400 if malformed else 422,
                              "INVALID_REQUEST" if malformed else "INVALID_INPUT")

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException):
        return error_response(request, error.status_code, error.detail, error.headers)

    @app.exception_handler(IntegrityError)
    async def integrity_failure(request: Request, error: IntegrityError):
        return error_response(request, 409, "DATABASE_CONFLICT")

    @app.exception_handler(SQLAlchemyError)
    async def unavailable(request: Request, error: SQLAlchemyError):
        return error_response(request, 503, "DATABASE_UNAVAILABLE")

    @app.get("/api/v1/health/live")
    def live():
        return {"status": "ok"}

    @app.get("/api/v1/health/ready")
    def ready(db: Database):
        versions = db.scalars(text("SELECT version_num FROM alembic_version")).all()
        if versions != [head]:
            raise HTTPException(503, "DATABASE_NOT_READY")
        return {"status": "ready"}

    app.include_router(auth.router, prefix="/api/v1")
    app.include_router(catalog.router, prefix="/api/v1")
    app.include_router(inspections.router, prefix="/api/v1")
    app.include_router(inspection_history.router, prefix="/api/v1")
    app.include_router(measurement.router, prefix="/api/v1")
    app.include_router(sorting.router, prefix="/api/v1")
    return app
