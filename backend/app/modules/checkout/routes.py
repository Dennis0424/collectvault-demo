import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request, Response
from starlette.concurrency import run_in_threadpool

from app.dependencies import Cursor, Db, Member
from app.errors import (
    PRIVATE_HEADERS, REQUEST_ID_HEADER, ApiError, ErrorResponse, invalid_field, response_contract, unavailable,
)
from app.integrations.stripe_gateway import MAX_WEBHOOK_BYTES, InvalidWebhook, verify_webhook
from app.modules.checkout import service
from app.modules.checkout.models import CheckoutView, OrderDetail, OrderSummary, Quote, ReserveRequest, ShipRequest
from app.modules.payments.inbox import ingest
from app.paging import Page, PageInput
from app.rate_limits import admit

logger = logging.getLogger("collectvault.payments")
LOCATION = {"Location": {"description": "The order status resource.", "schema": {"type": "string"}}}


def error(description: str, *, headers: dict = PRIVATE_HEADERS) -> dict:
    return {"model": ErrorResponse, "description": description, "headers": headers}


member_errors = {
    401: error("UNAUTHENTICATED"),
    403: error("EMAIL_UNVERIFIED or ACCOUNT_DISABLED"),
    500: error("INTERNAL_ERROR"),
    503: error("SERVICE_UNAVAILABLE"),
}
checkout = APIRouter(tags=["Checkout"], responses=member_errors)
payments = APIRouter(tags=["Payments"])
checkout_limit_error = response_contract(429, private=True)[429]


def limit_request(request: Request, db: Db, member: Member, scope: str, maximum: int) -> None:
    if request.app.state.hosted_sandbox:
        with db.begin() as connection:
            admit(connection, scope, maximum, "Too many requests. Wait before trying again.", actor=member.id)


@checkout.get(
    "/listings/{id}/quote", operation_id="getListingQuote",
    responses={
        200: {"headers": PRIVATE_HEADERS},
        403: error("EMAIL_UNVERIFIED, ACCOUNT_DISABLED or SELF_PURCHASE"),
        404: error("NOT_FOUND for a missing, draft, paused or hidden listing"),
        409: error("LISTING_UNAVAILABLE for a reserved or sold listing"),
        422: error("VALIDATION_FAILED"),
        429: checkout_limit_error,
    },
)
def get_listing_quote(id: UUID, request: Request, db: Db, member: Member) -> Quote:
    limit_request(request, db, member, "checkout_quote", 60)
    return service.get_quote(db, id, member.id)


@checkout.post(
    "/checkout", status_code=202, operation_id="reserveCheckout",
    description=(
        "Reserve the listing for the caller and queue Stripe session creation. A committed request replayed "
        "with the same Idempotency-Key and normalized body returns 200 with the same order, even when new "
        "checkout is paused."
    ),
    responses={
        200: {"model": OrderSummary, "description": "Matching replay", "headers": PRIVATE_HEADERS | LOCATION},
        202: {"description": "New reservation", "headers": PRIVATE_HEADERS | LOCATION},
        403: error("EMAIL_UNVERIFIED, ACCOUNT_DISABLED or SELF_PURCHASE"),
        404: error("NOT_FOUND for a missing, draft, paused or hidden listing"),
        409: error("QUOTE_CHANGED, LISTING_UNAVAILABLE or IDEMPOTENCY_KEY_REUSED"),
        422: error("VALIDATION_FAILED"),
        429: checkout_limit_error,
        503: error("SERVICE_UNAVAILABLE, including paused or unconfigured checkout initiation"),
    },
)
def reserve_checkout(
    body: ReserveRequest, request: Request, response: Response, db: Db, member: Member,
    idempotency_key: Annotated[UUID, Header(alias="Idempotency-Key", description="UUID v4 chosen by the client.")],
) -> OrderSummary:
    if idempotency_key.version != 4:
        raise invalid_field("header", "Idempotency-Key", "Use a UUID v4.")
    state = request.app.state
    response.status_code, summary = service.reserve(
        db, member.id, idempotency_key, body, accepting=state.checkout_accepting, web_origin=state.web_origin,
        hosted_sandbox=state.hosted_sandbox,
    )
    response.headers["Location"] = f"/api/v1/orders/{summary.id}"
    return summary


page_errors = {
    200: {"headers": PRIVATE_HEADERS},
    400: error("INVALID_CURSOR for a cursor from another list, caller or sort"),
    422: error("VALIDATION_FAILED"),
}


@checkout.get(
    "/orders", operation_id="listOrders", responses=page_errors,
    description="The caller's own purchases in every state, newest first by created time then ID. No addresses.",
)
def list_orders(db: Db, codec: Cursor, member: Member, page: Annotated[PageInput, Query()]) -> Page[OrderSummary]:
    return service.purchases(db, codec, page, member.id)


