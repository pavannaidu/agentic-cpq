from __future__ import annotations

import copy
import secrets
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "app"))

from server import lakebase
from server.agent_plans import ActionProposal, PlanStatus, QuotePlan, QuoteScenario, issue_confirmation_token
from server.models import DraftLineItem
from server.state import DraftConflict, DraftOrderStore


ACTOR = "seller@example.com"


def _lines(quantity: int = 1) -> list[DraftLineItem]:
    return [
        DraftLineItem(sku="EQUIP", title="Equipment", category="equipment", quantity=quantity,
                      unit_price=87.5, list_price=100, supplier_cost=40, warranty_eligible=True),
        DraftLineItem(sku="CARE", title="Equipment Care", category="care", quantity=quantity,
                      unit_price=8.75, is_addon=True, covers_sku="EQUIP"),
    ]


def _ready():
    store = DraftOrderStore()
    order = store.create("acct-1", _lines(), owner_email=ACTOR)
    recommendation = store.set_latest_recommendation(order.draft_order_id, {"apply_mode": "replace"})
    scenario = QuoteScenario(scenario_id="edit", title="Edit quote",
                             recommendation_id=recommendation["recommendation_id"],
                             recommendation_revision=recommendation["revision"])
    plan = store.create_plan(QuotePlan(account_id=order.account_id, draft_order_id=order.draft_order_id,
                                      draft_version=order.version, goal="Update equipment"), ACTOR)
    confirmation = issue_confirmation_token(
        secret=secrets.token_bytes(32), actor_email=ACTOR, account_id=order.account_id,
        draft_order_id=order.draft_order_id, draft_version=order.version,
        plan_id=plan.plan_id, plan_revision=2, idempotency_key="apply-edit",
    )
    plan = store.update_plan(
        plan.plan_id, expected_revision=1, status=PlanStatus.READY, scenarios=[scenario],
        selected_scenario_id=scenario.scenario_id,
        action_proposal=ActionProposal(
            summary="Change equipment quantity", scenario_id=scenario.scenario_id,
            recommendation_id=scenario.recommendation_id,
            recommendation_revision=scenario.recommendation_revision,
            plan_revision=2, draft_version=order.version,
            idempotency_key="apply-edit", confirmation=confirmation,
        ),
    )
    arguments = dict(
        expected_plan_revision=plan.revision, expected_draft_version=order.version,
        scenario_id=scenario.scenario_id, recommendation_id=scenario.recommendation_id,
        recommendation_revision=scenario.recommendation_revision, mode="replace",
        line_items=_lines(3), actor_email=ACTOR, idempotency_key="apply-edit",
        confirmation_token_id=confirmation.token_id, confirmation_token=confirmation.token,
        next_plan_changes={"status": PlanStatus.READY_FOR_PDF, "action_proposal": None},
        # The actual snapshot must override anything supplied by the caller.
        action_payload={"before_order": {"line_items": []}},
    )
    return store, order, plan, arguments


