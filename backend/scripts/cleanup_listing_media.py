"""Reap abandoned uploads and retry deletion for every retained tombstone."""

import json

import httpx

from app.config import Settings
from app.db import postgres_engine
from app.errors import ApiError
from app.integrations.supabase_storage import SupabaseStorage
from app.modules.marketplace.media import cleanup_media


def main() -> int:
    settings = Settings.from_env()
    database = postgres_engine(settings.database_url)
    try:
        with httpx.Client(timeout=5, trust_env=False) as http:
            report = cleanup_media(database, SupabaseStorage(settings, http))
    except ApiError as error:
        print(error.code)
        return 1
    finally:
        database.dispose()
    print(json.dumps(report, sort_keys=True))
    return int(bool(report["failed"]))


if __name__ == "__main__":
    raise SystemExit(main())
