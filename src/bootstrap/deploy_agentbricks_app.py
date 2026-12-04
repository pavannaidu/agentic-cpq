"""Deploy Agent Bricks into an existing CPQ app without changing its identity.

The pinned Agent Bricks CLI prefixes app names. This adapter uses its 0.11.0
provisioning clients and the Apps SDK to preserve an existing app and URL.
Default execution only reads configuration and workspace metadata; --deploy
creates stores/grants, uploads staged source, and starts a deployment.
An existing app with no deployment history requires --initial-deployment.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any

import yaml

REQUIRED_RESOURCES = frozenset({
    "lakebase", "agent-warehouse", "seller-genie-agent", "genie-guidance-volume",
    "quote-agent-model", "followup-model", "plan-confirmation-secret",
})
_EXCLUDED = frozenset({
    ".git", ".agentbricks", ".databricks", ".venv", "venv", "node_modules",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".DS_Store",
    "agent-bricks-migrate", ".claude", ".agent", ".agents", "uv.lock",
})
_SENSITIVE = re.compile(r"password|secret|token|credential|api[_-]?key", re.I)
_LOCAL_RUNTIME = "DATABRICKS_AGENTBRICKS_RUNTIME_STORE_LOCAL"


def _value(obj: dict, key: str, default=None):
    camel = key.split("_")[0] + "".join(part.title() for part in key.split("_")[1:])
    return obj.get(key, obj.get(camel, default))


def _clients(profile: str):
    if importlib.metadata.version("databricks-agentbricks") != "0.11.0":
        raise RuntimeError("This deployment adapter requires databricks-agentbricks==0.11.0.")
    from databricks_agentbricks.clients.api_client_provider import ApiClientProvider
    from databricks_agentbricks.clients.apps_client import AppsClient
    from databricks_agentbricks.clients.conversation_store_client import SessionStoreClient
    from databricks_agentbricks.clients.managed_runtime_store import get_or_create_backend
    from databricks_agentbricks.clients.tracing_client import TracingClient
    from databricks.sdk.service.apps import AppDeployment, AppDeploymentMode

    provider = ApiClientProvider(profile)
    apps = AppsClient(profile)
    return SimpleNamespace(
        provider=provider,
        apps=apps,
        sessions=SessionStoreClient(provider),
        tracing=TracingClient(provider, apps, profile),
        runtime_backend=get_or_create_backend,
        deployment=lambda path: AppDeployment(source_code_path=path, mode=AppDeploymentMode.SNAPSHOT),
    )


def read_project(source: Path) -> tuple[dict, dict]:
    project = tomllib.loads((source / "agent.toml").read_text())
    manifest = yaml.safe_load((source / "app.yaml").read_text())
    if project.get("agent", {}).get("framework") != "openai" or project["agent"].get("server") != "agentbricks":
        raise ValueError("The source must declare the OpenAI framework and Agent Bricks server.")
    if not project.get("session_store", {}).get("name") or not project.get("tracing", {}).get("experiment_name"):
        raise ValueError("agent.toml must bind a session store and tracing experiment.")
    if project.get("memory_store") or project.get("tools"):
        raise ValueError("This adapter supports CPQ's code-defined tools and session/tracing bindings only.")
    if not isinstance(manifest, dict) or not manifest.get("command"):
        raise ValueError("app.yaml must contain the app's startup command.")
    for entry in manifest.get("env", []):
        if not isinstance(entry, dict):
            raise ValueError("app.yaml env entries must be objects.")
        if entry.get("name") == _LOCAL_RUNTIME and str(entry.get("value", "")).lower() in {"true", "1", "yes", "on"}:
            raise ValueError("A deployed app cannot opt into a local Runtime Store.")
        if _SENSITIVE.search(str(entry.get("name", ""))) and entry.get("value"):
            raise ValueError(f"Use a resource valueFrom for sensitive environment entry {entry['name']}.")
    index = source / "static" / "index.html"
    if not index.is_file():
        raise ValueError("Build the frontend first: static/index.html is missing.")
    for relative in re.findall(r'(?:src|href)=[\"\'](/static/[^\"\']+)', index.read_text()):
        asset = source / relative.lstrip("/").split("?", 1)[0]
        if not asset.resolve().is_relative_to((source / "static").resolve()) or not asset.is_file():
            raise ValueError(f"Built frontend asset is missing or invalid: {relative}")
    return project, manifest


def _ignore(directory: str, names: list[str]) -> set[str]:
    ignored = {
        name for name in names
        if name in _EXCLUDED or name.startswith(".env") or name.endswith((".pyc", ".pem", ".key"))
    }
    for name in set(names) - ignored:
        if (Path(directory) / name).is_symlink():
            raise ValueError(f"Deployment source cannot contain symlinks: {Path(directory) / name}")
    return ignored


def stage_source(source: Path, target: Path, updates: dict[str, str]) -> None:
    if target.resolve().is_relative_to(source.resolve()):
        raise ValueError("The staging directory must be outside the source tree.")
    shutil.copytree(source, target, ignore=_ignore)
    _update_env(target, updates)


def _update_env(target: Path, updates: dict[str, str]) -> None:
    manifest = yaml.safe_load((target / "app.yaml").read_text())
    env = [entry for entry in manifest.get("env", []) if entry.get("name") != _LOCAL_RUNTIME]
    manifest["env"] = env
    by_name = {entry["name"]: entry for entry in env}
    for name, value in updates.items():
        entry = by_name.get(name)
        if entry is None:
            entry = {"name": name}
            env.append(entry)
        entry.pop("valueFrom", None)
        entry["value"] = value
    (target / "app.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False))


def _previous_source_paths(app: dict) -> set[str]:
    active = _value(app, "active_deployment", {}) or {}
    artifacts = _value(active, "deployment_artifacts", {}) or {}
    return {
        _value(app, "default_source_code_path"), _value(app, "source_code_path"),
        _value(active, "source_code_path"), _value(artifacts, "source_code_path"),
    } - {None, ""}


def _validate_initial_deployment(app: dict) -> None:
    """Fail closed if an explicit first deployment could replace existing work."""
    if (_value(app, "active_deployment") or _value(app, "pending_deployment")
            or _previous_source_paths(app)):
        raise ValueError("Initial deployment requires an undeployed app with no deployment records or previous source paths.")
    compute = _value(_value(app, "compute_status", {}) or {}, "state")
    if compute not in {"ACTIVE", "STOPPED"}:
        raise ValueError("Initial deployment requires idle ACTIVE or STOPPED app compute; an operation may be in progress.")
    state = _value(_value(app, "app_status", {}) or {}, "state")
    if state not in {None, "UNAVAILABLE", "STOPPED"}:
        raise ValueError("Initial deployment requires an undeployed app with no app operation in progress.")


def preflight(args, project: dict, manifest: dict, clients) -> dict:
    app = clients.apps.get(args.app)
    principal = _value(app, "service_principal_client_id")
    if _value(app, "name") != args.app or not isinstance(principal, str) or not principal.strip():
        raise ValueError("The existing app must return its name and service principal client ID.")
    resources = _value(app, "resources", [])
    if not isinstance(resources, list) or any(not isinstance(item, dict) for item in resources):
        raise ValueError("The app returned an invalid resources array.")
    names = {item.get("name") for item in resources}
    missing = REQUIRED_RESOURCES - names
    referenced = {entry["valueFrom"] for entry in manifest.get("env", []) if entry.get("valueFrom")}
    if missing or referenced - names:
        raise ValueError(f"Existing app is missing CPQ resources: {sorted(missing | (referenced - names))}")
    prior_paths = _previous_source_paths(app)
    if getattr(args, "initial_deployment", False):
        _validate_initial_deployment(app)
    elif not prior_paths:
        raise ValueError("The existing app has no previous source path to record for rollback.")
    destination = PurePosixPath(args.workspace_path)
    if not str(destination).startswith("/Workspace/") or ".." in destination.parts:
        raise ValueError("Use an absolute /Workspace/... upload path without '..'.")
    for prior in prior_paths:
        original = PurePosixPath(prior)
        if destination.is_relative_to(original) or original.is_relative_to(destination):
            raise ValueError("Use a distinct workspace path so the previous deployment source stays intact.")
    pending = _value(app, "pending_deployment", {}) or {}
    if _value(_value(pending, "status", {}) or {}, "state") == "IN_PROGRESS":
        raise ValueError("The app already has a deployment in progress.")
    clients.sessions.check_enabled()
    # 0.11's check_enabled intentionally only raises FEATURE_DISABLED. This
    # second read also fails preflight on authorization/network errors.
    clients.provider.get().list_session_stores(page_size=1)
    return app


def _backup(app: dict, target: Path, *, initial_deployment: bool = False) -> dict:
    """Record immutable source locators and selectors; never fetch vault values."""
    keys = (
        "name", "id", "url", "description", "service_principal_client_id", "resources",
        "default_source_code_path", "source_code_path", "compute_size",
        "compute_min_instances", "compute_max_instances", "user_api_scopes",
    )
    metadata = {key: _value(app, key) for key in keys if _value(app, key) is not None}
    active = _value(app, "active_deployment", {}) or {}
    previous = {
        key: _value(active, key) for key in
        ("deployment_id", "source_code_path", "deployment_artifacts", "mode", "create_time")
        if _value(active, key) is not None
    }
    rollback = {"app": metadata, "active_deployment": previous}
    if initial_deployment:
        rollback.update(initial_deployment=True, rollback_available=False)
    (target / "rollback.json").write_text(json.dumps(rollback, indent=2) + "\n")
    return rollback


def _wait_for_deploy_slot(
    apps, name: str, *, timeout_seconds: float = 600, poll_seconds: float = 5,
    sleep=None, monotonic=None, initial_deployment: bool = False,
) -> dict:
    """Wait for both Apps deployment slots, including a restart's active rollout.

    Agent Bricks 0.11 only checks pending_deployment. Apps can instead report
    the restarted deployment as active + IN_PROGRESS with no pending record.
    Failed deployments are terminal and may be replaced by our new source.
    """
    sleep, monotonic = sleep or time.sleep, monotonic or time.monotonic
    deadline = monotonic() + timeout_seconds
    while True:
        app = apps.get(name)
        if initial_deployment:
            _validate_initial_deployment(app)
        if _value(_value(app, "compute_status", {}) or {}, "state") != "ACTIVE":
            raise RuntimeError("The existing app compute is not ACTIVE; source was not deployed.")
        busy = any(
            _value(_value(_value(app, field, {}) or {}, "status", {}) or {}, "state") == "IN_PROGRESS"
            for field in ("active_deployment", "pending_deployment")
        )
        if not busy:
            return app
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise RuntimeError("The existing app deployment did not finish before the timeout; source was not deployed.")
        print("Waiting for the app's existing deployment to finish…", file=sys.stderr, flush=True)
        sleep(min(poll_seconds, remaining))


def run(args, *, clients=None, sync=None) -> dict[str, Any]:
    source = Path(args.source).resolve()
    project, manifest = read_project(source)
    clients = clients or _clients(args.profile)
    app = preflight(args, project, manifest, clients)
    initial_deployment = bool(getattr(args, "initial_deployment", False))
    plan = {
        "mode": "deploy" if args.deploy else "plan",
        "profile": args.profile,
        "workspace": clients.provider.get().host,
        "app": args.app,
        "url": _value(app, "url"),
        "source": str(source),
        "workspace_path": args.workspace_path,
        "session_store": project["session_store"]["name"],
        "tracing_experiment": project["tracing"]["experiment_name"],
        "preserved_resources": sorted(item["name"] for item in _value(app, "resources", [])),
        **({"initial_deployment": True, "rollback_available": False} if initial_deployment else {}),
    }
    if not args.deploy:
        return plan

    artifacts = Path(args.artifacts_dir).resolve() if args.artifacts_dir else Path(tempfile.mkdtemp(prefix="cpq-agentbricks-deploy-"))
    repository = next((parent for parent in (source, *source.parents) if (parent / ".git").exists()), None)
    if repository is not None and artifacts.is_relative_to(repository):
        raise ValueError("Use an artifacts directory outside the Git repository.")
    if args.artifacts_dir:
        artifacts.mkdir(parents=True, exist_ok=False)
    _backup(app, artifacts, initial_deployment=initial_deployment)
    staged = artifacts / "source"
    stage_source(source, staged, {})
    metadata_label = "Initial deployment metadata (no previous source to roll back)" if initial_deployment else "Rollback metadata"
    print(f"{metadata_label}: {artifacts / 'rollback.json'}", file=sys.stderr, flush=True)
    session = clients.sessions.reconcile(plan["session_store"])
    principal = _value(app, "service_principal_client_id")
    error = clients.sessions.grant(session.store_name, principal)
    if error:
        raise RuntimeError(f"Session-store grant failed: {error}")
    # The pinned helper validates the returned runtime owner, app name, and SP.
    backend = clients.runtime_backend(clients.provider.get(), args.app, principal)
    trace = clients.tracing.ensure_experiment(plan["tracing_experiment"])
    if trace is None or not trace.experiment_id:
        raise RuntimeError("The bound tracing experiment did not resolve.")
    error = clients.tracing.reconcile_app_resources(args.app, trace.experiment_id, trace.tables.otel_tables())
    if error:
        raise RuntimeError(f"Tracing grant failed: {error}")
    _update_env(staged, {
        "AGENTIC_CPQ_AGENT_RUNTIME": "agentbricks",
        "AGENT_SESSION_STORE": plan["session_store"],
        "MLFLOW_TRACKING_URI": "databricks",
        "MLFLOW_EXPERIMENT_ID": str(trace.experiment_id),
        "DATABRICKS_AGENTBRICKS_RUNTIME_STORE_LAKEBASE_BRANCH": backend.branch,
        "DATABRICKS_AGENTBRICKS_RUNTIME_STORE_DATABASE": backend.database_id,
        "DATABRICKS_AGENTBRICKS_RUNTIME_STORE_USERNAME": backend.username,
        "DATABRICKS_AGENTBRICKS_RUNTIME_STORE_SCHEMA": "databricks_agentkit_runtime",
    })
    latest = clients.apps.get(args.app)
    if _value(latest, "service_principal_client_id") != principal:
        raise RuntimeError("The app identity changed during deployment preparation.")
    if initial_deployment:
        _validate_initial_deployment(latest)
    if _value(_value(latest, "compute_status", {}) or {}, "state") == "STOPPED":
        clients.apps.start_no_wait(args.app)
    if sync is None:
        sync = lambda command: subprocess.run(command, check=True, stdout=sys.stderr)
    sync(["databricks", "sync", str(staged), args.workspace_path, "--profile", args.profile])
    clients.apps.wait_for_active(args.app)
    _wait_for_deploy_slot(clients.apps, args.app, initial_deployment=initial_deployment)
    deployment = clients.provider.get().workspace_client.apps.deploy(
        args.app, clients.deployment(args.workspace_path)
    ).response
    details = deployment.as_dict()
    return {
        **plan,
        "artifacts_dir": str(artifacts),
        "rollback": str(artifacts / "rollback.json"),
        "staged_source": str(staged),
        "deployment": details,
        "deployment_status": _value(_value(details, "status", {}) or {}, "state", "IN_PROGRESS"),
        "deployment_complete": _value(_value(details, "status", {}) or {}, "state") == "SUCCEEDED",
    }


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--app", required=True)
    parser.add_argument("--workspace-path", required=True)
    parser.add_argument("--source", default=str(Path(__file__).resolve().parents[1] / "app"))
    parser.add_argument("--artifacts-dir", help="New local directory for rollback metadata and staged source")
    parser.add_argument("--deploy", action="store_true", help="Provision and deploy; otherwise return a read-only plan")
    parser.add_argument("--initial-deployment", action="store_true", help="Explicitly permit the first deployment of an existing app with no deployment records or previous source paths")
    return parser.parse_args(argv)


if __name__ == "__main__":
    try:
        print(json.dumps(run(parse_args()), indent=2))
    except Exception as exc:
        print(f"Agent Bricks deployment failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
