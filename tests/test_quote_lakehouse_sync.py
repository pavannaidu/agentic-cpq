from __future__ import annotations

import importlib
import json
import sqlite3
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, Mock, patch

import pytest


BOOTSTRAP = Path(__file__).resolve().parents[1] / "src" / "bootstrap"
sys.path.insert(0, str(BOOTSTRAP))
sync = importlib.import_module("quote_lakehouse_sync")


def options(tmp_path: Path, **overrides):
    values = dict(
        profile="configured-profile", endpoint="projects/p/branches/b/endpoints/e",
        database_resource="projects/p/branches/b/databases/d", database_name="cpq_database",
        catalog="catalog", raw_schema="quote_history", schema="quote_analytics",
        source_schema="cpq", analytics_schema="cpq_analytics", reference_schema="agentic_cpq_ref",
        warehouse_id="warehouse", genie_space_id="existing-genie", app_client_id="app-principal",
        artifacts_dir=tmp_path, wait_timeout_seconds=1, poll_interval_seconds=0.1,
    )
    values.update(overrides)
    return sync.SyncOptions(**values)


def history_metadata(name: str, sort_type="bigint"):
    columns = [NS(name=column, type_text="string") for column in sync.projections()[name]["columns"]]
    columns.extend([NS(name="_sort_by", type_text=sort_type), NS(name="_timestamp", type_text="timestamp"),
                    NS(name="_pg_change_type", type_text="string")])
    return NS(columns=columns)


def cdf_statuses(cfg, state="CDF_STATE_STREAMING"):
    return [NS(postgres_table=name, state=state, status_detail="", uc_table=f"{cfg.catalog}.{cfg.raw_schema}.lb_{name}_history")
            for name in sync.PROJECTION_NAMES]


def workspace(cfg):
    existing = {"version": 2, "data_sources": {"tables": [{"identifier": "catalog.seed.accounts"}],
                "volumes": [{"path": "/Volumes/catalog/seed/guidance/"}]}, "future_key": "keep"}
    return NS(
        workspace_settings_v2=NS(get_public_workspace_setting=Mock(return_value=NS(effective_boolean_val=NS(value=True)))),
        catalogs=NS(get=Mock(return_value=NS(catalog_type="MANAGED_CATALOG", storage_root="s3://managed-root/", storage_location="s3://managed-root/catalog/"))),
        warehouses=NS(get=Mock(return_value=NS(enable_serverless_compute=True))),
        postgres=NS(
            get_database=Mock(return_value=NS(status=NS(postgres_database=cfg.database_name))),
            get_endpoint=Mock(return_value=NS(status=NS(hosts=NS(host="read-write.example")))),
            list_cdf_configs=Mock(return_value=[NS(postgres_schema=cfg.analytics_schema, catalog=cfg.catalog,
                schema=cfg.raw_schema, name=cfg.database_resource + "/cdf-configs/" + cfg.analytics_schema)]),
            generate_database_credential=Mock(return_value=NS(token="test-credential")),
            list_cdf_statuses=Mock(return_value=cdf_statuses(cfg)),
        ),
        genie=NS(get_space=Mock(return_value=NS(serialized_space=json.dumps(existing), etag="revision-7", warehouse_id=cfg.warehouse_id))),
        current_user=NS(me=Mock(return_value=NS(user_name="installer@example.com"))),
        tables=NS(get=Mock(side_effect=lambda full_name: history_metadata(full_name.rsplit(".lb_", 1)[1].removesuffix("_history")))),
        api_client=NS(do=Mock()),
        grants=NS(get_effective=Mock(return_value=NS(privilege_assignments=[], next_page_token=None))),
    )


def shared_workspace(cfg):
    ws = workspace(cfg)
    tables = {}
    for name, statement in zip(sync.projections(), sync.view_statements(cfg)):
        tables[f"{cfg.catalog}.{cfg.raw_schema}.lb_{name}_history"] = history_metadata(name)
        tables[f"{cfg.catalog}.{cfg.schema}.cpq_{name}_current"] = NS(
            table_type="VIEW", view_definition=statement.split("\nAS ", 1)[1],
        )
    ws.tables.get.side_effect = lambda full_name: tables[full_name]
    return ws, tables


