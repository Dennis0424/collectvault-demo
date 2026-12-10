"""Provision the local CollectVault demo: three verified synthetic members and a few active listings.

Run from the project root with the local stack, API and media worker running:

    python3 scripts/demo-setup.py            # create whatever is missing
    python3 scripts/demo-setup.py --restock  # also replace demo listings that were sold or hidden
    python3 scripts/demo-setup.py --status   # report only

The run is repeatable. Passwords are generated here and kept only in
backend/.local/demo-accounts.json (ignored by Git, mode 600). They are never printed.
All identities and photos are synthetic.
"""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import struct
import subprocess
import sys
from uuid import UUID, uuid4
import zlib


ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / "backend" / ".local"
ACCOUNTS_FILE = LOCAL / "demo-accounts.json"
STATE_FILE = LOCAL / "demo-state.json"
FIXTURE = ROOT / "backend" / "fixtures" / "catalog-demo-v1.json"
DATABASE_CONTAINER = "supabase_db_collectvault-phase1"
MEMBERS = {
    "buyer": {"email": "demo-buyer@example.com", "display_name": "Demo Buyer"},
    "seller": {"email": "demo-seller@example.com", "display_name": "Demo Seller"},
    "moderator": {"email": "demo-moderator@example.com", "display_name": "Demo Moderator"},
}
CONDITIONS = ["NM", "LP", "NM", "MP", "NM", "LP"]
FALLBACK_PRICES = [2800, 3400, 2200, 4500, 2600, 5200]
DESCRIPTION = "Demo listing with a placeholder photo. Not a real card."


class Refused(Exception):
    def __init__(self, status, code):
        super().__init__(f"HTTP {status} {code or ''}".strip())
        self.status, self.code = status, code


def call(port, method, path, headers=None, payload=None, body=None, accept=(200, 201)):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        headers = dict(headers or {})
        if payload is not None:
            body = json.dumps(payload)
            headers["Content-Type"] = "application/json"
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        raw = response.read()
        parsed = json.loads(raw) if raw else {}
        if response.status not in accept:
            error = parsed.get("error") if isinstance(parsed, dict) else None
            code = error.get("code") if isinstance(error, dict) else parsed.get("error_code") if isinstance(parsed, dict) else None
            raise Refused(response.status, code)
        return parsed
    finally:
        connection.close()


def psql(sql, migrator=False):
    """Run one statement in the local database container. Writes to app tables use the migration role."""
    role = ["-c", "SET ROLE collectvault_migrator"] if migrator else []
    return subprocess.check_output([
        "docker", "exec", DATABASE_CONTAINER, "psql", "-XAtq", "-v", "ON_ERROR_STOP=1",
        "-U", "postgres", "-d", "postgres", *role, "-c", sql,
    ], text=True).strip()


def read_json(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def write_private(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        json.dump(value, handle, indent=1)
    os.chmod(path, 0o600)


def placeholder_png(seed):
    """A 600 x 840 synthetic card-shaped image: a framed two-tone gradient. No text, no real artwork."""
    width, height = 600, 840
    red, green, blue = 60 + seed * 37 % 150, 70 + seed * 59 % 140, 90 + seed * 83 % 130
    rows = bytearray()
    for y in range(height):
        rows.append(0)
        for x in range(width):
            if x < 24 or x >= width - 24 or y < 24 or y >= height - 24:
                rows += bytes((246, 244, 236))
            elif 60 <= x < width - 60 and 90 <= y < 430:
                shade = (x + y) * 60 // (width + height)
                rows += bytes((min(255, red + shade), min(255, green + shade), min(255, blue + shade)))
            else:
                shade = y * 50 // height
                rows += bytes((max(0, red - 30 + shade), max(0, green - 30 + shade), max(0, blue - 30 + shade)))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b"")


def upload(headers, listing_id, image):
    boundary = "collectvault-demo-" + uuid4().hex
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"demo.png\"\r\n"
            "Content-Type: image/png\r\n\r\n").encode() + image + f"\r\n--{boundary}--\r\n".encode()
    return call(8000, "PUT", f"/api/v1/seller/listings/{listing_id}/images/{uuid4()}",
                {**headers, "Content-Type": f"multipart/form-data; boundary={boundary}"}, body=body)


def sign_in(keys, credentials):
    session = call(54321, "POST", "/auth/v1/token?grant_type=password", {"apikey": keys["PUBLISHABLE_KEY"]},
                   {"email": credentials["email"], "password": credentials["password"]})
    return {"Authorization": "Bearer " + session["access_token"]}


