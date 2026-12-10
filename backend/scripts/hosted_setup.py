"""Provision a dedicated hosted CollectVault sandbox. Run from backend/."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
from contextlib import ExitStack
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from uuid import UUID, uuid5

import httpx
import psycopg
from PIL import Image, ImageDraw
from psycopg import sql
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.config import Settings
from app.db import postgres_engine
from app.errors import ApiError
from app.integrations.supabase_storage import BUCKET, SupabaseStorage
from app.modules.accounts.service import users
from app.modules.marketplace.tables import listing_images, listings
from scripts.bootstrap_local_db import MIGRATOR, RUNTIME, provision_role
from scripts.hosted_setup_target import DEMO_ACCOUNTS, ROLES, Refused, Target, create_credentials, load_credentials
from scripts.import_catalog import DEFAULT_FIXTURE, CatalogueFixture, import_fixture

BACKEND = Path(__file__).resolve().parents[1]
HEAD = "0007_rate_windows"
CATALOGUE_TABLES = ("card_sets", "catalog_items", "item_variants", "price_points")
EMPTY_TABLES = (
    "vault_items", "audit_events", "listing_upload_discards", "orders", "reservations",
    "payment_attempts", "idempotency_keys", "stripe_events", "checkout_jobs",
)
APP_TABLES = {*CATALOGUE_TABLES, *EMPTY_TABLES, "alembic_version", "users", "listings", "listing_images", "rate_windows"}
MANAGED_SCHEMAS = (
    "information_schema", "collectvault", "auth", "storage", "extensions", "graphql", "graphql_public",
    "realtime", "_realtime", "supabase_migrations", "supabase_functions", "vault", "net", "cron",
    "pgbouncer", "pgsodium", "pgsodium_masks", "_analytics", "_supavisor",
)
CONDITIONS = ("NM", "LP", "NM", "MP", "NM", "LP")
PRICES = (2800, 3400, 2200, 4500, 2600, 5200)
DESCRIPTION = "Synthetic demo listing with a placeholder photo."


def admin_connection(target):
    return psycopg.connect(target.admin_url.render_as_string(hide_password=False), connect_timeout=5, autocommit=True)


def request(client, target, method, path, **kwargs):
    response = client.request(method, target.origin + path, headers={
        "apikey": target.service_key, "Authorization": f"Bearer {target.service_key}",
    }, **kwargs)
    if not response.is_success:
        raise Refused(f"Supabase rejected {method} {path} (HTTP {response.status_code}).")
    return response.json()


def member_ids(connection, credentials):
    by_email = {entry[0]: role for role, entry in DEMO_ACCOUNTS.items()}
    found = {}
    for id, email, marker, confirmed, active in connection.execute("""
        SELECT id, email, raw_app_meta_data->>'collectvault_setup', email_confirmed_at IS NOT NULL,
               deleted_at IS NULL AND (banned_until IS NULL OR banned_until <= now())
        FROM auth.users LIMIT 4
    """):
        role = by_email.get(email)
        if not credentials or not role or role in found or marker != credentials["setup_id"] or not confirmed or not active:
            raise Refused("The target contains Auth users outside this setup.")
        found[role] = id
    return found


def inspect_target(connection, credentials):
    # Default Supabase system schemas contain provider metadata. Check data-bearing user schemas separately.
    for schema, table, kind in connection.execute("""
        SELECT n.nspname, c.relname, c.relkind
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind IN ('r', 'p', 'm', 'f') AND left(n.nspname, 3) <> 'pg_'
          AND NOT n.nspname = ANY(%s)
          AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                          AND d.objid = c.oid AND d.deptype = 'e')
    """, (list(MANAGED_SCHEMAS),)):
        if kind == "f" or connection.execute(sql.SQL("SELECT 1 FROM {} LIMIT 1").format(
            sql.Identifier(schema, table),
        )).fetchone():
            raise Refused("The target contains data or a foreign table outside the demo schema.")

    members = member_ids(connection, credentials)
    bucket = False
    for id, name, public, mime in connection.execute("SELECT id,name,public,allowed_mime_types FROM storage.buckets LIMIT 2"):
        if (id, name, public, mime) != (BUCKET, BUCKET, False, ["image/jpeg"]):
            raise Refused("The target has an unrelated or incorrectly configured Storage bucket.")
        bucket = True
    objects = set(connection.execute("SELECT bucket_id,name FROM storage.objects LIMIT 7").fetchall())

    role_rows = connection.execute("""
        SELECT rolname, rolcanlogin AND NOT (rolinherit OR rolsuper OR rolcreatedb OR rolcreaterole OR
                                             rolreplication OR rolbypassrls)
            AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member = pg_roles.oid)
        FROM pg_roles WHERE rolname = ANY(%s)
    """, (list(ROLES),)).fetchall()
    roles = {role for role, _ in role_rows}
    owner = connection.execute("""
        SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'collectvault'
    """).fetchone()
    if (roles and not credentials) or any(not safe for _, safe in role_rows):
        raise Refused("Existing database roles cannot be matched to this setup.")
    if owner and (owner[0] != MIGRATOR or roles != set(ROLES)):
        raise Refused("The existing collectvault schema has unexpected ownership.")
    return members, bucket, objects, roles, owner is not None


def confirm_endpoints(client, target, members, bucket):
    auth = request(client, target, "GET", "/auth/v1/admin/users", params={"page": 1, "per_page": 4})
    if {UUID(row["id"]) for row in auth["users"]} != set(members.values()):
        raise Refused("Auth and PostgreSQL disagree about the demo accounts.")
    buckets = request(client, target, "GET", "/storage/v1/bucket")
    if {row["id"] for row in buckets} != ({BUCKET} if bucket else set()):
        raise Refused("Storage and PostgreSQL disagree about the demo bucket.")


@dataclass
class ListingSeed:
    listing_id: UUID
    variant_id: UUID
    upload_id: UUID
    key: str
    image: bytes
    digest: str
    condition: str
    price: int


def seed_plan(variants, credentials):
    if not credentials:
        return []
    namespace = UUID(credentials["setup_id"])
    plan = []
    for index, variant in enumerate(variants):
        listing_id = uuid5(namespace, f"listing:{variant}")
        upload_id = uuid5(namespace, f"photo:{variant}")
        with Image.new("RGB", (360, 504), (32 + index * 21, 72, 127 + index * 11)) as tile, BytesIO() as output:
            draw = ImageDraw.Draw(tile)
            draw.rounded_rectangle((18, 18, 341, 485), radius=22, outline="#faf4e4", width=6)
            draw.ellipse((84, 84, 276, 276), fill="#faf4e4")
            draw.rectangle((56, 324, 304, 406), outline="#faf4e4", width=4)
            tile.save(output, "JPEG", quality=85)
            image = output.getvalue()
        plan.append(ListingSeed(
            listing_id, variant, upload_id, f"{listing_id}/{upload_id}.jpg", image, hashlib.sha256(image).hexdigest(),
            CONDITIONS[index], PRICES[index],
        ))
    return plan


def inspect_app(engine, fixture, members, credentials):
    engine = engine.execution_options(postgresql_readonly=True)
    with engine.connect() as connection:
        tables = set(connection.execute(text("""
            SELECT relname FROM pg_class
            WHERE relnamespace = 'collectvault'::regnamespace AND relkind IN ('r', 'p', 'm', 'f')
        """)).scalars())
        if not tables:
            return None, [], {}
        if tables != APP_TABLES or connection.execute(text(
            "SELECT version_num FROM collectvault.alembic_version"
        )).scalars().all() != [HEAD]:
            raise Refused("The existing app schema is outside this setup or is at an unsupported revision.")
        counts = import_fixture(engine, fixture, dry_run=True)["tables"]
        for table in CATALOGUE_TABLES:
            if connection.scalar(text(f"SELECT count(*) FROM collectvault.{table}")) != counts[table]["unchanged"]:
                raise Refused("The target contains non-demo catalogue rows.")
        for table in EMPTY_TABLES:
            if connection.execute(text(f"SELECT 1 FROM collectvault.{table} LIMIT 1")).first():
                raise Refused(f"The target contains non-seed rows in {table}.")
        variants = connection.execute(text("SELECT id FROM collectvault.item_variants ORDER BY id")).scalars().all()
        seeds = seed_plan(variants, credentials)
        expected = listing_rows(seeds, members.get("seller"))
        actual_members = set(connection.execute(text(
            "SELECT id,display_name,is_moderator,status FROM collectvault.users LIMIT 4"
        )).tuples())
        if actual_members - {(id, DEMO_ACCOUNTS[role][1], role == "moderator", "active") for role, id in members.items()}:
            raise Refused("The target contains non-seed application accounts.")
        current = set(connection.execute(text("""
            SELECT id,seller_id,variant_id,condition,price_minor,currency,description,status,version
            FROM collectvault.listings LIMIT 7
        """)).tuples())
        photos = set(connection.execute(text("""
            SELECT listing_id,client_upload_id,object_key,upload_sha256,object_sha256,status,position,lease_token,lease_until
            FROM collectvault.listing_images LIMIT 7
        """)).tuples())
        if current - {tuple(row.values()) for row in expected} or photos - {
            (seed.listing_id, seed.upload_id, seed.key, seed.digest, seed.digest, "ready", 1, None, None) for seed in seeds
        }:
            raise Refused("The target contains non-seed listings or image rows.")
        admitted = set(connection.execute(text("SELECT scope, actor FROM collectvault.rate_windows LIMIT 3")).tuples())
        allowed = {("photo_public", UUID(int=0)), ("photo_private", UUID(int=0))}
        if admitted - allowed:
            raise Refused("The target contains non-seed checkout rate rows.")
        return HEAD, seeds, {
            "listings": len(current), "photos": len(photos), "application_members": len(actual_members),
            "catalogue_complete": all(counts[table]["inserted"] == 0 for table in CATALOGUE_TABLES),
        }


def listing_rows(seeds, seller):
    return [
        dict(id=seed.listing_id, seller_id=seller, variant_id=seed.variant_id, condition=seed.condition,
             price_minor=seed.price, currency="MYR", description=DESCRIPTION, status="active", version=1)
        for seed in seeds
    ]


def provision_database(admin, roles, schema_exists, credentials):
    if roles == set(ROLES) and schema_exists:
        return
    with admin.transaction():
        for role in ROLES:
            if role not in roles:
                provision_role(admin, role, credentials["role_passwords"][role])
        if not schema_exists:
            admin.execute(sql.SQL("GRANT {} TO CURRENT_USER").format(sql.Identifier(MIGRATOR)))
            admin.execute(sql.SQL("CREATE SCHEMA collectvault AUTHORIZATION {}").format(sql.Identifier(MIGRATOR)))
        admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}, {}").format(
            sql.Identifier(admin.info.dbname), sql.Identifier(MIGRATOR), sql.Identifier(RUNTIME),
        ))


def migrate(url):
    try:
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", HEAD], cwd=BACKEND, check=True, timeout=120,
            env=os.environ | {"COLLECTVAULT_MIGRATION_DATABASE_URL": url, "PYTHONDONTWRITEBYTECODE": "1"},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except (subprocess.SubprocessError, OSError):
        raise Refused("Alembic failed to reach the demo migration. Check the role privileges and database connection.") from None


def create_missing_members(client, target, members, credentials):
    for role, (email, _) in DEMO_ACCOUNTS.items():
        if role not in members:
            request(client, target, "POST", "/auth/v1/admin/users", json={
                "email": email, "password": credentials["account_passwords"][role], "email_confirm": True,
                "app_metadata": {"collectvault_setup": credentials["setup_id"]},
            })


def seed_inventory(engine, members, seeds):
    with engine.begin() as connection:
        for role, id in members.items():
            if connection.scalar(users.select().with_only_columns(users.c.id).where(users.c.id == id)) is None:
                connection.execute(users.insert().values(id=id, display_name=DEMO_ACCOUNTS[role][1],
                                                        is_moderator=role == "moderator"))
        for row, seed in zip(listing_rows(seeds, members["seller"]), seeds, strict=True):
            if connection.scalar(listings.select().with_only_columns(listings.c.id).where(
                listings.c.id == seed.listing_id,
            )) is None:
                connection.execute(listings.insert().values(**row))
            if connection.scalar(listing_images.select().with_only_columns(listing_images.c.client_upload_id).where(
                listing_images.c.listing_id == seed.listing_id, listing_images.c.client_upload_id == seed.upload_id,
            )) is None:
                connection.execute(listing_images.insert().values(
                    listing_id=seed.listing_id, client_upload_id=seed.upload_id, object_key=seed.key,
                    position=1, status="ready", upload_sha256=seed.digest, object_sha256=seed.digest,
                ))


def storage_state(storage, seeds, objects, bucket):
    if objects - {(BUCKET, seed.key) for seed in seeds}:
        raise Refused("The target contains Storage objects outside this setup.")
    present = set()
    if bucket:
        for seed in seeds:
            digest = storage.object_digest(seed.key)
            if digest == seed.digest:
                present.add(seed.key)
            elif digest is not None:
                raise Refused("A demo photo key contains unexpected content.")
    return present


def run(target, mode, client):
    credentials = load_credentials(target.private_file, target.ref)
    fixture = CatalogueFixture.model_validate_json(DEFAULT_FIXTURE.read_bytes())
    with ExitStack() as stack:
        admin = stack.enter_context(admin_connection(target))
        apply = mode == "apply"
        if apply and not admin.execute("SELECT pg_try_advisory_lock(hashtextextended('collectvault.hosted_setup',0))").fetchone()[0]:
            raise Refused("Another setup is running for the named project.")
        with admin.transaction():
            admin.execute("SET TRANSACTION READ ONLY")
            admin.execute("SET LOCAL row_security = off")
            members, bucket, objects, roles, schema_exists = inspect_target(admin, credentials)
        confirm_endpoints(client, target, members, bucket)
        storage = SupabaseStorage(Settings("", target.origin, target.origin + "/auth/v1", "",
                                           supabase_service_role_key=target.service_key), client)

        def role_engine(role):
            engine = postgres_engine(target.role_url(role, credentials).render_as_string(hide_password=False))
            stack.callback(engine.dispose)
            with engine.connect() as connection:
                if connection.scalar(text("SELECT current_user")) != role:
                    raise Refused("PostgreSQL authenticated a different role from the setup role.")
            return engine

        engines = {role: role_engine(role) for role in sorted(roles)}
        revision, seeds, counts = (
            inspect_app(engines[MIGRATOR], fixture, members, credentials) if schema_exists else (None, [], {})
        )
        present = storage_state(storage, seeds, objects, bucket)
        if apply:
            credentials = credentials or create_credentials(target.private_file, target.ref)
            provision_database(admin, roles, schema_exists, credentials)
            migration_engine = engines.get(MIGRATOR) or role_engine(MIGRATOR)
            if RUNTIME not in engines:
                role_engine(RUNTIME)
            if revision is None:
                migrate(target.role_url(MIGRATOR, credentials).render_as_string(hide_password=False))
            if not counts.get("catalogue_complete"):
                import_fixture(migration_engine, fixture, dry_run=False)
                _, seeds, _ = inspect_app(migration_engine, fixture, members, credentials)
            if len(seeds) != 6:
                raise Refused("The catalogue must have six demo variants before publishing.")
            create_missing_members(client, target, members, credentials)
            members = member_ids(admin, credentials)
            if set(members) != set(DEMO_ACCOUNTS):
                raise Refused("The confirmed demo accounts could not be read back.")
            if not bucket:
                request(client, target, "POST", "/storage/v1/bucket", json={
                    "id": BUCKET, "name": BUCKET, "public": False, "allowed_mime_types": ["image/jpeg"],
                })
            for seed in seeds:
                if seed.key not in present:
                    storage.create(seed.key, seed.image)
                    if storage.object_digest(seed.key) != seed.digest:
                        raise Refused("The stored placeholder could not be verified.")
            seed_inventory(migration_engine, members, seeds)
            revision, _, counts = inspect_app(migration_engine, fixture, members, credentials)
            _, bucket, objects, roles, schema_exists = inspect_target(admin, credentials)
            present = storage_state(storage, seeds, objects, bucket)
            confirm_endpoints(client, target, members, bucket)
        return {
            "mode": mode, "project_ref": target.ref, "revision": revision, "catalogue": fixture.version,
            "roles": sorted(roles), "confirmed_accounts": sorted(members), "bucket_private": bucket,
            "verified_objects": len(present), "private_file_present": credentials is not None,
            "catalogue_complete": False, **dict.fromkeys(("listings", "photos", "application_members"), 0), **counts,
        }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-ref", required=True)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--status", action="store_true", help="Read the current demo state.")
    modes.add_argument("--dry-run", action="store_true", help="Validate settings and print an offline plan.")
    args = parser.parse_args(argv)
    try:
        target = Target.from_env(args.project_ref)
        if args.dry_run:
            report = {
                "mode": "dry-run", "project_ref": target.ref, "roles": list(ROLES), "revision": HEAD,
                "schema": "collectvault", "catalogue": "catalog-demo-v1", "bucket": BUCKET,
                "confirmed_accounts": sorted(DEMO_ACCOUNTS), "placeholder_listings": 6,
            }
        else:
            # Never follow redirects or use a proxy from the environment for administrator requests.
            with httpx.Client(timeout=15, trust_env=False, follow_redirects=False) as client:
                report = run(target, "status" if args.status else "apply", client)
    except Refused as error:
        print(f"Hosted setup refused: {error}", file=sys.stderr)
        return 1
    except KeyError as error:
        required = {"COLLECTVAULT_DB_ADMIN_URL", "COLLECTVAULT_DB_SSL_ROOT_CERT",
                    "COLLECTVAULT_SUPABASE_SERVICE_ROLE_KEY", "COLLECTVAULT_HOSTED_SETUP_FILE"}
        message = f"Set {error.args[0]}." if error.args[0] in required else "An expected setup field is missing."
        print(message, file=sys.stderr)
        return 1
    except (httpx.HTTPError, psycopg.Error, SQLAlchemyError, OSError, ValueError, TypeError, ApiError) as error:
        print(f"Hosted setup failed ({type(error).__name__}). Check the named target, TLS and service permissions.",
              file=sys.stderr)
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
