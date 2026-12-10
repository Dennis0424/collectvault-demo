from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import make_url


def postgres_engine(database_url: str) -> Engine:
    url = make_url(database_url)
    if url.drivername not in {"postgresql", "postgres", "postgresql+psycopg"}:
        raise ValueError("A PostgreSQL connection URL is required.")
    return create_engine(
        url.set(drivername="postgresql+psycopg"),
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=0,
        pool_timeout=5,
        connect_args={"connect_timeout": 3},
        hide_parameters=True,
    )
