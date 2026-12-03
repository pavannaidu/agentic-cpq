"""Product discovery uses bounded SQL facts and the current account price policy."""

from __future__ import annotations

import copy
from decimal import Decimal

import pytest

from server import catalog_search, databricks_api, lakebase


def _row(sku="SCAN-100", **changes):
    row = {
        "sku": sku, "title": "Intraoral scanner", "category": "imaging",
        "description": "Full mouth digital impressions", "unit_price": 24_000.0,
        "financing_eligible": True, "default_quantity": 1, "bundle_tags": ["digital"],
        "_account_segment": "enterprise", "_selected_pricing_sku": sku,
        "_selected_recommended_price": 19_000.0, "_default_pricing_sku": sku,
        "_default_recommended_price": 21_000.0, "warranty_eligible": True,
        "warranty_sku": "CARE-100", "warranty_title": "Scanner Care", "care_plan_pct": 0.1,
        "supplier_cost": 1000.0, "doc_source": "internal path",
    }
    row.update(changes)
    return row


class _SearchConnection:
    def __init__(self, rows):
        self.rows, self.statements = rows, []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def cursor(self):
        return self

    def execute(self, query, params):
        self.statements.append((query, params))

    def fetchall(self):
        return copy.deepcopy(self.rows)


def _sql(monkeypatch, rows=()):
    connection = _SearchConnection(list(rows))
    monkeypatch.setattr(lakebase, "_connect", lambda: connection)
    monkeypatch.setattr(lakebase, "_ref_schema", lambda: 'tenant"cpq_ref')
    return connection


def _candidates(monkeypatch, rows):
    calls = []

    def search(*args, **kwargs):
        calls.append((args, kwargs))
        return copy.deepcopy(rows)

    monkeypatch.setattr(lakebase, "search_products", search)
    return calls


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("mouth scanner under $20k", (None, 20_000.0, True, False)),
        ("scanner below USD 20,000", (None, 20_000.0, True, False)),
        ("scanner <= $20,000", (None, 20_000.0, True, True)),
        ("scanner up to 20k", (None, 20_000.0, True, True)),
        ("scanner over $10k", (10_000.0, None, False, True)),
        ("scanner at least 10,000", (10_000.0, None, True, True)),
        ("scanner between $10k and $0.02m", (10_000.0, 20_000.0, True, True)),
    ],
)
def test_price_language_becomes_hard_bounds(query, expected):
    criteria = catalog_search.parse_catalog_query(query)
    assert (criteria.min_price, criteria.max_price, criteria.min_price_inclusive, criteria.max_price_inclusive) == expected
    assert "scanner" in criteria.text
    assert "$" not in criteria.text


def test_explicit_price_parameters_intersect_query_bounds():
    criteria = catalog_search.parse_catalog_query("scanner under $20k over $10k", min_price=12_000, max_price=18_000)
    assert (criteria.min_price, criteria.max_price) == (12_000, 18_000)
    assert criteria.allows_price(12_000) and criteria.allows_price(18_000)
    assert not criteria.allows_price(11_999) and not criteria.allows_price(18_001)
    strict = catalog_search.parse_catalog_query("scanner under $20k", max_price=20_000)
    assert not strict.allows_price(20_000)


@pytest.mark.parametrize("kwargs", [
    {"query": "scanner under $10k", "min_price": 10_000},
    {"query": "scanner between $20k and $10k"},
    {"query": "scanner", "min_price": -1},
    {"query": "scanner", "max_price": float("nan")},
    {"query": "scanner", "min_price": True},
    {"query": "scanner", "max_price": float("inf")},
])
def test_invalid_or_empty_budgets_are_rejected(kwargs):
    with pytest.raises(ValueError):
        catalog_search.parse_catalog_query(**kwargs)


def test_category_is_explicit_or_inferred_and_removed_from_text():
    inferred = catalog_search.parse_catalog_query("Please find imaging scanner options under $20k")
    assert (inferred.category, inferred.text) == ("imaging", "scanner")
    explicit = catalog_search.parse_catalog_query("category:sterilisation autoclave", category="sterilization")
    assert (explicit.category, explicit.text) == ("sterilization", "autoclave")
    with pytest.raises(ValueError, match="Conflicting"):
        catalog_search.parse_catalog_query("category:software", category="imaging")
    with pytest.raises(ValueError, match="Conflicting"):
        catalog_search.parse_catalog_query("category:software category:imaging")
    with pytest.raises(ValueError, match="Unknown"):
        catalog_search.parse_catalog_query("", category="unknown")


