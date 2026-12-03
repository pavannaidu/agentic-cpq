"""Lifecycle orchestration and ownership checks without any remote API calls."""
from __future__ import annotations

import dataclasses
import importlib.util
import json
from pathlib import Path
import stat
import sys
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("cpq_lifecycle_test", ROOT / "setup/lifecycle.py")
lifecycle = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = lifecycle
assert SPEC.loader is not None
SPEC.loader.exec_module(lifecycle)


class FakeBackend:
    def __init__(self):
        self.events = []
        self.host = "https://synthetic-workspace.example.invalid"
        self.fail_full = False
        self.fail_cleanup = False

    def preflight(self, _cfg):
        self.events.append("preflight")
        return self.host

    def create(self, kind, cfg, _state):
        self.events.append(("create", kind))
        name = {
            "workspace": cfg.workspace_root,
            "database": cfg.database_resource,
            "scope": cfg.signing_scope,
            "experiment": cfg.experiment_name,
            "session": cfg.session_name,
        }[kind]
        if kind == "experiment" and _state.data.get("retained_experiment"):
            return dict(_state.data["retained_experiment"])
        return {"name": name, **({"id": "12345"} if kind == "experiment" else {})}

    def verify(self, kind, _cfg, _state):
        self.events.append(("verify", kind))

    def stage(self, _cfg, _state):
        self.events.append("stage")

    def deploy_bundle(self, _cfg, state, phase):
        # The durable phase must precede the deployment, even if it fails.
        assert json.loads(state.path.read_text())["phase"] == phase
        self.events.append(("deploy", phase))
        if phase == "full" and self.fail_full:
            raise RuntimeError("simulated deployment failure")

    def run_job(self, _cfg, _state, key):
        self.events.append(("job", key))

    def resolve_genie(self, cfg, _state):
        self.events.append("resolve_genie")
        return {"name": cfg.genie_title, "id": "fixture-genie"}

    def resolve_app(self, cfg, _state):
        self.events.append("resolve_app")
        return {"name": cfg.app, "principal": "fixture-principal", "url": "https://synthetic-app.example.invalid"}

    def wait_for_sync(self, _cfg, _state):
        self.events.append("wait_for_sync")

    def grant_postgres(self, _cfg, _state):
        self.events.append("grant_postgres")

    def deploy_runtime(self, _cfg, _state):
        self.events.append("deploy_runtime")

    def smoke(self, _cfg, _state):
        self.events.append("smoke")

    def preflight_teardown(self, _cfg, _state):
        self.events.append("preflight_teardown")

    def stop_and_delete_runtime(self, _cfg, _state):
        self.events.append("stop_and_delete_runtime")

    def cleanup_bundle(self, _cfg, _state):
        self.events.append("cleanup_bundle")
        if self.fail_cleanup:
            raise RuntimeError("simulated cleanup failure")

    def delete(self, kind, _cfg, _state):
        self.events.append(("delete", kind))

    def verify_removed(self, _cfg, _state):
        self.events.append("verify_removed")


@pytest.fixture
def installation(tmp_path):
    cfg = lifecycle.Config(
        install_id="fixture-123", profile="TEST", catalog="synthetic_catalog",
        warehouse_id="fixture-warehouse", postgres_branch="projects/fixture/branches/test",
        lakebase_instance="fixture-project", workspace_user="demo.user@example.invalid",
    )
    state = lifecycle.Manifest(tmp_path / "state", cfg)
    backend = FakeBackend()
    return lifecycle.Installer(cfg, state, backend)


