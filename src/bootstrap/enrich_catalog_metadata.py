"""Preview or merge CPQ planning metadata into the existing demo product table.

This is deliberately narrower than ``seed_demo_data.py``: it changes only
description/bundle_tags/bundle_tags_text for compatible existing SKUs. Existing
tags are retained. The three reviewed legacy Care names receive tags while
keeping their existing descriptions. It never
inserts products, rewrites prices or IDs, changes table schemas, or touches quote
and conversation tables. Run the default dry-run first, inspect mismatches, then
repeat with --apply when the selected catalog is ready. Refresh the existing
Lakebase products snapshot after an apply so Genie and the app see the same tags.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path
from typing import Any, Iterable, Mapping
from uuid import uuid4


SHARED_ROOT = Path(__file__).resolve().parents[1] / "shared"
if SHARED_ROOT.exists() and str(SHARED_ROOT) not in sys.path:
    sys.path.insert(0, str(SHARED_ROOT))

from agentic_cpq_demo.demo_data import PRODUCTS


_READ_COLUMNS = (
    "sku", "title", "category", "unit_price", "description", "bundle_tags", "bundle_tags_text",
)
_UPDATE_COLUMNS = ("description", "bundle_tags", "bundle_tags_text")
_LEGACY_CARE_TITLES = {
    "SUPPORT-CARE-12": "Legacy Care · Operatory Care",
    "SUPPORT-CARE-IMG": "Legacy Care · Imaging Care",
    "SUPPORT-CARE-STER": "Legacy Care · Sterilization Care",
}


def metadata_delta(existing_rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Prepare a deterministic metadata-only delta without contacting Databricks.

    Existing commercial fields must still match the source fixture, apart from
    the three exact reviewed legacy Care titles. Those keep their descriptions.
    Other reused SKUs with different identities or prices require review.
    Live-only rows remain untouched;
    source-only rows are reported rather than partially seeding their references.
    """
    existing: dict[str, Mapping[str, Any]] = {}
    for row in existing_rows:
        sku = str(row.get("sku") or "").strip()
        if not sku:
            raise ValueError("The existing product table contains an empty SKU.")
        if sku in existing:
            raise ValueError(f"The existing product table contains duplicate SKU {sku}.")
        existing[sku] = row

    source = {product["sku"]: product for product in PRODUCTS}
    updates: list[dict[str, Any]] = []
    incompatible: list[dict[str, Any]] = []
    unchanged: list[str] = []
    legacy_aliases: list[str] = []
    for sku in sorted(source.keys() & existing.keys()):
        product, current = source[sku], existing[sku]
        legacy_title = current.get("title") == _LEGACY_CARE_TITLES.get(sku) and sku in _LEGACY_CARE_TITLES
        differing = [
            field for field in ("title", "category")
            if current.get(field) != product[field] and not (field == "title" and legacy_title)
        ]
        try:
            same_price = math.isclose(float(current["unit_price"]), product["unit_price"], abs_tol=0.005, rel_tol=0)
        except (KeyError, TypeError, ValueError):
            same_price = False
        if not same_price:
            differing.append("unit_price")
        if differing:
            incompatible.append({"sku": sku, "fields": differing})
            continue
        if legacy_title:
            legacy_aliases.append(sku)
        current_tags = current.get("bundle_tags") or []
        if not isinstance(current_tags, (list, tuple)) or not all(isinstance(tag, str) for tag in current_tags):
            raise ValueError(f"The existing product {sku} has invalid bundle_tags; expected an array of strings.")
        tags = list(dict.fromkeys([*current_tags, *product["bundle_tags"]]))
        update = {
            "sku": sku,
            "description": current.get("description") if legacy_title else product["description"],
            "bundle_tags": tags,
            "bundle_tags_text": ", ".join(tags),
        }
        if all(current.get(field) == update[field] for field in _UPDATE_COLUMNS):
            unchanged.append(sku)
        else:
            updates.append(update)

    return {
        "can_apply": not incompatible,
        "updates": updates,
        "unchanged_skus": unchanged,
        "incompatible_skus": incompatible,
        "legacy_alias_skus": legacy_aliases,
        "missing_source_skus": sorted(source.keys() - existing.keys()),
        "untouched_live_skus": sorted(existing.keys() - source.keys()),
        "source_product_count": len(source),
        "live_product_count": len(existing),
    }


