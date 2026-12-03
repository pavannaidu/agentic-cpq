from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from server.config import get_settings
from server.genie import _resolve_space_id


@pytest.fixture(autouse=True)
def clean_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_local_defaults_and_deployed_manifest_share_agentic_identity(monkeypatch):
    for name in ("DATABRICKS_APP_NAME", "AGENTIC_CPQ_AGENT_PREFIX", "AGENTIC_CPQ_ENVIRONMENT"):
        monkeypatch.delenv(name, raising=False)
    settings = get_settings()
    manifest = yaml.safe_load((Path(__file__).resolve().parents[1] / "src/app/app.yaml").read_text())
    manifest_env = {entry["name"]: entry for entry in manifest["env"]}

    assert settings.databricks_app_name == "agentic-cpq"
    assert settings.agent_prefix == manifest_env["AGENTIC_CPQ_AGENT_PREFIX"]["value"] == "agentic-cpq"
    assert settings.genie_space_title == "agentic-cpq-genie-dev"


def test_renamed_genie_title_keeps_explicit_space_binding_authoritative(monkeypatch):
    monkeypatch.setenv("DATABRICKS_APP_NAME", "agentic-cpq-prod")
    monkeypatch.setenv("AGENTIC_CPQ_AGENT_PREFIX", "agentic-cpq")
    monkeypatch.setenv("AGENTIC_CPQ_GENIE_SPACE_ID", "existing-genie-space-id")
    monkeypatch.delenv("AGENTIC_CPQ_ENVIRONMENT", raising=False)
    settings = get_settings()

    assert settings.environment == "prod"
    assert settings.genie_space_title == "agentic-cpq-genie-prod"
    # Resolving by the injected stable ID must not discover or create another space.
    assert _resolve_space_id(object(), settings) == "existing-genie-space-id"
