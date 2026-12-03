"""Creative quote edits share one governed, read-only final-cart simulation."""

from __future__ import annotations

from functools import partial
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from agentic_cpq_demo.demo_data import build_warranty_eligibility_rows
from server import databricks_api, lakebase
from server.models import DraftLineItem
from server.quote_edits import (
    QuoteEditAction,
    QuoteLineTarget,
    materialize_governed_targets,
    quote_targets_from_lines,
    simulate_quote_edits,
    simulate_quote_targets,
)


CHAIR = "EQUIP-CHAIR-500"
CBCT = "IMAG-CBCT-210"
SENSOR = "SENSOR-IO-20"
TRAINING = "SERV-TRAIN-02"
ACCOUNT = "acct-riverfront"


@pytest.fixture(autouse=True)
def governed_care_rules(monkeypatch):
    monkeypatch.setattr(lakebase, "get_warranty_eligibility", build_warranty_eligibility_rows)


def _price(targets, **kwargs):
    return materialize_governed_targets(targets, account_id=ACCOUNT, **kwargs)


def _current(*skus, quantity=1, include_care=None):
    return _price([
        QuoteLineTarget(sku=sku, quantity=quantity, include_care=include_care) for sku in skus
    ])


def _product(lines, sku):
    return next(line for line in lines if not line.is_addon and line.sku == sku)


def _care(lines, sku):
    return next(line for line in lines if line.is_addon and line.covers_sku == sku)


def test_increment_existing_sku_scales_parent_and_care_without_mutating_quote():
    current = _current(CHAIR)
    original = [line.model_dump() for line in current]
    result = simulate_quote_edits(current, [{"op": "increment", "sku": CHAIR, "quantity": 1}], price_lines=_price)
    assert _product(result.target_lines, CHAIR).quantity == 2
    assert _care(result.target_lines, CHAIR).quantity == 2
    assert result.current_total == 27_170
    assert result.projected_total == 54_340
    assert result.total_delta == 27_170
    assert len(result.changed) == 2
    assert not result.added and not result.removed
    assert [line.model_dump() for line in current] == original


def test_set_quantity_preserves_unaffected_shared_service_and_actual_net():
    current = _current(CHAIR, TRAINING)
    old_training = _product(current, TRAINING).model_dump()
    result = simulate_quote_edits(current, [{"op": "set_quantity", "sku": CHAIR, "quantity": 3}], price_lines=_price)
    assert _product(result.target_lines, CHAIR).quantity == 3
    assert _care(result.target_lines, CHAIR).quantity == 3
    assert _product(result.target_lines, TRAINING).model_dump() == old_training
    assert {line.sku for line in result.changed} == {CHAIR, "SUPPORT-CARE-12"}


def test_remove_drops_only_selected_product_and_its_paired_care():
    current = _current(CHAIR, CBCT)
    before_cbct = [_product(current, CBCT).model_dump(), _care(current, CBCT).model_dump()]
    result = simulate_quote_edits(current, [{"op": "remove", "sku": CHAIR}], price_lines=_price)
    assert [line.model_dump() for line in result.target_lines] == before_cbct
    assert {line.sku for line in result.removed} == {CHAIR, "SUPPORT-CARE-12"}
    assert not result.added and not result.changed
    assert result.total_delta == -27_170


def test_swap_preserves_quantity_replaces_care_family_and_keeps_other_lines():
    current = _current(CHAIR, TRAINING, quantity=2)
    result = simulate_quote_edits(current, [{"op": "swap", "sku": CHAIR, "replacement_sku": CBCT}], price_lines=_price)
    assert _product(result.target_lines, CBCT).quantity == 2
    assert _product(result.target_lines, CBCT).unit_price == 17_575
    assert _care(result.target_lines, CBCT).sku == "SUPPORT-CARE-IMG"
    assert _care(result.target_lines, CBCT).quantity == 2
    assert _product(result.target_lines, TRAINING) == _product(current, TRAINING)
    assert {line.sku for line in result.removed} == {CHAIR, "SUPPORT-CARE-12"}
    assert {line.sku for line in result.added} == {CBCT, "SUPPORT-CARE-IMG"}
    assert not result.changed


@pytest.mark.parametrize("source_care,new_policy", [(False, True), (True, False)])
def test_swap_preserves_existing_care_intent_when_default_policy_differs(source_care, new_policy):
    current = _current(CHAIR, include_care=source_care)
    result = simulate_quote_edits(
        current, [{"op": "swap", "sku": CHAIR, "replacement_sku": CBCT}],
        price_lines=partial(_price, auto_attach_care_plan=new_policy),
    )
    assert bool([line for line in result.target_lines if line.is_addon]) == source_care


@pytest.mark.parametrize("auto_care", [False, True])
def test_new_products_use_governed_price_and_current_care_policy(auto_care):
    result = simulate_quote_edits(
        [], [{"op": "add", "sku": CBCT, "quantity": 1}],
        price_lines=partial(_price, auto_attach_care_plan=auto_care),
    )
    assert _product(result.target_lines, CBCT).unit_price == 17_575
    assert bool([line for line in result.target_lines if line.is_addon]) == auto_care


def test_existing_care_opt_out_is_not_reattached_on_increment():
    result = simulate_quote_edits(
        _current(CHAIR, include_care=False), [{"op": "add", "sku": CHAIR, "quantity": 1}],
        price_lines=_price,
    )
    assert len(result.target_lines) == 1
    assert result.target_lines[0].quantity == 2


