from pathlib import Path


API_FILE = Path(__file__).resolve().parents[1] / "api" / "ImportExportSyncAPI.py"


def _api_source() -> str:
    return API_FILE.read_text(encoding="utf-8")


def test_project_endpoints_are_registered_for_openapi_schema():
    source = _api_source()

    expected_routes = [
        '"/extsvc/api/v1/quickbooks/projects/cdc-view"',
        '"/extsvc/api/v1/quickbooks/projects/export"',
        '"/extsvc/api/v1/quickbooks/projects/import"',
        '"/extsvc/api/v1/quickbooks/projects/sync"',
    ]

    for route in expected_routes:
        assert route in source

    assert "summary=" in source
    assert "description=" in source
    assert "Requires bearer token and api-secret" in source


def test_project_manual_export_test_endpoint_is_removed():
    source = _api_source()

    assert "/extsvc/api/v1/quickbooks/projects/export/test" not in source
    assert "QuickBooksProjectExportTestRequest" not in source
    assert "export_project_test" not in source