class Clock:
    def __init__(self):
        self.now = 0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def test_current_line_view_excludes_preimages_and_deleted_ids_without_collapsing_care(tmp_path):
    cfg = options(tmp_path)
    statement = dict(zip(sync.projections(), sync.view_statements(cfg)))["quote_lines"]
    select = statement.split("\nAS ", 1)[1].replace("`catalog`.`quote_history`.`lb_quote_lines_history`", "history")
    columns = sync.projections()["quote_lines"]["columns"]
    with sqlite3.connect(":memory:") as connection:
        connection.execute("CREATE TABLE history (" + ",".join(f'"{column}"' for column in columns) + ",_sort_by BIGINT,_timestamp TEXT,_pg_change_type TEXT)")

        def event(line_id, sequence, operation, **values):
            row = dict(id=line_id, draft_order_id="draft-1", sku="CHAIR", quantity=1,
                       _sort_by=sequence, _timestamp=f"event-{sequence}", _pg_change_type=operation, **values)
            connection.execute("INSERT INTO history (" + ",".join(row) + ") VALUES (" + ",".join("?" for _ in row) + ")", tuple(row.values()))

        event(1, 1, "insert")
        event(1, 2, "update_postimage", total_price=200)
        event(1, 3, "update_preimage", total_price=100)
        event(2, 4, "insert")
        event(2, 5, "delete")
        event(3, 6, "insert", is_addon=True, covers_sku="CHAIR", total_price=20)
        event(4, 7, "insert", is_addon=True, covers_sku="DELIVERY", total_price=30)
        event(5, "9", "insert", total_price=9)
        event(5, "10", "update_postimage", total_price=10)
        cursor = connection.execute(select)
        rows = {row[0]: dict(zip([column[0] for column in cursor.description], row)) for row in cursor.fetchall()}
    assert set(rows) == {1, 3, 4, 5}
    assert rows[1]["total_price"] == 200
    assert rows[1]["lakehouse_synced_at"] == "event-2"
    assert rows[3]["covers_sku"] == "CHAIR"
    assert rows[4]["covers_sku"] == "DELIVERY"
    assert rows[5]["total_price"] == 10
    assert "_sort_by" not in rows[1]
    assert "_pg_change_type" not in rows[1]


def test_generated_lines_use_composite_key_and_no_business_timestamp_sort(tmp_path):
    statement = dict(zip(sync.projections(), sync.view_statements(options(tmp_path))))["generated_quote_lines"]
    assert "PARTITION BY `quote_id`, `position` ORDER BY CAST(`_sort_by` AS BIGINT) DESC" in statement
    assert "_pg_lsn" not in statement
    assert "ORDER BY created_at" not in statement
    assert statement.index("<> 'update_preimage'") < statement.index("_cpq_latest = 1") < statement.index("<> 'delete'")


def test_grants_cover_only_curated_views(tmp_path):
    cfg = options(tmp_path, app_client_id="principal`quoted")
    statements = sync.grant_statements(cfg)
    assert len(statements) == 8
    assert sum("GRANT SELECT" in statement for statement in statements) == 6
    assert all(cfg.raw_schema not in statement for statement in statements)
    assert all("`principal``quoted`" in statement for statement in statements)
    assert not any("ALL TABLES" in statement or "CREATE" in statement for statement in statements)