def test_scoped_names_cannot_escape_the_installation(installation):
    cfg = installation.cfg
    assert len(cfg.app) <= 30
    assert cfg.schema == "cpq_fixture_123"
    assert cfg.reference_schema.endswith("cpq_ref")
    assert cfg.database_resource == cfg.postgres_branch + "/databases/cpq-fixture-123"
    assert cfg.workspace_root == f"/Workspace/Users/{cfg.workspace_user}/agentic-cpq-lifecycle/{cfg.install_id}"
    assert cfg.experiment_name == f"/Users/{cfg.workspace_user}/agentic-cpq-lifecycle/{cfg.install_id}/traces"
    for invalid in ["../shared", "Aaa", "x", "a" * 14, "demo/catalog"]:
        with pytest.raises(ValueError):
            dataclasses.replace(cfg, install_id=invalid)
    with pytest.raises(ValueError):
        dataclasses.replace(cfg, postgres_endpoint="projects/other/branches/test/endpoints/write")
    assert dataclasses.replace(cfg, postgres_role=cfg.postgres_branch + "/roles/demo-owner").postgres_role.endswith("/roles/demo-owner")
    for role in ["projects/other/branches/test/roles/demo-owner", "projects/fixture/branches/test-other/roles/demo-owner", "demo-owner"]:
        with pytest.raises(ValueError, match="postgres_role must belong"):
            dataclasses.replace(cfg, postgres_role=role)
    with pytest.raises(ValueError):
        dataclasses.replace(cfg, workspace_user="someone/else@example.invalid")


def test_setup_dry_run_never_calls_backend_or_writes_state(installation):
    result = installation.setup()
    assert result["external"]["catalog"] == installation.cfg.catalog
    assert result["owned_schemas"] == [installation.cfg.schema, installation.cfg.reference_schema]
    assert installation.backend.events == []
    assert not installation.state.path.exists()


def test_fresh_setup_orders_bootstrap_before_full_runtime_and_smoke(installation):
    result = installation.setup(apply=True)
    events = installation.backend.events
    assert result["status"] == "complete"
    assert installation.state.data["phase"] == "complete"
    assert events.index(("deploy", "bootstrap")) < events.index(("job", "seed_demo_data"))
    assert events.index(("job", "seed_demo_data")) < events.index(("job", "bootstrap_agent_bricks"))
    assert events.index("resolve_genie") < events.index(("deploy", "full"))
    assert events.index("wait_for_sync") < events.index("grant_postgres") < events.index("deploy_runtime")
    assert events[-2:] == [("job", "smoke_test_stack"), "smoke"]
    assert stat.S_IMODE(installation.state.path.stat().st_mode) == 0o600


def test_completed_setup_verifies_resources_and_never_redeploys_bootstrap(installation):
    installation.setup(apply=True)
    installation.backend.events.clear()
    installation.setup(apply=True)
    events = installation.backend.events
    assert not any(isinstance(event, tuple) and event[0] == "create" for event in events)
    assert ("verify", "database") in events
    assert ("deploy", "full") in events
    assert ("deploy", "bootstrap") not in events
    assert ("job", "seed_demo_data") not in events
    assert "resolve_genie" not in events


def test_failed_full_deployment_persists_phase_and_rerun_cannot_destroy_app_state(installation):
    installation.backend.fail_full = True
    with pytest.raises(RuntimeError, match="deployment failure"):
        installation.setup(apply=True)
    assert json.loads(installation.state.path.read_text())["phase"] == "full"
    assert "genie" in installation.state.data["resources"]
    installation.backend.fail_full = False
    installation.backend.events.clear()
    installation.setup(apply=True)
    assert ("deploy", "bootstrap") not in installation.backend.events
    assert ("deploy", "full") in installation.backend.events


def test_setup_rejects_wrong_workspace_before_resource_mutations(installation):
    installation.state.data["workspace_host"] = "https://another.example.invalid"
    with pytest.raises(ValueError, match="Workspace differs"):
        installation.setup(apply=True)
    assert installation.backend.events == ["preflight"]


def test_manifest_refuses_rebinding_existing_installation(installation):
    installation.state.save()
    rebound = dataclasses.replace(installation.cfg, catalog="another_catalog")
    with pytest.raises(ValueError, match="manifest/config mismatch"):
        lifecycle.Manifest(installation.state.directory, rebound)


@pytest.mark.parametrize("kind,name", [("database", "projects/shared/branches/main/databases/production"), ("workspace", "/Workspace/Shared"), ("app", "shared-app")])
def test_manifest_rejects_unscoped_resource_receipts(installation, kind, name):
    installation.state.data["resources"][kind] = {"name": name}
    with pytest.raises(ValueError, match="Unscoped"):
        installation.state.validate()


