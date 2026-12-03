from __future__ import annotations

import copy
import importlib.util
from pathlib import Path
from unittest.mock import Mock

import pytest


PATH = Path(__file__).resolve().parents[1] / "src/bootstrap/seed_catalog_options.py"
SPEC = importlib.util.spec_from_file_location("seed_catalog_options", PATH)
assert SPEC and SPEC.loader
seed = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(seed)


def snapshots(*, populated=False):
    result = {}
    desired = seed.option_rows()
    for name in seed.TABLES:
        result[name] = {
            "table_id": "original-" + name,
            "columns": {"id": "bigint", **{key: value.lower() for key, value in seed.TYPES[name].items()}},
            "rows": [{"id": 250, "sku": "EXISTING-UNRELATED", **({"pricebook_id": "standard-us"} if name == "pricebook" else {"segment": "mid-market"} if name == "supplier_segment_pricing" else {})}],
        }
        if populated:
            result[name]["rows"].extend({"id": 251 + index, **row} for index, row in enumerate(desired[name]))
    return result


def test_option_catalog_is_complete_synthetic_and_distinct():
    rows = seed.option_rows()
    assert len(rows["products"]) == 2
    assert {row["unit_price"] for row in rows["products"]} == {18900, 31900}
    for row in rows["products"]:
        assert "Synthetic demo" in row["description"]
        assert "Choose one chair package per room" in row["description"]
        assert "scope:per_room" in row["bundle_tags"]
        assert "choice:operatory_chair" in row["bundle_tags"]
    assert len(rows["supplier_segment_pricing"]) == 6
    assert all(row["eligible"] and row["care_plan_pct"] == 0.1 for row in rows["warranty_eligibility"])
    core = next(row for row in rows["supplier_segment_pricing"] if row["sku"] == "EQUIP-CHAIR-CORE" and row["segment"] == "mid-market")
    assert core["recommended_price"] == 17955


def test_plan_preserves_existing_rows_and_assigns_only_new_ids():
    before = snapshots()
    original = copy.deepcopy(before)
    plan = seed.build_plan(before)
    assert plan["insert_count"] == 16
    assert before == original
    for table in plan["tables"]:
        assert table["existing_count"] == 1
        assert [row["id"] for row in table["inserts"]] == list(range(251, 251 + len(table["inserts"])))
        assert {row["sku"] for row in table["inserts"]} == seed.OPTION_SKUS
    assert plan["tables"][-1]["name"] == "products"


def test_compatible_existing_seed_is_idempotent():
    plan = seed.build_plan(snapshots(populated=True))
    assert plan["insert_count"] == 0
    assert all(table["already_present"] > 0 for table in plan["tables"])


@pytest.mark.parametrize("table,field", [("products", "title"), ("products", "unit_price"), ("supplier_segment_pricing", "recommended_price"), ("warranty_eligibility", "care_plan_pct")])
def test_incompatible_existing_option_aborts_all_planning(table, field):
    data = snapshots(populated=True)
    data[table]["rows"][1][field] = "changed"
    with pytest.raises(ValueError, match="Incompatible existing option"):
        seed.build_plan(data)


def test_duplicate_ids_and_business_keys_are_rejected():
    data = snapshots(populated=True)
    data["products"]["rows"][1]["id"] = 250
    with pytest.raises(ValueError, match="surrogate IDs"):
        seed.build_plan(data)
    data = snapshots(populated=True)
    data["products"]["rows"].append({**data["products"]["rows"][1], "id": 900})
    with pytest.raises(ValueError, match="business key"):
        seed.build_plan(data)


def test_schema_drift_is_rejected_before_insert():
    data = snapshots()
    data["products"]["columns"]["new_required_field"] = "string"
    with pytest.raises(ValueError, match="schema"):
        seed.build_plan(data)