def test_shared_uc_schema_requires_opt_in_and_preserves_the_safe_projection_and_grant_contract(tmp_path):
    cfg = options(tmp_path, raw_schema="assigned_demo", schema="ASSIGNED_DEMO")
    with pytest.raises(ValueError, match="--allow-shared-uc-schema"):
        sync.build_plan(cfg)
    cfg = replace(cfg, allow_shared_uc_schema=True)
    plan = sync.build_plan(cfg)
    assert plan["allow_shared_uc_schema"] is True
    assert plan["schema_sql"] == ["CREATE SCHEMA IF NOT EXISTS `catalog`.`assigned_demo`"]
    assert len(plan["view_sql"]) == 6
    assert all(statement.startswith("CREATE VIEW ") for statement in plan["view_sql"])
    assert plan["source_sql"].count('CREATE TABLE IF NOT EXISTS "cpq_analytics".') == 6
    grants = plan["grant_sql"]
    assert len(grants) == 8
    assert sum("GRANT SELECT ON TABLE" in statement for statement in grants) == 6
    assert not any("_history" in statement or "ALL TABLES" in statement or "ALL PRIVILEGES" in statement for statement in grants)
    assert {table["identifier"] for table in plan["genie_additions"]["data_sources"]["tables"]} == {
        f"catalog.ASSIGNED_DEMO.cpq_{name}_current" for name in sync.PROJECTION_NAMES
    }


def test_shared_uc_schema_accepts_only_its_matching_histories_and_view_definitions(tmp_path):
    cfg = options(tmp_path, raw_schema="assigned_demo", schema="assigned_demo", allow_shared_uc_schema=True)
    ws, tables = shared_workspace(cfg)
    # Harmless SQL formatting differences should not prevent repeat installation.
    view = tables[f"{cfg.catalog}.{cfg.schema}.cpq_accounts_current"]
    view.view_definition = "\n" + view.view_definition.replace("\n", "  ") + ";\n"
    sync.validate_shared_uc_targets(ws, cfg, sync.existing_cdf_config(ws, cfg))
    assert ws.tables.get.call_count == 12
    ws.postgres.generate_database_credential.assert_not_called()


@pytest.mark.parametrize("fault,match", [
    ("unowned_history", "matching native CDF"),
    ("history_destination", "matching native CDF"),
    ("history_view", "matching native CDF"),
    ("history_columns", "missing required columns"),
    ("view_table", "refusing to replace"),
    ("view_query", "refusing to replace"),
    ("extra_source", "reviewed projection sources"),
])
def test_shared_uc_collisions_fail_before_source_or_grant_changes(tmp_path, fault, match):
    cfg = options(tmp_path, raw_schema="assigned_demo", schema="assigned_demo", allow_shared_uc_schema=True)
    ws, tables = shared_workspace(cfg)
    history = tables[f"{cfg.catalog}.{cfg.raw_schema}.lb_quote_workspaces_history"]
    view = tables[f"{cfg.catalog}.{cfg.schema}.cpq_quote_workspaces_current"]
    if fault == "unowned_history": ws.postgres.list_cdf_configs.return_value = []
    if fault == "history_destination": ws.postgres.list_cdf_statuses.return_value[0].uc_table = "catalog.other.history"
    if fault == "history_view": history.table_type = "VIEW"
    if fault == "history_columns": history.columns = []
    if fault == "view_table": view.table_type = "MANAGED"
    if fault == "view_query": view.view_definition = "SELECT * FROM unrelated_private_table"
    if fault == "extra_source": ws.postgres.list_cdf_statuses.return_value.append(NS(postgres_table="conversations"))
    connect = Mock(side_effect=AssertionError("must not connect"))
    with patch.object(sync, "execute_sql") as sql:
        with pytest.raises(ValueError, match=match):
            sync.apply_sync(cfg, ws, sync.build_plan(cfg), connect=connect)
    sql.assert_not_called()
    connect.assert_not_called()
    ws.postgres.generate_database_credential.assert_not_called()
    ws.api_client.do.assert_not_called()


