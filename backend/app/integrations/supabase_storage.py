import hashlib
from collections import deque
from collections.abc import Callable
from functools import partial
from threading import Lock
from time import monotonic
from urllib.parse import quote, urlsplit

import httpx
from sqlalchemy.engine import Connection, Engine

from app.config import Settings
from app.errors import ApiError, rate_limited, unavailable
from app.rate_limits import admit

BUCKET = "collectvault-listing-photos"
SIGN_TTL = 300
MAX_PHOTO_BYTES = 5 * 1024 * 1024
SIGN_WINDOW = 60


class SigningWindow:
    # The one-process local demo keeps its in-memory signing budget.
    def __init__(self, maximum: int, clock: Callable[[], float]):
        self.maximum = maximum
        self.clock = clock
        self.remaining = maximum
        self.admitted: deque[tuple[float, int]] = deque()
        self.lock = Lock()

    def admit(self, count: int):
        with self.lock:
            now = self.clock()
            while self.admitted and self.admitted[0][0] <= now:
                _, expired = self.admitted.popleft()
                self.remaining += expired
            if count > self.remaining:
                required = count - self.remaining
                for expires_at, admitted in self.admitted:
                    required -= admitted
                    if required <= 0:
                        raise rate_limited("Photo links are busy. Wait before retrying.", expires_at - now)
                raise rate_limited("Request fewer photos in one page before retrying.", SIGN_WINDOW)
            self.admitted.append((now + SIGN_WINDOW, count))
            self.remaining -= count


class SupabaseStorage:
    def __init__(
        self, settings: Settings, http: httpx.Client, *, clock: Callable[[], float] = monotonic,
        signing_database: Engine | None = None,
    ):
        self.http = http
        self.signing_database = signing_database
        self.sign_limit = settings.photo_limits.signed_per_minute
        self.signing = {
            public: SigningWindow(settings.photo_limits.signed_per_minute, clock)
            for public in (False, True)
        }
        self.base_url = f"{settings.supabase_url}/storage/v1"
        key = settings.supabase_service_role_key
        self.headers = {"apikey": key, "Authorization": f"Bearer {key}"} if key else None

    def require_key(self):
        if self.headers is None:
            raise unavailable()

    def request(self, method: str, path: str, **kwargs) -> httpx.Response:
        self.require_key()
        try:
            headers = self.headers | kwargs.pop("headers", {})
            return self.http.request(method, f"{self.base_url}{path}", headers=headers, **kwargs)
        except httpx.HTTPError:
            raise unavailable() from None

    def create(self, key: str, content: bytes) -> bool:
        response = self.request(
            "POST", f"/object/{BUCKET}/{quote(key)}", content=content,
            headers={"Content-Type": "image/jpeg", "x-upsert": "false", "Cache-Control": "no-store"},
        )
        if response.is_success:
            return True
        if response.status_code == 409:
            return False
        # Some Storage versions report the no-overwrite conflict in a 400 envelope.
        if response.status_code == 400 and self.error_code(response) in {"Duplicate", "KeyAlreadyExists", "ResourceAlreadyExists"}:
            return False
        raise unavailable()

    @staticmethod
    def error_code(response: httpx.Response) -> str | None:
        try:
            body = response.json()
            if isinstance(body, dict):
                return body.get("code") or body.get("error")
        except ValueError:
            pass
        return None

    def object_digest(self, key: str) -> str | None:
        self.require_key()
        digest = hashlib.sha256()
        size = 0
        try:
            with self.http.stream(
                "GET", f"{self.base_url}/object/authenticated/{BUCKET}/{quote(key)}", headers=self.headers,
            ) as response:
                if response.status_code == 404:
                    return None
                if response.status_code == 400:
                    response.read()
                    if self.error_code(response) == "NoSuchKey":
                        return None
                if not response.is_success:
                    raise unavailable()
                for chunk in response.iter_bytes(chunk_size=64 * 1024):
                    size += len(chunk)
                    if size > MAX_PHOTO_BYTES:
                        raise unavailable()
                    digest.update(chunk)
        except httpx.HTTPError:
            raise unavailable() from None
        return digest.hexdigest()

    def prepare_signing(
        self, keys: list[str], *, public: bool = False, connection: Connection | None = None,
    ) -> Callable[[], dict[str, str]]:
        """Admit a batch now and let callers sign after their database transaction commits."""
        if not keys:
            return dict
        if self.signing_database is None:
            self.signing[public].admit(len(keys))
        else:
            try:
                if connection is not None:
                    self._admit_signing(connection, public, len(keys))
                else:
                    with self.signing_database.begin() as signing_connection:
                        self._admit_signing(signing_connection, public, len(keys))
            except ApiError as error:
                if public and error.code == "RATE_LIMITED":
                    return dict  # Keep hosted listings readable when their optional photos cannot be signed.
                raise
        return partial(self._sign, tuple(keys))

    def _admit_signing(self, connection: Connection, public: bool, count: int) -> None:
        scope = "photo_public" if public else "photo_private"
        admit(connection, scope, self.sign_limit, "Photo links are busy. Wait before retrying.", count=count)

    def _sign(self, keys: tuple[str, ...]) -> dict[str, str]:
        response = self.request("POST", f"/object/sign/{BUCKET}", json={"paths": keys, "expiresIn": SIGN_TTL})
        if not response.is_success:
            raise unavailable()
        urls = {}
        try:
            for item in response.json():
                key = item["path"]
                relative = item["signedURL"]
                target = urlsplit(relative)
                if (
                    key not in keys or key in urls or item.get("error") or
                    target.scheme or target.netloc or target.fragment or
                    target.path != f"/object/sign/{BUCKET}/{quote(key)}" or not target.query.startswith("token=")
                ):
                    raise ValueError
                urls[key] = f"{self.base_url}{relative}"
        except (AttributeError, KeyError, TypeError, ValueError):
            raise unavailable() from None
        if urls.keys() != set(keys):
            raise unavailable()
        return urls

    def delete(self, keys: list[str]):
        if keys:
            response = self.request("DELETE", f"/object/{BUCKET}", json={"prefixes": keys})
            if not response.is_success:
                raise unavailable()
