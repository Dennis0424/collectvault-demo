"""Validate a hosted demo target and keep its generated passwords private."""

import json
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from secrets import token_urlsafe
from uuid import UUID, uuid4

import jwt
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

from scripts.bootstrap_local_db import MIGRATOR, RUNTIME

REPO = Path(__file__).resolve().parents[2]
ROLES = (MIGRATOR, RUNTIME)
DEMO_ACCOUNTS = {
    "buyer": ("demo-buyer@example.com", "Demo Buyer"),
    "seller": ("demo-seller@example.com", "Demo Seller"),
    "moderator": ("demo-moderator@example.com", "Demo Moderator"),
}
POOLER = re.compile(r"aws-[0-9]+-[a-z0-9-]+\.pooler\.supabase\.com")


class Refused(Exception):
    """An error safe to show without logging connection details or provider responses."""


def database_url(value: str, ref: str, role: str, setting: str) -> URL:
    try:
        url = make_url(value)
    except (ArgumentError, ValueError):
        raise Refused(f"{setting} must contain a PostgreSQL connection URL.") from None
    direct = url.host == f"db.{ref}.supabase.co" and url.username == role
    pooled = POOLER.fullmatch(url.host or "") and url.username == f"{role}.{ref}"
    if (
        url.drivername not in ("postgresql", "postgres", "postgresql+psycopg")
        or not (direct or pooled) or url.port not in (None, 5432)
        or url.database != "postgres" or not url.password
    ):
        raise Refused(f"{setting} must match the named Supabase project and use port 5432.")
    if url.query.get("sslmode") != "verify-full" or set(url.query) - {"sslmode", "sslrootcert"}:
        raise Refused(f"{setting} requires sslmode=verify-full and no connection overrides.")
    return url.set(drivername="postgresql", port=5432)


@dataclass(frozen=True)
class Target:
    ref: str
    origin: str
    admin_url: URL = field(repr=False)
    service_key: str = field(repr=False)
    private_file: Path

    @classmethod
    def from_env(cls, ref: str) -> "Target":
        if not re.fullmatch(r"[a-z0-9]{20}", ref):
            raise Refused("Name the 20-character Supabase project ref.")
        origin = f"https://{ref}.supabase.co"
        if os.environ.get("COLLECTVAULT_SUPABASE_URL", "").removesuffix("/") != origin:
            raise Refused("COLLECTVAULT_SUPABASE_URL must be the HTTPS origin of the named project.")
        if os.environ.get("COLLECTVAULT_SUPABASE_ISSUER", f"{origin}/auth/v1") != f"{origin}/auth/v1":
            raise Refused("COLLECTVAULT_SUPABASE_ISSUER must match the named project.")
        for name in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PGOPTIONS", "PGSSLSNI", "PGSSLNEGOTIATION"):
            if os.environ.get(name):
                raise Refused(f"Unset the libpq override {name}.")
        admin = database_url(os.environ["COLLECTVAULT_DB_ADMIN_URL"], ref, "postgres", "COLLECTVAULT_DB_ADMIN_URL")
        for setting, role in (
            ("COLLECTVAULT_DATABASE_URL", RUNTIME), ("COLLECTVAULT_MIGRATION_DATABASE_URL", MIGRATOR),
        ):
            if value := os.environ.get(setting):
                database_url(value, ref, role, setting)
        cert = Path(os.environ["COLLECTVAULT_DB_SSL_ROOT_CERT"])
        if not cert.is_absolute() or not cert.is_file():
            raise Refused("COLLECTVAULT_DB_SSL_ROOT_CERT must name the downloaded CA certificate by absolute path.")
        admin = admin.update_query_dict({"sslrootcert": str(cert.resolve()), "gssencmode": "disable"})

        key = os.environ["COLLECTVAULT_SUPABASE_SERVICE_ROLE_KEY"]
        try:
            claims = jwt.decode(key, options={"verify_signature": False})
        except jwt.InvalidTokenError:
            raise Refused("Supply the named project's legacy service-role JWT.") from None
        if claims.get("role") != "service_role" or claims.get("ref") != ref:
            raise Refused("The legacy service-role JWT must match the named project.")

        path = Path(os.environ["COLLECTVAULT_HOSTED_SETUP_FILE"])
        if not path.is_absolute() or path.resolve().is_relative_to(REPO) or path.is_symlink():
            raise Refused("The setup file must be an absolute, non-symlink path outside the repository.")
        parent = path.parent.stat()
        if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid() or parent.st_mode & 0o077:
            raise Refused("Use a private setup directory owned by this user (mode 700).")
        return cls(ref, origin, admin, key, path)

    def role_url(self, role: str, credentials: dict) -> URL:
        # Supavisor routes by the project suffix in its connection username.
        username = role + ("." + self.ref if self.admin_url.username.endswith(f".{self.ref}") else "")
        return self.admin_url.set(username=username, password=credentials["role_passwords"][role])


def load_credentials(path: Path, ref: str) -> dict | None:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(descriptor) as handle:
        info = os.fstat(handle.fileno())
        if (
            not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 16384
        ):
            raise Refused("The setup credentials file must be a private regular file (mode 600).")
        try:
            data = json.load(handle)
            setup_id = UUID(data["setup_id"])
            if data["project_ref"] != ref or setup_id.version != 4:
                raise ValueError
            passwords = []
            for section, names in (("role_passwords", ROLES), ("account_passwords", DEMO_ACCOUNTS)):
                if set(data[section]) != set(names):
                    raise ValueError
                passwords.extend(data[section].values())
            if any(not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", value)
                   for value in passwords) or len(set(passwords)) != len(passwords):
                raise ValueError
            return data
        except (ValueError, AttributeError, KeyError, TypeError):
            raise Refused("The setup credentials file is invalid or belongs to a different project.") from None


def create_credentials(path: Path, ref: str) -> dict:
    data = {
        "project_ref": ref, "setup_id": str(uuid4()),
        "role_passwords": {role: token_urlsafe(32) for role in ROLES},
        "account_passwords": {role: token_urlsafe(32) for role in DEMO_ACCOUNTS},
    }
    # Save the passwords before any remote writes so a partial setup can resume with the same identity.
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "w") as handle:
        os.fchmod(handle.fileno(), 0o600)
        json.dump(data, handle, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    return data