def test_shared_schema_creates_missing_views_without_replacement_and_repeats_safely(tmp_path):
    cfg = options(tmp_path, raw_schema="assigned_demo", schema="assigned_demo", allow_shared_uc_schema=True)
    ws, all_tables = shared_workspace(cfg)
    tables = {}

    class NotFound(Exception):
        error_code = "NOT_FOUND"

    def get(full_name):
        if full_name not in tables:
            raise NotFound(full_name)
        return tables[full_name]

    ws.tables.get.side_effect = get
    connection = MagicMock()
    connection.__enter__.return_value = connection
    plan = sync.build_plan(cfg)
    executed = []

    def sql(_workspace, _options, statement):
        executed.append(statement)
        for name, expected in zip(sync.projections(), plan["view_sql"]):
            if statement == expected:
                target = f"{cfg.catalog}.{cfg.schema}.cpq_{name}_current"
                assert target not in tables
                tables[target] = all_tables[target]

    def histories_ready(*args):
        tables.update({name: table for name, table in all_tables.items() if ".lb_" in name})

    with patch.object(sync, "execute_sql", side_effect=sql), patch.object(sync, "wait_history_tables", side_effect=histories_ready):
        sync.apply_sync(cfg, ws, plan, connect=Mock(return_value=connection))
        assert sum(statement.startswith("CREATE VIEW ") for statement in executed) == 6
        executed.clear()
        sync.apply_sync(cfg, ws, plan, connect=Mock(return_value=connection))
    assert not any(statement.startswith("CREATE VIEW ") or "CREATE OR REPLACE" in statement for statement in executed)
    assert [statement for statement in executed if statement.startswith("GRANT")] == plan["grant_sql"]
    assert all("_history" not in statement for statement in executed if statement.startswith("GRANT"))


def test_genie_additions_preserve_existing_config_and_explain_boundaries(tmp_path):
    cfg = options(tmp_path)
    original = {"version": 2, "future": {"keep": True}, "data_sources": {"volumes": [{"path": "/Volumes/c/s/docs/"}],
                "tables": [{"identifier": "c.s.seed_table"}]},
                "instructions": {"text_instructions": [{"id": "old", "content": ["Keep guidance"]}]}}
    merged = sync.merge_genie_export(json.dumps(original), cfg)
    parsed = json.loads(merged)
    assert parsed["future"] == original["future"]
    assert parsed["data_sources"]["volumes"] == original["data_sources"]["volumes"]
    assert len(parsed["data_sources"]["tables"]) == 7
    assert {"id": "old", "content": ["Keep guidance"]} in parsed["instructions"]["text_instructions"]
    assert parsed["instructions"]["text_instructions"] == original["instructions"]["text_instructions"]
    assert len(parsed["instructions"]["text_instructions"]) == 1
    assert sync.merge_genie_export(merged, cfg) == merged
    additions = sync.genie_additions(cfg)
    assert "benchmarks" not in additions
    assert "text_instructions" not in additions["instructions"]
    assert len(additions["instructions"]["example_question_sqls"]) == 3
    assert "not feed-health" in sync.COLUMN_DESCRIPTIONS["lakehouse_synced_at"]
    assert "not actionable" in sync.DESCRIPTIONS["quote_workspaces"]
    assert "never deduplicate by SKU" in sync.DESCRIPTIONS["quote_lines"]


def test_genie_limit_fails_before_any_apply(tmp_path):
    original = {"version": 2, "data_sources": {"tables": [{"identifier": f"c.s.table_{i}"} for i in range(25)]}}
    with pytest.raises(ValueError, match="30-table"):
        sync.merge_genie_export(json.dumps(original), options(tmp_path))


@pytest.mark.parametrize("overrides,match", [
    ({"raw_schema": "quote_analytics"}, "separate UC"),
    ({"analytics_schema": "cpq"}, "dedicated"),
    ({"analytics_schema": "_analytics"}, "start with a letter"),
    ({"endpoint": "projects/p/branches/other/endpoints/e"}, "same branch"),
    ({"endpoint": "endpoint-id"}, "full Postgres"),
    ({"poll_interval_seconds": 61}, "at most 30"),
])
def test_invalid_options_fail_before_remote_calls(tmp_path, overrides, match):
    with pytest.raises(ValueError, match=match):
        sync.build_plan(options(tmp_path, **overrides))


