from uuid import uuid4

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import app, create_app
from test_auth import ISSUER, UNUSED_DB_URL, expect_error


def test_listing_routes_keep_management_private_and_validate_public_filters():
    settings = Settings(UNUSED_DB_URL, "http://127.0.0.1:54321", ISSUER, "test-public-key")
    with TestClient(create_app(settings)) as client:
        listing = uuid4()
        for path in ("/seller/listings", f"/seller/listings/{listing}", f"/admin/listings/{listing}"):
            expect_error(client.get(f"/api/v1{path}"), 401, "UNAUTHENTICATED")

        result = client.get("/api/v1/listings", params={"sort": "invalid"})
        assert result.status_code == 422
        assert result.json()["error"]["code"] == "VALIDATION_FAILED"
        assert result.headers["cache-control"] == "no-store"


def test_photo_upload_contract_documents_multipart_and_both_success_statuses():
    operation = app.openapi()["paths"]["/api/v1/seller/listings/{id}/images/{upload_id}"]["put"]
    assert operation["security"] == [{"SupabaseBearer": []}]
    assert operation["requestBody"]["content"]["multipart/form-data"]["schema"]["properties"]["file"] == {
        "type": "string", "format": "binary",
    }
    for status in ("200", "201"):
        assert operation["responses"][status]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/Photo",
        }
        assert set(operation["responses"][status]["headers"]) == {"Cache-Control", "X-Request-ID"}


def test_media_signing_routes_document_retry_after():
    operations = {
        "/listings": ("get",),
        "/listings/{id}": ("get",),
        "/seller/listings": ("get",),
        "/seller/listings/{id}": ("get", "patch"),
        "/seller/listings/{id}/publish": ("post",),
        "/seller/listings/{id}/pause": ("post",),
        "/seller/listings/{id}/images/{upload_id}": ("put",),
        "/admin/listings/{id}": ("get",),
        "/admin/listings/{id}/hide": ("post",),
    }
    paths = app.openapi()["paths"]
    for path, methods in operations.items():
        for method in methods:
            response = paths[f"/api/v1{path}"][method]["responses"]["429"]
            assert response["description"] == "RATE_LIMITED"
            assert set(response["headers"]) == {"Retry-After", "Cache-Control", "X-Request-ID"}
            assert response["headers"]["Retry-After"]["required"] is True
            assert response["headers"]["Retry-After"]["schema"]["type"] == "integer"
    assert "429" not in paths["/api/v1/seller/listings/{id}/images/{upload_id}"]["delete"]["responses"]


def test_photo_discard_contract_acknowledges_unseen_upload_ids():
    image = app.openapi()["paths"]["/api/v1/seller/listings/{id}/images/{upload_id}"]
    assert "discarded" in image["delete"]["responses"]["204"]["description"]
    assert "unseen" in image["delete"]["responses"]["204"]["description"]
    assert "UPLOAD_ID_REUSED" in image["put"]["description"]
