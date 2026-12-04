from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "bootstrap"))
import deploy_agentbricks_app as deployer  # noqa: E402


WORKSPACE_FIXTURE_ROOT = os.environ.get(
    "AGENTIC_CPQ_TEST_WORKSPACE_ROOT", "/Workspace/Shared/agentic-cpq-fixtures",
).rstrip("/")


@pytest.fixture
def project(tmp_path):
    repository = tmp_path / "repo"
    source = repository / "src" / "app"
    source.mkdir(parents=True)
    (repository / ".git").mkdir()
    (repository / ".gitignore").write_text("src/app/static/\n")
    (source / "agent.toml").write_text(
        'schema_version = 1\n[agent]\nframework = "openai"\nserver = "agentbricks"\n'
        '[session_store]\nname = "cpq-sessions"\n[tracing]\nexperiment_name = "/Shared/cpq-traces"\n'
    )
    (source / "app.yaml").write_text(yaml.safe_dump({
        "command": ["python", "app.py"],
        "env": [
            {"name": "AGENTIC_CPQ_AGENT_MODEL", "valueFrom": "quote-agent-model"},
            {"name": "AGENTIC_CPQ_PLAN_CONFIRMATION_SECRET", "valueFrom": "plan-confirmation-secret"},
            {"name": "CUSTOM_SETTING", "value": "preserve me"},
            {"name": "AGENT_SESSION_STORE", "value": "old-store"},
        ],
    }))
    (source / "app.py").write_text("print('app')\n")
    (source / "static" / "assets").mkdir(parents=True)
    (source / "static" / "index.html").write_text('<script src="/static/assets/app-123.js"></script>')
    (source / "static" / "assets" / "app-123.js").write_text("console.log('built app');")
    for relative in (".env", ".env.local", "client/node_modules/pkg/index.js", "server/__pycache__/cached.pyc", ".agentbricks/deploy.log"):
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("must not upload")
    return SimpleNamespace(source=source, root=tmp_path, repository=repository)


def _args(project, **changes):
    return SimpleNamespace(**{
        "profile": "chosen-fevm",
        "app": "existing-cpq",
        "workspace_path": f"{WORKSPACE_FIXTURE_ROOT}/cpq-agentbricks-new",
        "source": str(project.source),
        "artifacts_dir": str(project.root / "artifacts"),
        "deploy": False,
        "initial_deployment": False,
        **changes,
    })


class Clients:
    def __init__(self, *, fail=None, compute="ACTIVE"):
        self.events = []
        self.fail = fail
        self.compute = compute
        self.metadata = {
            "name": "existing-cpq",
            "url": "https://existing-cpq.example.invalid",
            "service_principal_client_id": "original-app-principal",
            "client_secret": "DO-NOT-BACK-UP",
            "resources": [
                {"name": name, "reference": f"bound-{name}"}
                for name in sorted(deployer.REQUIRED_RESOURCES)
            ] + [{"name": "custom-resource", "reference": "preserve me"}],
            "active_deployment": {
                "deployment_id": "previous-deployment",
                "source_code_path": f"{WORKSPACE_FIXTURE_ROOT}/old-cpq",
                "deployment_artifacts": {"source_code_path": f"{WORKSPACE_FIXTURE_ROOT}/old-cpq-snapshot"},
                "env_vars": [{"name": "SECRET", "value": "DO-NOT-BACK-UP"}],
            },
        }
        api = SimpleNamespace(
            host="https://chosen-workspace.example.invalid",
            list_session_stores=self.probe,
            workspace_client=SimpleNamespace(apps=SimpleNamespace(deploy=self.deploy)),
        )
        self.provider = SimpleNamespace(get=lambda: api)
        self.apps = SimpleNamespace(
            get=self.get,
            start_no_wait=self.start,
            wait_for_active=self.wait,
            deployment_in_progress=lambda _app: False,
            wait_for_deployment=lambda _app: self.events.append("wait-prior"),
        )
        self.sessions = SimpleNamespace(
            check_enabled=lambda: self.record("session-check"),
            reconcile=lambda name: (self.record("session-reconcile") or SimpleNamespace(store_name=f"session-stores/{name}")),
            grant=lambda name, principal: self.grant(name, principal),
        )
        self.tracing = SimpleNamespace(
            ensure_experiment=lambda name: (
                self.record("trace-ensure") or
                SimpleNamespace(experiment_id="123", tables=SimpleNamespace(otel_tables=lambda: []))
            ),
            reconcile_app_resources=lambda *_args: self.trace_grant(),
        )
        self.deployment = lambda path: SimpleNamespace(source_code_path=path)
        self.synced = []

    def record(self, event):
        self.events.append(event)
        if self.fail == event:
            raise RuntimeError(f"failed {event}")

    def get(self, _app):
        self.record("app-get")
        return {**copy.deepcopy(self.metadata), "compute_status": {"state": self.compute}}

    def probe(self, **kwargs):
        assert kwargs == {"page_size": 1}
        self.record("session-probe")
        return {"session_stores": []}

    def grant(self, name, principal):
        assert name == "session-stores/cpq-sessions"
        assert principal == "original-app-principal"
        self.events.append("session-grant")
        return "grant denied" if self.fail == "session-grant" else None

    def runtime_backend(self, _api, app, principal):
        assert app == "existing-cpq"
        assert principal == "original-app-principal"
        self.record("runtime")
        return SimpleNamespace(branch="projects/managed/branches/main", database_id="runtime-db", username=principal)

    def trace_grant(self):
        self.events.append("trace-grant")
        return "grant denied" if self.fail == "trace-grant" else None

    def start(self, _app):
        self.record("start")
        self.compute = "ACTIVE"

    def wait(self, _app):
        self.record("wait-active")
        return False  # Installed API: no previous deployment is in progress.

    def sync(self, command):
        self.record("sync")
        self.synced.append(command)

    def deploy(self, app, deployment):
        self.record("deploy")
        assert app == "existing-cpq"
        assert deployment.source_code_path == f"{WORKSPACE_FIXTURE_ROOT}/cpq-agentbricks-new"
        return SimpleNamespace(response=SimpleNamespace(as_dict=lambda: {
            "deployment_id": "new-deployment", "status": {"state": "IN_PROGRESS"}
        }))


