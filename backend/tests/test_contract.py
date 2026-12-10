import json
from pathlib import Path

from app.main import app


def test_get_me_openapi_contract():
    document = app.openapi()
    operation = document["paths"]["/api/v1/me"]["get"]

    assert operation["operationId"] == "getMe"
    assert operation["security"] == [{"SupabaseBearer": []}]
    assert set(operation["responses"]) == {"200", "401", "403", "500", "503"}
    for response in operation["responses"].values():
        assert {"Cache-Control", "X-Request-ID"} <= response["headers"].keys()
    assert set(document["components"]["schemas"]["Account"]["required"]) == {
        "id", "display_name", "is_moderator",
    }

    assert set(document["components"]["schemas"]["ErrorBody"]["required"]) == {
        "code", "message", "details", "request_id",
    }


def test_openapi_export_matches_app():
    artifact = Path(__file__).resolve().parents[1] / "openapi.json"
    expected = json.dumps(app.openapi(), indent=2, sort_keys=True) + "\n"
    assert artifact.read_text() == expected
