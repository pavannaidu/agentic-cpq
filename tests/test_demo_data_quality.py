from __future__ import annotations

import json
import unittest
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse

from agentic_cpq_demo.demo_data import (
    ACCOUNTS,
    PRODUCTS,
    TABLE_NAMES,
    build_genie_serialized_space,
    build_inventory_rows,
    build_installed_base_rows,
    build_equipment_order_history_rows,
    build_pricebook_rows,
    build_supplier_price_book_rows,
    build_supplier_segment_pricing_rows,
    build_warranty_eligibility_rows,
    care_plan_unit_price,
    recommended_price,
)


class SupplierSegmentPricingQualityTests(unittest.TestCase):
    def test_genie_sources_include_account_context_and_source_freshness(self) -> None:
        serialized = json.loads(
            build_genie_serialized_space("catalog", "schema", "cpq_guidance")
        )
        identifiers = {
            table["identifier"]
            for table in serialized["data_sources"]["tables"]
        }

        self.assertIn("accounts", TABLE_NAMES)
        self.assertIn("source_freshness", TABLE_NAMES)
        self.assertIn("catalog.schema.accounts", identifiers)
        self.assertIn("catalog.schema.source_freshness", identifiers)
        self.assertEqual(
            serialized["data_sources"]["volumes"],
            [{"path": "/Volumes/catalog/schema/cpq_guidance/"}],
        )

    def test_supplier_segment_pricing_is_unique_by_segment_and_sku(self) -> None:
        rows = build_supplier_segment_pricing_rows()
        keys = [(row["segment"], row["sku"]) for row in rows]

        self.assertEqual(len(rows), 3 * len(PRODUCTS))
        self.assertFalse([key for key, count in Counter(keys).items() if count > 1])

    def test_cbct_has_one_price_row_per_segment(self) -> None:
        rows = [
            row
            for row in build_supplier_segment_pricing_rows()
            if row["sku"] == "IMAG-CBCT-210"
        ]

        self.assertEqual(
            {row["segment"]: row["recommended_price"] for row in rows},
            {"growth": 17945.0, "mid-market": 17575.0, "enterprise": 17020.0},
        )
        self.assertEqual({row["supplier_cost"] for row in rows}, {12580.0})