def test_sql_filters_all_product_text_before_bounded_limit(monkeypatch):
    connection = _sql(monkeypatch)
    assert lakebase.search_products("mouth scanner", category="imaging", account_id="acct-current", limit=500) == []
    query, params = connection.statements[0]
    assert 'FROM "tenant""cpq_ref".products p' in query
    assert query.index("WHERE") < query.index("ORDER BY") < query.index("LIMIT %s")
    assert query.count("p.sku ILIKE ANY(%s::text[])") == 2
    assert query.count("p.title ILIKE ANY(%s::text[])") == 2
    assert query.count("p.category ILIKE ANY(%s::text[])") == 2
    assert query.count("COALESCE(p.description, '') ILIKE ANY(%s::text[])") == 2
    assert "a.account_id IS NOT NULL" in query
    assert "LOWER(p.category) = LOWER(%s)" in query
    assert params[0] == "acct-current" and params[-1] == 96
    assert params[1:5] == [["%mouth%"]] * 4
    assert params[5:9] == [["%scanner%"]] * 4
    assert params[9] == "imaging"
    assert query.count("%s") == len(params)


def test_sql_escapes_wildcards_and_parameterizes_untrusted_values(monkeypatch):
    connection = _sql(monkeypatch)
    text = r"%_\';DROP"
    account = "acct'; DROP TABLE products; --"
    category = "imaging' OR true --"
    lakebase.search_products(text, category=category, account_id=account, min_price=100, max_price=20_000, max_price_inclusive=False)
    query, params = connection.statements[0]
    assert text not in query and account not in query and category not in query
    assert params[0] == account and category in params
    assert params[1] == [r"%\%\_\\';DROP%"]
    assert ") >= %s" in query and ") < %s" in query
    assert 100.0 in params and 20_000.0 in params
    assert query.count("%s") == len(params)


def test_sql_price_policy_respects_selected_null_then_list_price(monkeypatch):
    connection = _sql(monkeypatch, [_row(unit_price=Decimal("24000"), _selected_recommended_price=None, care_plan_pct=Decimal("0.1"))])
    rows = lakebase.search_products("scanner", account_id="acct-current", max_price=20_000)
    query, _ = connection.statements[0]
    assert "CASE WHEN chosen.sku IS NOT NULL THEN COALESCE(chosen.recommended_price, p.unit_price) ELSE COALESCE(base.recommended_price, p.unit_price) END" in query
    assert rows[0]["unit_price"] == 24_000.0
    assert rows[0]["care_plan_pct"] == 0.1
    assert rows[0]["_selected_recommended_price"] is None


def test_shared_search_uses_sql_synonyms_and_account_scope(monkeypatch):
    calls = _candidates(monkeypatch, [_row()])
    result = catalog_search.search_catalog("Find mouth scanner under $20k", account_id=" acct-current ")
    args, kwargs = calls[0]
    assert args == ("mouth scanner",)
    assert kwargs["account_id"] == "acct-current"
    assert kwargs["term_groups"] == (("mouth", "intraoral", "chairside"), ("scanner",))
    assert kwargs["identity_terms"] == ("scanner", "scanners")
    assert kwargs["max_price"] == 20_000 and kwargs["max_price_inclusive"] is False
    assert kwargs["limit"] == 48
    assert result["source"] == "lakebase"
    assert result["criteria"]["max_price"] == 20_000
    assert result["metadata"]["price_basis"] == "account_unit_price"


def test_plural_scanner_queries_match_singular_catalog_names(monkeypatch):
    calls = _candidates(monkeypatch, [])
    catalog_search.search_catalog("mouth scanners under $20k", account_id="acct-current")
    assert calls[0][1]["term_groups"] == (("mouth", "intraoral", "chairside"), ("scanner",))