@checkout.get(
    "/seller/orders", operation_id="listSellerOrders", responses=page_errors,
    description="The caller's own confirmed sales, newest first by created time then ID. No addresses.",
)
def list_seller_orders(
    db: Db, codec: Cursor, member: Member, page: Annotated[PageInput, Query()],
) -> Page[OrderSummary]:
    return service.sales(db, codec, page, member.id)


@checkout.get(
    "/orders/{id}", operation_id="getOrder",
    responses={200: {"headers": PRIVATE_HEADERS}, 404: error("NOT_FOUND"), 422: error("VALIDATION_FAILED")},
)
def get_order(id: UUID, db: Db, member: Member) -> OrderDetail:
    return service.get_order(db, id, member.id)


@checkout.get(
    "/orders/{id}/checkout", operation_id="getOrderCheckout",
    description="Buyer-only, repeatable checkout status. `checkout_url` is present only in the ready state.",
    responses={
        200: {"headers": PRIVATE_HEADERS}, 404: error("NOT_FOUND"), 422: error("VALIDATION_FAILED"),
        429: checkout_limit_error,
    },
)
def get_order_checkout(id: UUID, request: Request, db: Db, member: Member) -> CheckoutView:
    limit_request(request, db, member, "checkout_status", 120)
    return service.checkout_view(db, id, member.id)


@checkout.post(
    "/orders/{id}/cancel", status_code=202, operation_id="cancelOrder",
    description="Request cancellation. Stock is released only after verified non-payment; payment still wins.",
    responses={
        200: {"model": OrderDetail, "description": "Already cancelled", "headers": PRIVATE_HEADERS},
        202: {"description": "Cancellation requested while pending", "headers": PRIVATE_HEADERS},
        404: error("NOT_FOUND"),
        409: error("INVALID_STATE for a confirmed order"),
        422: error("VALIDATION_FAILED"),
        429: checkout_limit_error,
    },
)
def cancel_order(id: UUID, request: Request, response: Response, db: Db, member: Member) -> OrderDetail:
    limit_request(request, db, member, "checkout_cancel", 12)
    response.status_code, detail = service.cancel_order(db, id, member.id)
    return detail


@checkout.post(
    "/orders/{id}/ship", operation_id="shipOrder",
    description=(
        "The assigned seller marks a confirmed order shipped once, with an optional demo tracking reference "
        "(trimmed, 1-80 characters). Repeating the same normalized reference, or repeating with none after "
        "shipping with none, returns the current detail without a change."
    ),
    responses={
        200: {"headers": PRIVATE_HEADERS},
        403: error("EMAIL_UNVERIFIED, ACCOUNT_DISABLED, or FORBIDDEN when the caller is the order's buyer"),
        404: error("NOT_FOUND for another member's order, or the seller's order before confirmation"),
        409: error("INVALID_STATE when the order was already shipped with a different reference"),
        422: error("VALIDATION_FAILED"),
    },
)
def ship_order(id: UUID, body: ShipRequest, db: Db, member: Member) -> OrderDetail:
    return service.ship_order(db, id, member.id, body.tracking_reference)


def invalid_webhook() -> ApiError:
    return ApiError(400, "INVALID_WEBHOOK", "The webhook could not be verified.")


async def raw_body(request: Request) -> bytes:
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_WEBHOOK_BYTES:
            raise invalid_webhook()
        chunks.append(chunk)
    return b"".join(chunks)


@payments.post(
    "/webhooks/stripe", status_code=204, operation_id="receiveStripeWebhook", response_class=Response,
    description=(
        "Stripe signed webhook endpoint. The exact raw body is verified with the Stripe-Signature header before "
        "parsing. A verified receipt is stored durably before 204."
    ),
    responses={
        204: {"description": "Stored, verified duplicate or ignored type", "headers": REQUEST_ID_HEADER},
        400: error("INVALID_WEBHOOK", headers=REQUEST_ID_HEADER),
        500: error("INTERNAL_ERROR", headers=REQUEST_ID_HEADER),
        503: error("SERVICE_UNAVAILABLE when the endpoint secret is unset or a required write fails",
                   headers=REQUEST_ID_HEADER),
    },
    openapi_extra={
        "parameters": [{"name": "Stripe-Signature", "in": "header", "required": True, "schema": {"type": "string"}}],
        "requestBody": {"required": True, "content": {"application/json": {"schema": {"type": "object"}}}},
    },
)
async def receive_stripe_webhook(request: Request, db: Db) -> Response:
    secret = request.app.state.stripe_webhook_secret
    if secret is None:
        raise unavailable()
    payload = await raw_body(request)
    try:
        event = verify_webhook(
            payload, request.headers.get("Stripe-Signature"), secret, now=request.app.state.webhook_clock(),
        )
        outcome = await run_in_threadpool(ingest, db, event)
    except InvalidWebhook:
        logger.info("stripe webhook rejected request_id=%s", request.state.request_id)
        raise invalid_webhook() from None
    logger.info("stripe webhook %s request_id=%s", outcome, request.state.request_id)
    return Response(status_code=204)
