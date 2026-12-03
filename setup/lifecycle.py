"""Scoped CPQ installation lifecycle. Nothing remote changes without --apply.

Shared platform prerequisites are inputs, never teardown targets. Every owned
resource is recorded in an install-specific local manifest before the next step.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import dataclasses
import json
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import time
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
OWNER_PROPERTY = "agentic_cpq_install_id"


@dataclasses.dataclass(frozen=True)
class Config:
    install_id: str
    profile: str
    catalog: str
    warehouse_id: str
    postgres_branch: str
    workspace_user: str
    lakebase_instance: str = ""
    postgres_endpoint: str = ""
    postgres_role: str = ""
    secret_scope: str = ""
    secret_key: str = "quote-confirmation"
    manager_emails: str = ""
    vp_emails: str = ""
    quote_model: str = "databricks-gpt-5-6-terra"
    followup_model: str = "databricks-gpt-5-6-luna"
    spark_version: str = "15.4.x-scala2.12"
    node_type: str = "i3.xlarge"

    def __post_init__(self):
        if not re.fullmatch(r"[a-z][a-z0-9-]{2,12}", self.install_id):
            raise ValueError("install_id must be 3–13 lowercase letters/digits/hyphens, starting with a letter")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", self.catalog):
            raise ValueError("catalog must be one catalog identifier")
        if not re.fullmatch(r"projects/[a-z0-9-]+/branches/[a-z0-9-]+", self.postgres_branch):
            raise ValueError("postgres_branch must be an existing projects/.../branches/... resource")
        if not self.profile or not self.warehouse_id:
            raise ValueError("profile and warehouse_id are required external bindings")
        if not re.fullmatch(r"[A-Za-z0-9_.@+-]+", self.workspace_user):
            raise ValueError("workspace_user must be the deployment identity's username")
        if self.postgres_endpoint and not self.postgres_endpoint.startswith(self.postgres_branch + "/endpoints/"):
            raise ValueError("postgres_endpoint must belong to the supplied external branch")
        if self.postgres_role and not self.postgres_role.startswith(self.postgres_branch + "/roles/"):
            raise ValueError("postgres_role must belong to the supplied external branch")
        if not re.fullmatch(r"[A-Za-z0-9_.@-]+", self.secret_key):
            raise ValueError("invalid secret key name")
        if self.secret_scope and not re.fullmatch(r"[A-Za-z0-9_.@-]+", self.secret_scope):
            raise ValueError("invalid external secret scope name")

    @property
    def app(self): return f"agentic-cpq-{self.install_id}"
    @property
    def schema(self): return "cpq_" + self.install_id.replace("-", "_")
    @property
    def reference_schema(self): return self.schema + "_cpq_ref"
    @property
    def database_name(self): return self.schema
    @property
    def database_resource(self): return self.postgres_branch + "/databases/cpq-" + self.install_id
    @property
    def signing_scope(self): return self.secret_scope or self.app + "-signing"
    @property
    def workspace_root(self): return f"/Workspace/Users/{self.workspace_user}/agentic-cpq-lifecycle/{self.install_id}"
    @property
    def experiment_name(self): return self.workspace_root.removeprefix("/Workspace") + "/traces"
    @property
    def session_name(self): return self.app + "-sessions"
    @property
    def genie_title(self): return self.app + "-genie-install"
    @property
    def marker(self): return f"agentic-cpq lifecycle install={self.install_id}"


def _dict(value):
    if hasattr(value, "as_dict"): return value.as_dict()
    return dict(value) if isinstance(value, dict) else vars(value)


def _missing(exc):
    return getattr(exc, "error_code", "") in {"NOT_FOUND", "RESOURCE_DOES_NOT_EXIST"} or type(exc).__name__ in {"NotFound", "ResourceDoesNotExist"}


@contextmanager
def installation_lock(directory):
    """Prevent two local CLI operations mutating one ownership ledger."""
    import fcntl
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "operation.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Another lifecycle command is using this installation") from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


class Manifest:
    def __init__(self, directory: Path, config: Config):
        self.directory, self.path, self.config = directory, directory / "ownership.json", config
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {
            "version": 1, "install_id": config.install_id, "config": dataclasses.asdict(config),
            "phase": "new", "resources": {}, "workspace_host": "", "ownership_token": secrets.token_hex(16),
        }
        if self.data.get("version") != 1 or self.data.get("config") != dataclasses.asdict(config):
            raise ValueError("Ownership manifest/config mismatch; refusing to adopt another installation")
        self.validate()

    def save(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.data, indent=2) + "\n")
        temporary.chmod(0o600)
        temporary.replace(self.path)

    def record(self, kind: str, resource: dict):
        self.data["resources"][kind] = resource
        self.validate()
        self.save()

    @property
    def genie_marker(self):
        return self.config.marker + " ledger=" + self.data["ownership_token"]

    def validate(self):
        cfg = self.config
        expected = {"database": cfg.database_resource, "workspace": cfg.workspace_root,
                    "scope": cfg.signing_scope, "experiment": cfg.experiment_name,
                    "session": cfg.session_name, "app": cfg.app, "genie": cfg.genie_title}
        resources = self.data.get("resources", {})
        if not isinstance(resources, dict) or set(resources) - set(expected):
            raise ValueError("Unknown resource in ownership manifest")
        for kind, value in resources.items():
            if not isinstance(value, dict) or value.get("name") != expected[kind]:
                raise ValueError(f"Unscoped {kind} resource in ownership manifest")
            if kind == "scope" and cfg.secret_scope:
                raise ValueError("An external secret scope must never be recorded as owned")
        for pipeline in self.data.get("pipelines", []):
            if pipeline.get("source_schema") != cfg.reference_schema or pipeline.get("catalog") != cfg.catalog:
                raise ValueError("Unscoped sync pipeline in ownership manifest")
        retained = self.data.get("retained_experiment")
        if retained and (retained.get("name") != cfg.experiment_name or not str(retained.get("id", "")).isdigit()):
            raise ValueError("Unscoped retained experiment in ownership manifest")
        token = self.data.get("ownership_token", "")
        if not re.fullmatch(r"[a-f0-9]{32}", token): raise ValueError("Invalid ownership ledger token")
        intent = self.data.get("genie_intent")
        if intent and intent != {"name": cfg.genie_title, "marker": self.genie_marker}:
            raise ValueError("Unscoped Genie creation intent")


class Installer:
    def __init__(self, config: Config, manifest: Manifest, backend):
        self.cfg, self.state, self.backend = config, manifest, backend

    def plan(self):
        return {"install_id": self.cfg.install_id, "app": self.cfg.app,
                "owned_schemas": [self.cfg.schema, self.cfg.reference_schema],
                "owned_database": self.cfg.database_resource,
                "external": {"catalog": self.cfg.catalog, "warehouse": self.cfg.warehouse_id,
                             "postgres_branch": self.cfg.postgres_branch,
                             "model_endpoints": [self.cfg.quote_model, self.cfg.followup_model],
                             "secret_scope": self.cfg.secret_scope or None},
                "phases": ["preflight", "build", "bootstrap sources and Genie", "full DAB app/sync", "runtime and smoke"]}

    def setup(self, *, apply=False):
        if not apply: return self.plan()
        host = self.backend.preflight(self.cfg)
        if self.state.data["workspace_host"] not in {"", host}:
            raise ValueError("Workspace differs from recorded installation")
        self.state.data["workspace_host"] = host
        self.state.save()
        for kind in ["workspace", "database", "scope", "experiment", "session"]:
            if kind == "scope" and self.cfg.secret_scope: continue
            if kind not in self.state.data["resources"]:
                self.state.record(kind, self.backend.create(kind, self.cfg, self.state))
            else:
                self.backend.verify(kind, self.cfg, self.state)
        self.backend.stage(self.cfg, self.state)
        # Never replace full bundle state with a bootstrap-only resource set.
        if self.state.data["phase"] not in {"full", "complete"}:
            self.state.data["phase"] = "bootstrap"
            self.state.save()
            self.backend.deploy_bundle(self.cfg, self.state, "bootstrap")
            self.backend.run_job(self.cfg, self.state, "seed_demo_data")
            self.state.data["genie_intent"] = {"name": self.cfg.genie_title, "marker": self.state.genie_marker}
            self.state.save()
            self.backend.run_job(self.cfg, self.state, "bootstrap_agent_bricks")
            self.state.record("genie", self.backend.resolve_genie(self.cfg, self.state))
        self.state.data["phase"] = "full"
        self.state.save()
        self.backend.deploy_bundle(self.cfg, self.state, "full")
        self.state.record("app", self.backend.resolve_app(self.cfg, self.state))
        self.backend.wait_for_sync(self.cfg, self.state)
        self.backend.run_job(self.cfg, self.state, "grant_app_access")
        self.backend.grant_postgres(self.cfg, self.state)
        self.backend.deploy_runtime(self.cfg, self.state)
        self.backend.run_job(self.cfg, self.state, "smoke_test_stack")
        self.backend.smoke(self.cfg, self.state)
        self.state.data["phase"] = "complete"
        self.state.save()
        return {**self.plan(), "status": "complete", "url": self.state.data["resources"]["app"].get("url")}

    def teardown(self, *, apply=False, confirm_install_id=""):
        self.state.validate()
        if not apply: return {"install_id": self.cfg.install_id, "would_delete": self.state.data["resources"], "external_resources_preserved": True}
        if confirm_install_id != self.cfg.install_id:
            raise ValueError("Teardown requires --confirm-install-id matching this exact installation")
        if not self.state.path.exists(): raise ValueError("Ownership manifest is required for teardown")
        if self.state.data["phase"] == "removed" and not self.state.data["resources"]:
            return {"install_id": self.cfg.install_id, "status": "removed", "external_resources_preserved": True}
        if not self.state.data["resources"] and not self.state.data.get("bundle_attempted"):
            # A failed preflight never acquired ownership. Deterministic names
            # alone cannot authorize touching an installation in another ledger.
            self.state.data["phase"] = "removed"; self.state.save()
            return {"install_id": self.cfg.install_id, "status": "removed", "external_resources_preserved": True}
        self.backend.preflight_teardown(self.cfg, self.state)
        # Runtime data requires the still-existing app service principal.
        self.backend.stop_and_delete_runtime(self.cfg, self.state)
        if "session" in self.state.data["resources"]:
            self.backend.delete("session", self.cfg, self.state)
        self.backend.cleanup_bundle(self.cfg, self.state)
        for kind in ["genie", "experiment", "database", "scope", "workspace"]:
            if kind in self.state.data["resources"]:
                self.backend.delete(kind, self.cfg, self.state)
        self.backend.verify_removed(self.cfg, self.state)
        # MLflow retains deleted experiments and their audit data. Keep this exact
        # owned ID so a later setup can restore it instead of adopting by name.
        if "experiment" in self.state.data["resources"]:
            self.state.data["retained_experiment"] = self.state.data["resources"]["experiment"]
        self.state.data.update(phase="removed", resources={}, pipelines=[], bundle_attempted=False)
        self.state.save()
        return {"install_id": self.cfg.install_id, "status": "removed", "external_resources_preserved": True}


class DatabricksBackend:
    """Real SDK/CLI implementation; tests replace the backend, not safety checks."""
    def __init__(self, config: Config, *, repository=ROOT, runner=subprocess.run, client=None):
        from databricks.sdk import WorkspaceClient
        self.w = client or WorkspaceClient(profile=config.profile)
        self.repository, self.runner = Path(repository), runner

    def command(self, args, *, cwd=None):
        result = self.runner(args, cwd=cwd or self.repository, check=True, capture_output=True, text=True)
        return result.stdout

    def preflight(self, cfg):
        self.initialize_identity(cfg)
        self.w.catalogs.get(cfg.catalog)
        self.w.warehouses.get(cfg.warehouse_id)
        self.w.postgres.get_branch(cfg.postgres_branch)
        self.verify_postgres_compatibility(cfg)
        roles = list(self.w.postgres.list_roles(cfg.postgres_branch))
        matches = [role for role in roles if (role.name == cfg.postgres_role if cfg.postgres_role else role.status and role.status.postgres_role == self.actor)]
        if len(matches) != 1:
            raise ValueError("Specify an existing same-branch postgres_role owned/usable by the deployment identity")
        self.database_role = matches[0].name
        self.w.serving_endpoints.get(cfg.quote_model)
        self.w.serving_endpoints.get(cfg.followup_model)
        self.agent.list_session_stores(page_size=1)
        if cfg.secret_scope:
            if cfg.secret_key not in {item.key for item in self.w.secrets.list_secrets(cfg.secret_scope)}:
                raise ValueError("The supplied external scope/key does not exist")
        return self.w.config.host.rstrip("/")

    def initialize_identity(self, cfg):
        from databricks_agentbricks.clients.api_client_provider import ApiClientProvider
        self.agent = ApiClientProvider(cfg.profile).get()
        self.actor = self.w.current_user.me().user_name
        if self.actor != cfg.workspace_user:
            raise ValueError("workspace_user must match the authenticated deployment identity")

    def verify_postgres_compatibility(self, cfg):
        endpoints = [self.w.postgres.get_endpoint(cfg.postgres_endpoint)] if cfg.postgres_endpoint else list(self.w.postgres.list_endpoints(cfg.postgres_branch))
        def effective_type(endpoint):
            value = getattr(endpoint.spec, "endpoint_type", None) or getattr(endpoint.status, "endpoint_type", None)
            return getattr(value, "value", value)
        endpoints = [endpoint for endpoint in endpoints if effective_type(endpoint) == "ENDPOINT_TYPE_READ_WRITE"]
        if len(endpoints) != 1:
            raise ValueError("Specify one existing read/write postgres_endpoint for this branch")
        endpoint = endpoints[0]
        if not endpoint.status or not endpoint.status.hosts or not str(endpoint.status.hosts.host or "").strip():
            raise ValueError("The configured read/write Postgres endpoint must expose a ready DNS host")
        self.endpoint = endpoint
        return endpoint

    def _absent(self, read):
        try:
            if read() is None: return
        except Exception as exc:
            if _missing(exc): return
            raise
        raise ValueError("Resource already exists without this installation's ownership record")

    def create(self, kind, cfg, state):
        from databricks.sdk.service import postgres
        from databricks.sdk.common.lro import LroOptions
        from datetime import timedelta
        if kind == "workspace":
            self._absent(lambda: self.w.workspace.get_status(cfg.workspace_root))
            self._absent(lambda: self.w.apps.get(cfg.app))
            for schema in [cfg.schema, cfg.reference_schema]:
                self._absent(lambda schema=schema: self.w.schemas.get(f"{cfg.catalog}.{schema}"))
            if self.genie_spaces(cfg):
                raise ValueError("A Genie space already uses this installation title; refusing to adopt it")
            self.w.workspace.mkdirs(cfg.workspace_root)
            return {"name": cfg.workspace_root}
        if kind == "database":
            self._absent(lambda: self.w.postgres.get_database(cfg.database_resource))
            result = self.w.postgres.create_database(cfg.postgres_branch,
                postgres.Database(spec=postgres.DatabaseDatabaseSpec(role=self.database_role, postgres_database=cfg.database_name)),
                database_id=cfg.database_resource.rsplit("/", 1)[-1]).wait(LroOptions(timeout=timedelta(minutes=15)))
            if result.name != cfg.database_resource: raise ValueError("Unexpected created database identity")
            return {"name": result.name, "physical_name": cfg.database_name}
        if kind == "scope":
            if cfg.signing_scope in {item.name for item in self.w.secrets.list_scopes()}:
                raise ValueError("Refusing to adopt an existing secret scope")
            self.w.secrets.create_scope(cfg.signing_scope)
            # Record scope creation before putting the secret, so a failed put is cleanable.
            state.record("scope", {"name": cfg.signing_scope})
            self.w.secrets.put_secret(cfg.signing_scope, cfg.secret_key, string_value=secrets.token_urlsafe(48))
            return {"name": cfg.signing_scope}
        if kind == "experiment":
            retained = state.data.get("retained_experiment")
            if retained:
                try: experiment = self.w.experiments.get_experiment(retained["id"]).experiment
                except Exception as exc:
                    if not _missing(exc): raise
                    experiment = None
                if experiment:
                    if experiment.name != cfg.experiment_name or experiment.lifecycle_stage != "deleted":
                        raise ValueError("Retained experiment identity/state mismatch")
                    self.w.experiments.restore_experiment(retained["id"])
                    return dict(retained)
            self._absent(lambda: self.w.experiments.get_by_name(cfg.experiment_name).experiment)
            result = self.w.experiments.create_experiment(cfg.experiment_name)
            state.record("experiment", {"name": cfg.experiment_name, "id": str(result.experiment_id)})
            self.w.experiments.set_experiment_tag(str(result.experiment_id), OWNER_PROPERTY, cfg.install_id)
            return {"name": cfg.experiment_name, "id": str(result.experiment_id)}
        if kind == "session":
            self._absent(lambda: self.agent.get_session_store(cfg.session_name))
            result = self.agent.create_session_store(cfg.session_name, metadata={OWNER_PROPERTY: cfg.install_id})
            return {"name": cfg.session_name, "resource_name": result.get("name", cfg.session_name)}
        raise ValueError("Unsupported owned resource kind")

    def verify(self, kind, cfg, state):
        resource = state.data["resources"][kind]
        if kind == "database":
            database = self.w.postgres.get_database(resource["name"])
            if database.status.postgres_database != cfg.database_name: raise ValueError("Database ownership mismatch")
        elif kind == "session":
            store = self.agent.get_session_store(cfg.session_name)
            if store.get("metadata", {}).get(OWNER_PROPERTY) != cfg.install_id: raise ValueError("Session-store ownership mismatch")
        elif kind == "scope":
            if resource["name"] not in {item.name for item in self.w.secrets.list_scopes()}: raise ValueError("Owned secret scope disappeared")
            if cfg.secret_key not in {item.key for item in self.w.secrets.list_secrets(cfg.signing_scope)}:
                # Resume after a failed initial put. Never replace an existing key.
                self.w.secrets.put_secret(cfg.signing_scope, cfg.secret_key, string_value=secrets.token_urlsafe(48))
        elif kind == "experiment":
            experiment = self.w.experiments.get_by_name(cfg.experiment_name)
            if not experiment.experiment or str(experiment.experiment.experiment_id) != resource["id"]: raise ValueError("Experiment ownership mismatch")
        elif kind == "workspace": self.w.workspace.get_status(cfg.workspace_root)

    def stage(self, cfg, state):
        import yaml
        self.command(["npm", "ci", "--prefix", "src/app/client"])
        self.command(["npm", "run", "build", "--prefix", "src/app/client"])
        self.command([sys.executable, "src/bootstrap/create_genie_guidance_docs.py"])
        target = state.directory / "bundle"
        if target.exists(): shutil.rmtree(target)
        target.mkdir()
        def ignore(_path, names):
            excluded = {"node_modules", "__pycache__", ".agentbricks", ".databricks", ".venv", "business_rules.py", "evaluate_quote_checks_v1.sql"}
            return {n for n in names if n in excluded or n.startswith(".env")}
        for directory in ["src", "resources"]:
            shutil.copytree(self.repository / directory, target / directory, ignore=ignore)
        manifest_path = target / "src/app/app.yaml"
        manifest = yaml.safe_load(manifest_path.read_text())
        entries = {entry["name"]: entry for entry in manifest["env"]}
        for name, value in {"AGENTIC_CPQ_MANAGER_EMAILS": cfg.manager_emails, "AGENTIC_CPQ_VP_EMAILS": cfg.vp_emails,
                            "AGENTIC_CPQ_LAKEBASE_INSTANCE": cfg.lakebase_instance,
                            "AGENTIC_CPQ_POSTGRES_ENDPOINT": self.endpoint.name}.items():
            entries[name] = {"name": name, "value": value}
        manifest["env"] = list(entries.values())
        manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False))
        (target / "src/app/agent.toml").write_text(
            'schema_version = 1\n[agent]\nframework = "openai"\nserver = "agentbricks"\ndeployment_name = "cpq"\n'
            + f'[session_store]\nname = "{cfg.session_name}"\n[tracing]\nexperiment_name = "{cfg.experiment_name}"\n')

    def render_bundle(self, cfg, state, phase):
        import yaml
        bundle = yaml.safe_load((self.repository / "databricks.yml").read_text())
        bundle.pop("include", None)
        bundle["bundle"] = {"name": cfg.app}
        bundle["workspace"] = {"root_path": cfg.workspace_root + "/bundle"}
        values = {"catalog": cfg.catalog, "schema": cfg.schema, "reference_schema": cfg.reference_schema,
                  "warehouse_id": cfg.warehouse_id, "trace_experiment_id": state.data["resources"]["experiment"]["id"],
                  "lakebase_instance": cfg.lakebase_instance, "lakebase_database": cfg.database_name,
                  "postgres_branch": cfg.postgres_branch, "postgres_database": cfg.database_resource,
                  "genie_space_id": state.data["resources"].get("genie", {}).get("id", ""),
                  "plan_confirmation_secret_scope": cfg.signing_scope, "plan_confirmation_secret_key": cfg.secret_key,
                  "agent_prefix": cfg.app, "app_name": cfg.app, "jobs_spark_version": cfg.spark_version,
                  "jobs_cluster_node_type": cfg.node_type}
        bundle["targets"] = {"install": {"default": True, "variables": values}}
        resources = {}
        for file in sorted((self.repository / "resources").glob("*.yml")):
            for kind, definitions in (yaml.safe_load(file.read_text()) or {}).get("resources", {}).items():
                resources.setdefault(kind, {}).update(definitions)
        for definition in resources.get("schemas", {}).values():
            definition["properties"] = {OWNER_PROPERTY: cfg.install_id}
        for job in resources.get("jobs", {}).values():
            job["name"] = cfg.app + " · " + job["name"]
            job.pop("permissions", None)
            job.setdefault("tags", {})[OWNER_PROPERTY] = cfg.install_id
        resources["jobs"]["bootstrap_agent_bricks"]["tasks"][0]["spark_python_task"]["parameters"].extend(
            ["--lifecycle-owner", state.genie_marker])
        # The selected DBR supplies Spark/DBUtils. The smoke job additionally
        # uses the current SDK Genie waiter, beyond older DBR-bundled SDKs.
        smoke_task = resources["jobs"]["smoke_test_stack"]["tasks"][0]
        smoke_task.setdefault("libraries", []).append({"pypi": {"package": "databricks-sdk==0.171.0"}})
        # Resources are now in the root config rather than resources/*.yml.
        def rebase(value):
            if isinstance(value, str): return "./src/" + value[7:] if value.startswith("../src/") else value
            if isinstance(value, list): return [rebase(v) for v in value]
            if isinstance(value, dict): return {k: rebase(v) for k, v in value.items()}
            return value
        resources = rebase(resources)
        if phase == "bootstrap":
            resources = {kind: definitions for kind, definitions in resources.items() if kind in {"schemas", "volumes", "jobs"}}
            resources["jobs"] = {key: value for key, value in resources["jobs"].items() if key in {"seed_demo_data", "bootstrap_agent_bricks"}}
        else:
            app = resources["apps"]["seller_demo_app"]
            app["description"] = cfg.marker
            for resource in app["resources"]:
                if resource["name"] == "quote-agent-model": resource["serving_endpoint"]["name"] = cfg.quote_model
                if resource["name"] == "followup-model": resource["serving_endpoint"]["name"] = cfg.followup_model
        bundle["resources"] = resources
        target = state.directory / "bundle"
        (target / "databricks.yml").write_text(yaml.safe_dump(bundle, sort_keys=False))
        return bundle

    def cli(self, cfg, state, *args):
        return self.command(["databricks", "bundle", *args, "--profile", cfg.profile, "-t", "install"], cwd=state.directory / "bundle")

    def deploy_bundle(self, cfg, state, phase):
        self.render_bundle(cfg, state, phase)
        state.data["bundle_attempted"] = True; state.save()
        self.cli(cfg, state, "validate", "--strict")
        self.cli(cfg, state, "deploy", "--auto-approve")

    def run_job(self, cfg, state, key): self.cli(cfg, state, "run", key)

    def genie_spaces(self, cfg):
        matches = []
        page = self.w.genie.list_spaces(page_size=100)
        while True:
            matches.extend(space for space in page.spaces or [] if space.title == cfg.genie_title)
            if not page.next_page_token: break
            page = self.w.genie.list_spaces(page_size=100, page_token=page.next_page_token)
        return matches

    def resolve_genie(self, cfg, state):
        matches = self.genie_spaces(cfg)
        if len(matches) != 1: raise ValueError("Cannot uniquely resolve the installation's Genie space")
        identity = matches[0].space_id
        if self.w.genie.get_space(identity).description != state.genie_marker:
            raise ValueError("Genie was not created with this ledger's ownership marker")
        return {"name": cfg.genie_title, "id": identity}

    def resolve_app(self, cfg, state):
        app = self.w.apps.get(cfg.app)
        if app.description != cfg.marker: raise ValueError("App ownership marker mismatch")
        previous = state.data["resources"].get("app")
        if previous and previous["principal"] != app.service_principal_client_id: raise ValueError("App identity changed")
        return {"name": cfg.app, "principal": app.service_principal_client_id, "url": app.url}

    def sync_names(self, cfg, state):
        import yaml
        definitions = yaml.safe_load((self.repository / "resources/synced_tables.yml").read_text())["resources"]["postgres_synced_tables"]
        return [f"synced_tables/{cfg.catalog}.{cfg.reference_schema}." + item["synced_table_id"].rsplit(".", 1)[-1] for item in definitions.values()]

    def wait_for_sync(self, cfg, state):
        deadline = time.monotonic() + 1800
        while True:
            tables = [self.w.postgres.get_synced_table(name) for name in self.sync_names(cfg, state)]
            state.data["pipelines"] = [{"id": table.status.pipeline_id, "catalog": cfg.catalog, "source_schema": cfg.reference_schema}
                                       for table in tables if table.status and table.status.pipeline_id]
            state.save()
            if all(table.status and table.status.last_sync_time for table in tables): return
            if time.monotonic() >= deadline: raise TimeoutError("Reference snapshots did not finish; installation retained for retry/teardown")
            time.sleep(10)

    def grant_postgres(self, cfg, state):
        import psycopg
        from psycopg import sql
        endpoint = self.endpoint
        credential = self.w.postgres.generate_database_credential(endpoint.name)
        with psycopg.connect(host=endpoint.status.hosts.host, dbname=cfg.database_name, user=self.actor, password=credential.token, sslmode="require") as connection:
            principal = state.data["resources"]["app"]["principal"]
            with connection.cursor() as cursor:
                cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(sql.Identifier(cfg.reference_schema), sql.Identifier(principal)))
                cursor.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}").format(sql.Identifier(cfg.reference_schema), sql.Identifier(principal)))

    def deploy_runtime(self, cfg, state):
        source = state.directory / "bundle/src/app"
        release = cfg.workspace_root + "/releases/" + secrets.token_hex(8)
        output = self.command([sys.executable, "src/bootstrap/deploy_agentbricks_app.py", "--profile", cfg.profile,
            "--app", cfg.app, "--workspace-path", release, "--source", str(source), "--deploy"])
        state.data["last_runtime_deployment"] = json.loads(output).get("deployment", {}).get("deployment_id")
        state.save()

    def smoke(self, cfg, state):
        import requests
        response = requests.get(state.data["resources"]["app"]["url"].rstrip("/") + "/health", headers=self.w.config.authenticate(), timeout=60)
        response.raise_for_status()
        health = response.json()
        if health.get("status") != "ok" or health.get("durable") is not True or health.get("cpq_store") != "lakebase":
            raise RuntimeError("App must report healthy durable Agent Bricks and Lakebase storage")

    def preflight_teardown(self, cfg, state):
        # Cleanup must still work if an unrelated external model/warehouse/scope
        # has gone away since setup. Only identity and owned resources matter.
        self.initialize_identity(cfg)
        if self.w.config.host.rstrip("/") != state.data["workspace_host"]: raise ValueError("Wrong teardown workspace")
        if state.data.get("genie_intent") and "genie" not in state.data["resources"]:
            matches = self.genie_spaces(cfg)
            owned = [space for space in matches if self.w.genie.get_space(space.space_id).description == state.genie_marker]
            if len(owned) > 1: raise ValueError("Multiple Genie spaces claim this ledger's ownership")
            if owned: state.record("genie", {"name": cfg.genie_title, "id": owned[0].space_id})
        for kind in state.data["resources"]:
            if kind == "scope":
                # The scoped ledger is the authority for this generated scope;
                # setup's key-repair path must never run during teardown.
                continue
            if kind in {"database", "scope", "session", "experiment", "workspace"}:
                try: self.verify(kind, cfg, state)
                except Exception as exc:
                    if not _missing(exc): raise
        for schema in ([cfg.schema, cfg.reference_schema] if state.data.get("bundle_attempted") else []):
            try: current = self.w.schemas.get(f"{cfg.catalog}.{schema}")
            except Exception as exc:
                if _missing(exc): continue
                raise
            if (current.properties or {}).get(OWNER_PROPERTY) != cfg.install_id: raise ValueError("Schema ownership marker mismatch")

    def stop_and_delete_runtime(self, cfg, state):
        from databricks_agentbricks.clients.managed_runtime_store import delete
        if "workspace" not in state.data["resources"] or not state.data.get("bundle_attempted"):
            return
        try: app = self.w.apps.get(cfg.app)
        except Exception as exc:
            if _missing(exc): return
            raise
        if app.description != cfg.marker: raise ValueError("Refusing to stop another app")
        recorded = state.data["resources"].get("app")
        if recorded:
            if recorded["principal"] != app.service_principal_client_id: raise ValueError("App principal changed")
        else:
            # A full deploy can create the app and then fail before resolve_app.
            # A matching name/description is insufficient: confirm this exact
            # app in this ledger's remotely persisted bundle deployment state.
            import yaml
            rendered = yaml.safe_load((state.directory / "bundle/databricks.yml").read_text())
            if rendered.get("workspace", {}).get("root_path") != cfg.workspace_root + "/bundle":
                raise ValueError("Bundle state is not scoped to this owned workspace")
            summary = json.loads(self.cli(cfg, state, "summary", "--force-pull", "--output", "json"))
            owned = summary.get("resources", {}).get("apps", {}).get("seller_demo_app", {})
            if owned.get("id") != cfg.app:
                raise ValueError("This ledger's bundle state does not own the app")
            state.record("app", {"name": cfg.app, "principal": app.service_principal_client_id, "url": app.url})
        compute = getattr(app, "compute_status", None)
        compute_state = getattr(compute, "state", None)
        if getattr(compute_state, "value", compute_state) != "STOPPED":
            self.w.apps.stop(cfg.app).result()
        delete(self.agent, cfg.app, app.service_principal_client_id)

    def cleanup_bundle(self, cfg, state):
        if not state.data.get("bundle_attempted"): return
        if "workspace" not in state.data["resources"]:
            raise ValueError("Bundle cleanup requires this ledger's owned workspace receipt")
        from datetime import timedelta
        from databricks.sdk.common.lro import LroOptions
        # Stop owned bootstrap jobs before dropping any of their output schemas.
        # Tags are installed by this lifecycle renderer, not inferred from names.
        for job in self.w.jobs.list():
            if job.settings and (job.settings.tags or {}).get(OWNER_PROPERTY) == cfg.install_id:
                for run in self.w.jobs.list_runs(job_id=job.job_id, active_only=True):
                    self.w.jobs.cancel_run(run.run_id).result()
        pipelines = {item["id"]: item for item in state.data.get("pipelines", [])}
        for name in self.sync_names(cfg, state):
            try:
                table = self.w.postgres.get_synced_table(name)
                if table.status and table.status.pipeline_id:
                    pipelines[table.status.pipeline_id] = {"id": table.status.pipeline_id, "catalog": cfg.catalog, "source_schema": cfg.reference_schema}
                    # Persist before deleting the table, including failed setup runs
                    # which never reached wait_for_sync().
                    state.data["pipelines"] = list(pipelines.values()); state.save()
                self.w.postgres.delete_synced_table(name).wait(LroOptions(timeout=timedelta(minutes=15)))
            except Exception as exc:
                if not _missing(exc): raise
        for item in pipelines.values():
            try:
                pipeline = self.w.pipelines.get(item["id"])
                if pipeline.spec.catalog != cfg.catalog or cfg.reference_schema not in {pipeline.spec.schema, pipeline.spec.target}:
                    raise ValueError("Sync pipeline ownership does not match the isolated reference schema")
                self.w.pipelines.delete(item["id"])
            except Exception as exc:
                if not _missing(exc): raise
        # Tables/volumes were created by seed/sync, not individually tracked by DAB.
        # Their parent schemas carry the verified install ownership marker.
        for schema in [cfg.reference_schema, cfg.schema]:
            try: self.w.schemas.delete(f"{cfg.catalog}.{schema}", force=True)
            except Exception as exc:
                if not _missing(exc): raise
        self.cli(cfg, state, "destroy", "--auto-approve")

    def delete(self, kind, cfg, state):
        from datetime import timedelta
        from databricks.sdk.common.lro import LroOptions
        resource = state.data["resources"][kind]
        try:
            if kind == "session": self.agent.delete_session_store(cfg.session_name)
            elif kind == "genie":
                current = self.w.genie.get_space(resource["id"])
                if current.description != state.genie_marker: raise ValueError("Genie ownership marker mismatch")
                self.w.genie.trash_space(resource["id"])
            elif kind == "experiment":
                experiment = self.w.experiments.get_experiment(resource["id"]).experiment
                if experiment and experiment.lifecycle_stage != "deleted":
                    self.w.experiments.delete_experiment(resource["id"])
            elif kind == "database": self.w.postgres.delete_database(cfg.database_resource).wait(LroOptions(timeout=timedelta(minutes=15)))
            elif kind == "scope": self.w.secrets.delete_scope(cfg.signing_scope)
            elif kind == "workspace": self.w.workspace.delete(cfg.workspace_root, recursive=True)
            else: raise ValueError("Unknown teardown resource")
        except Exception as exc:
            if not _missing(exc): raise

    def verify_removed(self, cfg, state):
        resources = state.data["resources"]
        if state.data.get("bundle_attempted"):
            for schema in [cfg.schema, cfg.reference_schema]: self._absent(lambda schema=schema: self.w.schemas.get(f"{cfg.catalog}.{schema}"))
            for name in self.sync_names(cfg, state): self._absent(lambda name=name: self.w.postgres.get_synced_table(name))
        if "app" in resources:
            self._absent(lambda: self.w.apps.get(cfg.app))
            self._absent(lambda: self.agent.get_runtime_store(cfg.app))
        if "database" in resources: self._absent(lambda: self.w.postgres.get_database(cfg.database_resource))
        if "session" in resources: self._absent(lambda: self.agent.get_session_store(cfg.session_name))
        if "workspace" in resources: self._absent(lambda: self.w.workspace.get_status(cfg.workspace_root))
        if "scope" in state.data["resources"] and cfg.signing_scope in {s.name for s in self.w.secrets.list_scopes()}:
            raise ValueError("Owned secret scope remains after teardown")
        if "genie" in state.data["resources"] and any(s.space_id == state.data["resources"]["genie"]["id"] for s in self.genie_spaces(cfg)):
            raise ValueError("Owned Genie space remains active after teardown")
        if "experiment" in state.data["resources"]:
            try: experiment = self.w.experiments.get_experiment(state.data["resources"]["experiment"]["id"]).experiment
            except Exception as exc:
                if not _missing(exc): raise
                experiment = None
            if experiment and experiment.lifecycle_stage != "deleted":
                raise ValueError("Owned experiment remains active after teardown")
        for item in state.data.get("pipelines", []):
            self._absent(lambda item=item: self.w.pipelines.get(item["id"]))
        if state.data.get("bundle_attempted") and any(job.settings and (job.settings.tags or {}).get(OWNER_PROPERTY) == cfg.install_id for job in self.w.jobs.list()):
            raise ValueError("Owned jobs remain after bundle teardown")


def main(argv=None, *, default_command=None):
    parser = argparse.ArgumentParser(description=__doc__)
    if default_command is None: parser.add_argument("command", choices=["setup", "teardown"])
    parser.add_argument("--config", type=Path, required=True, help="Install JSON: explicit external platform bindings, no secret values")
    parser.add_argument("--state-dir", type=Path, help="Local ownership directory; default .databricks/lifecycle/<install_id>")
    parser.add_argument("--apply", action="store_true", help="Perform remote changes; default prints a plan")
    parser.add_argument("--confirm-install-id", default="", help="Required for teardown --apply")
    args = parser.parse_args(argv)
    cfg = Config(**json.loads(args.config.read_text()))
    directory = args.state_dir or ROOT / ".databricks/lifecycle" / cfg.install_id
    directory = directory.resolve()
    def execute():
        state = Manifest(directory, cfg)
        backend = DatabricksBackend(cfg) if args.apply else None
        installer = Installer(cfg, state, backend)
        return installer.setup(apply=args.apply) if (default_command or args.command) == "setup" else installer.teardown(apply=args.apply, confirm_install_id=args.confirm_install_id)
    if args.apply:
        with installation_lock(directory): result = execute()
    else:
        result = execute()
    print(json.dumps(result, indent=2))


if __name__ == "__main__": main()
