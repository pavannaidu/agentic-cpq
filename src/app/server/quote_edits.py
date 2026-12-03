"""Pure quote edits and one canonical preview for both agent plans and writes.

Actions contain product identities and quantities, never model-authored prices.
Only the supplied governed materializer can turn targets into commercial lines.
The caller still owns authorization, confirmation, concurrency and persistence.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import databricks_api
from .models import DraftLineItem


class QuoteEditAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    op: Literal["add", "increment", "set_quantity", "remove", "swap"]
    sku: str = Field(min_length=1)
    quantity: int | None = Field(default=None, ge=1, strict=True)
    replacement_sku: str | None = None
    rationale: str = ""

    @field_validator("sku", "replacement_sku")
    @classmethod
    def clean_sku(cls, value: str | None) -> str | None:
        if value is None:
            return None
        clean = value.strip()
        if not clean:
            raise ValueError("A nonempty product SKU is required.")
        return clean

    @model_validator(mode="after")
    def validate_action(self) -> "QuoteEditAction":
        if self.op == "swap":
            if not self.replacement_sku or self.replacement_sku == self.sku:
                raise ValueError("A swap requires a different replacement SKU.")
        elif self.replacement_sku is not None:
            raise ValueError("Only a swap may specify a replacement SKU.")
        if self.op == "remove" and self.quantity is not None:
            raise ValueError("Use set_quantity to remove only some units.")
        if self.op == "set_quantity" and self.quantity is None:
            raise ValueError("set_quantity requires the desired total quantity.")
        return self


class QuoteLineTarget(BaseModel):
    """Complete desired product line, with server-owned existing economics.

    ``include_care=None`` means use the current default attachment policy.
    False records an existing opt-out; True preserves an existing care choice.
    An absent existing_line must be priced as a new governed catalog identity.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    sku: str = Field(min_length=1)
    quantity: int = Field(ge=1, strict=True)
    existing_line: DraftLineItem | None = None
    include_care: bool | None = None

    @field_validator("sku")
    @classmethod
    def clean_sku(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("A nonempty product SKU is required.")
        return value.strip()

    @model_validator(mode="after")
    def validate_existing_line(self) -> "QuoteLineTarget":
        if self.existing_line is not None and (
            self.existing_line.sku != self.sku or self.existing_line.is_addon
        ):
            raise ValueError("Existing economics must belong to the same covered product SKU.")
        return self


class QuoteLineChange(BaseModel):
    sku: str
    covers_sku: str | None = None
    before: DraftLineItem
    after: DraftLineItem


class QuoteEditPreview(BaseModel):
    target_lines: list[DraftLineItem]
    added: list[DraftLineItem]
    changed: list[QuoteLineChange]
    removed: list[DraftLineItem]
    current_total: float
    projected_total: float
    total_delta: float
    requires_approval: bool

    @property
    def has_changes(self) -> bool:
        return bool(self.added or self.changed or self.removed)


PriceLines = Callable[[list[QuoteLineTarget]], list[DraftLineItem]]


def _copy_lines(lines: Iterable[DraftLineItem | dict[str, Any]]) -> list[DraftLineItem]:
    return [
        line.model_copy(deep=True) if isinstance(line, DraftLineItem) else DraftLineItem.model_validate(line)
        for line in lines
    ]


def _identity(line: DraftLineItem) -> tuple[str, str]:
    return ("care", line.covers_sku or "") if line.is_addon else ("product", line.sku)


def quote_targets_from_lines(current_lines: list[DraftLineItem]) -> list[QuoteLineTarget]:
    """Capture current products and care intent without retaining caller objects."""
    lines = _copy_lines(current_lines)
    products: dict[str, DraftLineItem] = {}
    covered: set[str] = set()
    for line in lines:
        if isinstance(line.quantity, bool) or not isinstance(line.quantity, int) or line.quantity < 1:
            raise ValueError("Quote quantities must be positive integers.")
        if line.is_addon:
            if not line.covers_sku or line.covers_sku in covered:
                raise ValueError("Each care line must identify one uniquely covered product.")
            covered.add(line.covers_sku)
        else:
            if line.sku in products:
                raise ValueError(f"Duplicate quote SKU {line.sku}.")
            products[line.sku] = line
    orphaned = covered - products.keys()
    if orphaned:
        raise ValueError("Care coverage has no matching equipment: " + ", ".join(sorted(orphaned)))
    return [
        QuoteLineTarget(
            sku=line.sku,
            quantity=line.quantity,
            existing_line=line,
            include_care=True if line.sku in covered else (False if line.warranty_eligible else None),
        )
        for line in products.values()
    ]


def materialize_governed_targets(
    targets: list[QuoteLineTarget],
    *,
    account_id: str,
    auto_attach_care_plan: bool = True,
    max_seller_discount_pct: float = 100.0,
) -> list[DraftLineItem]:
    """Price products and regenerate paired care from the existing CPQ policies.

    Existing products retain their actual net unit price. New and swapped-in
    identities use the governed account-segment price; no action can set a price.
    """
    account = databricks_api.account_lookup().get(account_id)
    if account is None:
        raise ValueError(f"Unknown account {account_id}.")
    rules = databricks_api.warranty_rules_by_sku()
    care_skus = {str(rule["warranty_sku"]) for rule in rules.values() if rule.get("warranty_sku")}
    materialized: list[DraftLineItem] = []
    seen: set[str] = set()
    for target in targets:
        if target.sku in seen:
            raise ValueError(f"Duplicate target SKU {target.sku}.")
        seen.add(target.sku)
        if target.sku in care_skus:
            raise ValueError("Care must be attached through its covered equipment, not added as a product.")
        if target.existing_line is None:
            product = databricks_api.build_catalog_line(
                target.sku, quantity=target.quantity, account_id=account_id,
                max_seller_discount_pct=max_seller_discount_pct,
            )
        else:
            product = databricks_api.reprice_catalog_line(
                target.sku, quantity=target.quantity, unit_price=target.existing_line.unit_price,
                account_id=account_id, max_seller_discount_pct=max_seller_discount_pct,
            )
        if product is None:
            raise ValueError(f"Unknown SKU {target.sku}.")
        include_care = auto_attach_care_plan if target.include_care is None else target.include_care
        priced = (
            databricks_api.attach_default_care_plans([product], account, rules=rules)
            if include_care else [product]
        )
        materialized.extend(DraftLineItem.model_validate(line) for line in priced)
    return materialized


def _priced_targets(targets: list[QuoteLineTarget], price_lines: PriceLines) -> list[DraftLineItem]:
    target_by_sku = {target.sku: target for target in targets}
    if len(target_by_sku) != len(targets):
        raise ValueError("A full-cart target cannot contain duplicate product SKUs.")
    priced = _copy_lines(price_lines([target.model_copy(deep=True) for target in targets]))
    products: dict[str, DraftLineItem] = {}
    care: dict[str, DraftLineItem] = {}
    for line in priced:
        if isinstance(line.quantity, bool) or not isinstance(line.quantity, int) or line.quantity < 1:
            raise ValueError("The governed pricer returned an invalid quantity.")
        if not math.isfinite(line.unit_price) or line.unit_price < 0:
            raise ValueError("The governed pricer returned an invalid unit price.")
        if line.total_price is None or not math.isfinite(line.total_price) or not math.isclose(
            line.total_price, round(line.unit_price * line.quantity, 2), abs_tol=0.005, rel_tol=0,
        ):
            raise ValueError("The governed pricer returned an inconsistent line total.")
        if line.is_addon:
            if not line.covers_sku or line.covers_sku in care:
                raise ValueError("The governed pricer returned ambiguous care coverage.")
            care[line.covers_sku] = line
        else:
            if line.sku in products:
                raise ValueError("The governed pricer returned duplicate product SKUs.")
            products[line.sku] = line
    if products.keys() != target_by_sku.keys() or care.keys() - products.keys():
        raise ValueError("The governed pricer returned a different product configuration.")
    result: list[DraftLineItem] = []
    for target in targets:
        product = products[target.sku]
        child = care.get(target.sku)
        if product.quantity != target.quantity or (child and child.quantity != product.quantity):
            raise ValueError("The governed pricer changed the requested product or care quantity.")
        if target.include_care is False and child is not None:
            raise ValueError("The governed pricer did not preserve the care opt-out.")
        if target.include_care is True and product.warranty_eligible and child is None:
            raise ValueError("The governed pricer omitted requested care coverage.")
        result.append(product)
        if child is not None:
            result.append(child)
    return result


def _total(lines: list[DraftLineItem]) -> float:
    total = sum(line.total_price if line.total_price is not None else line.unit_price * line.quantity for line in lines)
    if not math.isfinite(total):
        raise ValueError("Quote totals must be finite.")
    return round(total, 2)


def simulate_quote_targets(
    current_lines: list[DraftLineItem],
    targets: list[QuoteLineTarget],
    *,
    price_lines: PriceLines,
    approval_threshold: float = 80_000.0,
) -> QuoteEditPreview:
    """Simulate a complete alternative cart without changing the current quote."""
    if isinstance(approval_threshold, bool) or not math.isfinite(approval_threshold) or approval_threshold <= 0:
        raise ValueError("The approval threshold must be positive and finite.")
    before = _copy_lines(current_lines)
    quote_targets_from_lines(before)
    target_lines = _priced_targets(targets, price_lines)
    old = {_identity(line): line for line in before}
    new = {_identity(line): line for line in target_lines}
    current_total = _total(before)
    projected_total = _total(target_lines)
    return QuoteEditPreview(
        target_lines=target_lines,
        added=[line.model_copy(deep=True) for key, line in new.items() if key not in old],
        removed=[line.model_copy(deep=True) for key, line in old.items() if key not in new],
        changed=[
            QuoteLineChange(
                sku=line.sku, covers_sku=line.covers_sku,
                before=old[key].model_copy(deep=True), after=line.model_copy(deep=True),
            )
            for key, line in new.items() if key in old and line.model_dump() != old[key].model_dump()
        ],
        current_total=current_total,
        projected_total=projected_total,
        total_delta=round(projected_total - current_total, 2),
        requires_approval=projected_total > approval_threshold or any(line.approval_required for line in target_lines),
    )


def simulate_quote_edits(
    current_lines: list[DraftLineItem],
    actions: list[QuoteEditAction | dict[str, Any]],
    *,
    price_lines: PriceLines,
    approval_threshold: float = 80_000.0,
) -> QuoteEditPreview:
    """Apply ordered identity/quantity actions to a private, complete quote target.

    add/increment quantities are additional units; set_quantity is the desired
    final quantity. A swap retains the old quantity and care choice by default.
    To merge into an already-present replacement SKU, use remove + increment.
    """
    targets = quote_targets_from_lines(current_lines)
    care_skus = {line.sku for line in current_lines if line.is_addon}
    for value in actions:
        # Pydantic model_copy/update and later assignment can bypass field
        # validation, so every action crosses the same validation boundary.
        action = QuoteEditAction.model_validate(
            value.model_dump() if isinstance(value, QuoteEditAction) else value
        )
        by_sku = {target.sku: target for target in targets}
        existing = by_sku.get(action.sku)
        if action.sku in care_skus and existing is None:
            raise ValueError("Edit care through its covered equipment SKU.")
        if action.op in {"add", "increment"}:
            quantity = action.quantity or 1
            if existing is not None:
                updated = QuoteLineTarget(**{**existing.model_dump(), "quantity": existing.quantity + quantity})
                targets[targets.index(existing)] = updated
            else:
                targets.append(QuoteLineTarget(sku=action.sku, quantity=quantity))
            continue
        if existing is None:
            raise ValueError(f"SKU {action.sku} is not in the current quote target.")
        position = targets.index(existing)
        if action.op == "remove":
            targets.pop(position)
        elif action.op == "set_quantity":
            targets[position] = QuoteLineTarget(**{**existing.model_dump(), "quantity": action.quantity})
        else:
            if action.replacement_sku in by_sku:
                raise ValueError("The replacement SKU is already present; use remove and increment explicitly.")
            targets[position] = QuoteLineTarget(
                sku=action.replacement_sku,
                quantity=action.quantity or existing.quantity,
                include_care=existing.include_care,
            )
    return simulate_quote_targets(
        current_lines, targets, price_lines=price_lines, approval_threshold=approval_threshold,
    )
