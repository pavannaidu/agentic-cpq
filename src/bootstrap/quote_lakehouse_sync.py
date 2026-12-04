"""Plan or install restricted quote analytics using native Lakebase CDF.

The default writes reviewable local artifacts and performs no remote calls.
``--apply`` installs the source projections in one Postgres transaction, adopts
or creates their schema CDF configuration, and extends an existing Genie space.
SDK and database-driver imports are intentionally lazy.

History tables and curated views normally use separate UC schemas. Deployments
restricted to one assigned schema can opt in with --allow-shared-uc-schema;
the installer still grants SELECT only on the six curated views and refuses
conflicting target objects before changing the source database.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from genie_config import merge_genie_serialized_space
from uc_permissions import has_effective_privilege


PROJECTION_NAMES = (
    "quote_workspaces", "quote_lines", "generated_quotes",
    "generated_quote_lines", "approval_requests", "accounts",
)

DESCRIPTIONS = {
    "quote_workspaces": "Operational CPQ quote workspaces, one row per draft_order_id and revision, replicated from the app; not seeded legacy quote history. status='quote-created' means a document was generated, not a won deal. customer_status records not_sent/sent/accepted/declined. Revisions are separate workspaces; do not sum all revisions as one opportunity. Recorded approval status is not actionable authorization.",
    "quote_lines": "Current operational CPQ lines, one row per live physical line id. Line edits replace IDs; deleted historical IDs are excluded. Join draft_order_id to quote workspaces. Equipment Care is an actual line only when is_addon is true; covers_sku identifies the covered product. A shared care SKU can cover different products; never deduplicate by SKU. Do not combine these lines with frozen generated quote lines in one sum.",
    "generated_quotes": "Generated CPQ documents, one row per quote_id, with immutable generation-time totals and approval evidence. These operational records differ from seeded legacy_quote_history. Generation is not customer acceptance, a closed sale, or an OMS order. Join draft_order_id to quote workspaces for current customer_status; revisions remain separate documents.",
    "generated_quote_lines": "Frozen generated-document lines, one row per (quote_id, position). Join quote_id to generated quotes. The source chooses one frozen line array, preserving actual Equipment Care is_addon/covers_sku where available. NULL care metadata on older documents means unknown; do not infer care attachment from eligibility or recommendations. Never sum header totals after a line join.",
    "approval_requests": "Operational approval requests, one row per request_id with its latest recorded status. A workspace can have many requests, so aggregate before joining headers. recorded_status is historical recorded evidence; the application also checks snapshot/account/policy freshness before allowing a decision. A recorded pending or approved status does not grant authority or prove the approval is actionable.",
    "accounts": "Current seller-safe account dimension, one row per account_id, merging canonical reference accounts and partial application overlays, plus app-created accounts. Reference facts refresh during setup and affected account/workspace writes, rather than on every reference sync. account_record_type distinguishes operational accounts, synthetic fixtures, and public demo prospects. Public demo prospects are research records and do not establish a customer relationship.",
}

COLUMN_DESCRIPTIONS = {
    "draft_order_id": "Workspace/revision key; joins workspace and current lines, never an account-level opportunity key.",
    "quote_id": "Generated immutable document key; joins frozen header and frozen lines.",
    "account_id": "Account key; joins the merged current account dimension.",
    "id": "Physical current line primary key; replaced when the app rewrites a draft's lines.",
    "position": "Zero-based position within the workspace or generated document; not a globally unique line key.",
    "status": "Workspace workflow state. quote-created means a document exists, not won/closed or accepted.",
    "customer_status": "Current customer outcome: not_sent, sent, accepted, or declined. Acceptance is not an OMS order or booked revenue.",
    "recorded_status": "Latest recorded approval-request status; application freshness checks still determine whether action is permitted.",
    "recorded_approval_status": "Recorded workspace approval status; may be stale against current commercial/account/policy inputs.",
    "frozen_approval_status": "Approval evidence captured when this document was generated; does not authorize later edits.",
    "frozen_total": "Generation-time customer selling total, once per generated quote. Avoid double counting revisions and line joins.",
    "grand_total": "Current workspace selling total, once per draft/revision. Do not sum after joining to multiple lines or approvals.",
    "subtotal": "Current workspace selling subtotal, once per draft/revision.",
    "unit_price": "Customer selling price per unit; excludes supplier cost and margin.",
    "total_price": "Extended customer selling amount for this single line, including quantity.",
    "is_addon": "True for an actually attached Equipment Care line; NULL on older frozen documents means unavailable metadata.",
    "covers_sku": "Product SKU covered by this actual Equipment Care line. The same care SKU can cover multiple products.",
    "warranty_eligible": "Eligibility for Equipment Care; does not prove the seller retained a care line.",
    "approval_required": "Recorded line review flag; does not itself grant or establish a valid approval.",
    "revision_number": "Revision sequence within a linked draft family; not unique across all accounts or workspaces.",
    "parent_draft_order_id": "Immediate prior workspace revision, when this draft revises a generated quote.",
    "source_quote_id": "Generated document from which this workspace revision was created.",
    "account_record_type": "Provenance boundary. synthetic_demo_prospect is fictional; .example domains are illustrative, not live evidence. Never describe demo prospects as real customers.",
    "archived": "Whether this account is archived in the app; retained for historical reporting.",
    "lakehouse_synced_at": "Native CDF _timestamp of this retained row event, not feed-health telemetry. An old unchanged row does not imply replication lag; consult native CDF status/last_sync_time for feed health.",
}


@dataclass(frozen=True)
class SyncOptions:
    profile: str
    endpoint: str
    database_resource: str
    database_name: str
    catalog: str
    raw_schema: str
    schema: str
    source_schema: str
    analytics_schema: str
    reference_schema: str
    warehouse_id: str
    genie_space_id: str
    app_client_id: str
    artifacts_dir: Path
    apply: bool = False
    allow_shared_uc_schema: bool = False
    wait_timeout_seconds: float = 600
    poll_interval_seconds: float = 5


def parse_args(argv: list[str] | None = None) -> SyncOptions:
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in (
        "profile", "endpoint", "database-resource", "database-name", "catalog",
        "raw-schema", "schema", "source-schema", "analytics-schema", "reference-schema",
        "warehouse-id", "genie-space-id", "app-client-id",
    ):
        parser.add_argument(f"--{flag}", required=True)
    parser.add_argument("--artifacts-dir", type=Path, required=True)
    parser.add_argument("--apply", action="store_true", help="Apply the generated setup; otherwise only write local artifacts.")
    parser.add_argument("--allow-shared-uc-schema", action="store_true",
                        help="Allow history tables and curated views in one assigned UC schema; grants remain view-only and existing target objects are checked before applying.")
    parser.add_argument("--wait-timeout-seconds", type=float, default=600)
    parser.add_argument("--poll-interval-seconds", type=float, default=5)
    options = SyncOptions(**vars(parser.parse_args(argv)))
    validate_options(options)
    return options


def validate_options(options: SyncOptions) -> None:
    for key, value in asdict(options).items():
        if isinstance(value, str) and (not value.strip() or any(ord(char) < 32 for char in value)):
            raise ValueError(f"{key} must be non-empty and contain no control characters.")
    for key in ("source_schema", "analytics_schema", "reference_schema"):
        if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", getattr(options, key)):
            raise ValueError(f"{key} must be a lowercase Postgres schema identifier.")
    if options.analytics_schema in {options.source_schema, options.reference_schema}:
        raise ValueError("The Postgres analytics schema must be dedicated to the six safe projections.")
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", options.analytics_schema):
        raise ValueError("analytics_schema must start with a letter because it is also the native CDF configuration ID.")
    if options.raw_schema.casefold() == options.schema.casefold() and not options.allow_shared_uc_schema:
        raise ValueError("Raw CDF history and seller-facing views require separate UC schemas unless --allow-shared-uc-schema is explicitly supplied.")
    if not re.fullmatch(r"projects/[^/]+/branches/[^/]+/endpoints/[^/]+", options.endpoint):
        raise ValueError("endpoint must be a full Postgres endpoint resource name.")
    if not re.fullmatch(r"projects/[^/]+/branches/[^/]+/databases/[^/]+", options.database_resource):
        raise ValueError("database_resource must be a full Postgres database resource name.")
    if options.endpoint.rsplit("/endpoints/", 1)[0] != options.database_resource.rsplit("/databases/", 1)[0]:
        raise ValueError("The endpoint and database resource must belong to the same branch.")
    if options.wait_timeout_seconds <= 0 or not 0 < options.poll_interval_seconds <= 30:
        raise ValueError("Use a positive wait timeout and a poll interval of at most 30 seconds.")


def identifier(value: str) -> str:
    if not value or any(ord(char) < 32 for char in value):
        raise ValueError("SQL identifiers must be non-empty and contain no control characters.")
    return "`" + value.replace("`", "``") + "`"


def qualified(*parts: str) -> str:
    return ".".join(identifier(part) for part in parts)


def literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def projections() -> dict[str, dict[str, tuple[str, ...]]]:
    from quote_analytics_source import PROJECTIONS

    if set(PROJECTIONS) != set(PROJECTION_NAMES):
        raise ValueError("Quote source manifest must contain exactly the six reviewed projections.")
    for name, manifest in PROJECTIONS.items():
        if not manifest["primary_key"] or not set(manifest["primary_key"]) <= set(manifest["columns"]):
            raise ValueError(f"Invalid projection key for {name}.")
    return PROJECTIONS


def view_statements(options: SyncOptions) -> list[str]:
    statements = []
    # Shared namespaces may contain unrelated application objects. Never replace
    # a newly occupied target name between preflight and view creation.
    create = "CREATE VIEW" if options.raw_schema.casefold() == options.schema.casefold() else "CREATE OR REPLACE VIEW"
    for name, manifest in projections().items():
        columns = ", ".join(identifier(column) for column in manifest["columns"])
        keys = ", ".join(identifier(column) for column in manifest["primary_key"])
        source = qualified(options.catalog, options.raw_schema, f"lb_{name}_history")
        target = qualified(options.catalog, options.schema, f"cpq_{name}_current")
        statements.append(f"""{create} {target}