def test_mouth_scanner_synonym_retains_scanner_identity(monkeypatch):
    calls = _candidates(monkeypatch, [
        _row("SCANNER-CHAIR-01", title="Chairside Scanner Bundle", description="Portable restorative workflow"),
        _row("SENSOR-IO-20", title="Intraoral Sensor Kit", description="Digital imaging at the chairside"),
    ])

    result = catalog_search.search_catalog("mouth scanner under $20k", account_id="acct-current")

    assert calls[0][1]["term_groups"][0] == ("mouth", "intraoral", "chairside")
    assert [product["sku"] for product in result["results"]] == ["SCANNER-CHAIR-01"]


def test_literal_chair_search_requires_chair_identity_and_equipment_before_limit(monkeypatch):
    connection = _sql(monkeypatch)
    lakebase.search_products(
        "chair", account_id="acct-current", max_price=20_000, max_price_inclusive=False,
        identity_terms=("chair", "chairs"), identity_category="equipment", limit=24,
    )
    query, params = connection.statements[0]
    predicate = "(p.sku ~* ANY(%s::text[]) OR p.title ~* ANY(%s::text[]))"
    assert query.index(predicate) < query.index("ORDER BY") < query.index("LIMIT %s")
    assert "LOWER(p.category) = LOWER(%s)" in query
    assert [r"\mchair\M", r"\mchairs\M"] in params
    assert "equipment" in params
    assert query.count("%s") == len(params)


def test_chair_budget_does_not_return_related_accessories_or_chairside_scanner(monkeypatch):
    rows = [
        _row("EQUIP-CHAIR-500", title="A-dec 500 Operatory Package", category="equipment", _selected_recommended_price=24_700),
        _row("SCANNER-CHAIR-01", title="Chairside Scanner Bundle", description="A scanner used alongside active chairs", _selected_recommended_price=13_205),
        _row("SUPPORT-CARE-12", title="Equipment Care · Operatory Care", category="services", description="Care for chairs", _selected_recommended_price=1_520),
        _row("IMAG-CAMERA-15", title="Intraoral Camera Kit", description="For patient education at existing chairs", _selected_recommended_price=1_852.5),
        _row("SENSOR-IO-20", title="Intraoral Sensor Kit", description="A shared chair sensor", _selected_recommended_price=4_560),
        _row("EQUIP-LIGHT-LED-210", title="Integrated Treatment Light", category="equipment", description="Light for a chair", _selected_recommended_price=2_280),
        _row("EQUIP-DELIVERY-300", title="Operatory Delivery Unit", category="equipment", description="Controls beside a dental chair", _selected_recommended_price=7_600),
    ]
    calls = _candidates(monkeypatch, rows)

    result = catalog_search.search_catalog("chair under $20k", account_id="acct-current")

    assert result["results"] == []
    assert calls[0][1]["identity_terms"] == ("chair", "chairs")
    assert calls[0][1]["identity_category"] == "equipment"


def test_chair_identity_accepts_actual_catalog_chairs_by_sku_or_whole_title_word(monkeypatch):
    _candidates(monkeypatch, [
        _row("EQUIP-CHAIR-500", title="A-dec 500 Operatory Package", category="equipment", _selected_recommended_price=24_700),
        _row("VALUE-100", title="Value Operatory Chair", category="equipment", _selected_recommended_price=15_000),
        _row("IMAG-100", title="Chairside Scanner Bundle", _selected_recommended_price=10_000),
    ])

    result = catalog_search.search_catalog("dental chairs under $20k", account_id="acct-current")

    assert [product["sku"] for product in result["results"]] == ["VALUE-100"]


def test_broader_descriptive_search_keeps_description_matching(monkeypatch):
    calls = _candidates(monkeypatch, [_row(title="Optical Capture System", description="Full mouth digital impressions")])

    result = catalog_search.search_catalog("full mouth digital impressions under $20k", account_id="acct-current")

    assert calls[0][1]["identity_terms"] == ()
    assert calls[0][1]["identity_category"] is None
    assert [product["sku"] for product in result["results"]] == ["SCAN-100"]


def test_search_sql_prefers_authoritative_care_product_title(monkeypatch):
    connection = _sql(monkeypatch)

    lakebase.search_products("scanner", account_id="acct-current")

    query, _ = connection.statements[0]
    assert 'LEFT JOIN "tenant""cpq_ref".products care_product ON care_product.sku = care.warranty_sku' in query
    assert "COALESCE(NULLIF(BTRIM(care_product.title), ''), care.warranty_title) AS warranty_title" in query


