import hashlib
from datetime import timedelta
from io import BytesIO
from threading import BoundedSemaphore
from uuid import UUID, uuid4

import sqlalchemy as sa
from PIL import Image, ImageOps, UnidentifiedImageError

from app.config import PhotoLimits
from app.errors import ApiError, invalid_field, rate_limited
from app.integrations.supabase_storage import MAX_PHOTO_BYTES, SupabaseStorage
from app.modules.marketplace.listings import change_listing, edit_statuses, invalid_state, lock_listing, refuse_hold
from app.modules.marketplace.models import Photo
from app.modules.marketplace.tables import listing_images, listing_upload_discards, listings

MAX_PIXELS = 16_000_000
UPLOAD_LEASE = timedelta(seconds=60)
ABANDONED_AFTER = timedelta(minutes=15)
UPLOAD_WINDOW = timedelta(hours=1)
FORMATS = ("JPEG", "PNG", "WEBP")
decode_slots = BoundedSemaphore(2)
no_lease = {"lease_token": None, "lease_until": None}


def too_large() -> ApiError:
    return ApiError(413, "PAYLOAD_TOO_LARGE", "Choose an image within 5 MiB and 16 megapixels.")


def unsupported() -> ApiError:
    return ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Choose a JPEG, PNG or WebP image.")


def in_progress() -> ApiError:
    return ApiError(409, "UPLOAD_IN_PROGRESS", "Retry the same upload shortly.")


def retired() -> ApiError:
    return ApiError(409, "UPLOAD_ID_REUSED", "Use a new upload ID for another image.")


def normalize(raw: bytes) -> bytes:
    if len(raw) > MAX_PHOTO_BYTES:
        raise too_large()
    try:
        with decode_slots:
            with Image.open(BytesIO(raw), formats=FORMATS) as source:
                if source.width * source.height > MAX_PIXELS:
                    raise too_large()
                source.verify()
            with Image.open(BytesIO(raw), formats=FORMATS) as source:
                source.load()
                ImageOps.exif_transpose(source, in_place=True)
                source.thumbnail((2400, 2400))
                output = BytesIO()
                # Pillow's JPEG encoder can carry source comments through convert().
                with Image.new("RGB", source.size, "white") as photo:
                    if source.has_transparency_data:
                        foreground = source.convert("RGBA")
                        photo.paste(foreground, mask=foreground.getchannel("A"))
                    else:
                        photo.paste(source.convert("RGB"))
                    photo.save(output, format="JPEG", quality=85)
    except Image.DecompressionBombError:
        raise too_large() from None
    except UnidentifiedImageError:
        raise unsupported() from None
    except (OSError, SyntaxError, ValueError, OverflowError):
        raise invalid_field("body", "file", "Choose an image that decodes successfully.") from None
    if output.tell() > MAX_PHOTO_BYTES:
        raise too_large()
    return output.getvalue()


def image_key(listing_id: UUID, upload_id: UUID):
    return (
        listing_images.c.listing_id == listing_id,
        listing_images.c.client_upload_id == upload_id,
    )


def was_discarded(connection, id: UUID, upload_id: UUID) -> bool:
    return connection.scalar(sa.select(sa.exists().where(
        listing_upload_discards.c.listing_id == id,
        listing_upload_discards.c.client_upload_id == upload_id,
    )))


def media_editable(connection, listing):
    if listing["status"] not in edit_statuses:
        raise invalid_state("Photos can only change on draft or paused listings.")
    refuse_hold(connection, listing["id"])


def photo_from_image(image, url: str) -> Photo:
    return Photo(upload_id=image["client_upload_id"], position=image["position"], url=url)


def check_seller_quota(connection, seller_id: UUID, limits: PhotoLimits):
    # Lock one listing first, then serialize new claims for the seller across listings and API processes.
    connection.execute(sa.select(sa.func.pg_advisory_xact_lock(
        sa.func.hashtextextended(f"collectvault:photo-quota:{seller_id}", 0),
    )))
    seller_images = listing_images.join(listings, listings.c.id == listing_images.c.listing_id)
    retained = connection.scalar(
        sa.select(sa.literal(1)).select_from(seller_images)
        .where(listings.c.seller_id == seller_id, listing_images.c.status != "removed")
        .offset(limits.retained_per_seller - 1).limit(1)
    )
    if retained is not None:
        raise invalid_state("Remove a photo from your inventory before adding another.")

    now = sa.func.statement_timestamp()
    retry_after = connection.scalar(
        sa.select(listing_images.c.created_at + UPLOAD_WINDOW - now).select_from(seller_images)
        .where(listings.c.seller_id == seller_id, listing_images.c.created_at > now - UPLOAD_WINDOW)
        .order_by(listing_images.c.created_at.desc())
        .offset(limits.new_per_seller_hour - 1).limit(1)
    )
    if retry_after is not None:
        raise rate_limited("You've reached the hourly upload limit. Wait before retrying.", retry_after.total_seconds())


def claimable_image(connection, seller_id, id, upload_id, body_hash):
    listing = lock_listing(connection, id, seller_id)
    image = connection.execute(
        sa.select(listing_images, (listing_images.c.lease_until > sa.func.clock_timestamp()).label("leased"))
        .where(*image_key(id, upload_id))
    ).mappings().one_or_none()
    if image:
        if image["status"] == "removed" or image["upload_sha256"] != body_hash:
            raise retired()
        if image["status"] == "ready":
            return image
        if image["leased"]:
            raise in_progress()
    elif was_discarded(connection, id, upload_id):
        raise retired()
    media_editable(connection, listing)
    return image


