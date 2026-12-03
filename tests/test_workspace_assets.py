from types import SimpleNamespace
import os
import secrets

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from server import workspace_assets as assets

FIXTURE_HOST = os.environ.get("AGENTIC_CPQ_TEST_WORKSPACE_HOST", "demo.example.invalid")


def test_workspace_link_uses_configured_origin_and_quotes_the_genie_id():
    assert assets.workspace_asset_links(f"https://{FIXTURE_HOST}/", "space/with ?query#") == [{
        "label": "Open Genie space",
        "url": f"https://{FIXTURE_HOST}/genie/rooms/space%2Fwith%20%3Fquery%23",
    }]
    assert assets.workspace_asset_links(FIXTURE_HOST, "space-id")[0]["url"] == (
        f"https://{FIXTURE_HOST}/genie/rooms/space-id"
    )


@pytest.mark.parametrize("host", [
    "", f"http://{FIXTURE_HOST}", "javascript://example.com",
    "https://example.com/path",
    "https://example.com?key=value", "https://example.com#fragment",
    "https://example.com:invalid", "https://example.com\\@other.com", "https://bad host.com",
])
def test_invalid_or_missing_workspace_origin_never_creates_a_link(host):
    assert assets.workspace_asset_links(host, "space-id") == []


def test_workspace_origin_rejects_embedded_credentials():
    authority = secrets.token_hex(12) + ":" + secrets.token_hex(12)
    assert assets.workspace_asset_links(f"https://{authority}@example.com", "space-id") == []


@pytest.mark.parametrize("space", [None, "", "   "])
def test_missing_genie_configuration_omits_the_link(space):
    assert assets.workspace_asset_links(f"https://{FIXTURE_HOST}", space) == []


def test_asset_endpoint_exposes_only_the_configured_link(monkeypatch):
    monkeypatch.setenv("DATABRICKS_HOST", FIXTURE_HOST)
    monkeypatch.setenv("UNRELATED_SENSITIVE_SETTING", "must-not-be-in-response")
    monkeypatch.setattr(assets, "get_settings", lambda: SimpleNamespace(genie_space_id="configured-space"))
    app = FastAPI()
    app.include_router(assets.router)
    with TestClient(app) as client:
        response = client.get("/api/workspace-assets")
    assert response.status_code == 200
    assert response.json() == {"links": [{
        "label": "Open Genie space", "url": f"https://{FIXTURE_HOST}/genie/rooms/configured-space",
    }]}
