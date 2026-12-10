"""Provision the private listing-photo bucket on the local CollectVault stack."""
import http.client
import json
import sys


BUCKET = "collectvault-listing-photos"
GATEWAY = "http://127.0.0.1:54321"
status = json.load(sys.stdin)
if status["API_URL"] != GATEWAY:
    raise SystemExit("Unexpected local gateway. Check the CollectVault project directory.")

key = status["SERVICE_ROLE_KEY"]
headers = {"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json"}


def request(method, path, payload=None):
    connection = http.client.HTTPConnection("127.0.0.1", 54321, timeout=10)
    try:
        body = json.dumps(payload) if payload is not None else None
        connection.request(method, "/storage/v1/bucket" + path, body, headers)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


code, data = request("GET", "")
if code != 200:
    raise SystemExit(f"Local Storage bucket list returned HTTP {code}. Check the Storage service.")
if not any(row["id"] == BUCKET for row in json.loads(data)):
    code, _ = request("POST", "", {
        "id": BUCKET, "name": BUCKET, "public": False, "allowed_mime_types": ["image/jpeg"],
    })
    if code not in (200, 201, 409):
        raise SystemExit(f"Local photo bucket creation returned HTTP {code}.")

code, data = request("GET", "/" + BUCKET)
if code != 200:
    raise SystemExit(f"Could not verify the local photo bucket (HTTP {code}).")
bucket = json.loads(data)
if bucket.get("public") is not False or bucket.get("allowed_mime_types") != ["image/jpeg"]:
    raise SystemExit("The local photo bucket must be private and restricted to JPEG objects.")
print("Local listing-photo bucket is private and accepts processed JPEGs.")
