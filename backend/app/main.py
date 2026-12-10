import logging
import os
from secrets import token_bytes
from collections.abc import Callable
from contextlib import asynccontextmanager
from time import monotonic, time
from typing import Literal
from uuid import uuid4

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy import literal, select
from sqlalchemy.exc import InterfaceError, OperationalError, SQLAlchemyError, TimeoutError
from starlette.exceptions import HTTPException

from app.config import Settings, validate_stripe_credentials
from app.db import postgres_engine
from app.dependencies import Member
from app.errors import (
    PRIVATE_HEADERS,
    REQUEST_ID_HEADER,
    ApiError,
    ErrorResponse,
    respond_with_error,
    unavailable,
)
from app.integrations.supabase_auth import SupabaseAuth
from app.integrations.supabase_storage import SupabaseStorage
from app.modules.accounts.service import Account, AccountUpdate, rename_account, users
from app.modules.catalog.routes import router as catalogue_router
from app.modules.checkout.routes import checkout as checkout_router, payments as payments_router
from app.modules.marketplace.routes import admin as admin_router, public as marketplace_router, seller as seller_router
from app.modules.vault.routes import router as vault_router
from app.paging import CursorCodec
from app.public_browse import BrowseAdmission, ReadinessCache
from app.rate_limits import rate_windows


logger = logging.getLogger(__name__)


class Health(BaseModel):
    status: Literal["ok"] = "ok"


