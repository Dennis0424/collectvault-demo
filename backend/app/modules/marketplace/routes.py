from contextlib import aclosing
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from app.dependencies import Cursor, Db, Member, Storage
from app.errors import PRIVATE_HEADERS, invalid_field, response_contract
from app.integrations.supabase_storage import MAX_PHOTO_BYTES
from app.modules.marketplace import listings as service
from app.modules.marketplace.media import remove_photo, too_large, unsupported, upload_photo
from app.modules.marketplace.models import (
    ExpectedVersion, HideListing, Listing, ListingCreate, ListingPageInput, ListingPatch,
    ManagedListing, Photo, SellerPageInput,
)
from app.modules.marketplace.tables import listings
from app.paging import Page
from app.public_browse import admit_public_read

read_headers = {200: {"headers": PRIVATE_HEADERS}}
created_headers = {201: {"headers": PRIVATE_HEADERS}}
private_errors = response_contract(401, 403, 500, 503, private=True)
detail_errors = response_contract(404, 422, private=True)
page_errors = response_contract(400, 422, private=True)
mutation_errors = response_contract(404, 409, 422, private=True)
signing_errors = response_contract(429, private=True)
public = APIRouter(
    prefix="/listings", tags=["Marketplace"], dependencies=[Depends(admit_public_read)],
    responses=response_contract(500, 503, private=True) | signing_errors,
)
seller = APIRouter(prefix="/seller/listings", tags=["Seller inventory"], responses=private_errors)
admin_errors = private_errors | {
    403: private_errors[403] | {"description": "EMAIL_UNVERIFIED, ACCOUNT_DISABLED or FORBIDDEN"},
}
admin = APIRouter(prefix="/admin/listings", tags=["Moderation"], responses=admin_errors)


@public.get("", operation_id="listListings", responses=read_headers | page_errors)
def list_listings(db: Db, storage: Storage, codec: Cursor, page: Annotated[ListingPageInput, Query()]) -> Page[Listing]:
    query, scope = service.public_query(page)
    return service.listing_page(db, storage, Listing, query, scope, page, codec, page.sort)


@public.get("/{id}", operation_id="getListing", responses=read_headers | detail_errors)
def get_listing(id: UUID, db: Db, storage: Storage) -> Listing:
    with db.connect() as connection:
        row = service.one_listing(connection, id, listings.c.status == "active")
    return service.prepare_listings([row], storage, Listing)()[0]


@seller.get("", operation_id="listSellerListings", responses=read_headers | page_errors | signing_errors)
def list_seller_listings(
    db: Db, storage: Storage, codec: Cursor, member: Member, page: Annotated[SellerPageInput, Query()],
) -> Page[ManagedListing]:
    query, scope = service.seller_query(page, member.id)
    return service.listing_page(db, storage, ManagedListing, query, scope, page, codec)


@seller.get("/{id}", operation_id="getSellerListing", responses=read_headers | detail_errors | signing_errors)
def get_seller_listing(id: UUID, db: Db, storage: Storage, member: Member) -> ManagedListing:
    with db.connect() as connection:
        row = service.one_listing(connection, id, listings.c.seller_id == member.id)
    return service.prepare_listings([row], storage, ManagedListing)()[0]


@seller.post("", status_code=201, operation_id="createSellerListing", responses=created_headers | detail_errors)
def create_seller_listing(body: ListingCreate, db: Db, storage: Storage, member: Member) -> ManagedListing:
    with db.begin() as connection:
        row = service.create_listing(connection, uuid4(), member.id, body)
    return service.prepare_listings([row], storage, ManagedListing)()[0]


@seller.patch("/{id}", operation_id="updateSellerListing", responses=read_headers | mutation_errors | signing_errors)
def update_seller_listing(id: UUID, body: ListingPatch, db: Db, storage: Storage, member: Member) -> ManagedListing:
    if len(body) == 1:
        raise invalid_field("body", "", "Provide at least one editable field.")
    with db.begin() as connection:
        row = service.edit_listing(connection, id, member.id, body)
        render = service.prepare_listings([row], storage, ManagedListing, connection=connection)
    return render()[0]


@seller.post("/{id}/publish", operation_id="publishSellerListing", responses=read_headers | mutation_errors | signing_errors)
def publish_seller_listing(id: UUID, body: ExpectedVersion, db: Db, storage: Storage, member: Member) -> ManagedListing:
    with db.begin() as connection:
        row = service.set_listing_state(connection, id, member.id, body.expected_version, "active")
        render = service.prepare_listings([row], storage, ManagedListing, connection=connection)
    return render()[0]


