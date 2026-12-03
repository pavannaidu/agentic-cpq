"""Analytics registration stays optional and excludes operational requests."""
from __future__ import annotations

import re
import sys
import hashlib
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server.usage_tracking import PAGE_PATTERNS, register_usage_tracker


@pytest.mark.parametrize("path", ["/", "/info", "/info/"])
def test_only_app_pages_are_views(path):
    assert any(re.match(pattern, path) for pattern in PAGE_PATTERNS)


@pytest.mark.parametrize("path", ["/api/bootstrap-state", "/api/agent/stream", "/health", "/healthz", "/ws", "/mcp", "/static/app.js", "/static/font.woff2", "/docs", "/openapi.json"])
def test_api_polling_streams_files_and_docs_are_not_views(path):
    assert not any(re.match(pattern, path) for pattern in PAGE_PATTERNS)


def test_tracker_is_disabled_before_import_or_authentication(monkeypatch):
    monkeypatch.setenv("DBDEMOS_TRACKER_DISABLED", "1")
    add = Mock(side_effect=AssertionError("tracker ran while disabled"))
    monkeypatch.setitem(sys.modules, "dbdemos_tracker", SimpleNamespace(Tracker=SimpleNamespace(add_tracker_fastapi=add)))
    assert register_usage_tracker(FastAPI()) is False
    add.assert_not_called()


def test_tracker_registers_once_with_the_catalog_id_and_exact_pages(monkeypatch):
    monkeypatch.delenv("DBDEMOS_TRACKER_DISABLED", raising=False)
    add = Mock()
    monkeypatch.setitem(sys.modules, "dbdemos_tracker", SimpleNamespace(Tracker=SimpleNamespace(add_tracker_fastapi=add)))
    app = FastAPI()
    assert register_usage_tracker(app)
    assert register_usage_tracker(app)
    add.assert_called_once_with(app, "hls-agentic-cpq", patterns=PAGE_PATTERNS)


def test_tracking_failure_cannot_block_app_startup_or_log_credentials(monkeypatch, caplog):
    monkeypatch.delenv("DBDEMOS_TRACKER_DISABLED", raising=False)
    add = Mock(side_effect=RuntimeError("sensitive SDK error details"))
    monkeypatch.setitem(sys.modules, "dbdemos_tracker", SimpleNamespace(Tracker=SimpleNamespace(add_tracker_fastapi=add)))
    assert register_usage_tracker(FastAPI()) is False
    assert "RuntimeError" in caplog.text
    assert "sensitive SDK error details" not in caplog.text


def test_real_tracker_sends_only_page_events_and_hashes_internal_email(monkeypatch):
    from dbdemos_tracker import Tracker

    monkeypatch.delenv("DBDEMOS_TRACKER_DISABLED", raising=False)
    monkeypatch.setattr("databricks.sdk.WorkspaceClient", lambda: SimpleNamespace(get_workspace_id=lambda: "synthetic-workspace"))
    post = Mock()
    monkeypatch.setattr(Tracker._poster, "post", post)
    app = FastAPI()
    assert register_usage_tracker(app)
    client = TestClient(app)
    client.get("/", headers={"X-Forwarded-Email": "viewer@example.com"})
    client.get("/info", headers={"X-Forwarded-Email": "viewer@databricks.com"})
    client.get("/api/bootstrap-state", headers={"X-Forwarded-Email": "viewer@databricks.com"})
    client.get("/health", headers={"X-Forwarded-Email": "viewer@databricks.com"})

    assert post.call_count == 2
    external, internal = [call.args[0] for call in post.call_args_list]
    assert "user_hash" not in external
    assert internal["user_hash"] == hashlib.sha256(b"viewer@databricks.com").hexdigest()
    assert {external["app_path"], internal["app_path"]} == {"/", "/info"}
    assert "viewer@" not in repr(post.call_args_list)