@pytest.mark.parametrize(("facts", "expected"), [
    ({}, 19_000.0),
    ({"_selected_pricing_sku": None, "_selected_recommended_price": None}, 21_000.0),
    ({"_selected_recommended_price": None}, 24_000.0),
    ({"_selected_pricing_sku": None, "_default_pricing_sku": None}, 24_000.0),
])
def test_public_prices_follow_existing_policy_without_full_catalog(monkeypatch, facts, expected):
    def no_snapshot():
        raise AssertionError("Search must not load a cached full catalog or price snapshot")

    monkeypatch.setattr(lakebase, "get_products", no_snapshot)
    monkeypatch.setattr(lakebase, "get_segment_pricing", no_snapshot)
    _candidates(monkeypatch, [_row(**facts)])
    product = catalog_search.search_catalog("scanner", account_id="acct-current")["results"][0]
    assert product["unit_price"] == expected
    assert product["list_price"] == 24_000
    assert product["care_plan"]["unit_price"] == round(expected * 0.1, 2)
    assert not any(key.startswith("_") for key in product)
    assert {"supplier_cost", "doc_source", "gross_margin_pct"}.isdisjoint(product)


def test_hard_budget_and_category_are_rechecked_and_duplicates_removed(monkeypatch):
    _candidates(monkeypatch, [
        _row("EXACT", _selected_recommended_price=20_000),
        _row("ABOVE", _selected_recommended_price=20_001),
        _row("SOFTWARE", category="software", _selected_recommended_price=5_000),
        _row("SCAN-100"), _row("SCAN-100"),
    ])
    strict = catalog_search.search_catalog("imaging scanner under $20k", account_id="acct-current")
    assert [p["sku"] for p in strict["results"]] == ["SCAN-100"]
    inclusive = catalog_search.search_catalog("imaging scanner up to $20k", account_id="acct-current")
    assert [p["sku"] for p in inclusive["results"]] == ["EXACT", "SCAN-100"]


def test_quote_quantities_and_care_eligibility_are_projected(monkeypatch):
    _candidates(monkeypatch, [_row(), _row("NO-CARE", warranty_eligible=False)])
    result = catalog_search.search_catalog("scanner", account_id="acct-current", current_order_lines=[
        {"sku": "SCAN-100", "quantity": 2}, {"sku": "SCAN-100", "quantity": 3},
        {"sku": "UNRELATED", "quantity": 8},
    ])
    first, second = result["results"]
    assert first["in_quote_quantity"] == 5
    assert first["care_plan"] == {"sku": "CARE-100", "title": "Scanner Care", "rate": 0.1, "unit_price": 1900.0}
    assert second["in_quote_quantity"] == 0 and second["care_plan"] is None


def test_empty_catalog_and_errors_do_not_fabricate_or_broaden_results(monkeypatch):
    calls = _candidates(monkeypatch, [])
    result = catalog_search.search_catalog("nonexistent scanner under $20k", account_id="acct-current")
    assert result["results"] == [] and len(calls) == 1
    assert result["metadata"]["candidate_count"] == 0

    def unavailable(*_, **__):
        raise RuntimeError("Lakebase unavailable")

    monkeypatch.setattr(lakebase, "search_products", unavailable)
    with pytest.raises(RuntimeError, match="Lakebase unavailable"):
        catalog_search.search_catalog("scanner", account_id="acct-current")


def test_zero_limit_does_not_query_and_invalid_account_is_rejected(monkeypatch):
    calls = _candidates(monkeypatch, [_row()])
    assert catalog_search.search_catalog("", account_id="acct-current", limit=0)["results"] == []
    assert not calls
    with pytest.raises(ValueError, match="account"):
        catalog_search.search_catalog("", account_id=" ")


def test_optional_bounded_pricing_index_keeps_original_callers_compatible(monkeypatch):
    product = {"sku": "SCAN-100", "unit_price": 24_000}
    monkeypatch.setattr(databricks_api, "_segment_pricing_index", lambda: {("SCAN-100", "enterprise"): {"recommended_price": 19_000}})
    assert databricks_api.recommended_price(product, "enterprise") == 19_000
    assert databricks_api.recommended_price(product, "enterprise", pricing_index={}) == 24_000