def upload_photo(
    db, storage: SupabaseStorage, seller_id: UUID, id: UUID, upload_id: UUID, raw: bytes, limits: PhotoLimits,
):
    body_hash = hashlib.sha256(raw).hexdigest()
    where_image = image_key(id, upload_id)
    with db.begin() as connection:
        image = claimable_image(connection, seller_id, id, upload_id, body_hash)
    if image and image["status"] == "ready":
        key = image["object_key"]
        return 200, photo_from_image(image, storage.prepare_signing([key])()[key])

    storage.require_key()
    content = normalize(raw)
    normalized_hash = hashlib.sha256(content).hexdigest()
    lease = {
        "lease_token": uuid4(),
        "lease_until": sa.func.clock_timestamp() + UPLOAD_LEASE,
    }
    with db.begin() as connection:
        image = claimable_image(connection, seller_id, id, upload_id, body_hash)
        key = image["object_key"] if image else f"{id}/{upload_id}.jpg"
        if image is None:
            occupied = set(connection.scalars(sa.select(listing_images.c.position).where(
                listing_images.c.listing_id == id, listing_images.c.status != "removed",
            )))
            position = next((slot for slot in range(1, 5) if slot not in occupied), None)
            if position is None:
                raise invalid_state("Remove a photo before adding another.")
            check_seller_quota(connection, seller_id, limits)

        # Admission must succeed before creating or renewing a lease. Storage runs after commit.
        sign = storage.prepare_signing([key], connection=connection)
        if image is None:
            image = connection.execute(listing_images.insert().values(
                listing_id=id, client_upload_id=upload_id, object_key=key,
                position=position, upload_sha256=body_hash, object_sha256=normalized_hash,
                created_at=sa.func.statement_timestamp(),
                status="pending", **lease,
            ).returning(listing_images)).mappings().one()
        elif image["status"] == "pending":
            connection.execute(listing_images.update().where(*where_image).values(**lease))

    if image["status"] == "ready":
        return 200, photo_from_image(image, sign()[key])

    expected_hash = image["object_sha256"]
    created = normalized_hash == expected_hash and storage.create(key, content)
    if not created and storage.object_digest(key) != expected_hash:
        raise invalid_state("Remove this upload and try again with a new upload ID.")

    status = 201
    with db.begin() as connection:
        listing = lock_listing(connection, id, seller_id)
        image = connection.execute(
            sa.select(listing_images, (listing_images.c.lease_until > sa.func.clock_timestamp()).label("leased"))
            .where(*where_image)
        ).mappings().one()
        if image["status"] == "removed":
            raise retired()
        if image["status"] == "ready":
            status = 200
        else:
            media_editable(connection, listing)
            if image["lease_token"] != lease["lease_token"] or not image["leased"]:
                raise in_progress()
            connection.execute(listing_images.update().where(*where_image).values(status="ready", **no_lease))
            change_listing(connection, id)
    return status, photo_from_image(image, sign()[key])


def remove_photo(connection, seller_id: UUID, id: UUID, upload_id: UUID):
    listing = lock_listing(connection, id, seller_id)
    where_image = image_key(id, upload_id)
    status = connection.scalar(sa.select(listing_images.c.status).where(*where_image))
    if status == "removed" or (status is None and was_discarded(connection, id, upload_id)):
        return
    media_editable(connection, listing)
    if status is None:
        # No PUT has claimed this ID. Keep a marker without a slot or Storage object.
        connection.execute(listing_upload_discards.insert().values(listing_id=id, client_upload_id=upload_id))
        return
    connection.execute(listing_images.update().where(*where_image).values(status="removed", **no_lease))
    if status == "ready":
        change_listing(connection, id)


def abandoned():
    return sa.and_(
        listing_images.c.status == "pending",
        listing_images.c.created_at <= sa.func.clock_timestamp() - ABANDONED_AFTER,
        listing_images.c.lease_until <= sa.func.clock_timestamp(),
    )


def cleanup_media(db, storage: SupabaseStorage) -> dict[str, int]:
    storage.require_key()
    report = {"tombstoned": 0, "deletion_checked": 0, "failed": 0}
    key = sa.tuple_(listing_images.c.listing_id, listing_images.c.client_upload_id)
    cursor = None
    while True:
        candidates = sa.select(
            listing_images.c.listing_id, listing_images.c.client_upload_id,
            listing_images.c.status, listing_images.c.object_key,
        ).where(sa.or_(listing_images.c.status == "removed", abandoned())).order_by(
            listing_images.c.listing_id, listing_images.c.client_upload_id,
        ).limit(100)
        if cursor is not None:
            candidates = candidates.where(key > sa.tuple_(*cursor))
        with db.begin() as connection:
            rows = connection.execute(candidates).all()
            if not rows:
                return report
            keys = []
            for row in rows:
                if row.status == "pending":
                    lock_listing(connection, row.listing_id)
                    tombstoned = connection.execute(
                        listing_images.update().where(
                            *image_key(row.listing_id, row.client_upload_id), abandoned(),
                        ).values(status="removed", **no_lease)
                    ).rowcount
                    if not tombstoned:
                        continue
                    report["tombstoned"] += 1
                keys.append(row.object_key)
        try:
            storage.delete(keys)
        except ApiError:
            report["failed"] += len(keys)
        else:
            report["deletion_checked"] += len(keys)
        cursor = rows[-1].listing_id, rows[-1].client_upload_id
