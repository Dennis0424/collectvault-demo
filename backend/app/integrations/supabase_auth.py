from datetime import datetime
from threading import Lock
from time import monotonic
from uuid import UUID

import httpx
import jwt

from app.config import Settings
from app.errors import ApiError, unauthenticated, unavailable


ALGORITHMS = {"ES256": "EC", "RS256": "RSA"}
CACHE_SECONDS = 300
REFRESH_INTERVAL_SECONDS = 5


class SupabaseAuth:
    def __init__(self, settings: Settings, http: httpx.Client):
        self.settings = settings
        self.http = http
        self._keys: dict[tuple[str, str], jwt.PyJWK] = {}
        self._valid_until = 0.0
        self._next_refresh = 0.0
        self._refresh_failed = False
        self._lock = Lock()

    def verify(self, token: str) -> UUID:
        try:
            header = jwt.get_unverified_header(token)
            kid = header.get("kid")
            algorithm = header.get("alg")
            if not isinstance(kid, str) or not kid or not isinstance(algorithm, str):
                raise unauthenticated()
            if algorithm not in ALGORITHMS:
                raise unauthenticated()
            key = self._signing_key(kid, algorithm)
            claims = jwt.decode(
                token,
                key.key,
                algorithms=[algorithm],
                issuer=self.settings.supabase_issuer,
                audience=self.settings.supabase_audience,
                options={"require": ["exp", "sub", "iss", "aud"]},
            )
            return UUID(claims["sub"])
        except (jwt.InvalidTokenError, ValueError, TypeError, OverflowError):
            raise unauthenticated() from None

    def confirm_email(self, token: str, subject: UUID) -> None:
        try:
            response = self.http.get(
                f"{self.settings.supabase_url}/auth/v1/user",
                headers={
                    "apikey": self.settings.supabase_public_key,
                    "Authorization": f"Bearer {token}",
                },
            )
            if response.status_code in {401, 403, 404}:
                raise unauthenticated()
            response.raise_for_status()
            user = response.json()
            if not isinstance(user, dict) or not isinstance(user.get("id"), str):
                raise unavailable()
            if UUID(user["id"]) != subject:
                raise unauthenticated()
            confirmed_at = user.get("email_confirmed_at")
            if confirmed_at is None:
                raise ApiError(403, "EMAIL_UNVERIFIED", "Verify your email before continuing.")
            if not isinstance(confirmed_at, str) or datetime.fromisoformat(confirmed_at).tzinfo is None:
                raise unavailable()
        except (httpx.HTTPError, ValueError):
            raise unavailable() from None

    def _signing_key(self, kid: str, algorithm: str) -> jwt.PyJWK:
        with self._lock:
            now = monotonic()
            key = self._keys.get((kid, algorithm))
            if key is not None and now < self._valid_until:
                return key
            if now >= self._next_refresh:
                try:
                    self._keys = self._fetch_keys()
                except ApiError:
                    self._refresh_failed = True
                    raise
                else:
                    self._valid_until = monotonic() + CACHE_SECONDS
                    self._refresh_failed = False
                finally:
                    self._next_refresh = monotonic() + REFRESH_INTERVAL_SECONDS
            if self._refresh_failed or monotonic() >= self._valid_until:
                raise unavailable()
            key = self._keys.get((kid, algorithm))
            if key is None:
                raise unauthenticated()
            return key

    def _fetch_keys(self) -> dict[tuple[str, str], jwt.PyJWK]:
        try:
            response = self.http.get(f"{self.settings.supabase_url}/auth/v1/.well-known/jwks.json")
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict) or not isinstance(payload.get("keys"), list):
                raise unavailable()
            keys = {}
            for data in payload["keys"]:
                if not isinstance(data, dict):
                    raise unavailable()
                kid, algorithm = data.get("kid"), data.get("alg")
                if not isinstance(kid, str) or not kid or not isinstance(algorithm, str):
                    continue
                if algorithm not in ALGORITHMS or data.get("kty") != ALGORITHMS[algorithm]:
                    continue
                if data.get("use", "sig") != "sig":
                    continue
                if (kid, algorithm) in keys:
                    raise unavailable()
                keys[kid, algorithm] = jwt.PyJWK.from_dict(data, algorithm=algorithm)
            if not keys:
                raise unavailable()
            return keys
        except (httpx.HTTPError, jwt.PyJWTError, ValueError, TypeError, KeyError):
            raise unavailable() from None