def test_manifest_rejects_unscoped_pipeline_receipt(installation):
    installation.state.data["pipelines"] = [{"id": "fixture-pipeline", "catalog": "shared", "source_schema": "production"}]
    with pytest.raises(ValueError, match="Unscoped sync pipeline"):
        installation.state.validate()


def test_teardown_dry_run_never_calls_backend(installation):
    result = installation.teardown()
    assert result["external_resources_preserved"] is True
    assert installation.backend.events == []
    assert not installation.state.path.exists()


def test_teardown_requires_exact_confirmation_before_remote_calls(installation):
    installation.state.save()
    with pytest.raises(ValueError, match="confirm-install-id"):
        installation.teardown(apply=True, confirm_install_id="other-install")
    assert installation.backend.events == []


def test_teardown_requires_saved_ownership_manifest(installation):
    with pytest.raises(ValueError, match="manifest is required"):
        installation.teardown(apply=True, confirm_install_id=installation.cfg.install_id)
    assert installation.backend.events == []


@pytest.mark.parametrize("phase", ["new", "bootstrap"])
def test_empty_saved_ledger_cannot_teardown_other_install_with_same_deterministic_names(installation, phase):
    # A second local ledger may have passed preflight and then found an existing
    # workspace for the same ID. It owns nothing, even though names match.
    installation.state.data.update(phase=phase, workspace_host=installation.backend.host)
    installation.state.save()
    assert installation.state.data["resources"] == {}
    installation.backend.preflight_teardown = lambda *_args: pytest.fail("unowned ledger reached teardown backend")
    result = installation.teardown(apply=True, confirm_install_id=installation.cfg.install_id)
    assert result["status"] == "removed"
    assert installation.backend.events == []
    assert json.loads(installation.state.path.read_text())["phase"] == "removed"
    # Repeated cleanup of that tombstone remains a local no-op.
    installation.teardown(apply=True, confirm_install_id=installation.cfg.install_id)
    assert installation.backend.events == []


@pytest.mark.parametrize("has_workspace,bundle_attempted", [(False, False), (False, True), (True, False)])
def test_runtime_teardown_requires_owned_workspace_and_bundle_attempt_before_any_app_lookup(installation, has_workspace, bundle_attempted):
    cfg, state = installation.cfg, installation.state
    if has_workspace:
        state.record("workspace", {"name": cfg.workspace_root})
    state.data["bundle_attempted"] = bundle_attempted
    backend = object.__new__(lifecycle.DatabricksBackend)
    backend.w = SimpleNamespace(apps=SimpleNamespace(
        get=lambda *_args: pytest.fail("app lookup attempted without both ownership prerequisites"),
    ))
    backend.stop_and_delete_runtime(cfg, state)


@pytest.mark.parametrize("summary_app", [None, {"id": "a-different-app"}])
def test_runtime_teardown_without_app_receipt_requires_matching_remote_bundle_state(installation, summary_app):
    import yaml
    cfg, state = installation.cfg, installation.state
    state.record("workspace", {"name": cfg.workspace_root})
    state.data["bundle_attempted"] = True
    bundle = state.directory / "bundle"
    bundle.mkdir()
    (bundle / "databricks.yml").write_text(yaml.safe_dump({"workspace": {"root_path": cfg.workspace_root + "/bundle"}}))
    calls = []
    app = SimpleNamespace(description=cfg.marker, service_principal_client_id="fixture-principal", url="https://synthetic-app.example.invalid")
    backend = object.__new__(lifecycle.DatabricksBackend)
    backend.w = SimpleNamespace(apps=SimpleNamespace(
        get=lambda name: calls.append(("get", name)) or app,
        stop=lambda *_args: pytest.fail("an app absent from this ledger's bundle state was stopped"),
    ))
    summary = {"resources": {"apps": {"seller_demo_app": summary_app}}} if summary_app else {}
    backend.cli = lambda _cfg, _state, *args: calls.append(("cli", args)) or json.dumps(summary)
    with pytest.raises(ValueError, match="bundle state does not own the app"):
        backend.stop_and_delete_runtime(cfg, state)
    assert calls == [("get", cfg.app), ("cli", ("summary", "--force-pull", "--output", "json"))]
    assert "app" not in state.data["resources"]


