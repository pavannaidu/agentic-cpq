"""A durable invocation store cannot substitute for persistent quote state."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server import main


@pytest.fixture
def startup(monkeypatch):
    monkeypatch.delenv("DATABRICKS_AGENTBRICKS_RUNTIME_STORE_LOCAL", raising=False)
    monkeypatch.setattr(main, "settings", SimpleNamespace(is_databricks_app=True))
    monkeypatch.setattr(main, "agent_runtime", SimpleNamespace(is_durable=True))
    monkeypatch.setattr(main, "_lakebase_active", False)
    initialize = Mock()
    close = AsyncMock()
    monkeypatch.setattr(main.lakebase, "init_schema", initialize)
    monkeypatch.setattr(main, "agent_client", SimpleNamespace(close=close))
    app = FastAPI(lifespan=main.lifespan)
    app.add_api_route("/health", main.health)
    return SimpleNamespace(app=app, initialize=initialize, close=close)


def test_deployed_durable_runtime_refuses_ephemeral_cpq_state(startup):
    # A successfully provisioned Agent Bricks Runtime Store does not mean the
    # existing CPQ database resource was copied to a replacement app.
    with pytest.raises(RuntimeError, match="persistent CPQ Lakebase database resource"):
        with TestClient(startup.app):
            pytest.fail("The application served requests without persistent quote state")
    startup.initialize.assert_not_called()


def test_deployed_runtime_initializes_and_reports_persistent_cpq_store(startup, monkeypatch):
    monkeypatch.setattr(main, "_lakebase_active", True)
    with TestClient(startup.app) as client:
        assert client.get("/health").json() == {
            "status": "ok",
            "agent_runtime": "agentbricks",
            "agent_framework": "openai-agents",
            "durable": True,
            "cpq_store": "lakebase",
        }
        startup.initialize.assert_called_once_with()
    startup.close.assert_awaited_once_with()


@pytest.mark.parametrize("mode", ["local", "explicit-local-runtime", "legacy-app"])
def test_existing_local_and_legacy_startup_modes_remain_available(startup, monkeypatch, mode):
    if mode == "local":
        monkeypatch.setattr(main, "settings", SimpleNamespace(is_databricks_app=False))
    elif mode == "explicit-local-runtime":
        # agentbricks dev explicitly selects local stores, including when its
        # environment contains an inherited Databricks App name.
        monkeypatch.setenv("DATABRICKS_AGENTBRICKS_RUNTIME_STORE_LOCAL", "true")
    else:
        monkeypatch.setattr(main, "agent_runtime", None)
    with TestClient(startup.app) as client:
        health = client.get("/health").json()
        assert health["status"] == "ok"
        if mode != "legacy-app":
            assert health["cpq_store"] == "memory"
    startup.initialize.assert_not_called()
    startup.close.assert_awaited_once_with()