def _undeployed_clients(**kwargs):
    clients = Clients(**kwargs)
    clients.metadata.pop("active_deployment")
    clients.metadata["app_status"] = {"state": "UNAVAILABLE", "message": "App has not been deployed yet."}
    return clients


def test_cli_requires_explicit_initial_deployment_opt_in():
    required = ["--profile", "fixture", "--app", "existing-cpq", "--workspace-path", f"{WORKSPACE_FIXTURE_ROOT}/new-source"]
    assert deployer.parse_args(required).initial_deployment is False
    assert deployer.parse_args([*required, "--initial-deployment"]).initial_deployment is True


def test_undeployed_app_without_opt_in_still_requires_rollback_source(project):
    clients = _undeployed_clients()
    with pytest.raises(ValueError, match="previous source path.*rollback"):
        deployer.run(_args(project, deploy=True), clients=clients, sync=clients.sync)
    assert clients.events == ["app-get"]
    assert not (project.root / "artifacts").exists()


def test_explicit_initial_plan_accepts_unavailable_undeployed_app_without_mutations(project):
    clients = _undeployed_clients()
    result = deployer.run(_args(project, initial_deployment=True), clients=clients, sync=clients.sync)
    assert result["initial_deployment"] is True
    assert result["rollback_available"] is False
    assert result["mode"] == "plan"
    assert clients.events == ["app-get", "session-check", "session-probe"]
    assert not (project.root / "artifacts").exists()


@pytest.mark.parametrize("compute", ["ACTIVE", "STOPPED"])
def test_explicit_initial_deploy_records_honest_metadata_and_preserves_resources(project, compute):
    clients = _undeployed_clients(compute=compute)
    original_resources = copy.deepcopy(clients.metadata["resources"])
    result = deployer.run(_args(project, deploy=True, initial_deployment=True), clients=clients, sync=clients.sync)
    backup = json.loads(Path(result["rollback"]).read_text())
    assert backup["initial_deployment"] is True
    assert backup["rollback_available"] is False
    assert backup["active_deployment"] == {}
    assert "previous-deployment" not in json.dumps(backup)
    assert "FAILED" not in json.dumps(backup)
    assert clients.metadata["resources"] == original_resources
    assert clients.events.count("deploy") == 1
    assert result["deployment"]["deployment_id"] == "new-deployment"
    assert ("start" in clients.events) is (compute == "STOPPED")
    assert clients.events.index("session-probe") < clients.events.index("session-reconcile")


