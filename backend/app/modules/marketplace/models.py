from datetime import datetime, timezone
from typing import Annotated, Literal, NotRequired, TypedDict
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, field_validator

from app.modules.catalog.service import MAX_AMOUNT, Condition, Variant
from app.paging import PageInput

type ListingStatus = Literal["draft", "active", "paused", "moderated", "sold"]
type Sort = Literal["newest", "price_asc", "price_desc"]
Search = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80, pattern=r"^[^\x00]*$")]
Price = Annotated[int, Field(strict=True, ge=200, le=MAX_AMOUNT)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000, pattern=r"^[^\x00]*$")]
Version = Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]


class ListingPageInput(PageInput):
    q: Search | None = None
    set_id: UUID | None = None
    variant_id: UUID | None = None
    condition: Condition | None = None
    sort: Sort = "newest"


class SellerPageInput(PageInput):
    status: ListingStatus | None = None


class Photo(BaseModel):
    upload_id: UUID
    position: int = Field(ge=1, le=4)
    url: HttpUrl


class ListingFields(BaseModel):
    id: UUID
    variant: Variant
    seller_display_name: str
    condition: Condition
    price_minor: int
    currency: Literal["MYR"]
    description: str | None
    version: int
    photos: list[Photo]
    created_at: datetime

    @field_validator("created_at")
    @classmethod
    def normalize_created_at(cls, value: datetime) -> datetime:
        return value.astimezone(timezone.utc)


class Listing(ListingFields):
    availability: Literal["available", "reserved"]


class ManagedListing(ListingFields):
    availability: Literal["available", "reserved", "unavailable"]
    seller_id: UUID
    status: ListingStatus


class ListingCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    variant_id: UUID
    condition: Condition
    price_minor: Price
    description: Description | None = None


class ExpectedVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: Version


class ListingPatch(TypedDict):
    __pydantic_config__ = ConfigDict(extra="forbid", json_schema_extra={"minProperties": 2})

    expected_version: Version
    condition: NotRequired[Condition]
    price_minor: NotRequired[Price]
    description: NotRequired[Description | None]


class HideListing(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500, pattern=r"^[^\x00]*$")
    ]