def test_runtime_teardown_rejects_unscoped_staged_bundle_before_summary_or_stop(installation):
    import yaml
    cfg, state = installation.cfg, installation.state
    state.record("workspace", {"name": cfg.workspace_root})
    state.data["bundle_attempted"] = True
    bundle = state.directory / "bundle"
    bundle.mkdir()
    (bundle / "databricks.yml").write_text(yaml.safe_dump({"workspace": {"root_path": "/Workspace/Shared/another-install"}}))
    backend = object.__new__(lifecycle.DatabricksBackend)
    backend.w = SimpleNamespace(apps=SimpleNamespace(
        get=lambda _name: SimpleNamespace(description=cfg.marker, service_principal_client_id="fixture-principal"),
        stop=lambda *_args: pytest.fail("app was stopped using unscoped bundle state"),
    ))
    backend.cli = lambda *_args: pytest.fail("remote summary queried using an unscoped bundle root")
    with pytest.raises(ValueError, match="not scoped to this owned workspace"):
        backend.stop_and_delete_runtime(cfg, state)
    assert "app" not in state.data["resources"]


def test_removed_verification_of_workspace_only_install_does_not_depend_on_unowned_names(installation):
    cfg, state = installation.cfg, installation.state
    state.record("workspace", {"name": cfg.workspace_root})
    calls = []

    class UnownedAPI:
        def __getattr__(self, name):
            pytest.fail(f"verification touched unreceipted resource API {name}")

    backend = object.__new__(lifecycle.DatabricksBackend)
    backend.w = SimpleNamespace(
        workspace=SimpleNamespace(get_status=lambda name: calls.append(name)),
        apps=UnownedAPI(), schemas=UnownedAPI(), postgres=UnownedAPI(), jobs=UnownedAPI(),
    )
    backend.agent = UnownedAPI()
    backend.sync_names = lambda *_args: pytest.fail("unattempted bundle's synced tables were inspected")
    backend.verify_removed(cfg, state)
    assert calls == [cfg.workspace_root]


@pytest.mark.parametrize("has_intent,matching_marker,recovered", [(False, True, False), (True, False, False), (True, True, True)])
def test_teardown_recovers_genie_only_with_creation_intent_and_this_ledgers_nonce(installation, has_intent, matching_marker, recovered):
    cfg, state = installation.cfg, installation.state
    state.record("workspace", {"name": cfg.workspace_root})
    state.data["workspace_host"] = installation.backend.host
    if has_intent:
        state.data["genie_intent"] = {"name": cfg.genie_title, "marker": state.genie_marker}

    class MissingResource(Exception):
        error_code = "NOT_FOUND"

    def missing_schema(_name):
        raise MissingResource()

    backend = object.__new__(lifecycle.DatabricksBackend)
    backend.w = SimpleNamespace(
        config=SimpleNamespace(host=installation.backend.host),
        schemas=SimpleNamespace(get=missing_schema),
        genie=SimpleNamespace(get_space=lambda _identity: SimpleNamespace(description=state.genie_marker if matching_marker else cfg.marker + " ledger=" + "b" * 32)),
    )
    backend.initialize_identity = lambda _cfg: None
    backend.verify = lambda *_args: None
    backend.genie_spaces = lambda _cfg: [SimpleNamespace(space_id="fixture-genie", title=cfg.genie_title)] if has_intent else pytest.fail("Genie inspected without recorded creation intent")
    backend.preflight_teardown(cfg, state)
    assert ("genie" in state.data["resources"]) is recovered
    if recovered:
        assert state.data["resources"]["genie"]["id"] == "fixture-genie"