def create_app(
    settings: Settings | None = None,
    *,
    auth_transport: httpx.BaseTransport | None = None,
    storage_transport: httpx.BaseTransport | None = None,
    signing_clock: Callable[[], float] = monotonic,
    webhook_clock: Callable[[], float] = time,
    public_clock: Callable[[], float] = monotonic,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI):
        config = settings if settings is not None else Settings.from_env()
        # Refuse live or malformed Stripe credentials before serving anything.
        validate_stripe_credentials(config.stripe_secret_key, config.stripe_webhook_secret)
        cursor_secret = os.environ.get("COLLECTVAULT_CURSOR_SECRET")
        config.validate_hosted(cursor_secret)
        database = postgres_engine(config.database_url)
        try:
            with (
                httpx.Client(timeout=3, trust_env=False, transport=auth_transport) as http,
                httpx.Client(timeout=5, trust_env=False, transport=storage_transport) as media_http,
            ):
                application.state.database = database
                application.state.auth = SupabaseAuth(config, http)
                application.state.storage = SupabaseStorage(
                    config, media_http, clock=signing_clock, signing_database=database if config.hosted_sandbox else None,
                )
                application.state.photo_limits = config.photo_limits
                application.state.hosted_sandbox = config.hosted_sandbox
                application.state.browse_admission = (
                    BrowseAdmission(config.browse_edge_secret, public_clock) if config.hosted_sandbox else None
                )
                application.state.readiness_cache = ReadinessCache(public_clock) if config.hosted_sandbox else None
                application.state.web_origin = config.web_origin
                application.state.stripe_webhook_secret = config.stripe_webhook_secret
                application.state.webhook_clock = webhook_clock
                # Without sandbox credentials, or while paused, only new reservations are refused.
                application.state.checkout_accepting = config.checkout_configured and not config.checkout_paused
                if not application.state.checkout_accepting:
                    logger.warning(
                        "checkout initiation unavailable configured=%s paused=%s",
                        config.checkout_configured, config.checkout_paused,
                    )
                key = cursor_secret.encode() if cursor_secret else token_bytes(32)
                application.state.cursor_codec = CursorCodec(key)
                yield
        finally:
            database.dispose()

    app = FastAPI(title="CollectVault API", version="1.0.0", lifespan=lifespan)

    @app.middleware("http")
    async def sanitized_failures(request: Request, call_next):
        try:
            return await call_next(request)
        except Exception as exc:
            logger.error("API failure request_id=%s class=%s", request.state.request_id, type(exc).__name__)
            return respond_with_error(
                request, ApiError(500, "INTERNAL_ERROR", "Use the request ID for support.")
            )

    origin = settings.web_origin if settings else os.environ.get(
        "COLLECTVAULT_WEB_ORIGIN", "http://127.0.0.1:3000"
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[origin],
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
        expose_headers=["X-Request-ID", "Location", "Retry-After"],
    )

    @app.middleware("http")
    async def response_headers(request: Request, call_next):
        request.state.request_id = uuid4()
        response = await call_next(request)
        response.headers["X-Request-ID"] = str(request.state.request_id)
        path = request.url.path.rstrip("/")
        private_paths = (
            "/api/v1/me", "/api/v1/vault", "/api/v1/listings", "/api/v1/seller", "/api/v1/admin",
            "/api/v1/checkout", "/api/v1/orders", "/api/v1/webhooks",
        )
        if response.status_code == 429 or any(path == prefix or path.startswith(f"{prefix}/") for prefix in private_paths):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ApiError)
    async def api_error(request: Request, error: ApiError):
        return respond_with_error(request, error)

    async def database_error(request: Request, error: SQLAlchemyError):
        return respond_with_error(request, unavailable())

    for exception in (InterfaceError, OperationalError, TimeoutError):
        app.add_exception_handler(exception, database_error)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError):
        fields = [
            {"path": ".".join(map(str, field["loc"])), "message": "Invalid value."}
            for field in error.errors()
        ]
        return respond_with_error(
            request, ApiError(422, "VALIDATION_FAILED", "Correct the indicated fields."),
            {"fields": fields},
        )

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException):
        code = "NOT_FOUND" if error.status_code == 404 else "HTTP_ERROR"
        message = "Resource not found." if error.status_code == 404 else "Request could not be completed."
        response = respond_with_error(request, ApiError(error.status_code, code, message))
        if error.headers:
            response.headers.update(error.headers)
        return response

    @app.get("/health/live", response_model=Health, responses={200: {"headers": REQUEST_ID_HEADER}})
    def live():
        return Health()

    @app.get(
        "/health/ready",
        response_model=Health,
        responses={
            200: {"headers": REQUEST_ID_HEADER},
            503: {"model": ErrorResponse, "headers": REQUEST_ID_HEADER},
        },
    )
    def ready(request: Request):
        def probe():
            try:
                with request.app.state.database.connect() as connection:
                    connection.execute(select(literal(1)).select_from(users).limit(1))
                    if request.app.state.hosted_sandbox:
                        connection.execute(select(rate_windows.c.scope).limit(1))
            except SQLAlchemyError:
                return False
            return True

        cache = request.app.state.readiness_cache
        if not (cache.check(probe) if cache is not None else probe()):
            raise unavailable()
        return Health()

    @app.get(
        "/api/v1/me",
        operation_id="getMe",
        response_model=Account,
        responses={
            200: {"headers": PRIVATE_HEADERS},
            401: {
                "model": ErrorResponse,
                "description": "UNAUTHENTICATED",
                "headers": {**PRIVATE_HEADERS, "WWW-Authenticate": {"schema": {"type": "string"}}},
            },
            403: {
                "model": ErrorResponse,
                "description": "EMAIL_UNVERIFIED or ACCOUNT_DISABLED",
                "headers": PRIVATE_HEADERS,
            },
            500: {"model": ErrorResponse, "description": "INTERNAL_ERROR", "headers": PRIVATE_HEADERS},
            503: {"model": ErrorResponse, "description": "SERVICE_UNAVAILABLE", "headers": PRIVATE_HEADERS},
        },
    )
    def get_me(member: Member) -> Account:
        return member

    @app.patch(
        "/api/v1/me",
        operation_id="updateMe",
        response_model=Account,
        responses={
            200: {"headers": PRIVATE_HEADERS},
            401: {
                "model": ErrorResponse,
                "description": "UNAUTHENTICATED",
                "headers": {**PRIVATE_HEADERS, "WWW-Authenticate": {"schema": {"type": "string"}}},
            },
            403: {
                "model": ErrorResponse,
                "description": "EMAIL_UNVERIFIED or ACCOUNT_DISABLED",
                "headers": PRIVATE_HEADERS,
            },
            422: {"model": ErrorResponse, "description": "VALIDATION_FAILED", "headers": PRIVATE_HEADERS},
            500: {"model": ErrorResponse, "description": "INTERNAL_ERROR", "headers": PRIVATE_HEADERS},
            503: {"model": ErrorResponse, "description": "SERVICE_UNAVAILABLE", "headers": PRIVATE_HEADERS},
        },
    )
    def update_me(request: Request, member: Member, update: AccountUpdate) -> Account:
        return rename_account(request.app.state.database, member, update.display_name)

    app.include_router(catalogue_router, prefix="/api/v1")
    app.include_router(vault_router, prefix="/api/v1")
    for router in (marketplace_router, seller_router, admin_router, checkout_router, payments_router):
        app.include_router(router, prefix="/api/v1")
    return app


app = create_app()
