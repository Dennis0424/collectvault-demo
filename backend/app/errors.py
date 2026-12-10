from math import ceil
from uuid import UUID

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel


class ErrorBody(BaseModel):
    code: str
    message: str
    details: dict[str, object]
    request_id: UUID


class ErrorResponse(BaseModel):
    error: ErrorBody


class ApiError(Exception):
    def __init__(
        self, status: int, code: str, message: str, details: dict[str, object] | None = None,
        *, retry_after: int | None = None,
    ):
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message
        self.details = details
        self.retry_after = retry_after


def unauthenticated() -> ApiError:
    return ApiError(401, "UNAUTHENTICATED", "Refresh your session or sign in.")


def unavailable() -> ApiError:
    return ApiError(503, "SERVICE_UNAVAILABLE", "Try again shortly.")


def rate_limited(message: str, retry_seconds: float) -> ApiError:
    return ApiError(429, "RATE_LIMITED", message, retry_after=max(1, ceil(retry_seconds)))


def respond_with_error(
    request: Request,
    error: ApiError,
    details: dict[str, object] | None = None,
) -> JSONResponse:
    body = ErrorResponse(
        error=ErrorBody(
            code=error.code,
            message=error.message,
            details=details or error.details or {},
            request_id=request.state.request_id,
        )
    )
    headers = {"WWW-Authenticate": "Bearer"} if error.status == 401 else {}
    if error.retry_after is not None:
        headers["Retry-After"] = str(error.retry_after)
    return JSONResponse(body.model_dump(mode="json"), status_code=error.status, headers=headers)


REQUEST_ID_HEADER = {
    "X-Request-ID": {"description": "Request ID for support.", "schema": {"type": "string", "format": "uuid"}},
}
PRIVATE_HEADERS = {
    **REQUEST_ID_HEADER,
    "Cache-Control": {"schema": {"type": "string", "enum": ["no-store"]}},
}


def invalid_field(location: str, field: str, message: str) -> ApiError:
    path = f"{location}.{field}" if field else location
    return ApiError(
        422, "VALIDATION_FAILED", "Correct the indicated fields.",
        {"fields": [{"path": path, "message": message}]},
    )


def response_contract(*statuses: int, private: bool = False) -> dict[int, dict]:
    descriptions = {
        400: "INVALID_CURSOR",
        401: "UNAUTHENTICATED",
        403: "EMAIL_UNVERIFIED or ACCOUNT_DISABLED",
        404: "NOT_FOUND",
        409: "VERSION_CONFLICT, INVALID_STATE, UPLOAD_ID_REUSED or UPLOAD_IN_PROGRESS",
        413: "PAYLOAD_TOO_LARGE",
        415: "UNSUPPORTED_MEDIA_TYPE",
        422: "VALIDATION_FAILED",
        429: "RATE_LIMITED",
        500: "INTERNAL_ERROR",
        503: "SERVICE_UNAVAILABLE",
    }
    headers = PRIVATE_HEADERS if private else REQUEST_ID_HEADER
    retry_header = {"Retry-After": {
        "description": "Wait this many seconds before retrying.",
        "required": True,
        "schema": {"type": "integer", "minimum": 1},
    }}
    return {
        status: {
            "model": ErrorResponse, "description": descriptions[status],
            "headers": headers | retry_header if status == 429 else headers,
        }
        for status in statuses
    }