def _identifier(value: str) -> str:
    if not value.strip() or any(ord(character) < 32 for character in value):
        raise ValueError("Catalog and schema identifiers must be nonempty and contain no control characters.")
    return f"`{value.replace('`', '``')}`"


def merge_statement(catalog: str, schema: str, staging_view: str) -> str:
    """Only matched product metadata can change; no insert/delete path exists."""
    return _merge_sql(catalog, schema, _identifier(staging_view))


def _merge_sql(catalog: str, schema: str, source: str) -> str:
    target = ".".join(_identifier(part) for part in (catalog, schema, "products"))
    # Match the complete previewed row so concurrent catalog changes are skipped.
    # Commercial columns appear only in this guard, never in UPDATE SET.
    guard = " AND ".join(
        f"target.{column} <=> source.expected_{column}" for column in _READ_COLUMNS if column != "sku"
    )
    same_values = " AND ".join(f"target.{column} <=> source.{column}" for column in _UPDATE_COLUMNS)
    updates = ", ".join(f"target.{column} = source.{column}" for column in _UPDATE_COLUMNS)
    return (
        f"MERGE INTO {target} AS target USING {source} AS source ON target.sku = source.sku "
        f"WHEN MATCHED AND ({guard}) AND NOT ({same_values}) THEN UPDATE SET {updates}"
    )


def _plan(rows: list[dict[str, Any]], *, catalog: str, schema: str, apply: bool) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    plan = metadata_delta(rows)
    updates = plan.pop("updates")
    report = {
        **plan,
        "target": f"{catalog}.{schema}.products",
        "mode": "apply" if apply else "dry_run",
        "changed_skus": [row["sku"] for row in updates],
        "requested_count": len(updates),
        "applied_count": 0,
        "next_step": "Refresh the existing Lakebase products synced-table snapshot after applying metadata.",
    }
    if apply and not plan["can_apply"]:
        raise ValueError("Existing product identities or prices differ from the source fixture; inspect the dry-run report before applying metadata.")
    existing = {row["sku"]: row for row in rows}
    guarded_updates = [
        {
            **update,
            **{f"expected_{column}": existing[update["sku"]].get(column) for column in _READ_COLUMNS if column != "sku"},
        }
        for update in updates
    ]
    return report, guarded_updates


def _updated_count(rows: list[dict[str, Any]]) -> int:
    for row in rows:
        if "num_updated_rows" in row:
            return int(row["num_updated_rows"])
    raise RuntimeError("The metadata merge completed without update metrics; inspect the target before retrying.")


def run(spark: Any, *, catalog: str, schema: str, apply: bool = False) -> dict[str, Any]:
    target = ".".join(_identifier(part) for part in (catalog, schema, "products"))
    table = spark.table(target)
    missing_columns = sorted(set(_READ_COLUMNS) - set(table.columns))
    if missing_columns:
        raise ValueError(f"Existing products table lacks required columns: {', '.join(missing_columns)}")
    rows = [row.asDict(recursive=True) for row in table.select(*_READ_COLUMNS).toLocalIterator()]
    report, updates = _plan(rows, catalog=catalog, schema=schema, apply=apply)
    if not apply:
        return report
    if updates:
        staging_view = f"cpq_catalog_metadata_delta_{uuid4().hex}"
        spark.createDataFrame(updates).createOrReplaceTempView(staging_view)
        try:
            metrics = spark.sql(merge_statement(catalog, schema, staging_view)).collect()
            report["applied_count"] = _updated_count([row.asDict(recursive=True) for row in metrics])
        finally:
            spark.catalog.dropTempView(staging_view)
    return report


