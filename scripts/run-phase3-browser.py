"""Run Phase 3 browser tests with a new moderator on the local demo stack."""
import http.client
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from uuid import UUID, uuid4


ROOT = Path(__file__).resolve().parents[1]


def request(port, method, path, headers=None, payload=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request(method, path, json.dumps(payload) if payload is not None else None,
                           {"Content-Type": "application/json", **(headers or {})})
        response = connection.getresponse()
        if response.status not in (200, 201):
            raise SystemExit(f"Local {method} {path.split('?')[0]} returned HTTP {response.status}.")
        return json.loads(response.read())
    finally:
        connection.close()


def moderator(subject, enabled):
    # subject is parsed as a UUID and comes only from the newly created local fixture.
    value = "true" if enabled else "false"
    sql = (f"UPDATE collectvault.users SET is_moderator={value} WHERE id='{subject}' "
           "RETURNING id")
    result = subprocess.check_output([
        "docker", "exec", "supabase_db_collectvault-phase1", "psql", "-XAtq",
        "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "postgres",
        "-c", "SET ROLE collectvault_migrator", "-c", sql,
    ], text=True)
    if result.strip() != str(subject):
        raise SystemExit("Could not update the newly created moderator fixture.")


def main():
    request(8000, "GET", "/api/v1/listings?limit=1")
    status = json.loads(subprocess.check_output([
        "npx", "--yes", "supabase@3.5.0", "status", "-o", "json",
    ], cwd=ROOT, stderr=subprocess.DEVNULL))
    if status["API_URL"] != "http://127.0.0.1:54321":
        raise SystemExit("This launcher requires the local CollectVault gateway.")
    key = status["SERVICE_ROLE_KEY"]
    credentials = {"email": f"phase3-mod-{uuid4().hex}@example.com",
                   "password": secrets.token_urlsafe(32)}
    account = request(54321, "POST", "/auth/v1/admin/users",
                      {"apikey": key, "Authorization": f"Bearer {key}"},
                      {**credentials, "email_confirm": True})
    subject = UUID(account["id"])
    session = request(54321, "POST", "/auth/v1/token?grant_type=password",
                      {"apikey": status["PUBLISHABLE_KEY"]}, credentials)
    headers = {"Authorization": "Bearer " + session["access_token"]}
    account = request(8000, "GET", "/api/v1/me", headers)
    if account["id"] != str(subject) or account["is_moderator"] is not False:
        raise SystemExit("Unexpected identity or role for the new fixture.")

    try:
        moderator(subject, True)
        if request(8000, "GET", "/api/v1/me", headers)["is_moderator"] is not True:
            raise SystemExit("Local moderator sign-in check failed.")
        env = {k: v for k, v in os.environ.items() if not k.startswith("COLLECTVAULT_")}
        env.update(COLLECTVAULT_PHASE3="1", COLLECTVAULT_REAL_API="1",
                   COLLECTVAULT_PHASE3_MODERATOR_EMAIL=credentials["email"],
                   COLLECTVAULT_PHASE3_MODERATOR_PASSWORD=credentials["password"])
        return subprocess.run([
            "node_modules/.bin/playwright", "test", "tests/phase3.spec.ts", *sys.argv[1:],
        ], cwd=ROOT / "frontend", env=env).returncode
    finally:
        moderator(subject, False)


if __name__ == "__main__":
    sys.exit(main())
