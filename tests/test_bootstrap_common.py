from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest
from databricks.sdk.errors import PermissionDenied


@pytest.fixture
def common(monkeypatch):
    """Load the real transport without requiring a local Spark installation."""
    pyspark = ModuleType("pyspark")
    dbutils = ModuleType("pyspark.dbutils")
    sql = ModuleType("pyspark.sql")
    dbutils.DBUtils = object
    sql.SparkSession = object
    monkeypatch.setitem(sys.modules, "pyspark", pyspark)
    monkeypatch.setitem(sys.modules, "pyspark.dbutils", dbutils)
    monkeypatch.setitem(sys.modules, "pyspark.sql", sql)
    path = Path(__file__).resolve().parents[1] / "src" / "bootstrap" / "common.py"
    spec = importlib.util.spec_from_file_location("bootstrap_common_transport_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def sdk(common, monkeypatch):
    config = Mock(side_effect=lambda **kwargs: SimpleNamespace(**kwargs))
    api = Mock(return_value={"id": "fixture-resource"})
    client = SimpleNamespace(api_client=SimpleNamespace(do=api))
    factory = Mock(return_value=client)
    monkeypatch.setattr(common, "Config", config)
    monkeypatch.setattr(common, "WorkspaceClient", factory)
    monkeypatch.setattr(common, "get_dbutils", Mock(side_effect=AssertionError("Notebook/JVM context must not be accessed")))
    return SimpleNamespace(config=config, api=api, factory=factory, client=client)


def test_workspace_context_uses_runtime_sdk_auth_without_extracting_credentials(common, sdk, capsys):
    assert common.get_workspace_context(object()) is sdk.client
    sdk.config.assert_called_once_with(
        http_timeout_seconds=90,
        retry_timeout_seconds=90,
        product="agentic-cpq-demo-bootstrap",
        product_version="1.0",
    )
    sdk.factory.assert_called_once()
    assert vars(sdk.factory.call_args.kwargs["config"]) == sdk.config.call_args.kwargs
    assert not {"token", "password", "client_secret"} & sdk.config.call_args.kwargs.keys()
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("method", ["GET", "POST", "PATCH", "PUT", "DELETE"])
def test_call_api_preserves_method_path_json_body_and_query(common, sdk, method):
    payload = {"title": "Synthetic practice guidance", "enabled": True}
    query = {"update_mask": "title,description", "q": "spaces and & symbols"}
    result = common.call_api(object(), method, "/api/2.0/fixture/resources", payload, query, 17)
    assert result == {"id": "fixture-resource"}
    sdk.api.assert_called_once_with(
        method=method,
        path="/api/2.0/fixture/resources",
        body=payload,
        query=query,
        headers={"Content-Type": "application/json"},
    )
    configuration = sdk.factory.call_args.kwargs["config"]
    assert configuration.http_timeout_seconds == 17
    assert configuration.retry_timeout_seconds == 17


def test_get_without_payload_passes_no_json_body_or_query(common, sdk):
    common.call_api(object(), "GET", "/api/2.0/genie/spaces")
    assert sdk.api.call_args.kwargs["body"] is None
    assert sdk.api.call_args.kwargs["query"] is None


@pytest.mark.parametrize("response", [None, {}])
def test_empty_success_responses_return_an_empty_mapping(common, sdk, response):
    sdk.api.return_value = response
    assert common.call_api(object(), "PATCH", "/api/2.0/fixture/resources") == {}


def test_sdk_permission_errors_keep_public_request_context(common, sdk):
    error = PermissionDenied("The principal cannot access this fixture resource.")
    sdk.api.side_effect = error
    with pytest.raises(RuntimeError, match=r"GET /api/2.0/fixture/resources failed:.*cannot access") as raised:
        common.call_api(object(), "GET", "/api/2.0/fixture/resources")
    assert raised.value.__cause__ is error


@pytest.mark.parametrize("timeout", [0, -1])
def test_invalid_timeouts_fail_before_sdk_or_workspace_calls(common, sdk, timeout):
    with pytest.raises(ValueError, match="timeout must be positive"):
        common.call_api(object(), "GET", "/api/2.0/fixture/resources", timeout_seconds=timeout)
    sdk.factory.assert_not_called()
    sdk.api.assert_not_called()