COMMENT {literal(DESCRIPTIONS[name])}
AS WITH ranked AS (
  SELECT {columns}, `_timestamp` AS lakehouse_synced_at, `_pg_change_type`,
    ROW_NUMBER() OVER (PARTITION BY {keys} ORDER BY CAST(`_sort_by` AS BIGINT) DESC) AS _cpq_latest
  FROM {source}
  WHERE `_pg_change_type` <> 'update_preimage'
)
SELECT {columns}, lakehouse_synced_at
FROM ranked
WHERE _cpq_latest = 1 AND `_pg_change_type` <> 'delete'""")
    return statements


def schema_statements(options: SyncOptions) -> list[str]:
    schemas = (options.raw_schema,) if options.raw_schema.casefold() == options.schema.casefold() else (options.raw_schema, options.schema)
    return [f"CREATE SCHEMA IF NOT EXISTS {qualified(options.catalog, schema)}" for schema in schemas]


def grant_statements(options: SyncOptions) -> list[str]:
    principal = identifier(options.app_client_id)
    return [
        f"GRANT USE CATALOG ON CATALOG {identifier(options.catalog)} TO {principal}",
        f"GRANT USE SCHEMA ON SCHEMA {qualified(options.catalog, options.schema)} TO {principal}",
        *[f"GRANT SELECT ON TABLE {qualified(options.catalog, options.schema, f'cpq_{name}_current')} TO {principal}" for name in PROJECTION_NAMES],
    ]


def stable_id(label: str) -> str:
    return hashlib.md5(f"agentic-cpq:quote-analytics:{label}".encode(), usedforsecurity=False).hexdigest()


def genie_additions(options: SyncOptions) -> dict[str, Any]:
    tables = []
    for name, manifest in projections().items():
        tables.append({
            "identifier": f"{options.catalog}.{options.schema}.cpq_{name}_current",
            "description": [DESCRIPTIONS[name]],
            "column_configs": [{
                "column_name": column,
                "description": [COLUMN_DESCRIPTIONS.get(column, column.replace("_", " ").capitalize() + ".")],
            } for column in (*manifest["columns"], "lakehouse_synced_at")],
        })
    workspace = qualified(options.catalog, options.schema, "cpq_quote_workspaces_current")
    generated = qualified(options.catalog, options.schema, "cpq_generated_quotes_current")
    care_lines = qualified(options.catalog, options.schema, "cpq_generated_quote_lines_current")
    examples = [
        ("customer-outcomes", "Show generated quote revisions and their current customer outcomes.",
         f"SELECT q.quote_id, q.account_id, q.revision_number, q.generated_at, q.frozen_total, w.customer_status FROM {generated} q LEFT JOIN {workspace} w ON q.draft_order_id = w.draft_order_id ORDER BY q.generated_at DESC LIMIT 50"),
        ("workspaces", "Which operational quote workspaces are awaiting a customer response?",
         f"SELECT w.draft_order_id, w.quote_id, w.account_id, w.quote_name, w.revision_number, w.grand_total, w.customer_status, w.lakehouse_synced_at FROM {workspace} w WHERE w.status = 'quote-created' AND w.customer_status = 'sent' ORDER BY w.updated_at DESC LIMIT 50"),
        ("attached-care", "Which Equipment Care lines were actually included in generated quotes?",
         f"SELECT l.quote_id, l.position, l.sku, l.covers_sku, l.quantity, l.total_price FROM {care_lines} l WHERE l.is_addon = true ORDER BY l.quote_id, l.position LIMIT 100"),
    ]
    return {
        "data_sources": {"tables": sorted(tables, key=lambda item: item["identifier"])},
        "instructions": {
            "example_question_sqls": sorted([{
                "id": stable_id(label), "question": [question], "sql": [sql],
            } for label, question, sql in examples], key=lambda item: item["id"]),
        },
    }


def merge_genie_export(exported: str, options: SyncOptions) -> str:
    merged = merge_genie_serialized_space(exported, json.dumps(genie_additions(options)))
    if len(json.loads(merged).get("data_sources", {}).get("tables", [])) > 30:
        raise ValueError("Adding quote views would exceed Genie's 30-table/view limit; curate the existing space first.")
    return merged


def build_plan(options: SyncOptions) -> dict[str, Any]:
    from quote_analytics_source import build_source_sql

    validate_options(options)
    return {
        "mode": "apply" if options.apply else "plan",
        "targets": {key: str(value) for key, value in asdict(options).items() if key not in {"apply", "allow_shared_uc_schema", "wait_timeout_seconds", "poll_interval_seconds"}},
        "allow_shared_uc_schema": options.allow_shared_uc_schema,
        "cdf_config": {"parent": options.database_resource, "catalog": options.catalog, "schema": options.raw_schema, "postgres_schema": options.analytics_schema},
        "source_sql": build_source_sql(options.source_schema, options.analytics_schema, options.reference_schema),
        "schema_sql": schema_statements(options),
        "view_sql": view_statements(options),
        "grant_sql": grant_statements(options),
        "genie_additions": genie_additions(options),
    }


def write_plan_artifacts(options: SyncOptions, plan: dict[str, Any]) -> Path:
    directory = options.artifacts_dir.expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "source_setup.sql").write_text(plan["source_sql"] + "\n")
    (directory / "lakehouse_setup.sql").write_text(";\n\n".join([*plan["schema_sql"], *plan["view_sql"]]) + ";\n")
    (directory / "view_grants.sql").write_text(";\n".join(plan["grant_sql"]) + ";\n")
    (directory / "genie_additions.json").write_text(json.dumps(plan["genie_additions"], indent=2) + "\n")
    manifest = {key: value for key, value in plan.items() if key not in {"source_sql", "schema_sql", "view_sql", "grant_sql", "genie_additions"}}
    manifest["artifacts"] = ["source_setup.sql", "lakehouse_setup.sql", "view_grants.sql", "genie_additions.json"]
    (directory / "plan.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return directory


def _field(value: Any, name: str, default: Any = None) -> Any:
    return value.get(name, default) if isinstance(value, dict) else getattr(value, name, default)


def _enum(value: Any) -> str:
    return str(getattr(value, "value", value) or "")


def existing_cdf_config(workspace: Any, options: SyncOptions) -> Any | None:
    matches = []
    for config in workspace.postgres.list_cdf_configs(parent=options.database_resource):
        source_match = _field(config, "postgres_schema") == options.analytics_schema
        target_match = (_field(config, "catalog"), _field(config, "schema")) == (options.catalog, options.raw_schema)
        if source_match and not target_match:
            raise ValueError("Existing immutable CDF configuration for this Postgres schema targets a different UC schema.")
        if target_match and not source_match:
            raise ValueError("The requested raw UC schema is already used by a different CDF source.")
        if source_match:
            matches.append(config)
    if len(matches) > 1:
        raise ValueError("Multiple CDF configurations match the source schema; refusing an ambiguous setup.")
    return matches[0] if matches else None


def execute_sql(workspace: Any, options: SyncOptions, statement: str, *, sleep: Callable = time.sleep, monotonic: Callable = time.monotonic) -> Any:
    response = workspace.statement_execution.execute_statement(
        statement=statement, warehouse_id=options.warehouse_id, wait_timeout="10s",
        row_limit=1000, byte_limit=1_000_000,
    )
    deadline = monotonic() + options.wait_timeout_seconds
    while True:
        status = _field(response, "status")
        state = _enum(_field(status, "state"))
        if state == "SUCCEEDED":
            return response
        if state not in {"PENDING", "RUNNING"}:
            error = _field(status, "error")
            raise RuntimeError(f"Warehouse setup statement {state or 'has no state'}: {_field(error, 'message', error)}")
        statement_id = _field(response, "statement_id")
        if not statement_id:
            raise RuntimeError("Warehouse returned an unfinished statement without an ID.")
        if monotonic() >= deadline:
            workspace.statement_execution.cancel_execution(statement_id=statement_id)
            raise TimeoutError(f"Warehouse setup statement timed out: {statement_id}")
        sleep(min(options.poll_interval_seconds, max(0, deadline - monotonic())))
        response = workspace.statement_execution.get_statement(statement_id=statement_id)


def wait_cdf_creation(workspace: Any, operation: Any, options: SyncOptions, *, sleep: Callable = time.sleep, monotonic: Callable = time.monotonic) -> dict[str, Any]:
    operation_name = operation.name()
    deadline = monotonic() + options.wait_timeout_seconds
    print("Waiting for native Lakebase CDF configuration creation…", flush=True)
    while True:
        state = workspace.postgres.get_operation(name=operation_name)
        if _field(state, "done"):
            if _field(state, "error"):
                error = _field(state, "error")
                raise RuntimeError(f"CDF configuration creation failed: {_field(error, 'message', error)}")
            response = _field(state, "response")
            if not response:
                raise RuntimeError("CDF creation completed without a configuration response.")
            return response
        if monotonic() >= deadline:
            raise TimeoutError(f"CDF configuration creation timed out: {operation_name}; rerun to adopt it once ready.")
        sleep(min(options.poll_interval_seconds, max(0, deadline - monotonic())))


def _missing_table(error: Exception) -> bool:
    return _field(error, "error_code") in {"NOT_FOUND", "RESOURCE_DOES_NOT_EXIST", "TABLE_OR_VIEW_NOT_FOUND", "SCHEMA_NOT_FOUND"} or type(error).__name__ in {"NotFound", "ResourceDoesNotExist"}


def validate_history_metadata(table: Any, name: str) -> None:
    columns = {_field(column, "name"): column for column in (_field(table, "columns") or [])}
    required = {*projections()[name]["columns"], "_sort_by", "_timestamp", "_pg_change_type"}
    missing = required - columns.keys()
    if missing:
        raise ValueError(f"CDF history for {name} is missing required columns: {', '.join(sorted(missing))}")
    sort_column = columns["_sort_by"]
    sort_type = str(_field(sort_column, "type_text") or _enum(_field(sort_column, "type_name"))).lower()
    if sort_type not in {"bigint", "long"}:
        raise ValueError(f"CDF _sort_by for {name} must be BIGINT, found {sort_type!r}; refusing an unsafe sequence order.")


def validate_shared_uc_targets(workspace: Any, options: SyncOptions, config: Any | None) -> set[str]:
    """Fail closed on occupied names in an explicitly shared UC schema.

    An existing history must be attributed to the exact CDF configuration already
    verified by existing_cdf_config. An existing view must contain this installer's
    query, rather than silently replacing another object's definition. Return the
    validated existing view names so repeat installs can skip their creation.
    This does not grant raw-history access or modify existing permissions.
    """
    if options.raw_schema.casefold() != options.schema.casefold():
        return set()
    validate_options(options)
    histories = {f"lb_{name}_history".casefold() for name in PROJECTION_NAMES}
    views = {f"cpq_{name}_current".casefold() for name in PROJECTION_NAMES}
    if len(histories) != 6 or len(views) != 6 or histories & views:
        raise ValueError("Shared UC history and view target names must be twelve distinct reviewed objects.")
    statuses = {}
    if config is not None:
        config_name = _field(config, "name")
        if not config_name:
            raise ValueError("The existing CDF configuration has no identity for shared-schema validation.")
        for status in workspace.postgres.list_cdf_statuses(parent=config_name):
            name = str(_field(status, "postgres_table", "")).rsplit(".", 1)[-1].strip('"')
            if name not in PROJECTION_NAMES or name in statuses:
                raise ValueError("Shared UC schema CDF must contain exactly the reviewed projection sources without duplicates.")
            statuses[name] = status

    def existing(full_name: str) -> Any | None:
        try:
            return workspace.tables.get(full_name=full_name)
        except Exception as error:
            if _missing_table(error):
                return None
            raise

    expected_views = dict(zip(projections(), view_statements(options)))
    existing_views = set()
    for name in PROJECTION_NAMES:
        full_name = f"{options.catalog}.{options.raw_schema}.lb_{name}_history"
        table = existing(full_name)
        if table is not None:
            status = statuses.get(name)
            if status is None or _field(status, "uc_table") != full_name or _enum(_field(table, "table_type")) == "VIEW":
                raise ValueError(f"Shared UC target {full_name} already exists without its matching native CDF history mapping.")
            validate_history_metadata(table, name)
        full_name = f"{options.catalog}.{options.schema}.cpq_{name}_current"
        table = existing(full_name)
        if table is not None:
            definition = _field(table, "view_definition")
            expected = expected_views[name].split("\nAS ", 1)[1]
            normalize = lambda query: " ".join(query.strip().rstrip(";").split()).casefold()
            if (_enum(_field(table, "table_type")) != "VIEW" or not isinstance(definition, str)
                    or normalize(definition) != normalize(expected)):
                raise ValueError(f"Shared UC target {full_name} is not this installer's expected current-state view; refusing to replace it.")
            existing_views.add(full_name)
    return existing_views


def wait_history_tables(workspace: Any, options: SyncOptions, cdf_name: str, *, sleep: Callable = time.sleep, monotonic: Callable = time.monotonic) -> None:
    deadline = monotonic() + options.wait_timeout_seconds
    last_progress = None
    while True:
        statuses = {str(_field(status, "postgres_table", "")).rsplit(".", 1)[-1].strip('"'): status
                    for status in workspace.postgres.list_cdf_statuses(parent=cdf_name)}
        ready = []
        progress = []
        for name in PROJECTION_NAMES:
            status = statuses.get(name)
            state = _enum(_field(status, "state"))
            progress.append(f"{name}={state or 'waiting'}")
            if state in {"CDF_STATE_SKIPPED", "CDF_STATE_TERMINATED"}:
                raise RuntimeError(f"CDF cannot stream {name}: {state}: {_field(status, 'status_detail', '')}")
            if state and state not in {"CDF_STATE_SNAPSHOTTING", "CDF_STATE_STREAMING"}:
                raise RuntimeError(f"Unexpected native CDF state for {name}: {state}: {_field(status, 'status_detail', '')}")
            expected = f"{options.catalog}.{options.raw_schema}.lb_{name}_history"
            if _field(status, "uc_table") not in {None, "", expected}:
                raise ValueError(f"CDF history destination mismatch for {name}: {_field(status, 'uc_table')}")
            if state != "CDF_STATE_STREAMING":
                continue
            try:
                table = workspace.tables.get(full_name=expected)
            except Exception as error:
                if _missing_table(error):
                    continue
                raise
            validate_history_metadata(table, name)
            ready.append(name)
        summary = ", ".join(progress)
        if summary != last_progress:
            print(f"Native CDF progress: {summary}", flush=True)
            last_progress = summary
        if len(ready) == len(PROJECTION_NAMES):
            return
        if monotonic() >= deadline:
            missing = sorted(set(PROJECTION_NAMES) - set(ready))
            raise TimeoutError(f"CDF histories are not ready: {', '.join(missing)}. Configuration remains installed; rerun to continue.")
        sleep(min(options.poll_interval_seconds, max(0, deadline - monotonic())))


def apply_sync(options: SyncOptions, workspace: Any, plan: dict[str, Any], *, connect: Callable | None = None) -> dict[str, Any]:
    """Apply only after all non-mutating target/configuration checks succeed."""
    validate_options(options)
    flag = workspace.workspace_settings_v2.get_public_workspace_setting(name="lakebase_cdf")
    if _field(_field(flag, "effective_boolean_val"), "value") is not True:
        raise ValueError("Native Lakebase CDF is not enabled for this workspace (lakebase_cdf).")
    catalog = workspace.catalogs.get(name=options.catalog)
    storage_root = _field(catalog, "storage_root") or ""
    storage_location = _field(catalog, "storage_location") or storage_root
    cloud_storage = re.compile(r"^(s3|abfss|gs)://[^/]+(?:/.*)?$")
    if (
        _enum(_field(catalog, "catalog_type")) != "MANAGED_CATALOG"
        or not cloud_storage.fullmatch(storage_root)
        or not cloud_storage.fullmatch(storage_location)
        or any(marker in (storage_root + storage_location).lower() for marker in ("__default_storage", "default-storage"))
    ):
        raise ValueError("Native CDF requires a managed UC catalog with explicit non-default cloud managed storage.")
    warehouse = workspace.warehouses.get(id=options.warehouse_id)
    if _field(warehouse, "enable_serverless_compute") is not True:
        raise ValueError("Quote analytics setup requires the explicitly configured serverless SQL warehouse.")
    database = workspace.postgres.get_database(name=options.database_resource)
    actual_database = _field(_field(database, "status"), "postgres_database")
    if actual_database != options.database_name:
        raise ValueError(f"Database resource resolves to {actual_database!r}, not the requested database_name.")
    endpoint = workspace.postgres.get_endpoint(name=options.endpoint)
    host = _field(_field(_field(endpoint, "status"), "hosts"), "host")
    if not host:
        raise ValueError("Postgres endpoint does not expose a read-write host.")
    config = existing_cdf_config(workspace, options)
    validate_shared_uc_targets(workspace, options, config)
    genie = workspace.genie.get_space(space_id=options.genie_space_id, include_serialized_space=True)
    if _field(genie, "warehouse_id") != options.warehouse_id:
        raise ValueError("Existing Genie warehouse_id differs from --warehouse-id; setup does not change the Genie warehouse.")
    exported = _field(genie, "serialized_space")
    if not isinstance(exported, str) or not exported.strip():
        raise ValueError("Existing Genie export is unavailable; CAN EDIT is required to preserve it.")
    merged = merge_genie_export(exported, options)
    genie_changed = json.loads(merged) != json.loads(exported)
    etag = _field(genie, "etag")
    if genie_changed and not etag:
        raise ValueError("Genie did not return an ETag; refusing an unprotected configuration replacement.")
    directory = write_plan_artifacts(options, plan)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    backup = directory / f"genie_before_{stamp}.json"
    backup.write_text(json.dumps({"space_id": options.genie_space_id, "etag": etag, "serialized_space": json.loads(exported)}, indent=2) + "\n")
    (directory / "genie_after.json").write_text(json.dumps(json.loads(merged), indent=2) + "\n")
    identity = _field(workspace.current_user.me(), "user_name")
    if not identity:
        raise ValueError("The configured workspace identity has no Postgres user name.")
    print("Checking warehouse and UC schema creation before installing source triggers…", flush=True)
    for statement in plan["schema_sql"]:
        execute_sql(workspace, options, statement)
    credential = workspace.postgres.generate_database_credential(endpoint=options.endpoint)
    token = _field(credential, "token")
    if not token:
        raise ValueError("Postgres credential generation returned no token.")
    if connect is None:
        import psycopg
        connect = psycopg.connect
    print("Installing restricted source projections atomically…", flush=True)
    with connect(host=host, port=5432, dbname=options.database_name, user=identity,
                 password=token, sslmode="require", connect_timeout=15) as connection:
        with connection.transaction(), connection.cursor() as cursor:
            cursor.execute(plan["source_sql"], prepare=False)
    if config is None:
        from databricks.sdk.service.postgres import CdfConfig
        operation = workspace.postgres.create_cdf_config(
            parent=options.database_resource,
            cdf_config=CdfConfig(catalog=options.catalog, schema=options.raw_schema, postgres_schema=options.analytics_schema),
            cdf_config_id=options.analytics_schema,
        )
        config = wait_cdf_creation(workspace, operation, options)
    cdf_name = _field(config, "name")
    if not cdf_name:
        raise ValueError("CDF configuration has no resource name; cannot inspect replication readiness.")
    wait_history_tables(workspace, options, cdf_name)
    print("Creating current-state views and granting view-only app access…", flush=True)
    existing_views = validate_shared_uc_targets(workspace, options, config)
    for name, statement in zip(projections(), plan["view_sql"]):
        if f"{options.catalog}.{options.schema}.cpq_{name}_current" not in existing_views:
            execute_sql(workspace, options, statement)
    for example in plan["genie_additions"]["instructions"]["example_question_sqls"]:
        for statement in example["sql"]:
            execute_sql(workspace, options, "EXPLAIN " + statement)
    grant_targets = [
        ("catalog", options.catalog, "USE_CATALOG"),
        ("schema", f"{options.catalog}.{options.schema}", "USE_SCHEMA"),
        *[("table", f"{options.catalog}.{options.schema}.cpq_{name}_current", "SELECT") for name in PROJECTION_NAMES],
    ]
    for (securable_type, full_name, privilege), statement in zip(grant_targets, plan["grant_sql"], strict=True):
        if not has_effective_privilege(workspace, securable_type=securable_type, full_name=full_name, principal=options.app_client_id, privilege=privilege):
            execute_sql(workspace, options, statement)
    if genie_changed:
        print("Extending the existing Genie configuration with ETag protection…", flush=True)
        workspace.api_client.do(
            "PATCH", f"/api/2.0/genie/spaces/{options.genie_space_id}",
            body={"serialized_space": merged, "etag": etag},
            query={"update_mask": "serialized_space"},
        )
    result = {"status": "ok", "cdf_config": cdf_name, "genie_space_id": options.genie_space_id,
              "genie_changed": genie_changed, "genie_backup": str(backup),
              "views": [f"{options.catalog}.{options.schema}.cpq_{name}_current" for name in PROJECTION_NAMES]}
    (directory / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def main(argv: list[str] | None = None) -> None:
    options = parse_args(argv)
    plan = build_plan(options)
    directory = write_plan_artifacts(options, plan)
    if not options.apply:
        print(json.dumps({"status": "planned", "remote_changes": False, "artifacts_dir": str(directory),
                          "next_step": "Review the SQL and Genie additions, then rerun the same command with --apply."}, indent=2))
        return
    from databricks.sdk import WorkspaceClient
    result = apply_sync(options, WorkspaceClient(profile=options.profile), plan)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
