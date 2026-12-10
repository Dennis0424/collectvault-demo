import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit


@dataclass(frozen=True)
class PhotoLimits:
    retained_per_seller: int = 40
    new_per_seller_hour: int = 80
    signed_per_minute: int = 600

    def __post_init__(self):
        if min(self.retained_per_seller, self.new_per_seller_hour, self.signed_per_minute) < 1:
            raise ValueError("Photo limits must be positive.")


class LiveStripeKeyRefused(RuntimeError):
    """CollectVault runs Stripe in sandbox mode only."""


def _optional(name: str) -> str | None:
    return os.environ.get(name) or None


def _flag(name: str) -> bool:
    value = os.environ.get(name, "").strip().lower()
    if value in ("", "0", "false", "no", "off"):
        return False
    if value in ("1", "true", "yes", "on"):
        return True
    raise ValueError(f"{name} must be true or false.")


def validate_stripe_credentials(secret_key: str | None, webhook_secret: str | None) -> None:
    """Refuse live or unrecognized credentials before any process starts serving."""
    if secret_key is not None:
        if secret_key.startswith(("sk_live_", "rk_live_")):
            raise LiveStripeKeyRefused("A live Stripe key was supplied. Use a sandbox key.")
        if not secret_key.startswith(("sk_test_", "rk_test_")):
            raise ValueError("COLLECTVAULT_STRIPE_SECRET_KEY must be a Stripe sandbox secret or restricted key.")
    if webhook_secret is not None and not webhook_secret.startswith("whsec_"):
        raise ValueError("COLLECTVAULT_STRIPE_WEBHOOK_SECRET must be a Stripe webhook signing secret.")


def _require_https(name: str, value: str, *, path: str = "") -> None:
    try:
        url = urlsplit(value)
        if (
            url.scheme == "https" and url.hostname and not any(char.isspace() for char in value)
            and url.username is None and "*" not in url.hostname and url.path == path
            and not url.query and not url.fragment and value == url.geturl()
            and (url.port is None or url.port > 0)
        ):
            return
    except ValueError:
        pass
    raise ValueError(f"{name} must be an HTTPS URL ending in the configured origin or Auth issuer path.")


@dataclass(frozen=True)
class Settings:
    database_url: str = field(repr=False)
    supabase_url: str
    supabase_issuer: str
    supabase_public_key: str = field(repr=False)
    supabase_audience: str = "authenticated"
    web_origin: str = "http://127.0.0.1:3000"

    supabase_service_role_key: str | None = field(default=None, repr=False)

    photo_limits: PhotoLimits = field(default_factory=PhotoLimits)

    # Checkout initiation needs both sandbox credentials and an unpaused flag.
    stripe_secret_key: str | None = field(default=None, repr=False)
    stripe_webhook_secret: str | None = field(default=None, repr=False)
    checkout_paused: bool = False
    hosted_sandbox: bool = False
    browse_edge_secret: str | None = field(default=None, repr=False)

    @property
    def checkout_configured(self) -> bool:
        return self.stripe_secret_key is not None and self.stripe_webhook_secret is not None

    def validate_hosted(self, cursor_secret: str | None) -> None:
        if not self.hosted_sandbox:
            return
        _require_https("COLLECTVAULT_WEB_ORIGIN", self.web_origin)
        _require_https("COLLECTVAULT_SUPABASE_URL", self.supabase_url)
        _require_https("COLLECTVAULT_SUPABASE_ISSUER", self.supabase_issuer, path="/auth/v1")
        if not cursor_secret or len(cursor_secret.encode()) < 32:
            raise ValueError("Set COLLECTVAULT_CURSOR_SECRET to a shared secret of at least 32 bytes.")
        if self.browse_edge_secret is not None and not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", self.browse_edge_secret):
            raise ValueError("COLLECTVAULT_BROWSE_EDGE_SECRET needs a 32–128 character URL-safe secret.")

    @classmethod
    def from_env(cls) -> "Settings":
        supabase_url = os.environ["COLLECTVAULT_SUPABASE_URL"].rstrip("/")
        return cls(
            database_url=os.environ["COLLECTVAULT_DATABASE_URL"],
            supabase_url=supabase_url,
            supabase_issuer=os.environ.get("COLLECTVAULT_SUPABASE_ISSUER", f"{supabase_url}/auth/v1"),
            supabase_public_key=os.environ["COLLECTVAULT_SUPABASE_PUBLIC_KEY"],
            supabase_audience=os.environ.get("COLLECTVAULT_SUPABASE_AUDIENCE", "authenticated"),
            supabase_service_role_key=os.environ.get("COLLECTVAULT_SUPABASE_SERVICE_ROLE_KEY"),
            web_origin=os.environ.get("COLLECTVAULT_WEB_ORIGIN", "http://127.0.0.1:3000"),
            stripe_secret_key=_optional("COLLECTVAULT_STRIPE_SECRET_KEY"),
            stripe_webhook_secret=_optional("COLLECTVAULT_STRIPE_WEBHOOK_SECRET"),
            checkout_paused=_flag("COLLECTVAULT_CHECKOUT_PAUSED"),
            hosted_sandbox=_flag("COLLECTVAULT_HOSTED_SANDBOX"),
            browse_edge_secret=_optional("COLLECTVAULT_BROWSE_EDGE_SECRET"),
        )


@dataclass(frozen=True)
class WorkerSettings:
    """The checkout worker and operator commands need only the database and the sandbox key."""

    database_url: str = field(repr=False)
    stripe_secret_key: str = field(repr=False)

    @classmethod
    def from_env(cls) -> "WorkerSettings":
        key = _optional("COLLECTVAULT_STRIPE_SECRET_KEY")
        if key is None:
            raise ValueError("Set COLLECTVAULT_STRIPE_SECRET_KEY to a Stripe sandbox key.")
        validate_stripe_credentials(key, None)
        return cls(database_url=os.environ["COLLECTVAULT_DATABASE_URL"], stripe_secret_key=key)
