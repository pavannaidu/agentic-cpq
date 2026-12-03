from __future__ import annotations

import copy

import pytest

from server import databricks_api, lakebase


def _rule(**changes):
    return {
        "sku": "SCANNER-CHAIR-01", "eligible": True,
        "warranty_sku": "SUPPORT-CARE-IMG", "warranty_title": "Legacy Care · Imaging Care",
        "care_plan_pct": 0.1, "reason": "Live eligibility rule", **changes,
    }


def test_catalog_care_title_overrides_stale_rule_title_without_changing_rule_facts(monkeypatch):
    row = _rule()
    before = copy.deepcopy(row)
    monkeypatch.setattr(lakebase, "get_warranty_eligibility", lambda: [row])
    monkeypatch.setattr(lakebase, "get_products", lambda: [
        {"sku": "SUPPORT-CARE-IMG", "title": "Equipment Care · Imaging Care"},
    ])

    rule = databricks_api.warranty_rules_by_sku()[row["sku"]]

    assert rule == {**before, "warranty_title": "Equipment Care · Imaging Care"}
    assert row == before


def test_disabled_eligibility_and_custom_rate_remain_authoritative(monkeypatch):
    row = _rule(eligible=False, care_plan_pct=0.2375)
    monkeypatch.setattr(lakebase, "get_warranty_eligibility", lambda: [row])
    monkeypatch.setattr(lakebase, "get_products", lambda: [
        {"sku": "SUPPORT-CARE-IMG", "title": "Current Imaging Coverage"},
    ])

    rule = databricks_api.warranty_rules_by_sku()[row["sku"]]

    assert rule["eligible"] is False
    assert rule["care_plan_pct"] == 0.2375
    assert rule["warranty_sku"] == "SUPPORT-CARE-IMG"
    assert rule["warranty_title"] == "Current Imaging Coverage"


@pytest.mark.parametrize("catalog", [[], [{"sku": "SUPPORT-CARE-IMG", "title": "  "}]])
def test_missing_or_empty_catalog_title_preserves_existing_rule_fallback(monkeypatch, catalog):
    row = _rule(warranty_title="Custom Coverage")
    monkeypatch.setattr(lakebase, "get_warranty_eligibility", lambda: [row])
    monkeypatch.setattr(lakebase, "get_products", lambda: catalog)

    assert databricks_api.warranty_rules_by_sku()[row["sku"]] == row


def test_unavailable_catalog_preserves_rule_fallback(monkeypatch):
    row = _rule(warranty_title="Existing Coverage")
    monkeypatch.setattr(lakebase, "get_warranty_eligibility", lambda: [row])

    def unavailable():
        raise RuntimeError("Catalog fixture unavailable")

    monkeypatch.setattr(lakebase, "get_products", unavailable)

    assert databricks_api.warranty_rules_by_sku()[row["sku"]] == row