@pytest.mark.parametrize("metadata", [
    {"active_deployment": {"deployment_id": "existing", "status": {"state": "SUCCEEDED"}}},
    {"active_deployment": {"deployment_id": "existing", "status": {"state": "FAILED"}}},
    {"active_deployment": {"deployment_id": "existing", "status": {"state": "IN_PROGRESS"}}},
    {"pending_deployment": {"deployment_id": "existing", "status": {"state": "SUCCEEDED"}}},
    {"pending_deployment": {"deployment_id": "existing", "status": {"state": "FAILED"}}},
    {"pending_deployment": {"deployment_id": "existing", "status": {"state": "IN_PROGRESS"}}},
    {"default_source_code_path": f"{WORKSPACE_FIXTURE_ROOT}/previous-source"},
    {"source_code_path": f"{WORKSPACE_FIXTURE_ROOT}/previous-source"},
    {"active_deployment": {"deployment_artifacts": {"source_code_path": f"{WORKSPACE_FIXTURE_ROOT}/previous-snapshot"}}},
])
def test_initial_flag_never_bypasses_existing_deployment_or_source_history(project, metadata):
    clients = _undeployed_clients()
    clients.metadata.update(metadata)
    with pytest.raises(ValueError, match="undeployed app.*no deployment records or previous source paths"):
        deployer.run(_args(project, deploy=True, initial_deployment=True), clients=clients, sync=clients.sync)
    assert clients.events == ["app-get"]
    assert not (project.root / "artifacts").exists()


@pytest.mark.parametrize("resource", sorted(deployer.REQUIRED_RESOURCES))
def test_initial_deployment_still_requires_each_cpq_resource(project, resource):
    clients = _undeployed_clients()
    clients.metadata["resources"] = [item for item in clients.metadata["resources"] if item["name"] != resource]
    with pytest.raises(ValueError, match="missing CPQ resources"):
        deployer.run(_args(project, deploy=True, initial_deployment=True), clients=clients, sync=clients.sync)
    assert clients.events == ["app-get"]
    assert not (project.root / "artifacts").exists()


@pytest.mark.parametrize("failure", ["session-check", "session-probe"])
def test_initial_deployment_still_requires_sessions_and_session_read_access(project, failure):
    clients = _undeployed_clients(fail=failure)
    with pytest.raises(RuntimeError, match=f"failed {failure}"):
        deployer.run(_args(project, deploy=True, initial_deployment=True), clients=clients, sync=clients.sync)
    assert set(clients.events) <= {"app-get", "session-check", "session-probe"}
    assert not (project.root / "artifacts").exists()


@pytest.mark.parametrize("metadata", [
    {"name": "different-app"}, {"service_principal_client_id": None},
    {"service_principal_client_id": "  "}, {"service_principal_client_id": 123},
])
def test_initial_deployment_still_validates_app_identity(project, metadata):
    clients = _undeployed_clients()
    clients.metadata.update(metadata)
    with pytest.raises(ValueError, match="name and service principal"):
        deployer.run(_args(project, deploy=True, initial_deployment=True), clients=clients, sync=clients.sync)
    assert clients.events == ["app-get"]


@pytest.mark.parametrize("compute, app_state", [
    ("STARTING", "UNAVAILABLE"), ("STOPPING", "UNAVAILABLE"),
    ("ACTIVE", "STARTING"), ("ACTIVE", "RUNNING"),
])
def test_initial_deployment_rejects_in_progress_or_already_running_app_operations(project, compute, app_state):
    clients = _undeployed_clients(compute=compute)
    clients.metadata["app_status"] = {"state": app_state}
    with pytest.raises(ValueError, match="operation.*in progress"):
        deployer.run(_args(project, deploy=True, initial_deployment=True), clients=clients, sync=clients.sync)
    assert clients.events == ["app-get"]
    assert not (project.root / "artifacts").exists()


@pytest.mark.parametrize("workspace_path", ["relative/source", "/Workspace/Shared/../source"])
def test_initial_deployment_keeps_workspace_upload_path_validation(project, workspace_path):
    clients = _undeployed_clients()
    with pytest.raises(ValueError, match="absolute /Workspace"):
        deployer.run(_args(project, deploy=True, initial_deployment=True, workspace_path=workspace_path), clients=clients, sync=clients.sync)
    assert clients.events == ["app-get"]


@pytest.mark.parametrize("race_read", [2, 3])
def test_initial_deployment_rechecks_no_deployment_appeared_during_preparation(project, race_read):
    clients = _undeployed_clients()
    original_get = clients.apps.get
    reads = 0

    def get(name):
        nonlocal reads
        reads += 1
        app = original_get(name)
        if reads >= race_read:
            app["active_deployment"] = {"deployment_id": "concurrent-deployment", "status": {"state": "IN_PROGRESS"}}
        return app

    clients.apps.get = get
    with pytest.raises(ValueError, match="undeployed app.*no deployment records"):
        deployer.run(_args(project, deploy=True, initial_deployment=True), clients=clients, sync=clients.sync)
    assert "deploy" not in clients.events
    assert ("sync" in clients.events) is (race_read == 3)