def postgres_endpoint(cfg, *, writable=True, hostname="pg.synthetic.example.invalid", identity="write"):
    return SimpleNamespace(
        name=cfg.postgres_branch + "/endpoints/" + identity,
        spec=SimpleNamespace(endpoint_type=SimpleNamespace(value="ENDPOINT_TYPE_READ_WRITE" if writable else "ENDPOINT_TYPE_READ_ONLY")),
        status=SimpleNamespace(hosts=SimpleNamespace(host=hostname)),
    )


def postgres_backend(installation, endpoints):
    calls = []
    cfg = installation.cfg
    backend = object.__new__(lifecycle.DatabricksBackend)
    backend.w = SimpleNamespace(
        database=SimpleNamespace(get_database_instance=lambda *_args: pytest.fail("endpoint authentication must not depend on legacy instance discovery")),
        postgres=SimpleNamespace(
            list_endpoints=lambda branch: calls.append(("list", branch)) or endpoints,
            get_endpoint=lambda name: calls.append(("endpoint", name)) or next(endpoint for endpoint in endpoints if endpoint.name == name),
            create_database=lambda *_args, **_kwargs: pytest.fail("compatibility preflight created a database"),
        ),
    )
    return backend, calls


@pytest.mark.parametrize("explicit_endpoint", [False, True])
def test_postgres_compatibility_caches_existing_endpoint_without_legacy_instance_discovery(installation, explicit_endpoint):
    cfg = installation.cfg
    endpoint = postgres_endpoint(cfg)
    backend, calls = postgres_backend(installation, [endpoint, postgres_endpoint(cfg, writable=False, identity="read")])
    if explicit_endpoint:
        cfg = dataclasses.replace(cfg, postgres_endpoint=endpoint.name)
    assert backend.verify_postgres_compatibility(cfg) is endpoint
    assert backend.endpoint is endpoint
    assert calls == [("endpoint", endpoint.name) if explicit_endpoint else ("list", cfg.postgres_branch)]


def test_postgres_endpoint_authentication_supports_installation_without_legacy_instance(installation):
    values = dataclasses.asdict(installation.cfg)
    values.pop("lakebase_instance")
    cfg = lifecycle.Config(**values)
    assert cfg.lakebase_instance == ""
    endpoint = postgres_endpoint(cfg)
    backend, calls = postgres_backend(installation, [endpoint])
    assert backend.verify_postgres_compatibility(cfg) is endpoint
    assert calls == [("list", cfg.postgres_branch)]


@pytest.mark.parametrize("status_type", ["ENDPOINT_TYPE_READ_WRITE", "ENDPOINT_TYPE_READ_ONLY", None])
def test_postgres_compatibility_reads_status_endpoint_type_when_spec_is_absent(installation, status_type):
    endpoint = postgres_endpoint(installation.cfg)
    endpoint.spec = None
    if status_type is not None:
        endpoint.status.endpoint_type = SimpleNamespace(value=status_type)
    backend, _calls = postgres_backend(installation, [endpoint])
    if status_type == "ENDPOINT_TYPE_READ_WRITE":
        assert backend.verify_postgres_compatibility(installation.cfg) is endpoint
    else:
        with pytest.raises(ValueError, match="one existing read/write postgres_endpoint"):
            backend.verify_postgres_compatibility(installation.cfg)


@pytest.mark.parametrize("endpoint_count", [0, 2])
def test_postgres_compatibility_rejects_missing_or_ambiguous_read_write_endpoint(installation, endpoint_count):
    cfg = installation.cfg
    endpoints = [postgres_endpoint(cfg, identity=f"write-{number}") for number in range(endpoint_count)]
    endpoints.append(postgres_endpoint(cfg, writable=False, identity="read"))
    backend, calls = postgres_backend(installation, endpoints)
    with pytest.raises(ValueError, match="one existing read/write postgres_endpoint"):
        backend.verify_postgres_compatibility(cfg)
    assert calls == [("list", cfg.postgres_branch)]
    assert not hasattr(backend, "endpoint")