def test_ordered_repeated_sku_actions_have_one_deterministic_final_configuration():
    result = simulate_quote_edits(_current(CHAIR), [
        {"op": "add", "sku": CHAIR, "quantity": 2},
        {"op": "set_quantity", "sku": CHAIR, "quantity": 4},
        {"op": "increment", "sku": CHAIR, "quantity": 1},
    ], price_lines=_price)
    assert len(result.target_lines) == 2
    assert all(line.quantity == 5 for line in result.target_lines)


def test_existing_line_approval_survives_additive_plan_preview():
    # Regression: the old planner checked only newly proposed lines and marked
    # this exact final cart clear, despite its existing approval-required chair.
    discounted = DraftLineItem.model_validate(databricks_api.reprice_catalog_line(
        CHAIR, quantity=1, unit_price=1_000, account_id=ACCOUNT,
    ))
    assert discounted.approval_required
    result = simulate_quote_edits(
        [discounted], [{"op": "add", "sku": SENSOR, "quantity": 1}], price_lines=_price,
    )
    assert result.projected_total < 80_000
    assert _product(result.target_lines, CHAIR).unit_price == 1_000
    assert result.requires_approval is True


def test_complete_alternative_uses_same_simulation_and_approval_boundary():
    current = _current(CHAIR)
    targets = [QuoteLineTarget(sku=CBCT, quantity=1, include_care=True)]
    result = simulate_quote_targets(current, targets, price_lines=_price, approval_threshold=19_684)
    assert result.projected_total == 19_684
    assert result.requires_approval is False
    strict = simulate_quote_targets(current, targets, price_lines=_price, approval_threshold=19_683.99)
    assert strict.requires_approval is True
    assert result.total_delta == 19_684 - 27_170


def test_read_only_simulation_and_remove_all_are_supported():
    current = _current(CHAIR)
    unchanged = simulate_quote_edits(current, [], price_lines=_price)
    assert unchanged.target_lines == current
    assert unchanged.has_changes is False
    empty = simulate_quote_edits(current, [{"op": "remove", "sku": CHAIR}], price_lines=_price)
    assert empty.target_lines == []
    assert empty.projected_total == 0
    assert empty.requires_approval is False


@pytest.mark.parametrize("quantity", [0, -1, True, 1.5, "2"])
def test_invalid_quantities_never_reach_the_governed_pricer(quantity):
    price = Mock()
    with pytest.raises(ValidationError):
        simulate_quote_edits([], [{"op": "add", "sku": CHAIR, "quantity": quantity}], price_lines=price)
    price.assert_not_called()


def test_prebuilt_actions_are_revalidated_before_pricing():
    price = Mock()
    action = QuoteEditAction(op="add", sku=CHAIR, quantity=1).model_copy(update={"quantity": 0})
    with pytest.raises(ValidationError):
        simulate_quote_edits([], [action], price_lines=price)
    price.assert_not_called()


@pytest.mark.parametrize("action", [
    {"op": "add", "sku": CHAIR, "quantity": 1, "unit_price": 1},
    {"op": "set_quantity", "sku": CHAIR},
    {"op": "remove", "sku": CHAIR, "quantity": 1},
    {"op": "swap", "sku": CHAIR},
    {"op": "swap", "sku": CHAIR, "replacement_sku": CHAIR},
    {"op": "add", "sku": "  "},
])
def test_actions_cannot_supply_economics_or_ambiguous_edits(action):
    with pytest.raises(ValidationError):
        QuoteEditAction.model_validate(action)


def test_unknown_sku_and_bad_source_reject_without_mutation():
    current = _current(CHAIR)
    original = [line.model_dump() for line in current]
    with pytest.raises(ValueError, match="Unknown SKU"):
        simulate_quote_edits(current, [{"op": "add", "sku": "INVENTED-SKU"}], price_lines=_price)
    with pytest.raises(ValueError, match="not in the current quote"):
        simulate_quote_edits(current, [{"op": "remove", "sku": CBCT}], price_lines=_price)
    with pytest.raises(ValueError, match="already present"):
        simulate_quote_edits(_current(CHAIR, CBCT), [{"op": "swap", "sku": CHAIR, "replacement_sku": CBCT}], price_lines=_price)
    assert [line.model_dump() for line in current] == original


def test_care_cannot_be_edited_or_added_as_independent_equipment():
    with pytest.raises(ValueError, match="covered equipment"):
        simulate_quote_edits(_current(CHAIR), [{"op": "increment", "sku": "SUPPORT-CARE-12"}], price_lines=_price)
    with pytest.raises(ValueError, match="covered equipment"):
        simulate_quote_edits([], [{"op": "add", "sku": "SUPPORT-CARE-12"}], price_lines=_price)
    orphan = _care(_current(CHAIR), CHAIR)
    with pytest.raises(ValueError, match="no matching equipment"):
        quote_targets_from_lines([orphan])


def test_pricer_receives_private_copies_and_cannot_mutate_the_current_quote():
    current = _current(CHAIR)
    original = [line.model_dump() for line in current]

    def broken_pricer(targets):
        targets[0].existing_line.unit_price = 0
        raise ValueError("Authoritative pricing unavailable")

    with pytest.raises(ValueError, match="pricing unavailable"):
        simulate_quote_edits(current, [], price_lines=broken_pricer)
    assert [line.model_dump() for line in current] == original


def test_pricer_cannot_change_requested_configuration_or_detach_care_quantity():
    current = _current(CHAIR)
    with pytest.raises(ValueError, match="different product configuration"):
        simulate_quote_edits(current, [], price_lines=lambda _: _current(CBCT))

    def wrong_care(targets):
        lines = _price(targets)
        child = next(line for line in lines if line.is_addon)
        child.quantity += 1
        child.total_price = child.unit_price * child.quantity
        return lines

    with pytest.raises(ValueError, match="care quantity"):
        simulate_quote_edits(current, [], price_lines=wrong_care)