@pytest.mark.parametrize("shared_schema", [False, True])
def test_default_cli_plan_runs_without_sdk_or_driver(tmp_path, shared_schema):
    command = [sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(BOOTSTRAP)!r}); import quote_lakehouse_sync as m; m.main(sys.argv[1:]); assert not any(n.startswith(('databricks', 'psycopg', 'pyspark')) for n in sys.modules)"]
    cfg = options(tmp_path, **({"raw_schema": "assigned_demo", "schema": "assigned_demo"} if shared_schema else {}))
    for key in ("profile", "endpoint", "database_resource", "database_name", "catalog", "raw_schema", "schema", "source_schema", "analytics_schema", "reference_schema", "warehouse_id", "genie_space_id", "app_client_id", "artifacts_dir"):
        command.extend(["--" + key.replace("_", "-"), str(getattr(cfg, key))])
    if shared_schema:
        command.append("--allow-shared-uc-schema")
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    assert json.loads(result.stdout)["remote_changes"] is False
    assert {file.name for file in tmp_path.iterdir()} == {"source_setup.sql", "lakehouse_setup.sql", "view_grants.sql", "genie_additions.json", "plan.json"}


def test_cdf_adopts_exact_mapping_and_rejects_source_or_target_conflicts(tmp_path):
    cfg = options(tmp_path)
    ws = workspace(cfg)
    assert sync.existing_cdf_config(ws, cfg).postgres_schema == cfg.analytics_schema
    ws.postgres.list_cdf_configs.return_value[0].schema = "other"
    with pytest.raises(ValueError, match="different UC"):
        sync.existing_cdf_config(ws, cfg)
    ws.postgres.list_cdf_configs.return_value[0].schema = cfg.raw_schema
    ws.postgres.list_cdf_configs.return_value[0].postgres_schema = "another_source"
    with pytest.raises(ValueError, match="different CDF source"):
        sync.existing_cdf_config(ws, cfg)


def test_wait_requires_streaming_and_validates_typed_sequence(tmp_path):
    cfg = options(tmp_path)
    ws = workspace(cfg)
    ws.postgres.list_cdf_statuses.side_effect = [cdf_statuses(cfg, "CDF_STATE_SNAPSHOTTING"), cdf_statuses(cfg)]
    clock = Clock()
    sync.wait_history_tables(ws, cfg, "config-resource", sleep=clock.sleep, monotonic=clock.monotonic)
    assert clock.now > 0
    ws.postgres.list_cdf_statuses.assert_called_with(parent="config-resource")
    assert ws.tables.get.call_count == 6
    with pytest.raises(ValueError, match="must be BIGINT"):
        sync.validate_history_metadata(history_metadata("quote_lines", "string"), "quote_lines")


@pytest.mark.parametrize("state", ["CDF_STATE_SKIPPED", "CDF_STATE_TERMINATED", "NEW_ERROR_STATE"])
def test_wait_fails_known_and_unknown_cdf_errors_immediately(tmp_path, state):
    cfg = options(tmp_path)
    ws = workspace(cfg)
    ws.postgres.list_cdf_statuses.return_value = cdf_statuses(cfg, state)
    ws.postgres.list_cdf_statuses.return_value[0].status_detail = "source not eligible"
    with pytest.raises(RuntimeError, match="source not eligible"):
        sync.wait_history_tables(ws, cfg, "config-resource", sleep=Mock(side_effect=AssertionError("must not sleep")))


def test_wait_times_out_without_installing_views(tmp_path):
    cfg = options(tmp_path)
    ws = workspace(cfg)
    ws.postgres.list_cdf_statuses.return_value = []
    clock = Clock()
    with pytest.raises(TimeoutError, match="rerun to continue"):
        sync.wait_history_tables(ws, cfg, "config-resource", sleep=clock.sleep, monotonic=clock.monotonic)
    assert clock.now == cfg.wait_timeout_seconds


