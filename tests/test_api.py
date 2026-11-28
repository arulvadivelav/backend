from backend.main import app


def test_openapi_contains_core_workflow_routes():
    schema = app.openapi()
    paths = schema["paths"]

    assert "/api/v1/workers" in paths
    assert "/api/v1/work" in paths
    assert "/api/v1/salary-rates" in paths
    assert "/api/v1/payments/{payment_id}/reverse" in paths
    assert "/api/v1/statements/upload" in paths
    assert "/api/v1/statements/{document_id}/pdf" in paths
