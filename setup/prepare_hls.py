"""Prepare a local HLS bundle for the Gateway's existing app and UC schema.

This module performs no remote calls. Build frontend/guidance assets first;
validate, bind and deploy the resulting bundle explicitly afterward.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import tempfile

import yaml


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / ".databricks/hls/bundle"
BASE_REQUIRED = (
    "profile", "workspace_user", "catalog", "schema", "app_name", "warehouse_id",
    "postgres_branch", "postgres_database", "database_name", "postgres_endpoint",
    "secret_scope", "secret_key", "quote_model", "followup_model",
)
OPTIONAL = {
    "genie_space_id": "", "trace_experiment_id": "", "trace_experiment_name": "",
    "manager_emails": "", "vp_emails": "",
    "demo_owner_group": "role.fe-industry-contributors-hls",
    "jobs_spark_version": "15.4.x-scala2.12", "jobs_cluster_node_type": "i3.xlarge",
}
EXCLUDED = {
    ".git", ".databricks", ".agentbricks", ".venv", "venv", "node_modules",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".DS_Store",
    "agent-bricks-migrate", ".claude", ".agent", ".agents",
}


def read_config(path: Path, phase: str) -> dict[str, str]:
    raw = json.loads(path.read_text())
    if not isinstance(raw, dict) or set(raw) - (set(BASE_REQUIRED) | set(OPTIONAL)):
        raise ValueError("Configuration must contain only documented resource names and IDs, never secret values")
    cfg = {**OPTIONAL, **raw}
    if any(not isinstance(v, str) or any(ord(c) < 32 for c in v) for v in cfg.values()):
        raise ValueError("Configuration values must be strings without control characters")
    required = BASE_REQUIRED + (("genie_space_id", "trace_experiment_id") if phase == "full" else ())
    if any(not cfg.get(k, "").strip() for k in required):
        raise ValueError("Missing required resource names/IDs: " + ", ".join(k for k in required if not cfg.get(k, "").strip()))
    for key in ("catalog", "schema", "database_name"):
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", cfg[key]):
            raise ValueError(f"{key} must be one SQL identifier")
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,29}", cfg["app_name"]):
        raise ValueError("app_name must be a Databricks App name (at most 30 lowercase letters/digits/hyphens)")
    if not re.fullmatch(r"[A-Za-z0-9_.@+-]+", cfg["workspace_user"]):
        raise ValueError("workspace_user must be one authenticated deployment username")
    branch = cfg["postgres_branch"]
    if not re.fullmatch(r"projects/[a-z0-9-]+/branches/[a-z0-9-]+", branch):
        raise ValueError("Invalid Postgres branch resource name")
    for key, segment in (("postgres_database", "databases"), ("postgres_endpoint", "endpoints")):
        if not re.fullmatch(re.escape(branch) + rf"/{segment}/[a-z0-9-]+", cfg[key]):
            raise ValueError(f"{key} must belong to postgres_branch")
    for key in ("secret_scope", "secret_key"):
        if not re.fullmatch(r"[A-Za-z0-9_.@-]+", cfg[key]):
            raise ValueError(f"{key} must be a scope/key name, never a secret value")
    if cfg["trace_experiment_id"] and not cfg["trace_experiment_id"].isdigit():
        raise ValueError("trace_experiment_id must be numeric")
    if cfg["genie_space_id"] and not re.fullmatch(r"[A-Za-z0-9-]+", cfg["genie_space_id"]):
        raise ValueError("Invalid Genie space ID")
    if not cfg["trace_experiment_name"]:
        cfg["trace_experiment_name"] = f'/Users/{cfg["workspace_user"]}/agentic-cpq-hls/traces'
    if not cfg["trace_experiment_name"].startswith("/Users/" + cfg["workspace_user"] + "/"):
        raise ValueError("trace_experiment_name must be in the deployment user's workspace home")
    return cfg


def _ignore(directory: str, names: list[str]) -> set[str]:
    ignored = {n for n in names if n in EXCLUDED or n.startswith(".env") or n.endswith((".pyc", ".pem", ".key"))}
    for name in set(names) - ignored:
        if (Path(directory) / name).is_symlink():
            raise ValueError(f"Refusing to copy a source symlink: {Path(directory) / name}")
    return ignored


def render(cfg: dict[str, str], phase: str, repository: Path) -> tuple[dict, dict]:
    resources: dict = {}
    for path in sorted((repository / "resources").glob("*.yml")):
        for kind, definitions in yaml.safe_load(path.read_text()).get("resources", {}).items():
            resources.setdefault(kind, {}).update(definitions)
    resources.pop("schemas", None)  # The Gateway owns the only UC schema.
    resources["volumes"] = {"genie_guidance": {
        "catalog_name": "${var.catalog}", "schema_name": "${var.schema}",
        "name": "${var.genie_guidance_volume}", "volume_type": "MANAGED",
    }}
    if phase == "bootstrap":
        resources = {k: v for k, v in resources.items() if k in {"volumes", "jobs"}}
        resources["jobs"] = {k: v for k, v in resources["jobs"].items() if k in {"seed_demo_data", "bootstrap_agent_bricks"}}
        if not cfg["genie_space_id"]:
            for task in resources["jobs"]["bootstrap_agent_bricks"]["tasks"]:
                params = task["spark_python_task"]["parameters"]
                index = params.index("--genie-space-id")
                del params[index:index + 2]
    else:
        app = resources["apps"]["seller_demo_app"]
        app["lifecycle"] = {"prevent_destroy": True}
        for resource in app["resources"]:
            if resource["name"] in {"quote-agent-model", "followup-model"}:
                name = "quote_model" if resource["name"] == "quote-agent-model" else "followup_model"
                resource["serving_endpoint"]["name"] = "${var." + name + "}"
        for key, definition in resources["postgres_synced_tables"].items():
            source_name = definition["source_table_full_name"].rsplit(".", 1)[-1]
            if not re.fullmatch(r"[a-z_][a-z0-9_]*", source_name):
                raise ValueError("Reference source table must have a fixed SQL table name")
            definition["synced_table_id"] = "${var.catalog}.${var.schema}.ref_" + source_name
            definition["new_pipeline_spec"] = {"storage_catalog": "${var.catalog}", "storage_schema": "${var.schema}"}
            definition["create_database_objects_if_missing"] = True
    for job in resources["jobs"].values():
        dependencies = {"databricks-sdk==0.171.0"}
        for task in job["tasks"]:
            for key in ("new_cluster", "existing_cluster_id", "job_cluster_key"):
                task.pop(key, None)
            for library in task.pop("libraries", []):
                if set(library) != {"pypi"} or set(library["pypi"]) != {"package"}:
                    raise ValueError("HLS serverless jobs support only pinned PyPI dependencies")
                dependencies.add(library["pypi"]["package"])
            task["environment_key"] = "cpq"
        job.pop("job_clusters", None)
        job["environments"] = [{"environment_key": "cpq", "spec": {
            "environment_version": "2", "dependencies": sorted(dependencies),
        }}]
        job["performance_target"] = "STANDARD"
        job["tags"] = {**job.get("tags", {}), "aidevkit_project": "agentic-cpq"}
    values = {
        "catalog": cfg["catalog"], "schema": cfg["schema"], "app_name": cfg["app_name"],
        "warehouse_id": cfg["warehouse_id"], "postgres_branch": cfg["postgres_branch"],
        "postgres_database": cfg["postgres_database"], "lakebase_database": cfg["database_name"],
        "genie_space_id": cfg["genie_space_id"], "trace_experiment_id": cfg["trace_experiment_id"],
        "plan_confirmation_secret_scope": cfg["secret_scope"], "plan_confirmation_secret_key": cfg["secret_key"],
        "quote_model": cfg["quote_model"], "followup_model": cfg["followup_model"],
        "agent_prefix": cfg["app_name"], "genie_guidance_volume": "cpq_guidance",
        "demo_owner_group": cfg["demo_owner_group"], "jobs_spark_version": cfg["jobs_spark_version"],
        "jobs_cluster_node_type": cfg["jobs_cluster_node_type"],
    }
    used = set(re.findall(r"\$\{var\.([a-z_]+)\}", yaml.safe_dump(resources)))
    if used - set(values):
        raise ValueError(f"Unmapped bundle variables: {sorted(used - set(values))}")
    bundle = {
        "bundle": {"name": "agentic-cpq"}, "include": ["resources/*.yml"],
        # The staging directory lives under ignored .databricks; force every
        # safely copied source file into workspace sync, including Python jobs.
        "sync": {"include": ["src/**"]},
        "workspace": {
            "root_path": f'/Workspace/Users/{cfg["workspace_user"]}/.bundle/agentic-cpq/hls',
            "file_path": "${workspace.root_path}/files",
        },
        "variables": {k: {"description": "HLS deployment binding: " + k} for k in sorted(used)},
        "targets": {"hls": {"default": True, "mode": "production", "workspace": {
            "profile": cfg["profile"],
            "root_path": f'/Workspace/Users/{cfg["workspace_user"]}/.bundle/agentic-cpq/hls',
            "file_path": "${workspace.root_path}/files",
        },
                              "variables": {k: values[k] for k in sorted(used)}}},
    }
    return bundle, {"resources": resources}


def prepare(config: Path, phase: str, output: Path = DEFAULT_OUTPUT, *, repository: Path = ROOT) -> dict:
    if phase not in {"bootstrap", "full"}:
        raise ValueError("phase must be bootstrap or full")
    cfg = read_config(config, phase)
    if output.is_symlink():
        raise ValueError("Output must not be a symlink")
    output, repository = output.resolve(), repository.resolve()
    if output == repository or not output.is_relative_to(repository / ".databricks"):
        raise ValueError("Output must be inside this repository's ignored .databricks directory")
    receipt = output.parent / (output.name + ".preparation.json")
    identity = {k: cfg[k] for k in ("profile", "workspace_user", "catalog", "schema", "app_name")}
    if output.exists() and (not output.is_dir() or (any(output.iterdir()) and not receipt.is_file())):
        raise ValueError("Existing output has no HLS preparation receipt; use a separate empty output")
    if receipt.exists():
        prior = json.loads(receipt.read_text())
        if prior.get("identity") != identity:
            raise ValueError("Output belongs to a different deployment; use a separate output")
        if prior.get("phase") == "full" and phase == "bootstrap":
            raise ValueError("Refusing to shrink a full bundle to bootstrap; use a separate review output")
    bundle, resources = render(cfg, phase, repository)
    if output != repository / ".databricks/hls/bundle":
        # Alternate review outputs must not shrink the canonical deployment state.
        import hashlib
        key = hashlib.sha256(str(output).encode()).hexdigest()[:12]
        bundle["workspace"]["state_path"] = "${workspace.root_path}/review-state/" + key
        bundle["targets"]["hls"]["workspace"]["state_path"] = bundle["workspace"]["state_path"]
    guidance = repository / "src/bootstrap/genie_guidance_docs"
    if not guidance.is_dir() or not list(guidance.glob("*.docx")):
        raise ValueError("Build the reviewed guidance DOCX files before preparing the bundle")
    if phase == "full" and not (repository / "src/app/static/index.html").is_file():
        raise ValueError("Build the frontend before preparing the full bundle")
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".hls-prepare-", dir=output.parent))
    try:
        shutil.copytree(repository / "src", temporary / "src", ignore=_ignore)
        (temporary / "resources").mkdir()
        (temporary / "resources/hls.yml").write_text(yaml.safe_dump(resources, sort_keys=False))
        (temporary / "databricks.yml").write_text(yaml.safe_dump(bundle, sort_keys=False))
        manifest_path = temporary / "src/app/app.yaml"
        manifest = yaml.safe_load(manifest_path.read_text())
        env = {e["name"]: e for e in manifest["env"] if e["name"] != "AGENTIC_CPQ_LAKEBASE_INSTANCE"}
        for name, value in {
            "AGENTIC_CPQ_POSTGRES_ENDPOINT": cfg["postgres_endpoint"], "PGSSLMODE": "require",
            "AGENTIC_CPQ_MANAGER_EMAILS": cfg["manager_emails"], "AGENTIC_CPQ_VP_EMAILS": cfg["vp_emails"],
            "AGENTIC_CPQ_ENVIRONMENT": "hls",
        }.items():
            env[name] = {"name": name, "value": value}
        manifest["env"] = list(env.values())
        manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False))
        (temporary / "src/app/agent.toml").write_text(
            'schema_version = 1\n[agent]\nframework = "openai"\nserver = "agentbricks"\ndeployment_name = "cpq"\n'
            + '[session_store]\nname = ' + json.dumps(cfg["app_name"] + "-sessions") + '\n'
            + '[tracing]\nexperiment_name = ' + json.dumps(cfg["trace_experiment_name"]) + '\n'
        )
        # Preserve local CLI bind/cache state when refreshing staged sources.
        if (output / ".databricks").exists():
            shutil.copytree(output / ".databricks", temporary / ".databricks")
        if output.exists():
            shutil.rmtree(output)
        temporary.rename(output)
        receipt.write_text(json.dumps({"identity": identity, "phase": phase}, indent=2) + "\n")
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return {"phase": phase, "output": str(output), "target": "hls", "remote_changes": False,
            "existing_app_requires_bind": phase == "full", "gateway_schema_managed": False}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--phase", choices=("bootstrap", "full"), required=True)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)
    print(json.dumps(prepare(args.config, args.phase, args.output), indent=2))


if __name__ == "__main__":
    main()