@seller.post("/{id}/pause", operation_id="pauseSellerListing", responses=read_headers | mutation_errors | signing_errors)
def pause_seller_listing(id: UUID, body: ExpectedVersion, db: Db, storage: Storage, member: Member) -> ManagedListing:
    with db.begin() as connection:
        row = service.set_listing_state(connection, id, member.id, body.expected_version, "paused")
        render = service.prepare_listings([row], storage, ManagedListing, connection=connection)
    return render()[0]


class MultipartBodyTooLarge(MultiPartException):
    pass


async def image_body(request: Request) -> bytes:
    if request.headers.get("Content-Type", "").partition(";")[0].strip().lower() != "multipart/form-data":
        raise unsupported()
    # Budget separately for the file and its multipart framing, including chunked requests.
    max_body_bytes = MAX_PHOTO_BYTES + 16 * 1024

    async def bounded_stream():
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > max_body_bytes:
                raise MultipartBodyTooLarge("Multipart request exceeded its size limit.")
            yield chunk

    try:
        async with aclosing(bounded_stream()) as stream:
            form = await MultiPartParser(request.headers, stream, max_files=1, max_fields=0).parse()
    except MultipartBodyTooLarge:
        raise too_large() from None
    except MultiPartException:
        raise invalid_field("body", "file", "Submit exactly one multipart file.") from None
    try:
        file = form.get("file")
        if not isinstance(file, UploadFile):
            raise invalid_field("body", "file", "Submit exactly one multipart file.")
        if file.size is not None and file.size > MAX_PHOTO_BYTES:
            raise too_large()
        raw = await file.read(MAX_PHOTO_BYTES + 1)
        if len(raw) > MAX_PHOTO_BYTES:
            raise too_large()
        return raw
    finally:
        await form.close()


@seller.put(
    "/{id}/images/{upload_id}", status_code=201, operation_id="uploadListingPhoto",
    description="A previously discarded or removed upload ID returns 409 UPLOAD_ID_REUSED.",
    responses={
        200: {"model": Photo, "headers": PRIVATE_HEADERS, "description": "Matching ready upload replay"},
        **created_headers,
        **mutation_errors,
        **signing_errors,
        **response_contract(413, 415, private=True),
    },
    openapi_extra={"requestBody": {
        "required": True,
        "content": {"multipart/form-data": {"schema": {
            "type": "object", "properties": {"file": {"type": "string", "format": "binary"}},
            "required": ["file"], "additionalProperties": False,
        }}},
    }},
)
async def put_photo(
    id: UUID, upload_id: UUID, request: Request, response: Response, db: Db, storage: Storage, member: Member,
) -> Photo:
    raw = await image_body(request)
    response.status_code, photo = await run_in_threadpool(
        upload_photo, db, storage, member.id, id, upload_id, raw, request.app.state.photo_limits,
    )
    return photo


@seller.delete(
    "/{id}/images/{upload_id}", status_code=204, operation_id="removeListingPhoto", response_class=Response,
    responses={204: {
        "headers": PRIVATE_HEADERS,
        "description": "Upload ID discarded permanently for this listing, including an acknowledged unseen ID.",
    }} | mutation_errors,
    description=(
        "Discard a photo upload on an owned draft or paused listing, even before a matching PUT claims it. "
        "Repeating an acknowledged discard returns 204."
    ),
)
def delete_photo(id: UUID, upload_id: UUID, db: Db, member: Member) -> Response:
    with db.begin() as connection:
        remove_photo(connection, member.id, id, upload_id)
    return Response(status_code=204)


@admin.get("/{id}", operation_id="getAdminListing", responses=read_headers | detail_errors | signing_errors)
def get_admin_listing(id: UUID, db: Db, storage: Storage, member: Member) -> ManagedListing:
    service.require_moderator(member)
    with db.connect() as connection:
        row = service.one_listing(connection, id)
    return service.prepare_listings([row], storage, ManagedListing)()[0]


@admin.post("/{id}/hide", operation_id="hideAdminListing", responses=read_headers | mutation_errors | signing_errors)
def hide_admin_listing(id: UUID, body: HideListing, db: Db, storage: Storage, member: Member) -> ManagedListing:
    service.require_moderator(member)
    with db.begin() as connection:
        row = service.hide_listing(connection, id, member, body.reason)
        render = service.prepare_listings([row], storage, ManagedListing, connection=connection)
    return render()[0]