class _SQLDatabase:
    """Small transactional Postgres contract fake, running the actual SQL store methods."""

    def __init__(self, memory: DraftOrderStore, order_id: str):
        self.header = memory.get(order_id).model_dump(mode="python")
        self.lines = self.header.pop("line_items")
        self.plans = {key: self._plan_row(plan) for key, plan in memory._agent_plans.items()}
        self.actions = [action.model_dump(mode="python")
                        for records in memory._agent_actions.values() for action in records]
        self.recommendations = copy.deepcopy(memory._recommendations)
        self.applications = copy.deepcopy(memory._applied_recommendations)
        self.statements: list[tuple[str, object]] = []
        self.fail_audit = False
        self.fail_cas = False
        self.rowcount = 0
        self.rows = []

    @staticmethod
    def _plan_row(plan):
        row = plan.model_dump(mode="python")
        row["payload"] = plan.model_dump(mode="json")
        return row

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    @contextmanager
    def transaction(self):
        snapshot = copy.deepcopy((self.header, self.lines, self.plans, self.actions, self.applications))
        try:
            yield self
        except BaseException:
            self.header, self.lines, self.plans, self.actions, self.applications = snapshot
            raise

    def cursor(self):
        return self

    def fetchone(self):
        return copy.deepcopy(self.rows.pop(0)) if self.rows else None

    def fetchall(self):
        rows, self.rows = self.rows, []
        return copy.deepcopy(rows)

    def execute(self, sql, params=()):
        sql = " ".join(sql.split())
        self.statements.append((sql, params))
        self.rows, self.rowcount = [], 1
        if sql.startswith("SELECT d.draft_order_id"):
            self.rows = [{"draft_order_id": self.header["draft_order_id"]}] if params[0] in self.plans else []
        elif sql.startswith("SELECT draft_order_id, account_id, status"):
            self.rows = [self.header] if params[0] == self.header["draft_order_id"] else []
        elif "FROM agent_plans WHERE plan_id =" in sql:
            self.rows = [self.plans[params[0]]] if params[0] in self.plans else []
        elif "FROM agent_plans WHERE draft_order_id =" in sql:
            self.rows = list(self.plans.values())
        elif "FROM agent_actions WHERE plan_id =" in sql:
            self.rows = [row for row in self.actions if row["plan_id"] == params[0] and row["idempotency_key"] == params[1]]
        elif "FROM agent_actions WHERE confirmation_token_id =" in sql:
            self.rows = [row for row in self.actions if row["confirmation_token_id"] == params[0]]
        elif "FROM agent_actions WHERE draft_order_id =" in sql:
            self.rows = [row for row in self.actions if row["draft_order_id"] == params[0]]
        elif "FROM recommendation_revisions" in sql:
            rec = self.recommendations.get(params[0])
            self.rows = [{**rec, "payload": rec}] if rec else []
        elif "FROM recommendation_applications" in sql:
            self.rows = [{"exists": True}] if params[0] in self.applications else []
        elif sql.startswith("SELECT") and "FROM draft_line_items" in sql:
            self.rows = self.lines
        elif sql.startswith("DELETE FROM draft_line_items"):
            self.lines = []
        elif sql.startswith("INSERT INTO draft_line_items"):
            self.lines.append(dict(zip(lakebase._LINE_COLUMNS, params[2:])))
        elif sql.startswith("UPDATE draft_orders SET subtotal"):
            if self.fail_cas or self.header["version"] != params[3] or self.header["status"] == "quote-created":
                self.rowcount = 0
            else:
                self.header.update(subtotal=params[0], grand_total=params[1], version=self.header["version"] + 1)
        elif sql.startswith("UPDATE agent_plans SET revision"):
            row = self.plans[params[4]]
            if row["revision"] != params[5]:
                self.rowcount = 0
            else:
                row.update(revision=params[0], status=params[1], payload=params[2].obj, updated_at=params[3])
        elif sql.startswith("INSERT INTO recommendation_applications"):
            self.applications[params[0]] = params[4].obj
        elif sql.startswith("INSERT INTO agent_actions"):
            if self.fail_audit:
                raise RuntimeError("Simulated audit write failure")
            keys = "action_id plan_id draft_order_id account_id action_type actor_email plan_revision draft_version idempotency_key confirmation_token_id payload created_at".split()
            row = dict(zip(keys, params))
            row["payload"] = row["payload"].obj
            self.actions.append(row)
        else:
            raise AssertionError(f"Unexpected SQL: {sql}")

    def get(self):
        return lakebase.LakebaseDraftOrderStore._to_order(self.header, self.lines)


@pytest.fixture(params=["memory", "lakebase"])
def applied(request, monkeypatch):
    memory, before, plan, arguments = _ready()
    database = None
    store = memory
    if request.param == "lakebase":
        database = _SQLDatabase(memory, before.draft_order_id)
        monkeypatch.setattr(lakebase, "_connect", lambda: database)
        store = lakebase.LakebaseDraftOrderStore()
    order, _, action = store.apply_confirmed_plan_scenario(plan.plan_id, **arguments)
    read = database.get if database else lambda: memory.get(before.draft_order_id)
    return store, before, order, action, read, database


