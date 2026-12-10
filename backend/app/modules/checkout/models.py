from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.modules.catalog.service import MAX_AMOUNT, Condition

SHIPPING_MINOR = 800
TAX_MINOR = 0

type OrderStatus = Literal["pending_payment", "confirmed", "cancelled"]
type ClosedReason = Literal["buyer_cancelled", "moderated", "expired", "setup_timeout"]
type CheckoutState = Literal["preparing", "ready", "closing", "review", "closed"]


def _text(minimum: int, maximum: int):
    return Annotated[str, StringConstraints(
        strip_whitespace=True, min_length=minimum, max_length=maximum, pattern=r"^[^\x00-\x1f\x7f]*$",
    )]


def _utc(value: datetime | None) -> datetime | None:
    return value.astimezone(timezone.utc) if value is not None else None


class ShippingAddress(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{
        "recipient_name": "Demo Buyer", "line1": "01 Demo Street", "line2": None, "city": "Demo City",
        "state": "Selangor", "postal_code": "40000", "country": "MY",
    }]})

    recipient_name: _text(1, 80)
    line1: _text(1, 120)
    line2: _text(1, 120) | None = None
    city: _text(1, 80)
    state: _text(1, 80)
    postal_code: Annotated[str, StringConstraints(pattern=r"^[0-9]{5}$")]
    country: Literal["MY"]


class ShippingAddressOut(ShippingAddress):
    line2: str | None


class ReserveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    listing_id: UUID
    expected_listing_version: Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]
    expected_total_minor: Annotated[int, Field(strict=True, ge=0, le=MAX_AMOUNT + SHIPPING_MINOR)]
    shipping_address: ShippingAddress


class ItemSnapshot(BaseModel):
    variant_id: UUID
    set_name: str
    card_name: str
    collector_number: str
    language: Literal["en"]
    finish: str
    condition: Condition


class Totals(BaseModel):
    currency: Literal["MYR"]
    subtotal_minor: int
    shipping_minor: int
    tax_minor: int
    total_minor: int

    @classmethod
    def for_price(cls, price_minor: int) -> "Totals":
        return cls(
            currency="MYR", subtotal_minor=price_minor, shipping_minor=SHIPPING_MINOR, tax_minor=TAX_MINOR,
            total_minor=price_minor + SHIPPING_MINOR + TAX_MINOR,
        )


class Quote(BaseModel):
    listing_id: UUID
    listing_version: int
    item: ItemSnapshot
    totals: Totals


class OrderSummary(BaseModel):
    id: UUID
    listing_id: UUID
    status: OrderStatus
    item: ItemSnapshot
    totals: Totals
    fulfilment_status: Literal["unshipped", "shipped"] | None
    closed_reason: ClosedReason | None
    created_at: datetime

    @field_validator("created_at")
    @classmethod
    def utc_created(cls, value: datetime) -> datetime:
        return _utc(value)


class OrderDetail(OrderSummary):
    shipping_address: ShippingAddressOut
    confirmed_at: datetime | None
    shipped_at: datetime | None
    tracking_reference: str | None
    cancel_requested: bool

    @field_validator("confirmed_at", "shipped_at")
    @classmethod
    def utc_times(cls, value: datetime | None) -> datetime | None:
        return _utc(value)


class ShipRequest(BaseModel):
    """Optional demo tracking reference, trimmed, 1-80 characters. Omit the property to ship without one."""

    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{"tracking_reference": "DEMO-0001"}]})

    # Optional but not nullable: an explicit null is a validation error. No schema default, so generated
    # clients keep the property optional.
    tracking_reference: Annotated[_text(1, 80), Field(json_schema_extra=lambda schema: schema.pop("default", None))] = None


class CheckoutView(BaseModel):
    order_id: UUID
    order_status: OrderStatus
    state: CheckoutState
    # Returned verbatim from Stripe (no URL normalization) and only in the ready state.
    checkout_url: Annotated[str | None, Field(json_schema_extra={"format": "uri"})]
    expires_at: datetime | None

    @field_validator("expires_at")
    @classmethod
    def utc_expiry(cls, value: datetime | None) -> datetime | None:
        return _utc(value)


class CreateParams(BaseModel):
    """Typed form of `payment_attempts.stripe_create_params`, validated before it is written."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal[1]
    api_version: Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}(\.[a-z]+)?$")]
    form: Annotated[list[tuple[str, str]], Field(min_length=1)]
    expires_at: int
    amount_total: int
    currency: Literal["myr"]