def test_postgres_compatibility_rejects_explicit_read_only_endpoint(installation):
    cfg = installation.cfg
    endpoint = postgres_endpoint(cfg, writable=False, identity="read")
    backend, _calls = postgres_backend(installation, [endpoint])
    with pytest.raises(ValueError, match="one existing read/write postgres_endpoint"):
        backend.verify_postgres_compatibility(dataclasses.replace(cfg, postgres_endpoint=endpoint.name))
    assert not hasattr(backend, "endpoint")


@pytest.mark.parametrize("endpoint_hostname", ["", None])
def test_postgres_missing_hostname_fails_setup_before_remote_creates_or_ownership(installation, endpoint_hostname):
    cfg = installation.cfg
    backend, _calls = postgres_backend(installation, [postgres_endpoint(cfg, hostname=endpoint_hostname)])
    backend.initialize_identity = lambda _cfg: None
    backend.w.catalogs = SimpleNamespace(get=lambda _name: None)
    backend.w.warehouses = SimpleNamespace(get=lambda _identity: None)
    backend.w.postgres.get_branch = lambda _name: None
    backend.create = lambda *_args: pytest.fail("setup created a resource after failed compatibility check")
    with pytest.raises(ValueError):
        lifecycle.Installer(cfg, installation.state, backend).setup(apply=True)
    assert installation.state.data["resources"] == {}
    assert not installation.state.path.exists()
    assert not hasattr(backend, "endpoint")


def test_teardown_deletes_runtime_before_app_identity_and_database(installation):
    installation.setup(apply=True)
    installation.backend.events.clear()
    result = installation.teardown(apply=True, confirm_install_id=installation.cfg.install_id)
    events = installation.backend.events
    assert result["status"] == "removed"
    assert events.index("stop_and_delete_runtime") < events.index(("delete", "session")) < events.index("cleanup_bundle")
    assert events.index("cleanup_bundle") < events.index(("delete", "database"))
    assert events[-1] == "verify_removed"
    assert installation.state.data["phase"] == "removed"
    assert installation.state.data["resources"] == {}


def test_failed_teardown_keeps_receipts_for_safe_retry(installation):
    installation.setup(apply=True)
    before = json.loads(installation.state.path.read_text())
    installation.backend.fail_cleanup = True
    with pytest.raises(RuntimeError, match="cleanup failure"):
        installation.teardown(apply=True, confirm_install_id=installation.cfg.install_id)
    after = json.loads(installation.state.path.read_text())
    assert after["resources"] == before["resources"]
    assert after["phase"] != "removed"
    assert ("delete", "database") not in installation.backend.events


def test_external_secret_scope_is_never_owned_or_deleted(tmp_path, installation):
    cfg = dataclasses.replace(installation.cfg, secret_scope="platform-managed")
    state = lifecycle.Manifest(tmp_path / "external-state", cfg)
    backend = FakeBackend()
    installer = lifecycle.Installer(cfg, state, backend)
    installer.setup(apply=True)
    assert "scope" not in state.data["resources"]
    assert ("create", "scope") not in backend.events
    installer.teardown(apply=True, confirm_install_id=cfg.install_id)
    assert ("delete", "scope") not in backend.events
    state.data["resources"]["scope"] = {"name": cfg.signing_scope}
    with pytest.raises(ValueError, match="external secret scope"):
        state.validate()


def test_installation_lock_rejects_concurrent_operation_and_releases(tmp_path):
    directory = tmp_path / "local-ledger"
    with lifecycle.installation_lock(directory):
        with pytest.raises(RuntimeError, match="Another lifecycle command"):
            with lifecycle.installation_lock(directory):
                pytest.fail("concurrent operation acquired the installation lock")
    with lifecycle.installation_lock(directory):
        pass


@pytest.mark.parametrize("receipt", [{"name": "/Shared/another-install/traces", "id": "12345"}, {"name": None, "id": "12345"}, {"name": "matching-name", "id": "non-numeric"}])
def test_retained_experiment_receipt_must_be_scoped_and_have_numeric_identity(installation, receipt):
    installation.state.data["retained_experiment"] = receipt
    with pytest.raises(ValueError, match="Unscoped retained experiment"):
        installation.state.validate()