def test_apply_captures_prior_quote_and_undo_restores_care_and_actual_prices(applied):
    store, before, applied_order, action, read, database = applied
    checkpoint = store.get_undo_checkpoint(before.draft_order_id, " SELLER@example.com ")
    assert checkpoint["before_order"] == before.model_dump(mode="json")
    assert checkpoint["source_action_id"] == action.action_id
    assert checkpoint["result_draft_version"] == applied_order.version
    checkpoint["before_order"]["line_items"].clear()
    assert store.get_undo_checkpoint(before.draft_order_id, ACTOR)["before_order"]["line_items"]

    result = store.undo_last_agent_edit(before.draft_order_id, expected_version=applied_order.version,
                                      actor_email=ACTOR, idempotency_key="undo-once")
    assert result["order"].line_items == before.line_items
    assert result["order"].grand_total == before.grand_total
    assert result["order"].version == applied_order.version + 1
    assert result["source_action_id"] == action.action_id
    assert result["already_undone"] is False
    assert read() == result["order"]
    assert store.get_undo_checkpoint(before.draft_order_id, ACTOR) is None
    if database:
        assert all(row["status"] == "stale" for row in database.plans.values())
        assert any("FOR UPDATE OF d" in sql for sql, _ in database.statements)
        assert any("AND version = %s" in sql for sql, _ in database.statements)
    else:
        assert store.get_active_plan(before.draft_order_id) is None
        assert store.get_plan(action.plan_id).status == PlanStatus.STALE


def test_undo_is_idempotent_and_cannot_be_reused(applied):
    store, before, applied_order, action, read, database = applied
    args = dict(expected_version=applied_order.version, actor_email=ACTOR, idempotency_key="undo-once")
    first = store.undo_last_agent_edit(before.draft_order_id, **args)
    repeated = store.undo_last_agent_edit(before.draft_order_id, **args)
    assert repeated["already_undone"] is True
    assert repeated["order"] == first["order"]
    assert read().version == first["order"].version
    with pytest.raises(DraftConflict, match="does not match"):
        store.undo_last_agent_edit(before.draft_order_id, **{**args, "actor_email": "other@example.com"})
    with pytest.raises(DraftConflict):
        store.undo_last_agent_edit(before.draft_order_id, **{**args, "idempotency_key": "second-key"})
    with pytest.raises(DraftConflict, match="No current"):
        store.undo_last_agent_edit(before.draft_order_id, **{**args, "expected_version": first["order"].version,
                                                           "idempotency_key": "second-key"})


@pytest.mark.parametrize("condition", ["foreign_actor", "manual_edit", "generated", "stale"])
def test_undo_rejects_invalid_checkpoint_without_losing_a_quote_edit(applied, condition):
    store, before, applied_order, action, read, database = applied
    actor = "other@example.com" if condition == "foreign_actor" else ACTOR
    if condition == "manual_edit":
        if database:
            database.header["version"] += 1
            database.lines = [line.model_dump(mode="python") for line in _lines(5)]
        else:
            store.update_lines(before.draft_order_id, _lines(5), expected_version=applied_order.version)
    if condition == "generated":
        if database:
            database.header.update(status="quote-created", quote_id="quote-1")
        else:
            store.attach_quote(before.draft_order_id, "quote-1")
    saved = read()
    if condition != "stale":
        assert store.get_undo_checkpoint(before.draft_order_id, actor) is None
    with pytest.raises(DraftConflict):
        store.undo_last_agent_edit(before.draft_order_id, expected_version=applied_order.version - (condition == "stale"),
                                  actor_email=actor, idempotency_key="invalid-undo")
    assert read() == saved
    if condition == "manual_edit":
        # Passing the new version must never make a stale checkpoint usable again.
        with pytest.raises(DraftConflict, match="No current"):
            store.undo_last_agent_edit(before.draft_order_id, expected_version=saved.version,
                                      actor_email=ACTOR, idempotency_key="stale-checkpoint")
        assert read() == saved


