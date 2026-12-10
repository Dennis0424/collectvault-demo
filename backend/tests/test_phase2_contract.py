from app.main import app


def test_catalogue_and_vault_contract():
    document = app.openapi()
    paths = document["paths"]
    operations = {
        ("/catalog/sets", "get"): ("listCardSets", "200"),
        ("/catalog/variants", "get"): ("listCatalogVariants", "200"),
        ("/catalog/variants/{id}", "get"): ("getCatalogVariant", "200"),
        ("/catalog/variants/{id}/prices", "get"): ("getVariantPrices", "200"),
        ("/vault/items", "get"): ("listVaultItems", "200"),
        ("/vault/items", "post"): ("createVaultItem", "201"),
        ("/vault/items/{id}", "patch"): ("updateVaultItem", "200"),
        ("/vault/items/{id}", "delete"): ("deleteVaultItem", "204"),
        ("/vault/summary", "get"): ("getVaultSummary", "200"),
    }
    for (path, method), (operation_id, success_status) in operations.items():
        operation = paths[f"/api/v1{path}"][method]
        assert operation["operationId"] == operation_id
        response = operation["responses"][success_status]
        assert "X-Request-ID" in response["headers"]
        if path.startswith("/vault"):
            assert operation["security"] == [{"SupabaseBearer": []}]
            assert "Cache-Control" in response["headers"]
        else:
            assert "security" not in operation
            limit = operation["responses"]["429"]
            assert set(limit["headers"]) == {"X-Request-ID", "Cache-Control", "Retry-After"}
            assert limit["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/ErrorResponse"}
    assert "content" not in paths["/api/v1/vault/items/{id}"]["delete"]["responses"]["204"]
