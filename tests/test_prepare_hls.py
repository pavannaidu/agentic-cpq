"""Verify HLS staging boundaries without making remote calls."""
from __future__ import annotations

import importlib.util
import fnmatch
import json
from pathlib import Path
import shutil
import tomllib

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("prepare_hls_test", ROOT / "setup/prepare_hls.py")
prepare_hls = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(prepare_hls)


@pytest.fixture
def installation(tmp_path):
    repo = tmp_path / "repo"
    shutil.copytree(ROOT / "resources", repo / "resources")
    app = repo / "src/app"
    app.mkdir(parents=True)
    shutil.copyfile(ROOT / "src/app/app.yaml", app / "app.yaml")
    (app / "static").mkdir()
    (app / "static/index.html").write_text("<html>built fixture</html>")
    guidance = repo / "src/bootstrap/genie_guidance_docs"
    guidance.mkdir(parents=True)
    (guidance / "guide.docx").write_bytes(b"built fixture")
    for relative in ("src/bootstrap/seed_demo_data.py", "src/bootstrap/bootstrap_agent_bricks.py",
                     "src/bootstrap/grant_app_access.py", "src/bootstrap/smoke_test_stack.py",
                     "src/bootstrap/common.py", "src/app/server/main.py", "src/shared/agentic_cpq_demo/demo_data.py"):
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# source fixture\n")
    cfg = json.loads((ROOT / "setup/hls.config.example.json").read_text())
    cfg.update(genie_space_id="fixture-genie", trace_experiment_id="12345")
    config = repo / "config.json"
    config.write_text(json.dumps(cfg))
    return repo, config, cfg


def prepared(installation, phase="full", output_name="bundle"):
    repo, config, cfg = installation
    output = repo / ".databricks/hls" / output_name
    result = prepare_hls.prepare(config, phase, output, repository=repo)
    return output, result, yaml.safe_load((output / "databricks.yml").read_text()), yaml.safe_load((output / "resources/hls.yml").read_text())["resources"]


def test_full_keeps_every_uc_resource_in_assigned_schema(installation):
    output, result, bundle, resources = prepared(installation)
    assert result["remote_changes"] is False
    assert "schemas" not in resources
    assert set(resources["volumes"]) == {"genie_guidance"}
    assert resources["apps"]["seller_demo_app"]["lifecycle"]["prevent_destroy"] is True
    assert len(resources["postgres_synced_tables"]) == 10
    for definition in resources["postgres_synced_tables"].values():
        source = definition["source_table_full_name"]
        assert source.startswith("${var.catalog}.${var.schema}.")
        assert definition["synced_table_id"] == "${var.catalog}.${var.schema}.ref_" + source.rsplit(".", 1)[-1]
        assert definition["new_pipeline_spec"] == {"storage_catalog": "${var.catalog}", "storage_schema": "${var.schema}"}
    workspace = bundle["targets"]["hls"]["workspace"]
    assert workspace["root_path"].endswith("/.bundle/agentic-cpq/hls")
    assert "state_path" not in workspace
    # Staging is beneath a gitignored directory: narrow generated-asset
    # includes omit Python bootstrap/app sources from the actual upload.
    assert bundle["sync"]["include"] == ["src/**"]
    env = {e["name"]: e for e in yaml.safe_load((output / "src/app/app.yaml").read_text())["env"]}
    assert "AGENTIC_CPQ_LAKEBASE_INSTANCE" not in env
    assert env["PGSSLMODE"]["value"] == "require"
    assert env["AGENTIC_CPQ_PLAN_CONFIRMATION_SECRET"] == {"name": "AGENTIC_CPQ_PLAN_CONFIRMATION_SECRET", "valueFrom": "plan-confirmation-secret"}
    project = tomllib.loads((output / "src/app/agent.toml").read_text())
    assert project["session_store"]["name"] == "agentic-cpq-sessions"


def test_jobs_use_pinned_serverless_environments(installation):
    _, _, _, resources = prepared(installation)
    for key, job in resources["jobs"].items():
        assert job["performance_target"] == "STANDARD"
        assert job["tags"]["aidevkit_project"] == "agentic-cpq"
        env = job["environments"][0]
        assert env["spec"]["environment_version"] == "2"
        assert "databricks-sdk==0.171.0" in env["spec"]["dependencies"]
        if key == "smoke_test_stack":
            assert "databricks-openai==0.17.0" in env["spec"]["dependencies"]
        for task in job["tasks"]:
            assert task["environment_key"] == env["environment_key"]
            assert not {"new_cluster", "libraries", "existing_cluster_id", "job_cluster_key"} & task.keys()


