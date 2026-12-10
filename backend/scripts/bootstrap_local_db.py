"""Provision role credentials and schema ownership in the local Supabase database."""

import os
from getpass import getpass

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict


MIGRATOR = "collectvault_migrator"
RUNTIME = "collectvault_api"


def bootstrap(database_url: str, migration_password: str, runtime_password: str) -> None:
    connection_info = conninfo_to_dict(database_url)
    if (
        connection_info.get("host") not in {"127.0.0.1", "::1"}
        or connection_info.get("port") != "54322"
        or connection_info.get("hostaddr") not in {None, connection_info["host"]}
        or not connection_info.get("dbname")
    ):
        raise ValueError("Use the project-local PostgreSQL listener on port 54322.")
    if min(len(migration_password), len(runtime_password)) < 16 or migration_password == runtime_password:
        raise ValueError("Supply two distinct role passwords, each at least 16 characters.")

    with psycopg.connect(database_url, connect_timeout=3) as connection:
        for role, password in ((MIGRATOR, migration_password), (RUNTIME, runtime_password)):
            provision_role(connection, role, password)

        owner = connection.execute(
            "SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'collectvault'"
        ).fetchone()
        if owner is None:
            connection.execute(
                sql.SQL("GRANT {} TO CURRENT_USER WITH SET TRUE, INHERIT FALSE").format(
                    sql.Identifier(MIGRATOR)
                )
            )
            connection.execute(
                sql.SQL("CREATE SCHEMA collectvault AUTHORIZATION {}").format(sql.Identifier(MIGRATOR))
            )
        elif owner != (MIGRATOR,):
            raise ValueError("The existing collectvault schema has a different owner.")

        connection.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}, {}").format(
                sql.Identifier(connection.info.dbname), sql.Identifier(MIGRATOR), sql.Identifier(RUNTIME)
            )
        )


def provision_role(connection: psycopg.Connection, role: str, password: str) -> None:
    existing = connection.execute(
        """
        SELECT rolcanlogin, rolinherit, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls
        FROM pg_roles WHERE rolname = %s
        """,
        (role,),
    ).fetchone()
    if existing is None:
        connection.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(sql.Identifier(role)))
    elif existing != (True, False, False, False, False, False, False):
        raise ValueError("An existing CollectVault login has unexpected attributes.")

    verifier = connection.pgconn.encrypt_password(password.encode(), role.encode(), b"scram-sha-256")
    connection.execute(
        sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(role), sql.Literal(verifier.decode()))
    )


if __name__ == "__main__":
    try:
        bootstrap(
            os.environ["COLLECTVAULT_DB_ADMIN_URL"],
            os.environ.get("COLLECTVAULT_MIGRATION_PASSWORD") or getpass("Migration password: "),
            os.environ.get("COLLECTVAULT_RUNTIME_PASSWORD") or getpass("API runtime password: "),
        )
    except (psycopg.Error, KeyError, ValueError) as exc:
        sqlstate = getattr(exc, "sqlstate", None)
        detail = str(exc) if type(exc) is ValueError else (sqlstate or type(exc).__name__)
        raise SystemExit(f"Local database bootstrap failed ({detail}).") from None
    print("Local CollectVault database roles and schema are ready.")