class SearchableDemoDataQualityTests(unittest.TestCase):
    def test_planning_catalog_has_one_explicit_quantity_scope_per_product(self) -> None:
        known_scopes = {
            "scope:per_room", "scope:shared_site", "scope:procedure_stock",
            "scope:per_covered_unit", "scope:narrative_only",
        }
        for product in PRODUCTS:
            scopes = {tag for tag in product["bundle_tags"] if tag.startswith("scope:")}
            self.assertEqual(len(scopes), 1, product["sku"])
            self.assertTrue(scopes <= known_scopes, product["sku"])

    def test_existing_catalog_supports_distinct_room_and_shared_scope_choices(self) -> None:
        by_sku = {product["sku"]: product for product in PRODUCTS}
        essential = {
            product["sku"] for product in PRODUCTS
            if "tier:essential" in product["bundle_tags"]
        }
        self.assertEqual(essential, {
            "EQUIP-CHAIR-500", "EQUIP-CHAIR-CORE", "EQUIP-DELIVERY-300", "SUPPLY-START-050", "SERV-INSTALL-01",
        })
        for sku in essential:
            self.assertIn("scope:per_room", by_sku[sku]["bundle_tags"])
            self.assertIn("tier:complete", by_sku[sku]["bundle_tags"])
            self.assertIn("tier:future_ready", by_sku[sku]["bundle_tags"])
        for sku in ("EQUIP-COMPRESS-200", "STERI-M11-90", "SCANNER-CHAIR-01"):
            self.assertIn("scope:shared_site", by_sku[sku]["bundle_tags"])
            self.assertIn("capacity:verify", by_sku[sku]["bundle_tags"])
        self.assertIn("includes:integrated_light", by_sku["EQUIP-CHAIR-500"]["bundle_tags"])
        self.assertIn("overlap:chair_integrated_light", by_sku["EQUIP-LIGHT-LED-210"]["bundle_tags"])
        self.assertNotIn("tier:essential", by_sku["EQUIP-LIGHT-LED-210"]["bundle_tags"])

    def test_standard_chair_room_cost_exposes_budget_tradeoff(self) -> None:
        rules = {row["sku"]: row for row in build_warranty_eligibility_rows()}
        per_room_total = 0.0
        for product in PRODUCTS:
            # Tier tags identify alternatives, not a cart containing every chair.
            if "tier:essential" not in product["bundle_tags"] or product["sku"] == "EQUIP-CHAIR-CORE":
                continue
            per_room_total += recommended_price(product, "mid-market")
            rule = rules[product["sku"]]
            if rule["eligible"]:
                per_room_total += care_plan_unit_price(product, "mid-market", rule["care_plan_pct"])
        self.assertAlmostEqual(per_room_total, 40766.0)
        self.assertAlmostEqual(per_room_total * 2, 81532.0)
        self.assertAlmostEqual(per_room_total * 3, 122298.0)
        self.assertGreater(per_room_total * 2, 80_000)

    def test_installed_base_does_not_invent_spare_capacity(self) -> None:
        installed = build_installed_base_rows()
        self.assertTrue(installed)
        self.assertEqual({row["status"] for row in installed}, {"active"})
        self.assertFalse(any("spare_quantity" in row or "available_qty" in row for row in installed))
        serialized = json.loads(build_genie_serialized_space("catalog", "schema", "cpq_guidance"))
        installed_table = next(table for table in serialized["data_sources"]["tables"] if table["identifier"].endswith(".installed_base"))
        self.assertIn("does not prove spare expansion capacity", installed_table["description"][0])

    def test_deployment_catalog_mirror_matches_shared_source(self) -> None:
        root = Path(__file__).resolve().parents[1]
        self.assertEqual(
            (root / "src/shared/agentic_cpq_demo/demo_data.py").read_bytes(),
            (root / "src/app/agentic_cpq_demo/demo_data.py").read_bytes(),
        )

    def test_expanded_catalog_has_unique_skus_and_expected_categories(self) -> None:
        skus = [product["sku"] for product in PRODUCTS]
        added_skus = {
            "EQUIP-LIGHT-LED-210",
            "EQUIP-HANDPIECE-240",
            "IMAG-PSP-070",
            "IMAG-CEPH-140",
            "STERI-ULTRA-025",
            "SUPPLY-ENDO-080",
            "SOFT-RECALL-12",
            "SERV-MIGRATE-01",
        }

        self.assertGreaterEqual(len(PRODUCTS), 33)
        self.assertEqual(len(skus), len(set(skus)))
        self.assertTrue(added_skus.issubset(skus))
        self.assertEqual(
            {product["category"] for product in PRODUCTS if product["sku"] in added_skus},
            {"equipment", "imaging", "sterilization", "consumables", "software", "services"},
        )

    def test_product_derived_builders_cover_every_catalog_sku_once(self) -> None:
        expected_skus = {product["sku"] for product in PRODUCTS}
        for builder in (
            build_pricebook_rows,
            build_inventory_rows,
            build_supplier_price_book_rows,
            build_warranty_eligibility_rows,
        ):
            rows = builder()
            self.assertEqual(len(rows), len(PRODUCTS), builder.__name__)
            self.assertEqual({row["sku"] for row in rows}, expected_skus, builder.__name__)

    def test_accounts_have_unique_ids_and_synthetic_prospect_count(self) -> None:
        account_ids = [account["account_id"] for account in ACCOUNTS]

        self.assertGreaterEqual(len(ACCOUNTS), 20)
        self.assertEqual(len(account_ids), len(set(account_ids)))
        self.assertTrue(all(account["demo_record"] is True for account in ACCOUNTS))

    def test_synthetic_demo_prospects_have_reserved_domains_without_customer_claims(self) -> None:
        expected = {
            "Prairie Dental Collective": "https://prairie-dental.example/",
            "Summit Dental Network": "https://summit-dental.example/",
            "Evergreen Dental Centers": "https://evergreen-dental.example/",
            "Harbor Dental Alliance": "https://harbor-dental.example/",
            "Keystone Dental Partners": "https://keystone-dental.example/",
        }
        prospects = {
            account["name"]: account
            for account in ACCOUNTS
            if account["account_record_type"] == "synthetic_demo_prospect"
        }

        self.assertEqual(set(prospects), set(expected))
        for name, illustrative_url in expected.items():
            account = prospects[name]
            self.assertEqual(account["account_id"], "prospect-" + name.lower().replace(" ", "-"))
            self.assertEqual(account["relationship_status"], "demo_prospect_not_a_customer")
            self.assertEqual(account["provenance_source"], "synthetic_fixture")
            self.assertEqual(account["provenance_url"], illustrative_url)
            self.assertTrue(urlparse(account["provenance_url"]).hostname.endswith(".example"))
            self.assertIsNone(account["provenance_verified_on"])
            self.assertIsNone(account["erp_customer_id"])
            self.assertIsNone(account["salesforce_account_id"])
            self.assertIsNone(account["annual_spend_usd"])
            self.assertIsNone(account["days_since_last_purchase"])
            self.assertEqual(account["installed_base"], [])

        prospect_ids = {account["account_id"] for account in prospects.values()}
        order_account_ids = {row["account_id"] for row in build_equipment_order_history_rows()}
        self.assertFalse(prospect_ids & order_account_ids)

    def test_genie_account_guidance_preserves_synthetic_prospect_boundary(self) -> None:
        serialized = json.loads(
            build_genie_serialized_space("catalog", "schema", "cpq_guidance")
        )
        account_table = next(
            table
            for table in serialized["data_sources"]["tables"]
            if table["identifier"] == "catalog.schema.accounts"
        )
        instructions = " ".join(
            instruction["content"][0]
            for instruction in serialized["instructions"]["text_instructions"]
        )

        self.assertIn("synthetic_demo_prospect", account_table["description"][0])
        self.assertIn("do not assert a customer relationship", account_table["description"][0])
        self.assertIn("fictional demo prospect", instructions)
        self.assertIn("must not be cited as a live source", instructions)
        self.assertIn("never imply a customer relationship", instructions)


if __name__ == "__main__":
    unittest.main()