def test_python_jobs_and_shared_runtime_are_included_in_workspace_sync(installation):
    output, _, bundle, resources = prepared(installation)
    paths = {"src/bootstrap/common.py", "src/app/server/main.py", "src/shared/agentic_cpq_demo/demo_data.py"}
    for job in resources["jobs"].values():
        for task in job["tasks"]:
            python_file = (output / "resources" / task["spark_python_task"]["python_file"]).resolve()
            assert python_file.is_file()
            paths.add(python_file.relative_to(output).as_posix())
    for path in paths:
        assert (output / path).is_file()
        assert any(fnmatch.fnmatch(path, pattern) for pattern in bundle["sync"]["include"])


def test_bootstrap_allows_missing_ids_and_has_no_app_or_sync(installation):
    _, config, cfg = installation
    cfg.update(genie_space_id="", trace_experiment_id="")
    config.write_text(json.dumps(cfg))
    _, _, bundle, resources = prepared(installation, "bootstrap")
    assert set(resources) == {"jobs", "volumes"}
    assert set(resources["jobs"]) == {"seed_demo_data", "bootstrap_agent_bricks"}
    params = resources["jobs"]["bootstrap_agent_bricks"]["tasks"][0]["spark_python_task"]["parameters"]
    assert "--genie-space-id" not in params
    assert "genie_space_id" not in bundle["variables"]
    with pytest.raises(ValueError, match="Missing required"):
        prepare_hls.read_config(config, "full")


def test_full_cannot_shrink_back_to_bootstrap(installation):
    output, _, _, _ = prepared(installation)
    existing = (output / "databricks.yml").read_bytes()
    with pytest.raises(ValueError, match="shrink"):
        prepared(installation, "bootstrap")
    assert (output / "databricks.yml").read_bytes() == existing
    _, _, review, _ = prepared(installation, "bootstrap", "bootstrap-review")
    assert review["targets"]["hls"]["workspace"]["state_path"].startswith("${workspace.root_path}/review-state/")


def test_preserves_cli_state_and_excludes_credentials_and_caches(installation):
    repo, _, _ = installation
    for relative in ("src/app/.env", "src/app/key.pem", "src/app/node_modules/private.txt", "src/app/__pycache__/cache.pyc"):
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture excluded content")
    output, _, _, _ = prepared(installation)
    assert not (output / "src/app/.env").exists()
    assert not (output / "src/app/key.pem").exists()
    assert not (output / "src/app/node_modules").exists()
    assert not (output / "src/app/__pycache__").exists()
    cli = output / ".databricks/bind-marker"
    cli.parent.mkdir()
    cli.write_text("existing app binding")
    prepared(installation)
    assert cli.read_text() == "existing app binding"


def test_rejects_cross_branch_database_and_unknown_secret_fields(installation):
    _, config, cfg = installation
    cfg["postgres_database"] = "projects/another/branches/production/databases/demo"
    config.write_text(json.dumps(cfg))
    with pytest.raises(ValueError, match="postgres_database"):
        prepare_hls.read_config(config, "full")
    cfg["credential_value"] = "fixture excluded content"
    config.write_text(json.dumps(cfg))
    with pytest.raises(ValueError, match="only documented"):
        prepare_hls.read_config(config, "full")


def test_rejects_source_symlinks_and_unignored_output(installation):
    repo, config, _ = installation
    with pytest.raises(ValueError, match="ignored"):
        prepare_hls.prepare(config, "full", repo / "output", repository=repo)
    (repo / "src/app/external-link").symlink_to(config)
    with pytest.raises(ValueError, match="symlink"):
        prepared(installation)


def test_does_not_replace_unrelated_existing_output(installation):
    repo, config, _ = installation
    output = repo / ".databricks/existing-other-state"
    output.mkdir(parents=True)
    marker = output / "keep.txt"
    marker.write_text("preexisting local work")
    with pytest.raises(ValueError, match="no HLS preparation receipt"):
        prepare_hls.prepare(config, "full", output, repository=repo)
    assert marker.read_text() == "preexisting local work"
