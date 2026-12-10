import os

from alembic import context

from app.db import postgres_engine


def run_migrations() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Run this migration with the migration login against PostgreSQL.")

    engine = postgres_engine(os.environ["COLLECTVAULT_MIGRATION_DATABASE_URL"])
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, version_table_schema="collectvault")
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


run_migrations()