def test_statement_wait_checks_failure_and_cancels_timeout(tmp_path):
    cfg = options(tmp_path)
    ws = NS(statement_execution=NS(
        execute_statement=Mock(return_value=NS(status=NS(state="RUNNING"), statement_id="statement-id")),
        get_statement=Mock(return_value=NS(status=NS(state="SUCCEEDED"))), cancel_execution=Mock(),
    ))
    clock = Clock()
    sync.execute_sql(ws, cfg, "EXPLAIN SELECT 1", sleep=clock.sleep, monotonic=clock.monotonic)
    ws.statement_execution.get_statement.assert_called_once_with(statement_id="statement-id")
    ws.statement_execution.get_statement.return_value = NS(status=NS(state="RUNNING"), statement_id="statement-id")
    clock = Clock()
    with pytest.raises(TimeoutError):
        sync.execute_sql(ws, cfg, "SELECT 1", sleep=clock.sleep, monotonic=clock.monotonic)
    ws.statement_execution.cancel_execution.assert_called_once_with(statement_id="statement-id")
    ws.statement_execution.execute_statement.return_value = NS(status=NS(state="FAILED", error=NS(message="insufficient privileges")))
    with pytest.raises(RuntimeError, match="insufficient privileges"):
        sync.execute_sql(ws, cfg, "CREATE SCHEMA x")


@pytest.mark.parametrize("fault,match", [
    ("flag", "not enabled"), ("catalog", "non-default"), ("warehouse", "serverless"),
    ("database", "resolves"), ("genie_warehouse", "differs"), ("export", "unavailable"), ("etag", "ETag"),
])
def test_preflight_failures_never_install_source_or_mint_credentials(tmp_path, fault, match):
    cfg = options(tmp_path)
    ws = workspace(cfg)
    if fault == "flag": ws.workspace_settings_v2.get_public_workspace_setting.return_value.effective_boolean_val.value = False
    if fault == "catalog": ws.catalogs.get.return_value.storage_root = ""
    if fault == "warehouse": ws.warehouses.get.return_value.enable_serverless_compute = False
    if fault == "database": ws.postgres.get_database.return_value.status.postgres_database = "wrong_database"
    if fault == "genie_warehouse": ws.genie.get_space.return_value.warehouse_id = "different"
    if fault == "export": ws.genie.get_space.return_value.serialized_space = None
    if fault == "etag": ws.genie.get_space.return_value.etag = None
    connect = Mock(side_effect=AssertionError("must not connect"))
    with pytest.raises(ValueError, match=match):
        sync.apply_sync(cfg, ws, sync.build_plan(cfg), connect=connect)
    connect.assert_not_called()
    ws.postgres.generate_database_credential.assert_not_called()
    ws.api_client.do.assert_not_called()


def test_apply_is_atomic_at_source_backs_up_genie_and_explains_before_patch(tmp_path):
    cfg = options(tmp_path, apply=True)
    ws = workspace(cfg)
    plan = sync.build_plan(cfg)
    connection = MagicMock()
    connection.__enter__.return_value = connection
    cursor = connection.cursor.return_value.__enter__.return_value
    events = []
    connect = Mock(side_effect=lambda **kwargs: (events.append("source-connect") or connection))

    def sql(_workspace, _options, statement):
        events.append(statement)

    def patch_genie(*args, **kwargs):
        assert len(list(tmp_path.glob("genie_before_*.json"))) >= 1
        assert sum(item.startswith("EXPLAIN ") for item in events if isinstance(item, str)) == 3
        assert kwargs["body"]["etag"] == "revision-7"
        assert kwargs["query"] == {"update_mask": "serialized_space"}

    ws.api_client.do.side_effect = patch_genie
    with patch.object(sync, "execute_sql", side_effect=sql), patch.object(sync, "wait_history_tables"):
        result = sync.apply_sync(cfg, ws, plan, connect=connect)
    assert events[:2] == plan["schema_sql"]
    assert events[2] == "source-connect"
    connection.transaction.assert_called_once()
    cursor.execute.assert_called_once_with(plan["source_sql"], prepare=False)
    ws.postgres.generate_database_credential.assert_called_once_with(endpoint=cfg.endpoint)
    assert connect.call_args.kwargs["dbname"] == cfg.database_name
    assert connect.call_args.kwargs["user"] == "installer@example.com"
    assert Path(result["genie_backup"]).exists()
    assert result["genie_changed"] is True
    backup = json.loads(Path(result["genie_backup"]).read_text())
    assert backup["etag"] == "revision-7"
    assert backup["serialized_space"]["future_key"] == "keep"
    assert "test-credential" not in "".join(file.read_text() for file in tmp_path.iterdir())
    ws.genie.get_space.return_value.serialized_space = sync.merge_genie_export(ws.genie.get_space.return_value.serialized_space, cfg)
    ws.api_client.do.reset_mock()
    with patch.object(sync, "execute_sql"), patch.object(sync, "wait_history_tables"):
        repeat = sync.apply_sync(cfg, ws, plan, connect=Mock(return_value=connection))
    assert repeat["genie_changed"] is False
    ws.api_client.do.assert_not_called()