def test_default_plan_reads_only_and_keeps_original_identity(project):
    clients = Clients()
    result = deployer.run(_args(project), clients=clients, sync=clients.sync)

    assert result["mode"] == "plan"
    assert result["app"] == "existing-cpq"
    assert result["workspace"] == "https://chosen-workspace.example.invalid"
    assert result["url"] == clients.metadata["url"]
    assert clients.events == ["app-get", "session-check", "session-probe"]
    assert not (project.root / "artifacts").exists()


@pytest.mark.parametrize("failure", ["resource", "session-check", "session-probe"])
def test_preflight_failure_prevents_all_mutations(project, failure):
    clients = Clients(fail=failure)
    if failure == "resource":
        clients.metadata["resources"] = []

    with pytest.raises((ValueError, RuntimeError)):
        deployer.run(_args(project, deploy=True), clients=clients, sync=clients.sync)

    assert set(clients.events) <= {"app-get", "session-check", "session-probe"}
    assert not (project.root / "artifacts").exists()


def test_deploy_stages_built_assets_preserves_env_and_backs_up_only_locators(project):
    clients = Clients(compute="STOPPED")
    original_manifest = (project.source / "app.yaml").read_text()
    original_resources = copy.deepcopy(clients.metadata["resources"])

    result = deployer.run(_args(project, deploy=True), clients=clients, sync=clients.sync)

    stage = Path(result["staged_source"])
    assert stage.is_relative_to(project.root / "artifacts")
    assert not stage.is_relative_to(project.repository)
    assert (stage / "static" / "assets" / "app-123.js").is_file()
    for relative in (".env", ".env.local", "client/node_modules", "server/__pycache__", ".agentbricks"):
        assert not (stage / relative).exists()
    env = {item["name"]: item for item in yaml.safe_load((stage / "app.yaml").read_text())["env"]}
    assert env["AGENTIC_CPQ_AGENT_MODEL"] == {"name": "AGENTIC_CPQ_AGENT_MODEL", "valueFrom": "quote-agent-model"}
    assert env["AGENTIC_CPQ_PLAN_CONFIRMATION_SECRET"]["valueFrom"] == "plan-confirmation-secret"
    assert env["CUSTOM_SETTING"]["value"] == "preserve me"
    assert env["AGENT_SESSION_STORE"]["value"] == "cpq-sessions"
    assert env["MLFLOW_EXPERIMENT_ID"]["value"] == "123"
    assert env["DATABRICKS_AGENTBRICKS_RUNTIME_STORE_USERNAME"]["value"] == "original-app-principal"
    assert clients.metadata["resources"] == original_resources
    assert (project.source / "app.yaml").read_text() == original_manifest
    backup = Path(result["rollback"]).read_text()
    assert "previous-deployment" in backup
    assert f"{WORKSPACE_FIXTURE_ROOT}/old-cpq-snapshot" in backup
    assert "custom-resource" in backup
    assert "DO-NOT-BACK-UP" not in backup
    assert clients.synced[0][2] == str(stage)
    assert clients.synced[0][-2:] == ["--profile", "chosen-fevm"]
    assert result["deployment_status"] == "IN_PROGRESS"
    assert result["deployment_complete"] is False
    assert clients.events.index("session-probe") < clients.events.index("session-reconcile")
    assert clients.events.index("trace-grant") < clients.events.index("sync") < clients.events.index("deploy")


@pytest.mark.parametrize("failure", ["session-grant", "runtime", "trace-grant"])
def test_failed_provisioning_or_grants_never_upload_or_deploy(project, failure):
    clients = Clients(fail=failure)
    with pytest.raises(RuntimeError):
        deployer.run(_args(project, deploy=True), clients=clients, sync=clients.sync)
    assert "sync" not in clients.events
    assert "deploy" not in clients.events
    assert "start" not in clients.events
    assert (project.root / "artifacts" / "rollback.json").is_file()


def test_nonactive_compute_never_starts_a_source_deployment(project):
    clients = Clients(compute="FAILED")
    with pytest.raises(RuntimeError, match="not ACTIVE"):
        deployer.run(_args(project, deploy=True), clients=clients, sync=clients.sync)
    assert "deploy" not in clients.events