def _execute_sql(workspace: Any, *, warehouse_id: str, statement: str, parameters: list[Any] | None = None) -> list[dict[str, Any]]:
    """Execute bounded SQL through the official SDK without needing PySpark."""
    from databricks.sdk.service.sql import Disposition, Format, StatementState

    response = workspace.statement_execution.execute_statement(
        warehouse_id=warehouse_id, statement=statement, parameters=parameters,
        disposition=Disposition.INLINE, format=Format.JSON_ARRAY,
        wait_timeout="30s", row_limit=10001,
    )
    deadline = time.monotonic() + 180
    while response.status and response.status.state in {StatementState.PENDING, StatementState.RUNNING}:
        if time.monotonic() >= deadline:
            raise TimeoutError(f"SQL statement {response.statement_id} is still running; inspect its status before retrying.")
        time.sleep(1)
        response = workspace.statement_execution.get_statement(response.statement_id)
    if not response.status or response.status.state != StatementState.SUCCEEDED:
        error = response.status.error if response.status else None
        raise RuntimeError(f"SQL metadata operation failed: {getattr(error, 'message', None) or response.status}")
    if not response.manifest or not response.result:
        return []
    if response.manifest.truncated or response.result.next_chunk_index is not None:
        raise ValueError("Product query exceeded the bounded inline result; no metadata delta will be applied.")
    names = [column.name for column in response.manifest.schema.columns]
    rows = [dict(zip(names, values)) for values in (response.result.data_array or [])]
    if len(rows) > 10000:
        raise ValueError("Product query exceeded 10,000 rows; no metadata delta will be applied.")
    for row in rows:
        if isinstance(row.get("bundle_tags"), str):
            row["bundle_tags"] = json.loads(row["bundle_tags"])
        if isinstance(row.get("unit_price"), str):
            row["unit_price"] = float(row["unit_price"])
    return rows


def run_warehouse(workspace: Any, *, warehouse_id: str, catalog: str, schema: str, apply: bool = False) -> dict[str, Any]:
    """Preview/apply through an already selected WorkspaceClient and warehouse."""
    from databricks.sdk.service.sql import StatementParameterListItem

    target = ".".join(_identifier(part) for part in (catalog, schema, "products"))
    rows = _execute_sql(
        workspace, warehouse_id=warehouse_id,
        statement=f"SELECT {', '.join(_READ_COLUMNS)} FROM {target} ORDER BY sku",
    )
    report, updates = _plan(rows, catalog=catalog, schema=schema, apply=apply)
    report["warehouse_id"] = warehouse_id
    if apply and updates:
        fields = (
            "sku:STRING,description:STRING,bundle_tags:ARRAY<STRING>,bundle_tags_text:STRING,"
            "expected_title:STRING,expected_category:STRING,expected_unit_price:DOUBLE,"
            "expected_description:STRING,expected_bundle_tags:ARRAY<STRING>,expected_bundle_tags_text:STRING"
        )
        source = f"(SELECT * FROM inline(from_json(:cpq_metadata_delta, 'ARRAY<STRUCT<{fields}>>')))"
        metrics = _execute_sql(
            workspace, warehouse_id=warehouse_id, statement=_merge_sql(catalog, schema, source),
            parameters=[StatementParameterListItem(name="cpq_metadata_delta", value=json.dumps(updates, default=str))],
        )
        report["applied_count"] = _updated_count(metrics)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--schema", required=True)
    parser.add_argument("--warehouse-id", help="Use the official SQL statement SDK instead of Spark.")
    parser.add_argument("--profile", help="Explicitly selected Databricks profile; required with --warehouse-id.")
    parser.add_argument("--apply", action="store_true", help="Apply the reviewed metadata-only delta; default is read-only preview.")
    args = parser.parse_args()
    if args.warehouse_id:
        if not args.profile:
            parser.error("--profile is required with --warehouse-id; select the intended workspace explicitly.")
        from databricks.sdk import WorkspaceClient

        report = run_warehouse(WorkspaceClient(profile=args.profile), warehouse_id=args.warehouse_id, catalog=args.catalog, schema=args.schema, apply=args.apply)
    else:
        if args.profile:
            parser.error("--profile is supported with --warehouse-id; Spark mode uses the active workspace session.")
        from common import get_spark

        report = run(get_spark(), catalog=args.catalog, schema=args.schema, apply=args.apply)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
