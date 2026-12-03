from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agentic_cpq_demo.demo_data import PRODUCTS


_PATH = Path(__file__).resolve().parents[1] / "src/bootstrap/enrich_catalog_metadata.py"
_SPEC = importlib.util.spec_from_file_location("enrich_catalog_metadata", _PATH)
assert _SPEC and _SPEC.loader
metadata = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(metadata)


def existing_product(index: int = 0) -> dict:
    product = copy.deepcopy(PRODUCTS[index])
    return {"id": index + 100, **product, "bundle_tags_text": ", ".join(product["bundle_tags"])}


def test_delta_changes_only_existing_metadata_and_preserves_input_and_surrogate_id() -> None:
    live = existing_product()
    live.update(description="Earlier catalog description", bundle_tags=["operatory"], bundle_tags_text="operatory")
    before = copy.deepcopy(live)

    plan = metadata.metadata_delta([live])

    assert plan["can_apply"]
    assert len(plan["updates"]) == 1
    assert set(plan["updates"][0]) == {"sku", "description", "bundle_tags", "bundle_tags_text"}
    assert live == before
    assert "id" not in plan["updates"][0]
    assert "unit_price" not in plan["updates"][0]
    assert plan["missing_source_skus"] == sorted({product["sku"] for product in PRODUCTS} - {live["sku"]})


def test_metadata_delta_is_idempotent_and_leaves_live_only_rows_untouched() -> None:
    live = existing_product()
    live["description"] = "Earlier catalog description"
    extra = {**existing_product(), "sku": "EXISTING-CUSTOM-SKU"}
    plan = metadata.metadata_delta([live, extra])
    enriched = {**live, **plan["updates"][0]}

    repeated = metadata.metadata_delta([enriched, extra])

    assert repeated["updates"] == []
    assert repeated["unchanged_skus"] == [live["sku"]]
    assert repeated["untouched_live_skus"] == ["EXISTING-CUSTOM-SKU"]


def test_existing_custom_tags_are_retained_before_planning_tags() -> None:
    live = existing_product()
    live.update(bundle_tags=["custom:seller-approved", "operatory"], bundle_tags_text="custom:seller-approved, operatory")

    update = metadata.metadata_delta([live])["updates"][0]

    assert update["bundle_tags"][:2] == ["custom:seller-approved", "operatory"]
    assert set(live["bundle_tags"]) <= set(update["bundle_tags"])
    assert update["bundle_tags_text"] == ", ".join(update["bundle_tags"])


@pytest.mark.parametrize("sku,title", list(metadata._LEGACY_CARE_TITLES.items()))
def test_exact_legacy_care_alias_only_enriches_tags_and_preserves_description(sku: str, title: str) -> None:
    index = next(i for i, product in enumerate(PRODUCTS) if product["sku"] == sku)
    live = existing_product(index)
    live.update(title=title, description="Existing Legacy Care contractual wording", bundle_tags=["legacy-care"], bundle_tags_text="legacy-care")
    before = copy.deepcopy(live)

    plan = metadata.metadata_delta([live])

    assert plan["can_apply"]
    assert plan["legacy_alias_skus"] == [sku]
    assert plan["updates"][0]["description"] == before["description"]
    assert "legacy-care" in plan["updates"][0]["bundle_tags"]
    assert "scope:per_covered_unit" in plan["updates"][0]["bundle_tags"]
    assert live == before


def test_legacy_title_does_not_bypass_changed_price_or_category() -> None:
    index = next(i for i, product in enumerate(PRODUCTS) if product["sku"] == "SUPPORT-CARE-12")
    live = existing_product(index)
    live.update(title=metadata._LEGACY_CARE_TITLES[live["sku"]], unit_price=1.0, category="equipment")

    plan = metadata.metadata_delta([live])

    assert not plan["can_apply"]
    assert plan["incompatible_skus"] == [{"sku": live["sku"], "fields": ["category", "unit_price"]}]


@pytest.mark.parametrize("field,value", [("title", "Different offering"), ("category", "different"), ("unit_price", 1.0)])
def test_changed_product_identity_or_price_requires_review(field: str, value: object) -> None:
    live = existing_product()
    live[field] = value

    plan = metadata.metadata_delta([live])

    assert not plan["can_apply"]
    assert plan["updates"] == []
    assert plan["incompatible_skus"] == [{"sku": live["sku"], "fields": [field]}]


def test_duplicate_live_sku_is_rejected_before_merge() -> None:
    with pytest.raises(ValueError, match="duplicate SKU"):
        metadata.metadata_delta([existing_product(), existing_product()])


def fake_spark(live: dict) -> MagicMock:
    spark = MagicMock()
    table = spark.table.return_value
    table.columns = list(live)
    row = MagicMock()
    row.asDict.return_value = live
    table.select.return_value.toLocalIterator.return_value = iter([row])
    metric = MagicMock()
    metric.asDict.return_value = {"num_updated_rows": 1}
    spark.sql.return_value.collect.return_value = [metric]
    return spark


