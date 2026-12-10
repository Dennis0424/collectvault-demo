"""Generate the local Auth key before the CLI loads the project that requires it."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

destination = Path(sys.argv[1]).resolve()
cli = sys.argv[2:]
with TemporaryDirectory(dir=destination.parent) as staging:
    # Run the generator outside the project so the CLI cannot discover its config.
    with TemporaryDirectory() as blank_project:
        output = subprocess.check_output([*cli, "gen", "signing-key"], cwd=blank_project)
    key = json.loads(output)
    if key.get("alg") != "ES256" or not key.get("d"):
        raise ValueError("Supabase did not generate an ES256 private signing key")
    temporary_key = Path(staging) / "key.json"
    with open(os.open(temporary_key, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
        json.dump([key], f)
    try:
        os.link(temporary_key, destination)
    except FileExistsError:
        pass  # A concurrent invocation already provisioned the local key.