def test_teardown_tombstone_keeps_exact_experiment_receipt_for_rebuild(installation):
    installation.setup(apply=True)
    receipt = dict(installation.state.data["resources"]["experiment"])
    installation.teardown(apply=True, confirm_install_id=installation.cfg.install_id)
    state = lifecycle.Manifest(installation.state.directory, installation.cfg)
    assert state.data["retained_experiment"] == receipt
    assert state.data["resources"] == {}
    assert state.data["phase"] == "removed"
    installation.backend.events.clear()
    rebuilt = lifecycle.Installer(installation.cfg, state, installation.backend)
    rebuilt.setup(apply=True)
    assert state.data["resources"]["experiment"] == receipt
    assert ("deploy", "bootstrap") in installation.backend.events
    assert state.data["phase"] == "complete"


def test_rebuild_restores_only_the_exact_recorded_deleted_experiment(installation):
    cfg, state = installation.cfg, installation.state
    receipt = {"name": cfg.experiment_name, "id": "12345"}
    state.data["retained_experiment"] = receipt
    calls = []
    backend = object.__new__(lifecycle.DatabricksBackend)
    backend.w = SimpleNamespace(experiments=SimpleNamespace(
        get_experiment=lambda identity: calls.append(("get", identity)) or SimpleNamespace(experiment=SimpleNamespace(name=cfg.experiment_name, lifecycle_stage="deleted")),
        restore_experiment=lambda identity: calls.append(("restore", identity)),
    ))
    assert backend.create("experiment", cfg, state) == receipt
    assert calls == [("get", "12345"), ("restore", "12345")]


@pytest.mark.parametrize("name,lifecycle_stage", [("/Shared/unrelated/traces", "deleted"), ("correct", "active")])
def test_rebuild_refuses_changed_retained_experiment(installation, name, lifecycle_stage):
    cfg, state = installation.cfg, installation.state
    state.data["retained_experiment"] = {"name": cfg.experiment_name, "id": "12345"}
    backend = object.__new__(lifecycle.DatabricksBackend)
    backend.w = SimpleNamespace(experiments=SimpleNamespace(
        get_experiment=lambda _identity: SimpleNamespace(experiment=SimpleNamespace(name=cfg.experiment_name if name == "correct" else name, lifecycle_stage=lifecycle_stage)),
        restore_experiment=lambda _identity: pytest.fail("unverified experiment was restored"),
    ))
    with pytest.raises(ValueError, match="identity/state mismatch"):
        backend.create("experiment", cfg, state)


def rendered_bundle(installation, phase):
    state = installation.state
    state.record("experiment", {"name": installation.cfg.experiment_name, "id": "12345"})
    state.record("genie", {"name": installation.cfg.genie_title, "id": "fixture-genie"})
    (state.directory / "bundle").mkdir(exist_ok=True)
    backend = object.__new__(lifecycle.DatabricksBackend)
    backend.repository = ROOT
    return backend.render_bundle(installation.cfg, state, phase)


def test_bootstrap_bundle_excludes_app_and_sync_resources(installation):
    bundle = rendered_bundle(installation, "bootstrap")
    assert set(bundle["resources"]) == {"schemas", "volumes", "jobs"}
    assert set(bundle["resources"]["jobs"]) == {"seed_demo_data", "bootstrap_agent_bricks"}
    assert "apps" not in bundle["resources"]
    assert "postgres_synced_tables" not in bundle["resources"]