def test_invalid_local_runtime_or_missing_built_asset_fails_before_workspace_calls(project):
    clients = Clients()
    path = project.source / "app.yaml"
    manifest = yaml.safe_load(path.read_text())
    manifest["env"].append({"name": "DATABRICKS_AGENTBRICKS_RUNTIME_STORE_LOCAL", "value": "true"})
    path.write_text(yaml.safe_dump(manifest))
    with pytest.raises(ValueError, match="local Runtime Store"):
        deployer.run(_args(project, deploy=True), clients=clients, sync=clients.sync)
    assert clients.events == []
    manifest["env"].pop()
    path.write_text(yaml.safe_dump(manifest))
    (project.source / "static" / "assets" / "app-123.js").unlink()
    with pytest.raises(ValueError, match="asset is missing"):
        deployer.run(_args(project, deploy=True), clients=clients, sync=clients.sync)
    assert clients.events == []


def test_existing_source_upload_path_is_never_overwritten(project):
    clients = Clients()
    with pytest.raises(ValueError, match="distinct workspace path"):
        deployer.run(
            _args(project, deploy=True, workspace_path=f"{WORKSPACE_FIXTURE_ROOT}/old-cpq/staging"),
            clients=clients,
            sync=clients.sync,
        )
    assert clients.events == ["app-get"]


def test_symlink_staging_failure_happens_before_resource_mutations(project):
    clients = Clients()
    (project.source / "external").symlink_to(project.repository)
    with pytest.raises(ValueError, match="symlinks"):
        deployer.run(_args(project, deploy=True), clients=clients, sync=clients.sync)
    assert clients.events == ["app-get", "session-check", "session-probe"]


@pytest.mark.parametrize("terminal_state", ["SUCCEEDED", "FAILED"])
def test_active_startup_rollout_with_no_pending_slot_finishes_before_new_deploy(
    project, monkeypatch, terminal_state
):
    clients = Clients()
    original_get = clients.apps.get
    slot_states = iter(["IN_PROGRESS", "IN_PROGRESS", terminal_state])
    observed = []

    def get(name):
        app = original_get(name)
        if "wait-active" in clients.events:
            state = next(slot_states)
            observed.append(state)
            app["active_deployment"]["status"] = {
                "state": state, "message": "Installing packages..."
            }
            app["pending_deployment"] = None
        return app

    def forbidden(_name):
        pytest.fail("The installed pending-only deployment helper cannot detect startup rollouts")

    clients.apps.get = get
    clients.apps.deployment_in_progress = forbidden
    clients.apps.wait_for_deployment = forbidden
    monkeypatch.setattr(deployer.time, "sleep", lambda _seconds: clients.events.append("slot-wait"))

    result = deployer.run(_args(project, deploy=True), clients=clients, sync=clients.sync)

    assert observed == ["IN_PROGRESS", "IN_PROGRESS", terminal_state]
    assert clients.events.count("slot-wait") == 2
    assert clients.events.index("deploy") > max(
        index for index, event in enumerate(clients.events) if event == "slot-wait"
    )
    assert result["deployment"]["deployment_id"] == "new-deployment"


def test_deployment_slot_wait_checks_pending_as_well_as_active():
    snapshots = iter([
        {
            "compute_status": {"state": "ACTIVE"},
            "active_deployment": {"status": {"state": "SUCCEEDED"}},
            "pending_deployment": {"status": {"state": "IN_PROGRESS"}},
        },
        {
            "compute_status": {"state": "ACTIVE"},
            "active_deployment": {"status": {"state": "SUCCEEDED"}},
            "pending_deployment": None,
        },
    ])
    sleeps = []
    ready = deployer._wait_for_deploy_slot(
        SimpleNamespace(get=lambda _name: next(snapshots)), "existing-cpq", sleep=sleeps.append
    )
    assert sleeps == [5]
    assert ready["pending_deployment"] is None


def test_deployment_slot_wait_is_bounded_without_replacing_in_progress_source():
    app = {
        "compute_status": {"state": "ACTIVE"},
        "active_deployment": {"status": {"state": "IN_PROGRESS"}},
        "pending_deployment": None,
    }
    clock = iter([0, 0, 3])
    sleeps = []
    with pytest.raises(RuntimeError, match="did not finish before the timeout"):
        deployer._wait_for_deploy_slot(
            SimpleNamespace(get=lambda _name: app),
            "existing-cpq",
            timeout_seconds=2,
            sleep=sleeps.append,
            monotonic=lambda: next(clock),
        )
    assert sleeps == [2]