def test_dry_run_does_not_create_views_or_write_tables() -> None:
    live = existing_product()
    live["description"] = "Earlier catalog description"
    spark = fake_spark(live)

    report = metadata.run(spark, catalog="existing-catalog", schema="existing_schema")

    assert report["mode"] == "dry_run"
    assert report["changed_skus"] == [live["sku"]]
    assert report["applied_count"] == 0
    spark.createDataFrame.assert_not_called()
    spark.sql.assert_not_called()


def test_apply_has_no_insert_delete_schema_or_commercial_field_mutation() -> None:
    live = existing_product()
    live["description"] = "Earlier catalog description"
    spark = fake_spark(live)

    report = metadata.run(spark, catalog="existing-catalog", schema="existing_schema", apply=True)

    assert report["applied_count"] == 1
    statement = spark.sql.call_args.args[0]
    assert "MERGE INTO `existing-catalog`.`existing_schema`.`products`" in statement
    assert "target.sku = source.sku" in statement
    assert "WHEN MATCHED AND (" in statement
    assert "target.title <=> source.expected_title" in statement
    assert "target.unit_price <=> source.expected_unit_price" in statement
    assert "target.bundle_tags <=> source.expected_bundle_tags" in statement
    assert "description" in statement and "bundle_tags_text" in statement
    for forbidden in ("INSERT", "DELETE", "CREATE TABLE", "DROP TABLE", "target.id"):
        assert forbidden not in statement
    update_clause = statement.split("UPDATE SET ", 1)[1]
    assert "unit_price" not in update_clause and "title" not in update_clause and "category" not in update_clause
    spark.catalog.dropTempView.assert_called_once()


def test_incompatible_apply_fails_before_any_write() -> None:
    live = existing_product()
    live["unit_price"] = 1.0
    spark = fake_spark(live)

    with pytest.raises(ValueError, match="inspect the dry-run report"):
        metadata.run(spark, catalog="existing_catalog", schema="existing_schema", apply=True)

    spark.createDataFrame.assert_not_called()
    spark.sql.assert_not_called()


def sql_response(rows: list[dict], *, truncated: bool = False) -> SimpleNamespace:
    from databricks.sdk.service.sql import StatementState

    names = list(rows[0]) if rows else []
    return SimpleNamespace(
        statement_id="stmt-readonly-test",
        status=SimpleNamespace(state=StatementState.SUCCEEDED),
        manifest=SimpleNamespace(truncated=truncated, schema=SimpleNamespace(columns=[SimpleNamespace(name=name) for name in names])),
        result=SimpleNamespace(next_chunk_index=None, data_array=[[
            json.dumps(row[name]) if isinstance(row[name], list) else str(row[name]) if row[name] is not None else None
            for name in names
        ] for row in rows]),
    )


def test_warehouse_preview_uses_only_select_and_requires_no_spark() -> None:
    live = existing_product()
    live["description"] = "Earlier catalog description"
    workspace = MagicMock()
    workspace.statement_execution.execute_statement.return_value = sql_response([live])

    report = metadata.run_warehouse(workspace, warehouse_id="warehouse-test", catalog="existing-catalog", schema="existing_schema")

    assert report["mode"] == "dry_run" and report["applied_count"] == 0
    assert report["changed_skus"] == [live["sku"]]
    workspace.statement_execution.execute_statement.assert_called_once()
    assert workspace.statement_execution.execute_statement.call_args.kwargs["statement"].startswith("SELECT ")


def test_warehouse_apply_binds_payload_and_reports_actual_updated_count() -> None:
    live = existing_product()
    live["description"] = "Earlier catalog description"
    workspace = MagicMock()
    workspace.statement_execution.execute_statement.side_effect = [sql_response([live]), sql_response([{"num_updated_rows": 0}])]

    report = metadata.run_warehouse(workspace, warehouse_id="warehouse-test", catalog="catalog", schema="schema", apply=True)

    assert report["requested_count"] == 1 and report["applied_count"] == 0
    call = workspace.statement_execution.execute_statement.call_args.kwargs
    assert "from_json(:cpq_metadata_delta" in call["statement"]
    assert live["description"] not in call["statement"]
    payload = json.loads(call["parameters"][0].value)
    assert payload[0]["expected_unit_price"] == live["unit_price"]
    assert payload[0]["expected_title"] == live["title"]
    assert payload[0]["expected_description"] == live["description"]
    assert "target.title <=> source.expected_title" in call["statement"]
    assert "target.unit_price" not in call["statement"].split("UPDATE SET ", 1)[1]


def test_truncated_warehouse_read_stops_before_any_merge() -> None:
    workspace = MagicMock()
    workspace.statement_execution.execute_statement.return_value = sql_response([existing_product()], truncated=True)

    with pytest.raises(ValueError, match="bounded inline result"):
        metadata.run_warehouse(workspace, warehouse_id="warehouse-test", catalog="catalog", schema="schema", apply=True)

    workspace.statement_execution.execute_statement.assert_called_once()
