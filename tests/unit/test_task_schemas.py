from src.adapters.http.app import create_app


def test_openapi_describes_optional_patch_fields_and_nullable_deadline() -> None:
    schema = create_app().openapi()["components"]["schemas"]["TaskUpdate"]
    assert schema["minProperties"] == 1
    assert schema.get("required", []) == []
    assert schema["properties"]["title"]["type"] == "string"
    assert schema["properties"]["completed"]["type"] == "boolean"
    assert {"type": "null"} in schema["properties"]["due_at"]["anyOf"]
    assert {"type": "string", "format": "date-time"} in schema["properties"]["due_at"]["anyOf"]
