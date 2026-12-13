from app.main import create_app
from scripts.export_openapi import SPEC_PATH, render_spec


def test_committed_spec_matches_the_code():
    assert SPEC_PATH.read_text(encoding="utf-8") == render_spec(), (
        "openapi.yaml is out of date: run `python scripts/export_openapi.py` and commit it"
    )


def test_every_operation_requires_sigv4():
    spec = create_app().openapi()

    for operations in spec["paths"].values():
        for operation in operations.values():
            assert operation["security"] == [{"awsSigV4": []}]


def test_error_responses_document_the_real_error_body():
    spec = create_app().openapi()
    responses = spec["paths"]["/v1/payments"]["post"]["responses"]

    for status in ("400", "409", "422", "500"):
        schema_ref = responses[status]["content"]["application/json"]["schema"]["$ref"]
        assert schema_ref.endswith("/ErrorResponse")
    assert "402" in responses
    assert "HTTPValidationError" not in str(spec)