def test_canonical_undo_lines_cannot_change_saved_identities_or_quantities(applied):
    store, before, applied_order, _, read, _ = applied
    with pytest.raises(DraftConflict, match="checkpoint"):
        store.undo_last_agent_edit(before.draft_order_id, expected_version=applied_order.version,
                                  actor_email=ACTOR, idempotency_key="bad-lines", line_items=_lines(2))
    assert read() == applied_order
    with pytest.raises(DraftConflict, match="checkpoint"):
        store.undo_last_agent_edit(before.draft_order_id, expected_version=applied_order.version,
                                  actor_email=ACTOR, idempotency_key="bad-care", line_items=_lines()[:1])
    repriced = _lines()
    repriced[0].unit_price = 90
    repriced[0].total_price = 90
    result = store.undo_last_agent_edit(before.draft_order_id, expected_version=applied_order.version,
                                      actor_email=ACTOR, idempotency_key="repriced", line_items=repriced)
    assert result["order"].line_items == repriced


@pytest.mark.parametrize("failure", ["audit", "cas"])
def test_sql_undo_rolls_back_lines_draft_plan_and_checkpoint_on_failure(monkeypatch, failure):
    memory, before, plan, arguments = _ready()
    database = _SQLDatabase(memory, before.draft_order_id)
    monkeypatch.setattr(lakebase, "_connect", lambda: database)
    store = lakebase.LakebaseDraftOrderStore()
    applied_order, _, action = store.apply_confirmed_plan_scenario(plan.plan_id, **arguments)
    saved = copy.deepcopy((database.header, database.lines, database.plans, database.actions))
    database.fail_audit = failure == "audit"
    database.fail_cas = failure == "cas"
    with pytest.raises(RuntimeError):
        store.undo_last_agent_edit(before.draft_order_id, expected_version=applied_order.version,
                                  actor_email=ACTOR, idempotency_key="failed-attempt")
    assert (database.header, database.lines, database.plans, database.actions) == saved
    assert store.get_undo_checkpoint(before.draft_order_id, ACTOR)["source_action_id"] == action.action_id
    database.fail_audit = database.fail_cas = False
    assert store.undo_last_agent_edit(before.draft_order_id, expected_version=applied_order.version,
                                     actor_email=ACTOR, idempotency_key="failed-attempt")["order"].line_items == before.line_items


def test_sql_undo_checkpoint_survives_a_new_store_instance(monkeypatch):
    memory, before, plan, arguments = _ready()
    database = _SQLDatabase(memory, before.draft_order_id)
    monkeypatch.setattr(lakebase, "_connect", lambda: database)
    applied_order, _, _ = lakebase.LakebaseDraftOrderStore().apply_confirmed_plan_scenario(plan.plan_id, **arguments)
    reloaded = lakebase.LakebaseDraftOrderStore()
    assert reloaded.get_undo_checkpoint(before.draft_order_id, ACTOR)["before_order"] == before.model_dump(mode="json")
    result = reloaded.undo_last_agent_edit(before.draft_order_id, expected_version=applied_order.version,
                                         actor_email=ACTOR, idempotency_key="undo-after-reload")
    assert result["order"].line_items == before.line_items
    assert lakebase.LakebaseDraftOrderStore().undo_last_agent_edit(
        before.draft_order_id, expected_version=applied_order.version,
        actor_email=ACTOR, idempotency_key="undo-after-reload",
    )["already_undone"] is True


def test_memory_undo_validation_failure_leaves_plan_and_checkpoint_intact(monkeypatch):
    from server import state

    store, before, plan, arguments = _ready()
    applied_order, current_plan, action = store.apply_confirmed_plan_scenario(plan.plan_id, **arguments)
    original = state.apply_plan_changes
    monkeypatch.setattr(state, "apply_plan_changes", lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError("Plan invalidation failed")))
    with pytest.raises(ValueError, match="invalidation"):
        store.undo_last_agent_edit(before.draft_order_id, expected_version=applied_order.version,
                                  actor_email=ACTOR, idempotency_key="failed-undo")
    assert store.get(before.draft_order_id) == applied_order
    assert store.get_plan(plan.plan_id) == current_plan
    assert store.get_undo_checkpoint(before.draft_order_id, ACTOR)["source_action_id"] == action.action_id
    monkeypatch.setattr(state, "apply_plan_changes", original)
    assert store.undo_last_agent_edit(before.draft_order_id, expected_version=applied_order.version,
                                     actor_email=ACTOR, idempotency_key="failed-undo")["order"].line_items == before.line_items