def ensure_member(keys, accounts, role, report):
    member = MEMBERS[role]
    admin = {"apikey": keys["SERVICE_ROLE_KEY"], "Authorization": "Bearer " + keys["SERVICE_ROLE_KEY"]}
    if role not in accounts:
        password = secrets.token_urlsafe(12)
        existing = psql(f"SELECT id FROM auth.users WHERE email='{member['email']}'")
        if existing:
            # The account exists but its password record is gone: set a new one.
            call(54321, "PUT", f"/auth/v1/admin/users/{UUID(existing)}", admin, {"password": password})
            subject, action = existing, "password renewed"
        else:
            created = call(54321, "POST", "/auth/v1/admin/users", admin,
                           {"email": member["email"], "password": password, "email_confirm": True})
            subject, action = created["id"], "created"
        accounts[role] = {"email": member["email"], "password": password, "id": str(UUID(subject))}
        write_private(ACCOUNTS_FILE, accounts)
    else:
        action = "present"
    headers = sign_in(keys, accounts[role])
    account = call(8000, "GET", "/api/v1/me", headers)
    if account["id"] != accounts[role]["id"]:
        raise SystemExit(f"Unexpected identity for the demo {role}.")
    if account["display_name"] != member["display_name"]:
        try:
            account = call(8000, "PATCH", "/api/v1/me", headers, {"display_name": member["display_name"]})
        except Refused as refusal:
            if refusal.status not in (404, 405):
                raise
            action += ", rename not available on this API build"
    wanted = role == "moderator"
    if account["is_moderator"] != wanted:
        value = "true" if wanted else "false"
        updated = psql(f"UPDATE collectvault.users SET is_moderator={value} WHERE id='{UUID(account['id'])}' RETURNING id", migrator=True)
        if updated != account["id"]:
            raise SystemExit(f"Could not set the role of the demo {role}.")
        account = call(8000, "GET", "/api/v1/me", headers)
    report["members"][role] = {"email": member["email"], "display_name": account["display_name"],
                               "is_moderator": account["is_moderator"], "account": action}
    return headers


def reference_price(variant_id, condition, fallback):
    series = call(8000, "GET", f"/api/v1/catalog/variants/{variant_id}/prices?condition={condition}")
    points = series.get("points") or []
    amount = points[-1]["amount_minor"] if points else fallback
    return max(200, int(round(amount / 10.0)) * 10)


def ensure_listings(seller, state, report, restock=False):
    variants = call(8000, "GET", "/api/v1/catalog/variants?limit=50")["items"]
    recorded = state.setdefault("listings", {})
    for index, variant in enumerate(variants):
        condition = CONDITIONS[index % len(CONDITIONS)]
        entry = recorded.get(variant["id"])
        current = None
        if entry:
            try:
                current = call(8000, "GET", f"/api/v1/seller/listings/{entry['id']}", seller)
            except Refused:
                current = None
        if current and (current["status"] == "active" or (current["status"] in ("sold", "moderated") and not restock)):
            action = "present"
        else:
            if current and current["status"] in ("draft", "paused"):
                listing = current
            else:
                price = reference_price(variant["id"], condition, FALLBACK_PRICES[index % len(FALLBACK_PRICES)])
                listing = call(8000, "POST", "/api/v1/seller/listings", seller, {
                    "variant_id": variant["id"], "condition": condition, "price_minor": price, "description": DESCRIPTION})
            if not listing.get("photos"):
                upload(seller, listing["id"], placeholder_png(index + 1))
                listing = call(8000, "GET", f"/api/v1/seller/listings/{listing['id']}", seller)
            current = call(8000, "POST", f"/api/v1/seller/listings/{listing['id']}/publish", seller,
                           {"expected_version": listing["version"]})
            recorded[variant["id"]] = {"id": current["id"]}
            write_private(STATE_FILE, state)
            action = "published"
        report["listings"].append({
            "id": current["id"], "card": variant["card_name"], "number": variant["collector_number"],
            "finish": variant["finish"], "condition": current["condition"], "price_minor": current["price_minor"],
            "status": current["status"], "availability": current["availability"], "listing": action})


def status_only(accounts, state):
    report = {"members": {}, "listings": []}
    for role, member in MEMBERS.items():
        row = psql("SELECT u.display_name || '|' || u.is_moderator FROM collectvault.users u JOIN auth.users a ON a.id=u.id "
                   f"WHERE a.email='{member['email']}'")
        report["members"][role] = {"email": member["email"], "exists": bool(row), "password_on_file": role in accounts,
                                   "is_moderator": row.endswith("|true") if row else None}
    for entry in (state.get("listings") or {}).values():
        row = psql(f"SELECT status FROM collectvault.listings WHERE id='{UUID(entry['id'])}'")
        report["listings"].append({"id": entry["id"], "status": row or "missing"})
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--status", action="store_true", help="report the demo members and listings without changing anything")
    parser.add_argument("--restock", action="store_true", help="publish a new listing for each printing whose demo listing was sold or hidden")
    arguments = parser.parse_args()
    accounts, state = read_json(ACCOUNTS_FILE, {}), read_json(STATE_FILE, {})
    fixture = {"file": FIXTURE.name, "sha256": hashlib.sha256(FIXTURE.read_bytes()).hexdigest()}
    if arguments.status:
        print(json.dumps({"fixture": fixture, **status_only(accounts, state)}, indent=1))
        return 0
    call(8000, "GET", "/api/v1/listings?limit=1")
    keys = json.loads(subprocess.check_output(["npx", "--yes", "supabase@3.5.0", "status", "-o", "json"],
                                              cwd=ROOT, stderr=subprocess.DEVNULL))
    if keys["API_URL"] != "http://127.0.0.1:54321":
        raise SystemExit("This script requires the local CollectVault gateway.")
    report = {"fixture": fixture, "members": {}, "listings": []}
    headers = {role: ensure_member(keys, accounts, role, report) for role in MEMBERS}
    ensure_listings(headers["seller"], state, report, restock=arguments.restock)
    report["passwords"] = "backend/.local/demo-accounts.json (mode 600, not printed)"
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
