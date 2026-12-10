FROM python:3.13-slim
WORKDIR /srv/collectvault
COPY backend/pyproject.toml backend/uv.lock ./
RUN pip install --no-cache-dir uv==0.12.1 \
    && uv sync --locked --no-dev --no-install-project
ENV PATH="/srv/collectvault/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    COLLECTVAULT_WORKER_HEARTBEAT_FILE=/tmp/collectvault-worker-heartbeat.json

COPY backend/app ./app
COPY backend/migrations ./migrations
COPY backend/alembic.ini ./
COPY backend/scripts/checkout_status.py backend/scripts/cleanup_listing_media.py backend/scripts/import_catalog.py backend/scripts/reconcile_checkout.py ./scripts/
COPY backend/fixtures ./fixtures
USER 65534:65534
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port \"${PORT:-8000}\" --no-access-log"]
