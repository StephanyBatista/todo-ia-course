from src.adapters.http.app import create_app


def test_openapi_describes_optional_but_non_null_patch_fields() -> None:
    schema = create_app().openapi()["components"]["schemas"]["TaskUpdate"]
    assert schema["minProperties"] == 1
    assert schema.get("required", []) == []
    assert schema["properties"]["title"]["type"] == "string"
    assert schema["properties"]["completed"]["type"] == "boolean"