def test_insert_statement_never_updates_deletes_or_overwrites():
    sql = seed.insert_statement("catalog-with-hyphen", "schema", "products")
    assert "MERGE INTO `catalog-with-hyphen`.`schema`.`products`" in sql
    assert "target.id = source.id OR (target.sku <=> source.sku)" in sql
    assert "WHEN NOT MATCHED THEN INSERT" in sql
    assert ":cpq_option_rows" in sql
    for forbidden in ("UPDATE", "DELETE", "CREATE", "DROP", "OVERWRITE", "WHEN MATCHED THEN"):
        assert forbidden not in sql
    assert "EQUIP-CHAIR-CORE" not in sql
    with pytest.raises(ValueError, match="six reviewed"):
        seed.insert_statement("catalog", "schema", "quote_history")


def test_dry_run_performs_no_mutations(monkeypatch):
    monkeypatch.setattr(seed, "read_snapshots", Mock(return_value=snapshots()))
    execute = Mock()
    monkeypatch.setattr(seed, "_execute", execute)
    report = seed.run(Mock(), warehouse_id="warehouse", catalog="catalog", schema="schema")
    assert report["mode"] == "dry_run"
    assert report["insert_count"] == 16
    execute.assert_not_called()


@pytest.mark.parametrize("expected", [None, "stale-hash"])
def test_apply_requires_current_reviewed_plan_before_any_write(monkeypatch, expected):
    monkeypatch.setattr(seed, "read_snapshots", Mock(return_value=snapshots()))
    execute = Mock()
    monkeypatch.setattr(seed, "_execute", execute)
    with pytest.raises(ValueError, match="current reviewed"):
        seed.run(Mock(), warehouse_id="warehouse", catalog="catalog", schema="schema", apply=True, expected_plan=expected)
    execute.assert_not_called()


def test_successful_apply_binds_rows_and_proves_existing_rows_unchanged(monkeypatch):
    before = snapshots()
    after = snapshots(populated=True)
    plan = seed.build_plan(before)
    monkeypatch.setattr(seed, "read_snapshots", Mock(side_effect=[before, after]))
    execute = Mock(side_effect=[[{"num_inserted_rows": len(table["inserts"])}] for table in plan["tables"]])
    monkeypatch.setattr(seed, "_execute", execute)
    report = seed.run(Mock(), warehouse_id="warehouse", catalog="catalog", schema="schema", apply=True, expected_plan=plan["plan_hash"])
    assert report["verified_existing_rows_unchanged"]
    assert report["repeat_insert_count"] == 0
    assert sum(report["applied_counts"].values()) == 16
    assert execute.call_count == 6
    for call in execute.call_args_list:
        assert call.args[3][0].name == "cpq_option_rows"
        assert "EQUIP-CHAIR-" in call.args[3][0].value


def test_collision_or_partial_insert_stops_before_products_are_published(monkeypatch):
    before = snapshots()
    monkeypatch.setattr(seed, "read_snapshots", Mock(return_value=before))
    execute = Mock(return_value=[{"num_inserted_rows": 0}])
    monkeypatch.setattr(seed, "_execute", execute)
    with pytest.raises(RuntimeError, match="stop and inspect"):
        seed.run(Mock(), warehouse_id="warehouse", catalog="catalog", schema="schema", apply=True, expected_plan=seed.build_plan(before)["plan_hash"])
    assert execute.call_count == 1
    assert "`products`" not in execute.call_args.args[2]


def test_post_apply_preservation_check_catches_existing_row_changes(monkeypatch):
    before = snapshots()
    after = snapshots(populated=True)
    after["products"]["rows"][0]["title"] = "Changed concurrently"
    plan = seed.build_plan(before)
    monkeypatch.setattr(seed, "read_snapshots", Mock(side_effect=[before, after]))
    monkeypatch.setattr(seed, "_execute", Mock(side_effect=[[{"num_inserted_rows": len(table["inserts"])}] for table in plan["tables"]]))
    with pytest.raises(RuntimeError, match="Existing products rows changed"):
        seed.run(Mock(), warehouse_id="warehouse", catalog="catalog", schema="schema", apply=True, expected_plan=plan["plan_hash"])