def test_schema_privilege_error_occurs_before_source_connection(tmp_path):
    cfg = options(tmp_path)
    ws = workspace(cfg)
    connect = Mock()
    with patch.object(sync, "execute_sql", side_effect=RuntimeError("schema privileges")):
        with pytest.raises(RuntimeError, match="schema privileges"):
            sync.apply_sync(cfg, ws, sync.build_plan(cfg), connect=connect)
    connect.assert_not_called()
    ws.postgres.generate_database_credential.assert_not_called()


def test_apply_skips_only_proven_inherited_app_grants_and_keeps_reviewed_sql_plan(tmp_path):
    cfg = options(tmp_path)
    ws = workspace(cfg)
    plan = sync.build_plan(cfg)
    reviewed_grants = list(plan["grant_sql"])
    ws.grants.get_effective.return_value = NS(privilege_assignments=[NS(principal="account users", privileges=[
        NS(privilege=privilege, inherited_from_name=cfg.catalog, inherited_from_type="CATALOG")
        for privilege in ("USE_CATALOG", "USE_SCHEMA", "SELECT")
    ])])
    connection = MagicMock()
    connection.__enter__.return_value = connection
    with patch.object(sync, "execute_sql") as execute, patch.object(sync, "wait_history_tables"):
        sync.apply_sync(cfg, ws, plan, connect=Mock(return_value=connection))
    assert not any(call.args[2].startswith("GRANT") for call in execute.call_args_list)
    assert plan["grant_sql"] == reviewed_grants == sync.grant_statements(cfg)
    assert ws.grants.get_effective.call_count == 8
    assert all(call.kwargs["principal"] == cfg.app_client_id for call in ws.grants.get_effective.call_args_list)


def test_apply_executes_exact_missing_view_grant_after_effective_permission_check(tmp_path):
    cfg = options(tmp_path)
    ws = workspace(cfg)
    plan = sync.build_plan(cfg)
    missing = f"{cfg.catalog}.{cfg.schema}.cpq_accounts_current"

    def effective(**kwargs):
        privileges = [] if kwargs["full_name"] == missing else [NS(privilege="ALL_PRIVILEGES")]
        return NS(privilege_assignments=[NS(principal="account users", privileges=privileges)])

    ws.grants.get_effective.side_effect = effective
    connection = MagicMock()
    connection.__enter__.return_value = connection
    with patch.object(sync, "execute_sql") as execute, patch.object(sync, "wait_history_tables"):
        sync.apply_sync(cfg, ws, plan, connect=Mock(return_value=connection))
    granted = [call.args[2] for call in execute.call_args_list if call.args[2].startswith("GRANT")]
    assert granted == [plan["grant_sql"][-1]]


def test_apply_permission_inspection_failure_aborts_grants_and_genie_patch(tmp_path):
    cfg = options(tmp_path)
    ws = workspace(cfg)
    ws.grants.get_effective.side_effect = PermissionError("cannot inspect grants")
    connection = MagicMock()
    connection.__enter__.return_value = connection
    with patch.object(sync, "execute_sql") as execute, patch.object(sync, "wait_history_tables"):
        with pytest.raises(RuntimeError, match="Cannot inspect effective USE_CATALOG"):
            sync.apply_sync(cfg, ws, sync.build_plan(cfg), connect=Mock(return_value=connection))
    assert not any(call.args[2].startswith("GRANT") for call in execute.call_args_list)
    ws.api_client.do.assert_not_called()
