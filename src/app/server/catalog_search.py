"""Shared, read-only product discovery over bounded Lakebase candidates.

Both the manual product picker and agent tool use this callable. Async routes
should run it with asyncio.to_thread; it performs no model calls or writes.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass
from typing import Any, Iterable

from . import lakebase
from .databricks_api import recommended_price

_MAX_RESULTS = 48
_MONEY = r"(?:\$\s*|USD\s*)?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\s*[kKmM]?(?![\w.])"
_RANGE = re.compile(rf"\bbetween\s+(?P<low>{_MONEY})\s+and\s+(?P<high>{_MONEY})", re.I)
_UPPER = re.compile(
    rf"(?<!\w)(?P<op><=|<|under\b|below\b|less than\b|up to\b|at most\b|no more than\b|maximum(?: price)?(?: of)?\b|max(?: price)?(?: of)?\b)\s*(?P<amount>{_MONEY})",
    re.I,
)
_LOWER = re.compile(
    rf"(?<!\w)(?P<op>>=|>|over\b|above\b|more than\b|at least\b|minimum(?: price)?(?: of)?\b|min(?: price)?(?: of)?\b)\s*(?P<amount>{_MONEY})",
    re.I,
)
_CATEGORY = re.compile(r"\bcategory\s*:\s*([\w-]+)", re.I)
_CATEGORIES = {
    "equipment": "equipment", "imaging": "imaging", "sterilization": "sterilization",
    "sterilisation": "sterilization", "consumables": "consumables", "supplies": "consumables",
    "software": "software", "services": "services", "service": "services", "financing": "financing",
}
_STOP_WORDS = frozenset(
    "a an the me please find show search browse products product options option for this account "
    "with budget cost price priced at of per unit that are is i need want would like dental dentist clinic".split()
)
_SYNONYMS = {
    "mouth": ("mouth", "intraoral", "chairside"),
    "scanners": ("scanner",),
    "chairs": ("chair",),
    "operatories": ("operatory", "operatories"),
    "xray": ("x-ray", "xray", "radiograph"),
}
_PRODUCT_NOUNS = {
    "chair": ("chair", "chairs"), "scanner": ("scanner", "scanners"),
    "sensor": ("sensor", "sensors"), "camera": ("camera", "cameras"),
    "autoclave": ("autoclave", "autoclaves"), "compressor": ("compressor", "compressors"),
    "handpiece": ("handpiece", "handpieces"), "light": ("light", "lights"),
}
_NOUN_FORMS = {form: noun for noun, forms in _PRODUCT_NOUNS.items() for form in forms}
_PRODUCT_MODIFIERS = frozenset("new replacement portable digital mouth intraoral operatory treatment patient".split())


def _identity_filter(text: str) -> tuple[tuple[str, ...], str | None]:
    """Direct product nouns need an identity match, not an incidental description.

    Richer descriptive phrases retain the full-text behavior. The chair family
    also requires equipment because scanner SKUs can contain the word CHAIR.
    """
    tokens = text.split()
    nouns = {_NOUN_FORMS[token] for token in tokens if token in _NOUN_FORMS}
    if len(nouns) != 1 or any(token not in _NOUN_FORMS and token not in _PRODUCT_MODIFIERS for token in tokens):
        return (), None
    noun = nouns.pop()
    return _PRODUCT_NOUNS[noun], "equipment" if noun == "chair" else None


def _matches_identity(row: dict[str, Any], terms: tuple[str, ...], category: str | None) -> bool:
    if not terms:
        return True
    if category and str(row.get("category") or "").lower() != category:
        return False
    words = set(re.findall(r"\w+", f"{row.get('sku', '')} {row.get('title', '')}".lower()))
    return any(term in words for term in terms)


def _price(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError("Catalog price bounds must be finite and non-negative.")
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise ValueError("Catalog price bounds must be finite and non-negative.")
    return result


def _amount(value: str) -> float:
    clean = re.sub(r"\s|,|\$|USD", "", value, flags=re.I).lower()
    multiplier = 1_000 if clean.endswith("k") else 1_000_000 if clean.endswith("m") else 1
    return _price(float(clean.rstrip("km")) * multiplier)


@dataclass(frozen=True)
class CatalogCriteria:
    query: str
    text: str
    category: str | None
    min_price: float | None
    max_price: float | None
    min_price_inclusive: bool = True
    max_price_inclusive: bool = True

    def allows_price(self, price: float) -> bool:
        return not (
            self.min_price is not None and (price < self.min_price or (price == self.min_price and not self.min_price_inclusive))
            or self.max_price is not None and (price > self.max_price or (price == self.max_price and not self.max_price_inclusive))
        )


def parse_catalog_query(
    query: str = "", *, category: str | None = None,
    min_price: float | None = None, max_price: float | None = None,
) -> CatalogCriteria:
    """Extract explicit category and unit-price constraints without an LLM."""
    original = re.sub(r"\s+", " ", str(query or "")).strip()
    if len(original) > 240:
        raise ValueError("Catalog search queries must be at most 240 characters.")
    lower = _price(min_price) if min_price is not None else None
    upper = _price(max_price) if max_price is not None else None
    lower_inclusive = upper_inclusive = True
    text = original

    def bound(value: float, *, minimum: bool, inclusive: bool):
        nonlocal lower, upper, lower_inclusive, upper_inclusive
        if minimum:
            if lower is None or value > lower:
                lower, lower_inclusive = value, inclusive
            elif value == lower:
                lower_inclusive = lower_inclusive and inclusive
        else:
            if upper is None or value < upper:
                upper, upper_inclusive = value, inclusive
            elif value == upper:
                upper_inclusive = upper_inclusive and inclusive

    def range_match(match):
        bound(_amount(match["low"]), minimum=True, inclusive=True)
        bound(_amount(match["high"]), minimum=False, inclusive=True)
        return " "

    text = _RANGE.sub(range_match, text)
    for pattern, minimum, strict in (
        (_UPPER, False, {"<", "under", "below", "less than"}),
        (_LOWER, True, {">", "over", "above", "more than"}),
    ):
        def price_match(match):
            bound(_amount(match["amount"]), minimum=minimum, inclusive=match["op"].lower() not in strict)
            return " "
        text = pattern.sub(price_match, text)

    selected_category = (category or "").strip().lower() or None
    explicit = _CATEGORY.findall(text)
    if explicit:
        categories = {_CATEGORIES.get(value.lower(), value.lower()) for value in explicit}
        if selected_category:
            categories.add(_CATEGORIES.get(selected_category, selected_category))
        if len(categories) != 1:
            raise ValueError("Conflicting catalog categories were supplied.")
        selected_category = categories.pop()
        text = _CATEGORY.sub(" ", text)
    tokens = [token.lower() for token in re.findall(r"[\w]+(?:-[\w]+)*", text)]
    inferred = {_CATEGORIES[token] for token in tokens if token in _CATEGORIES}
    if selected_category is None and len(inferred) == 1:
        selected_category = inferred.pop()
    if selected_category:
        selected_category = _CATEGORIES.get(selected_category, selected_category)
        if selected_category not in set(_CATEGORIES.values()):
            raise ValueError("Unknown catalog category.")
        tokens = [token for token in tokens if _CATEGORIES.get(token) != selected_category]
    tokens = list(dict.fromkeys(token for token in tokens if token not in _STOP_WORDS))
    if len(tokens) > 8 or any(len(token) > 80 for token in tokens):
        raise ValueError("Use at most eight catalog search terms.")
    if lower is not None and upper is not None and (
        lower > upper or (lower == upper and not (lower_inclusive and upper_inclusive))
    ):
        raise ValueError("The catalog price range is empty.")
    return CatalogCriteria(original, " ".join(tokens), selected_category, lower, upper, lower_inclusive, upper_inclusive)


def _quote_quantities(lines: Iterable[Any]) -> dict[str, int]:
    quantities: dict[str, int] = {}
    for line in lines:
        value = line if isinstance(line, dict) else line.model_dump()
        sku = str(value.get("sku") or "")
        quantities[sku] = quantities.get(sku, 0) + max(0, int(value.get("quantity") or 0))
    return quantities


def _public_product(row: dict[str, Any], quantities: dict[str, int]) -> dict[str, Any]:
    sku, segment = row["sku"], row.get("_account_segment") or "mid-market"
    pricing: dict[tuple[str, str], dict[str, Any]] = {}
    if row.get("_default_pricing_sku"):
        pricing[(sku, "mid-market")] = {"recommended_price": row.get("_default_recommended_price")}
    if row.get("_selected_pricing_sku"):
        pricing[(sku, segment)] = {"recommended_price": row.get("_selected_recommended_price")}
    price = _price(recommended_price(row, segment, pricing_index=pricing))
    eligible = row.get("warranty_eligible") is True
    care = None
    if eligible and row.get("warranty_sku") and row.get("care_plan_pct") is not None:
        rate = _price(row["care_plan_pct"])
        care = {
            "sku": row["warranty_sku"], "title": str(row.get("warranty_title") or ""),
            "rate": rate, "unit_price": round(price * rate, 2),
        }
    return {
        "sku": sku, "title": row["title"], "category": row["category"],
        "description": str(row.get("description") or ""),
        "unit_price": price, "list_price": _price(row["unit_price"]),
        "financing_eligible": row.get("financing_eligible") is True,
        "default_quantity": max(1, int(row.get("default_quantity") or 1)),
        "bundle_tags": list(row.get("bundle_tags") or []),
        "warranty_eligible": eligible, "care_plan": care,
        "in_quote_quantity": quantities.get(sku, 0),
    }


def search_catalog(
    query: str = "", *, account_id: str, category: str | None = None,
    min_price: float | None = None, max_price: float | None = None,
    current_order_lines: Iterable[Any] = (), limit: int = 24,
) -> dict[str, Any]:
    """Return account-priced products; never broaden a failed or empty search.

    Deployment uses Lakebase directly. Offline tests should explicitly inject
    search_products rows; this module never falls back to a bootstrap catalog.
    """
    if not isinstance(account_id, str) or not account_id.strip():
        raise ValueError("A current account is required for catalog search.")
    criteria = parse_catalog_query(query, category=category, min_price=min_price, max_price=max_price)
    result_limit = max(0, min(int(limit), _MAX_RESULTS))
    candidate_limit = min(_MAX_RESULTS, max(result_limit * 2, 24)) if result_limit else 0
    groups = tuple(_SYNONYMS.get(token, (_NOUN_FORMS.get(token, token),)) for token in criteria.text.split())
    identity_terms, identity_category = _identity_filter(criteria.text)
    rows = lakebase.search_products(
        criteria.text, category=criteria.category, limit=candidate_limit, account_id=account_id.strip(),
        min_price=criteria.min_price, max_price=criteria.max_price,
        min_price_inclusive=criteria.min_price_inclusive, max_price_inclusive=criteria.max_price_inclusive,
        term_groups=groups,
        identity_terms=identity_terms, identity_category=identity_category,
    ) if candidate_limit else []
    quantities = _quote_quantities(current_order_lines)
    results = []
    seen = set()
    for row in rows:
        if not _matches_identity(row, identity_terms, identity_category):
            continue
        product = _public_product(row, quantities)
        if product["sku"] in seen or not criteria.allows_price(product["unit_price"]):
            continue
        if criteria.category is not None and product["category"].lower() != criteria.category:
            continue
        seen.add(product["sku"])
        results.append(product)
        if len(results) == result_limit:
            break
    return {
        "results": results, "criteria": asdict(criteria), "source": "lakebase",
        "metadata": {
            "mode": "bounded_catalog", "candidate_count": len(rows), "returned_count": len(results),
            "candidate_limit": candidate_limit, "price_basis": "account_unit_price",
        },
    }
