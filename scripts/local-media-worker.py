"""Run the local marketplace's existing media cleanup command once per minute."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from threading import Event
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
gateway = "http://127.0.0.1:54321"
database = urlsplit(os.environ["COLLECTVAULT_DATABASE_URL"])
if (database.hostname, database.port) != ("127.0.0.1", 54322) or os.environ["COLLECTVAULT_SUPABASE_URL"] != gateway:
    raise SystemExit("Use the local CollectVault database and Storage gateway.")
status = json.loads(subprocess.check_output(
    ["npx", "--yes", "supabase@3.5.0", "status", "-o", "json"], cwd=ROOT, stderr=subprocess.DEVNULL,
))
if status["API_URL"] != gateway:
    raise SystemExit("Unexpected Storage gateway.")
env = {**os.environ, "COLLECTVAULT_SUPABASE_SERVICE_ROLE_KEY": status["SERVICE_ROLE_KEY"]}
stop = Event()
for sig in (signal.SIGINT, signal.SIGTERM):
    signal.signal(sig, lambda *_: stop.set())
while not stop.is_set():
    run = subprocess.run(
        [sys.executable, "-m", "scripts.cleanup_listing_media"],
        cwd=ROOT / "backend", env=env, capture_output=True, text=True,
    )
    if run.returncode:
        print("Media cleanup failed. Retrying in 60 seconds.", file=sys.stderr, flush=True)
    else:
        print(run.stdout.strip(), flush=True)
    stop.wait(60)