def test_full_bundle_uses_scoped_resources_bindings_and_ownership_markers(installation):
    cfg = installation.cfg
    bundle = rendered_bundle(installation, "full")
    values = bundle["targets"]["install"]["variables"]
    assert bundle["bundle"]["name"] == cfg.app
    assert bundle["workspace"]["root_path"] == cfg.workspace_root + "/bundle"
    assert set(bundle["targets"]) == {"install"}
    assert "include" not in bundle
    assert values["catalog"] == cfg.catalog
    assert values["schema"] == cfg.schema
    assert values["reference_schema"] == cfg.reference_schema
    assert values["postgres_database"] == cfg.database_resource
    assert values["postgres_branch"] == cfg.postgres_branch
    assert values["lakebase_database"] == cfg.database_name
    assert values["warehouse_id"] == cfg.warehouse_id
    assert values["plan_confirmation_secret_scope"] == cfg.signing_scope
    assert values["plan_confirmation_secret_key"] == cfg.secret_key
    assert values["genie_space_id"] == "fixture-genie"
    for schema in bundle["resources"]["schemas"].values():
        assert schema["properties"][lifecycle.OWNER_PROPERTY] == cfg.install_id
    for job in bundle["resources"]["jobs"].values():
        assert job["tags"][lifecycle.OWNER_PROPERTY] == cfg.install_id
        assert job["name"].startswith(cfg.app + " · ")
        assert "permissions" not in job
        for task in job["tasks"]:
            assert task["spark_python_task"]["python_file"].startswith("./src/bootstrap/")
    assert bundle["resources"]["postgres_synced_tables"]
    app = bundle["resources"]["apps"]["seller_demo_app"]
    assert app["description"] == cfg.marker
    assert app["source_code_path"] == "./src/app"
    app_resources = {item["name"]: item for item in app["resources"]}
    assert app_resources["plan-confirmation-secret"]["secret"] == {
        "scope": "${var.plan_confirmation_secret_scope}", "key": "${var.plan_confirmation_secret_key}", "permission": "READ",
    }
    assert app_resources["quote-agent-model"]["serving_endpoint"]["name"] == cfg.quote_model
    assert app_resources["followup-model"]["serving_endpoint"]["name"] == cfg.followup_model


def test_staging_preserves_runtime_secret_reference_and_excludes_unwired_prototypes(tmp_path, installation):
    import yaml
    repository = tmp_path / "minimal-repository"
    app_directory = repository / "src/app"
    (app_directory / "server/sql").mkdir(parents=True)
    (repository / "resources").mkdir()
    (app_directory / "app.yaml").write_text((ROOT / "src/app/app.yaml").read_text())
    (app_directory / "server/business_rules.py").write_text("unwired prototype")
    (app_directory / "server/sql/evaluate_quote_checks_v1.sql").write_text("unwired prototype")
    (app_directory / "server/main.py").write_text("application")
    (app_directory / ".env.local").write_text("local-only configuration")
    backend = object.__new__(lifecycle.DatabricksBackend)
    backend.repository = repository
    backend.command = lambda *_args, **_kwargs: ""
    backend.endpoint = postgres_endpoint(installation.cfg)
    installation.state.directory.mkdir(parents=True)
    backend.stage(installation.cfg, installation.state)
    staged = installation.state.directory / "bundle/src/app"
    env = {entry["name"]: entry for entry in yaml.safe_load((staged / "app.yaml").read_text())["env"]}
    assert env["AGENTIC_CPQ_PLAN_CONFIRMATION_SECRET"] == {
        "name": "AGENTIC_CPQ_PLAN_CONFIRMATION_SECRET", "valueFrom": "plan-confirmation-secret",
    }
    assert env["AGENTIC_CPQ_MANAGER_EMAILS"]["value"] == installation.cfg.manager_emails
    assert env["AGENTIC_CPQ_VP_EMAILS"]["value"] == installation.cfg.vp_emails
    assert env["AGENTIC_CPQ_LAKEBASE_INSTANCE"]["value"] == installation.cfg.lakebase_instance
    assert env["AGENTIC_CPQ_POSTGRES_ENDPOINT"]["value"] == backend.endpoint.name
    assert not (staged / "server/business_rules.py").exists()
    assert not (staged / "server/sql/evaluate_quote_checks_v1.sql").exists()
    assert not (staged / ".env.local").exists()
    assert (staged / "server/main.py").exists()
    agent = (staged / "agent.toml").read_text()
    assert installation.cfg.session_name in agent
    assert installation.cfg.experiment_name in agent
