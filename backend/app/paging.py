import base64
import binascii
import hmac
import json
from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.errors import ApiError


class PageInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit: Annotated[int, Field(ge=1, le=50)] = 20
    cursor: str | None = None


class Page[T](BaseModel):
    items: list[T]
    next_cursor: str | None


class CursorCodec:
    def __init__(self, key: bytes):
        self.key = key

    def encode(self, scope: list[str], key: str | datetime, row_id: UUID) -> str:
        sort_key = key.isoformat() if isinstance(key, datetime) else key
        payload = json.dumps([1, scope, sort_key, str(row_id)], ensure_ascii=False, separators=(",", ":")).encode()
        encoded = base64.urlsafe_b64encode(payload).rstrip(b"=")
        signature = hmac.digest(self.key, encoded, "sha256").hex()
        return f"{encoded.decode()}.{signature}"

    def decode(self, token: str, scope: list[str]) -> tuple[str, UUID]:
        try:
            if len(token) > 2048:
                raise ValueError
            encoded, signature = token.split(".", maxsplit=1)
            expected = hmac.digest(self.key, encoded.encode("ascii"), "sha256").hex()
            if not hmac.compare_digest(signature, expected):
                raise ValueError
            version, saved_scope, key, row_id = json.loads(
                base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
            )
            if version != 1 or saved_scope != scope or not isinstance(key, str):
                raise ValueError
            return key, UUID(row_id)
        except (ValueError, TypeError, binascii.Error):
            raise ApiError(400, "INVALID_CURSOR", "Restart pagination.") from None
