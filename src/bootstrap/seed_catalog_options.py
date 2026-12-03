"""Preview or insert exactly two synthetic chair alternatives into an existing demo.

This helper never overwrites tables or existing rows. It adds only the two
reviewed SKUs and their six catalog reference sets, preserving surrogate IDs.
Dry-run is the default. Applying requires the exact plan hash from a reviewed
preview; drift or incompatible existing option rows aborts before any writes.
Refresh the existing Lakebase snapshots only after all insertions succeed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import time
from pathlib import Path
from typing import Any

SHARED_ROOT = Path(__file__).resolve().parents[1] / "shared"
if str(SHARED_ROOT) not in sys.path:
    sys.path.insert(0, str(SHARED_ROOT))

from agentic_cpq_demo.demo_data import (
    PRODUCTS, build_inventory_rows, build_pricebook_rows,
    build_supplier_price_book_rows, build_supplier_segment_pricing_rows,
    build_warranty_eligibility_rows,
)

OPTION_SKUS = frozenset({"EQUIP-CHAIR-CORE", "EQUIP-CHAIR-ERG"})
# The products master goes last, after every dependent reference is available.
TABLES = (
    "pricebook", "supplier_segment_pricing", "supplier_price_book",
    "warranty_eligibility", "inventory", "products",
)
KEYS = {name: ("sku",) for name in TABLES}
KEYS["pricebook"] = ("pricebook_id", "sku")
KEYS["supplier_segment_pricing"] = ("segment", "sku")
TYPES = {
    "products": {"bundle_tags": "ARRAY<STRING>", "bundle_tags_text": "STRING", "category": "STRING", "default_quantity": "BIGINT", "description": "STRING", "doc_source": "STRING", "financing_eligible": "BOOLEAN", "sku": "STRING", "title": "STRING", "unit_price": "DOUBLE"},
    "pricebook": {"currency_code": "STRING", "financing_eligible": "BOOLEAN", "gross_margin_pct": "DOUBLE", "list_price": "DOUBLE", "pricebook_id": "STRING", "recommended_price": "DOUBLE", "sku": "STRING", "supplier_cost": "DOUBLE"},
    "supplier_segment_pricing": {"approval_floor_pct": "DOUBLE", "gross_margin_pct": "DOUBLE", "recommended_price": "DOUBLE", "segment": "STRING", "sku": "STRING", "supplier_cost": "DOUBLE"},
    "supplier_price_book": {"annual_order_velocity": "BIGINT", "category": "STRING", "legacy_wholesale_cost": "DOUBLE", "negotiated_cost": "DOUBLE", "overpay_per_unit": "DOUBLE", "sku": "STRING"},
    "warranty_eligibility": {"attach_prompt": "STRING", "care_plan_pct": "DOUBLE", "eligible": "BOOLEAN", "sku": "STRING", "warranty_sku": "STRING", "warranty_title": "STRING"},
    "inventory": {"available_qty": "BIGINT", "lead_time_days": "BIGINT", "sku": "STRING"},
}


def _identifier(value: str) -> str:
    if not value.strip() or any(ord(c) < 32 for c in value):
        raise ValueError("Identifiers must be nonempty and contain no control characters.")
    return "`" + value.replace("`", "``") + "`"


def option_rows() -> dict[str, list[dict[str, Any]]]:
    builders = {
        "products": lambda: [{**p, "bundle_tags_text": ", ".join(p["bundle_tags"])} for p in PRODUCTS],
        "pricebook": build_pricebook_rows,
        "supplier_segment_pricing": build_supplier_segment_pricing_rows,
        "supplier_price_book": build_supplier_price_book_rows,
        "warranty_eligibility": build_warranty_eligibility_rows,
        "inventory": build_inventory_rows,
    }
    result = {name: [row for row in builders[name]() if row["sku"] in OPTION_SKUS] for name in TABLES}
    if any({row["sku"] for row in rows} != OPTION_SKUS for rows in result.values()):
        raise ValueError("Every reference set must cover both reviewed chair SKUs.")
    return result


def _same(actual: Any, expected: Any) -> bool:
    if isinstance(expected, float):
        return not isinstance(actual, bool) and isinstance(actual, (float, int)) and math.isclose(actual, expected, rel_tol=0, abs_tol=0.000001)
    return type(actual) is type(expected) and actual == expected


def build_plan(snapshots: dict[str, dict[str, Any]]) -> dict[str, Any]:
    desired = option_rows()
    tables = []
    for name in TABLES:
        snapshot = snapshots[name]
        expected_types = {"id": "BIGINT", **TYPES[name]}
        actual_types = {key: str(value).upper().replace(" ", "") for key, value in snapshot["columns"].items()}
        if actual_types != expected_types:
            raise ValueError(f"Unexpected {name} schema; inspect it before seeding options.")
        rows = snapshot["rows"]
        if not snapshot.get("table_id"):
            raise ValueError(f"Missing identity for existing table {name}.")
        ids = [row.get("id") for row in rows]
        if any(type(value) is not int or value < 0 for value in ids) or len(ids) != len(set(ids)):
            raise ValueError(f"Invalid or duplicate existing surrogate IDs in {name}.")
        keys = KEYS[name]
        by_key = {}
        for row in rows:
            key = tuple(row.get(column) for column in keys)
            if key in by_key:
                raise ValueError(f"Duplicate business key in {name}: {key}")
            by_key[key] = row
        next_id = max(ids, default=-1) + 1
        inserts = []
        present = 0
        for source in desired[name]:
            key = tuple(source[column] for column in keys)
            current = by_key.get(key)
            if current is not None:
                differences = [field for field, value in source.items() if not _same(current.get(field), value)]
                if differences:
                    raise ValueError(f"Incompatible existing option in {name} {key}: {', '.join(differences)}")
                present += 1
            else:
                inserts.append({"id": next_id, **source})
                next_id += 1
        tables.append({"name": name, "table_id": snapshot["table_id"], "existing_count": len(rows), "existing_fingerprint": _hash(sorted(rows, key=lambda row: row["id"])), "already_present": present, "inserts": inserts})
    plan = {"skus": sorted(OPTION_SKUS), "tables": tables, "insert_count": sum(len(table["inserts"]) for table in tables)}
    return {**plan, "plan_hash": _hash(plan)}


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def insert_statement(catalog: str, schema: str, name: str) -> str:
    if name not in TABLES:
        raise ValueError("Only the six reviewed catalog reference tables may be seeded.")
    target = ".".join(_identifier(part) for part in (catalog, schema, name))
    fields = {"id": "BIGINT", **TYPES[name]}
    struct = ",".join(f"{field}:{kind}" for field, kind in fields.items())
    # Both key and ID collisions are matched and skipped, never overwritten.
    match_key = " AND ".join(f"target.{field} <=> source.{field}" for field in KEYS[name])
    columns = ", ".join(fields)
    values = ", ".join(f"source.{field}" for field in fields)
    return (
        f"MERGE INTO {target} AS target USING "
        f"(SELECT * FROM inline(from_json(:cpq_option_rows, 'ARRAY<STRUCT<{struct}>>'))) AS source "
        f"ON target.id = source.id OR ({match_key}) "
        f"WHEN NOT MATCHED THEN INSERT ({columns}) VALUES ({values})"
    )


def _execute(workspace: Any, warehouse_id: str, statement: str, parameters=None) -> list[dict[str, Any]]:
    from databricks.sdk.service.sql import Disposition, Format, StatementState
    response = workspace.statement_execution.execute_statement(
        warehouse_id=warehouse_id, statement=statement, parameters=parameters,
        disposition=Disposition.INLINE, format=Format.JSON_ARRAY, wait_timeout="30s", row_limit=10001,
    )
    deadline = time.monotonic() + 180
    while response.status and response.status.state in {StatementState.PENDING, StatementState.RUNNING}:
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Statement {response.statement_id} is still running; inspect before retrying.")
        time.sleep(1)
        response = workspace.statement_execution.get_statement(response.statement_id)
    if not response.status or response.status.state != StatementState.SUCCEEDED:
        raise RuntimeError(f"Catalog option SQL failed: {getattr(response.status, 'error', None)}")
    if not response.result or not response.manifest:
        return []
    if response.manifest.truncated or response.result.next_chunk_index is not None:
        raise ValueError("Catalog reference result exceeded the bounded inline response.")
    names = [column.name for column in response.manifest.schema.columns]
    result = [dict(zip(names, values)) for values in response.result.data_array or []]
    if len(result) > 10000:
        raise ValueError("Catalog reference exceeds the 10,000-row safety bound.")
    return result


def read_snapshots(workspace: Any, *, warehouse_id: str, catalog: str, schema: str) -> dict[str, dict[str, Any]]:
    snapshots = {}
    for name in TABLES:
        table = workspace.tables.get(f"{catalog}.{schema}.{name}")
        target = ".".join(_identifier(part) for part in (catalog, schema, name))
        rows = _execute(workspace, warehouse_id, f"SELECT to_json(struct(*)) AS row_json FROM {target} ORDER BY id")
        snapshots[name] = {"table_id": table.table_id, "columns": {c.name: c.type_text for c in table.columns}, "rows": [json.loads(row["row_json"]) for row in rows]}
    return snapshots


def run(workspace: Any, *, warehouse_id: str, catalog: str, schema: str, apply: bool = False, expected_plan: str | None = None) -> dict[str, Any]:
    from databricks.sdk.service.sql import StatementParameterListItem
    snapshots = read_snapshots(workspace, warehouse_id=warehouse_id, catalog=catalog, schema=schema)
    plan = build_plan(snapshots)
    report = {**plan, "mode": "apply" if apply else "dry_run", "catalog": catalog, "schema": schema, "warehouse_id": warehouse_id, "applied_counts": {}, "next_step": "After success, refresh the existing catalog Lakebase snapshots with full_refresh=false."}
    if not apply:
        return report
    if not expected_plan or expected_plan != plan["plan_hash"]:
        raise ValueError("Apply requires --expected-plan matching a current reviewed dry-run hash.")
    for table in plan["tables"]:
        if not table["inserts"]:
            continue
        name = table["name"]
        metrics = _execute(workspace, warehouse_id, insert_statement(catalog, schema, name), [StatementParameterListItem(name="cpq_option_rows", value=json.dumps(table["inserts"]))])
        count = next((int(row["num_inserted_rows"]) for row in metrics if "num_inserted_rows" in row), None)
        if count != len(table["inserts"]):
            raise RuntimeError(f"{name} inserted {count} of {len(table['inserts'])} rows; stop and inspect before retrying.")
        report["applied_counts"][name] = count
    after = read_snapshots(workspace, warehouse_id=warehouse_id, catalog=catalog, schema=schema)
    for name in TABLES:
        if after[name]["table_id"] != snapshots[name]["table_id"]:
            raise RuntimeError(f"Existing table identity changed for {name}.")
        by_id = {row["id"]: row for row in after[name]["rows"]}
        if any(by_id.get(row["id"]) != row for row in snapshots[name]["rows"]):
            raise RuntimeError(f"Existing {name} rows changed during insertion; inspect before refresh.")
    remaining = build_plan(after)
    if remaining["insert_count"]:
        raise RuntimeError("Option reference sets are incomplete; inspect before refresh.")
    report["verified_existing_rows_unchanged"] = True
    report["repeat_insert_count"] = remaining["insert_count"]
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("profile", "warehouse-id", "catalog", "schema"):
        parser.add_argument("--" + flag, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--expected-plan")
    args = parser.parse_args()
    from databricks.sdk import WorkspaceClient
    print(json.dumps(run(WorkspaceClient(profile=args.profile), warehouse_id=args.warehouse_id, catalog=args.catalog, schema=args.schema, apply=args.apply, expected_plan=args.expected_plan), indent=2))


if __name__ == "__main__":
    main()
