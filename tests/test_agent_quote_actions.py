from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from agents import AgentOutputSchema
from agents.tool_context import ToolContext
from agents.run_internal.session_persistence import prepare_input_with_session
from databricks.sdk.errors import InternalError

from server import openai_agent
from server.models import DraftLineItem, EvidenceStatus, GenieEvidenceEnvelope
from server.openai_agent import (
    AgentFinalOutput, AgentQuoteRecommendation, OpenAIAgentClient, QuotePlannerOutput,
    QuoteScenarioProposal, build_agent_input, search_catalog_tool,
    preview_quote_tool,
)
from server.quote_edits import QuoteEditAction, materialize_governed_targets, QuoteLineTarget


def _client():
    client = OpenAIAgentClient(SimpleNamespace(agent_model="test-model", plans_enabled=True))
    client._workspace = object()
    return client


def _current():
    return materialize_governed_targets(
        [QuoteLineTarget(sku="EQUIP-CHAIR-500", quantity=2),
         QuoteLineTarget(sku="IMAG-CBCT-210", quantity=1)],
        account_id="acct-riverfront",
    )


def _plan(client, lines, actions, *, grounded=()):
    context = client._run_context("draft-1", "seller", account_id="acct-riverfront", current_order_lines=lines)
    context.grounded_skus.update(grounded)
    context.completed_tools.extend(["genie_intelligence", "search_catalog"])
    context.evidence.append(GenieEvidenceEnvelope(status=EvidenceStatus.SUCCESS, answer="Governed guidance.", conversation_id="conv-7"))
    return client._translate_plan_output(
        QuotePlannerOutput(scenarios=[QuoteScenarioProposal(title="Three rooms", summary="Per-room chair increase, shared imaging retained.",
                                                          actions=actions)], recommended_scenario_index=0,
                           assumptions=["Three operatories; one shared CBCT."]),
        goal="Actually make that three operatories", account_id="acct-riverfront",
        draft_order_id="draft-1", draft_version=4, current_order_lines=lines, run_context=context,
    )


def test_typed_actions_have_strict_sdk_schema_and_exclude_ambiguous_payloads():
    schema = AgentOutputSchema(QuotePlannerOutput)
    assert schema.is_strict_json_schema()
    assert "QuoteEditAction" in schema.json_schema()["$defs"]
    scenario_schema = schema.json_schema()["$defs"]["QuoteScenarioProposal"]
    assert set(scenario_schema["properties"]) == {"title", "summary", "actions"}
    assert set(scenario_schema["required"]) == {"title", "summary", "actions"}
    assert scenario_schema["additionalProperties"] is False
    with pytest.raises(ValueError, match="either typed"):
        QuoteScenarioProposal(title="Empty", summary="No edits")
    with pytest.raises(ValueError, match="either typed"):
        QuoteScenarioProposal(title="Ambiguous", summary="Two edit representations",
                              actions=[QuoteEditAction(op="remove", sku="A")],
                              recommendation=AgentQuoteRecommendation(summary="Legacy"))
    with pytest.raises(ValueError):
        QuoteEditAction(op="set_quantity", sku="A", quantity=True)
    with pytest.raises(ValueError):
        QuoteEditAction(op="add", sku="A", unit_price=1)


def test_strict_sdk_schema_accepts_live_increment_without_legacy_payload():
    payload = {
        "summary": "Add one chair package while care scales automatically.",
        "scenarios": [{
            "title": "Three chair packages", "summary": "One additional chair and paired care.",
            "actions": [{"op": "increment", "sku": "EQUIP-CHAIR-500", "quantity": 1,
                         "replacement_sku": None, "rationale": "Add another chair package."}],
        }],
        "recommended_scenario_index": 0, "needs_input": False,
        "clarifying_question": "", "assumptions": ["Existing net unit prices retained."],
    }
    parsed = AgentOutputSchema(QuotePlannerOutput).validate_json(json.dumps(payload))
    assert parsed.scenarios[0].actions[0].op == "increment"
    assert parsed.scenarios[0].recommendation is None
    # Internal legacy callers remain compatible, while mixed representations stay invalid.
    legacy = QuoteScenarioProposal(title="Legacy internal", summary="Internal translation compatibility",
                                   recommendation=AgentQuoteRecommendation(summary="Existing recommendation"))
    assert legacy.recommendation is not None
    payload["scenarios"][0]["recommendation"] = {"summary": "Accidental duplicate representation"}
    with pytest.raises(ValueError, match="either typed"):
        QuotePlannerOutput.model_validate(payload)


def test_action_plan_changes_only_per_room_quantity_and_preserves_shared_prices_care_and_metadata():
    lines = _current()
    # Existing actual net prices remain authoritative through the edit simulator.
    chair = next(line for line in lines if line.sku == "EQUIP-CHAIR-500")
    chair.unit_price = 25_000
    chair.total_price = 50_000
    original = [line.model_dump() for line in lines]
    plan = _plan(_client(), lines, [QuoteEditAction(op="set_quantity", sku=chair.sku, quantity=3, rationale="One chair per operatory.")])
    scenario = plan.scenarios[0]
    recommendation = scenario.recommendation
    assert recommendation.apply_mode == "replace"
    equipment = {line.sku: line for line in recommendation.items if not line.is_addon}
    assert equipment[chair.sku].quantity == 3
    assert equipment[chair.sku].unit_price == 25_000
    assert equipment["IMAG-CBCT-210"].quantity == 1
    for product in equipment.values():
        care = next(line for line in recommendation.items if line.covers_sku == product.sku)
        assert care.quantity == product.quantity
    assert scenario.estimated_total == round(sum(line.total_price for line in recommendation.items), 2)
    assert scenario.total_delta == round(scenario.estimated_total - sum(line.total_price for line in lines), 2)
    assert recommendation.metadata["quote_subtotal"] == scenario.estimated_total
    assert recommendation.metadata["scope_assumptions"] == ["Three operatories; one shared CBCT."]
    assert recommendation.metadata["genie_conversation_id"] == "conv-7"
    assert recommendation.evidence[0].conversation_id == "conv-7"
    assert plan.action_proposal.payload["apply_mode"] == "replace"
    assert [line.model_dump() for line in lines] == original


def test_action_plan_can_remove_last_product_and_its_care():
    lines = _current()
    actions = [QuoteEditAction(op="remove", sku=line.sku) for line in lines if not line.is_addon]
    scenario = _plan(_client(), lines, actions).scenarios[0]
    assert scenario.recommendation.apply_mode == "replace"
    assert scenario.recommendation.items == []
    assert scenario.estimated_total == 0


def test_action_plan_rejects_ungrounded_sku_and_no_op():
    lines = _current()
    with pytest.raises(RuntimeError, match="not returned by governed"):
        _plan(_client(), lines, [QuoteEditAction(op="add", sku="INVENTED", quantity=1)])
    with pytest.raises(RuntimeError, match="does not change"):
        _plan(_client(), lines, [QuoteEditAction(op="set_quantity", sku="EQUIP-CHAIR-500", quantity=2)])


def test_search_tool_binds_server_account_and_lines_and_grounds_only_returned_skus(monkeypatch):
    captured = {}
    lines = _current()
    context = _client()._run_context("draft-1", "seller", account_id="acct-riverfront", current_order_lines=lines)

    def search(query, **kwargs):
        captured.update(query=query, **kwargs)
        return {"results": [{"sku": "IMAG-SENSOR-120", "unit_price": 3_000}], "metadata": {"mode": "bounded_catalog"}}

    monkeypatch.setattr(openai_agent.catalog_search_service, "search_catalog", search)
    payload = asyncio.run(search_catalog_tool.on_invoke_tool(
        ToolContext(context=context, tool_name="search_catalog", tool_call_id="search-1", tool_arguments="{}"),
        json.dumps({"query": "sensor under $4000", "category": "imaging", "min_price": None, "max_price": 4000}),
    ))
    assert json.loads(payload)["results"][0]["sku"] == "IMAG-SENSOR-120"
    assert captured["account_id"] == "acct-riverfront"
    assert captured["current_order_lines"] == lines
    assert captured["limit"] == 16
    assert context.grounded_skus == {"IMAG-SENSOR-120"}
    assert context.completed_tools == ["search_catalog"]
    assert "account_id" not in search_catalog_tool.params_json_schema["properties"]
    assert "current_order_lines" not in search_catalog_tool.params_json_schema["properties"]


async def _catalog_search(context, **criteria):
    arguments = {"query": "chair", "category": None, "min_price": None, "max_price": None, **criteria}
    return await search_catalog_tool.on_invoke_tool(
        ToolContext(context=context, tool_name="search_catalog", tool_call_id="search-criteria", tool_arguments="{}"),
        json.dumps(arguments),
    )


@pytest.mark.parametrize("criteria", [
    {"query": "chair " * 50},
    {"query": "alpha bravo charlie delta echo foxtrot golf hotel india"},
    {"query": "operatory cabinetry compressor vacuum handpiece intraoral sensor camera sterilization training"},
    {"category": "operatory"},
    {"query": "category:operatory chair"},
    {"query": "category:imaging chair", "category": "equipment"},
    {"min_price": -1},
    {"min_price": 20000, "max_price": 10000},
])
def test_invalid_catalog_arguments_return_retryable_feedback_without_service_call(monkeypatch, criteria):
    context = _client()._run_context("draft-1", "seller", account_id="acct-riverfront")
    called = []
    monkeypatch.setattr(openai_agent.catalog_search_service, "search_catalog", lambda *_args, **_kwargs: called.append(True))
    result = json.loads(asyncio.run(_catalog_search(context, **criteria)))
    assert result["ok"] is False
    assert result["error"]["code"] == "invalid_catalog_criteria"
    assert result["error"]["retryable"] is True
    assert "eight focused terms" in result["error"]["guidance"]
    assert "equipment, imaging" in result["error"]["guidance"]
    assert "ONE product family per call" in result["error"]["guidance"]
    assert "unavailable" not in json.dumps(result)
    assert called == []
    assert context.grounded_skus == set()


def test_catalog_criteria_retry_preserves_requested_query_and_price_bounds(monkeypatch):
    context = _client()._run_context("draft-1", "seller", account_id="acct-riverfront")
    calls = []

    def search(query, **kwargs):
        calls.append({"query": query, **kwargs})
        return {"results": [], "metadata": {"returned_count": 0}}

    monkeypatch.setattr(openai_agent.catalog_search_service, "search_catalog", search)
    invalid = json.loads(asyncio.run(_catalog_search(context, category="operatory", max_price=20000)))
    assert invalid["error"]["code"] == "invalid_catalog_criteria"
    valid = json.loads(asyncio.run(_catalog_search(context, query="chair under $20000", category="equipment", min_price=10000, max_price=20000)))
    assert valid["results"] == []
    assert "error" not in valid
    assert len(calls) == 1
    assert calls[0]["query"] == "chair under $20000"
    assert calls[0]["category"] == "equipment"
    assert calls[0]["min_price"] == 10000
    assert calls[0]["max_price"] == 20000


@pytest.mark.parametrize("error", [RuntimeError("Private database connection details"), ValueError("Private malformed pricing data")])
def test_real_catalog_service_errors_remain_generic(monkeypatch, error):
    context = _client()._run_context("draft-1", "seller", account_id="acct-riverfront")

    def search(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(openai_agent.catalog_search_service, "search_catalog", search)
    result = asyncio.run(_catalog_search(context, query="chair", category="equipment", max_price=20000))
    assert result == "The governed tool is temporarily unavailable. Do not infer or fabricate its data."
    assert "Private" not in result


def test_catalog_search_limit_is_reported_as_a_limit_instead_of_an_outage(monkeypatch):
    context = _client()._run_context("draft-1", "seller", account_id="acct-riverfront")
    context.catalog_search_count = 8
    result = json.loads(asyncio.run(_catalog_search(context)))
    assert result["error"]["code"] == "catalog_search_limit"
    assert result["error"]["retryable"] is False
    assert "not a catalog outage" in result["error"]["message"]
    assert context.catalog_search_count == 8


@pytest.mark.parametrize("query", [
    "Actually make that three operatories", "Make it 3 rooms", "Set the chair quantity to three",
    "Reduce the scanner quantity to one", "Double the sensors", "Keep it under $100k",
])
def test_followup_mutations_route_to_a_replace_plan(query):
    client = _client()
    assert client.should_create_plan(query)
    assert openai_agent._derive_apply_mode(query) == "replace"


@pytest.mark.parametrize("query", [
    "Review the current quote total, care coverage and approval status before sending.",
    "Does the current quote cover three operatories?", "What would it cost to double the sensors?",
])
def test_factual_quote_reviews_stay_read_only(query):
    assert _client().should_create_plan(query) is False


def test_factual_review_rejects_an_accidental_model_quote_result():
    with pytest.raises(RuntimeError, match="read-only question"):
        _client()._translate_output(
            AgentFinalOutput(kind="quote", recommendation=AgentQuoteRecommendation(summary="Unrequested edit")),
            query="Review the current quote before sending.", account_id="acct-riverfront",
            current_order_lines=_current(), tools_used=[], grounded_skus=set(),
        )


@pytest.mark.parametrize("query", [
    "Compose three distinct quote options for one new operatory under $40,000.",
    "Please equip one new operatory.",
    "Could you trim the quote to fit the budget?",
    "Show three distinct quote options for one new operatory.",
    "Show me two quote alternatives under $40k.",
    "Compare basic, balanced, and premium quote options for one operatory.",
    "Can you compare three quote tier versions?",
    "Show tier versions of this quote.",
    "Show three cheaper alternatives to this quote.",
    "Compare basic and premium versions of the quote.",
    "Keep one fully working operatory, preserve care. Bring the quote under $40,000.",
    "Keep one fully working operatory and bring quote under $40,000.",
    "Bring quote under $40,000 while retaining a fully working operatory.",
])
def test_live_quote_option_and_budget_imperatives_route_to_plans(query):
    assert openai_agent._requires_quote_output(query)
    assert _client().should_create_plan(query)


@pytest.mark.parametrize("query", [
    "Explain how to compare quote options.",
    "How do I compose three distinct quote options?",
    "What does trim mean for the current quote?",
    "Compare the current quote with our installed base.",
    "Compare the prices of these two scanners.",
    "Compare these existing quote options and explain their totals.",
    "Show the current quote total and care coverage.",
    "What equipment would equip one operatory?",
    "Does the quote keep one fully working operatory?",
])
def test_option_how_to_and_factual_comparisons_remain_read_only(query):
    assert openai_agent._requires_quote_output(query) is False
    assert _client().should_create_plan(query) is False


@pytest.mark.parametrize("query", [
    "Trim the quote to fit the budget.",
    "Bring the quote under $40k.",
    "Keep one fully working operatory and bring quote under $40,000.",
])
def test_budget_reductions_use_replace_semantics(query):
    assert openai_agent._derive_apply_mode(query) == "replace"


def test_exact_live_budget_goal_routes_to_plan_with_replacement_semantics():
    query = (
        "Keep the two Core operatory setups, installation, consumables, care, and one team training day. "
        "Defer the shared scanner and its care to later. "
        "Bring this below $75,000 without changing any unit prices."
    )
    assert openai_agent._requires_quote_output(query)
    assert _client().should_create_plan(query)
    assert openai_agent._derive_apply_mode(query) == "replace"


@pytest.mark.parametrize("query", [
    "Defer the shared scanner and its care to later.",
    "Omit the scanner from the quote.",
    "Drop the extra sensor.",
    "Delete the shared scanner line.",
    "Prepare a quote for two Core operatories.",
    "Configure the quote for two operatories.",
    "Expand the quote to three operatories.",
    "Edit the current quote to remove the scanner.",
    "Rebalance the package toward Core equipment.",
    "Optimize the quote for the $75,000 budget.",
    "Adjust the package to retain one training day.",
    "Please defer the scanner until next quarter.",
    "Could you adjust the operatory package?",
    "Review the current scope. Then omit the shared scanner.",
    "Bring this below $75,000 without changing unit prices.",
    "Bring it under $75,000.",
    "Please bring that within the approved budget.",
])
def test_natural_quote_edit_imperatives_route_to_plan(query):
    assert openai_agent._requires_quote_output(query)
    assert _client().should_create_plan(query)


@pytest.mark.parametrize("query", [
    "Explain how to defer the shared scanner and its care.",
    "What if we omit the scanner from the quote?",
    "What if we drop the extra sensor?",
    "How do I delete a shared scanner line?",
    "Explain how to prepare a quote for two operatories.",
    "Could you explain how to configure an operatory?",
    "What if we expand the quote to three operatories?",
    "How can I edit the current quote?",
    "Explain how to rebalance a quote.",
    "What would change if we optimize the budget?",
    "Does the current quote adjust care automatically?",
    "What if we bring this below $75,000?",
    "Explain how to bring it under budget.",
    "Compare the current quote with the prior configuration.",
])
def test_edit_how_to_and_hypothetical_queries_remain_read_only(query):
    assert openai_agent._requires_quote_output(query) is False
    assert _client().should_create_plan(query) is False


def test_specialist_treats_installed_base_as_active_use_instead_of_spare_capacity():
    instructions = openai_agent.QUOTE_OPTION_SPECIALIST_INSTRUCTIONS
    assert "Installed-base equipment is in active use, not spare capacity" in instructions
    assert "seller explicitly authorizes that reuse" in instructions


async def _preview(context, actions):
    return json.loads(await preview_quote_tool.on_invoke_tool(
        ToolContext(context=context, tool_name="preview_quote", tool_call_id="preview-1", tool_arguments="{}"),
        json.dumps({"actions": [action.model_dump() for action in actions]}),
    ))


def test_preview_tool_prices_whole_quote_scales_care_and_hides_private_economics():
    lines = _current()
    original = [line.model_dump() for line in lines]
    context = _client()._run_context(
        "draft-1", "manager", account_id="acct-riverfront", current_order_lines=lines,
        approval_threshold=1,
    )
    actions = [QuoteEditAction(op="increment", sku="EQUIP-CHAIR-500", quantity=1)]
    preview = asyncio.run(_preview(context, actions))
    assert preview["ok"] is True
    products = {line["sku"]: line for line in preview["target_lines"] if not line["is_addon"]}
    assert products["EQUIP-CHAIR-500"]["quantity"] == 3
    assert products["IMAG-CBCT-210"]["quantity"] == 1
    care = next(line for line in preview["target_lines"] if line["covers_sku"] == "EQUIP-CHAIR-500")
    assert care["quantity"] == 3
    assert preview["projected_total"] == round(sum(line["total_price"] for line in preview["target_lines"]), 2)
    assert preview["total_delta"] == round(preview["projected_total"] - preview["current_total"], 2)
    assert preview["requires_approval"] is True
    assert preview["write_performed"] is False
    assert context.successful_quote_previews == {openai_agent._quote_action_key(actions)}
    assert context.completed_tools == ["preview_quote"]
    for private_field in ("supplier_cost", "gross_margin_pct", "legacy_supplier_cost", "correct_supplier_cost"):
        assert private_field not in json.dumps(preview)
    assert set(preview_quote_tool.params_json_schema["properties"]) == {"actions"}
    assert [line.model_dump() for line in lines] == original


@pytest.mark.parametrize("op", ["increment", "set_quantity", "remove"])
def test_preview_returns_actionable_care_feedback_without_ignoring_the_action(op):
    lines = _current()
    care = next(line for line in lines if line.is_addon)
    context = _client()._run_context("draft-1", "seller", account_id="acct-riverfront", current_order_lines=lines)
    action = QuoteEditAction(op=op, sku=care.sku, quantity=None if op == "remove" else 3)
    preview = asyncio.run(_preview(context, [action]))
    assert preview["ok"] is False
    assert "automatically paired and scaled" in preview["error"]
    assert "covered equipment SKU only" in preview["error"]
    assert "explicitly requested care removal" in preview["error"]
    assert context.successful_quote_previews == set()
    assert "target_lines" not in preview


def test_preview_count_is_bounded_and_ungrounded_products_are_not_priced():
    context = _client()._run_context("draft-1", "seller", account_id="acct-riverfront", current_order_lines=_current())
    invalid = [QuoteEditAction(op="add", sku="INVENTED")]
    assert "not returned by governed pricing data" in asyncio.run(_preview(context, invalid))["error"]
    context.quote_preview_count = 10
    assert "limit reached" in asyncio.run(_preview(context, invalid))["error"]
    assert context.quote_preview_count == 10


def test_preview_catches_live_support_care_12_before_ungrounded_sku_validation():
    lines = _current()
    next(line for line in lines if line.covers_sku == "EQUIP-CHAIR-500").sku = "SUPPORT-CARE-12"
    context = _client()._run_context("draft-1", "seller", account_id="acct-riverfront", current_order_lines=lines)
    preview = asyncio.run(_preview(context, [
        QuoteEditAction(op="increment", sku="EQUIP-CHAIR-500", quantity=1),
        QuoteEditAction(op="set_quantity", sku="SUPPORT-CARE-12", quantity=3),
    ]))
    assert preview["ok"] is False
    assert "automatically paired and scaled" in preview["error"]
    assert "not returned by governed" not in preview["error"]


def _candidate(actions):
    return QuotePlannerOutput(
        scenarios=[QuoteScenarioProposal(title="Another chair", summary="One additional chair with paired care.", actions=actions)],
        recommended_scenario_index=0,
    )


def _prepare_plan_run(monkeypatch):
    client = _client()
    client._settings.agent_timeout_seconds = 10
    client._plan_agent = object()

    async def prefetch(context, _query, *, tool_name=None):
        context.completed_tools.append("genie_intelligence")
        context.evidence.append(GenieEvidenceEnvelope(status=EvidenceStatus.SUCCESS, answer="Governed guidance."))
        return tool_name

    monkeypatch.setattr(client, "_prefetch_primary_intelligence", prefetch)
    return client


@pytest.mark.parametrize("invalid_first", ["care_action", "unpreviewed"])
def test_plan_repairs_invalid_or_unpreviewed_final_once_using_preview_feedback(monkeypatch, invalid_first):
    client = _prepare_plan_run(monkeypatch)
    lines = _current()
    original = [line.model_dump() for line in lines]
    correct = [QuoteEditAction(op="increment", sku="EQUIP-CHAIR-500", quantity=1)]
    invalid = [*correct, QuoteEditAction(op="set_quantity", sku=next(line.sku for line in lines if line.is_addon), quantity=3)]
    calls = []

    async def run(_agent, **kwargs):
        calls.append(json.loads(kwargs["input"]))
        if len(calls) == 1:
            return SimpleNamespace(final_output=_candidate(invalid if invalid_first == "care_action" else correct))
        feedback = calls[-1]["validation_feedback"]
        assert ("automatically paired and scaled" if invalid_first == "care_action" else "not successfully previewed") in feedback
        assert calls[-1]["seller_request"].startswith("Add another")
        assert "previous_proposal" in calls[-1]
        preview = await _preview(kwargs["context"], correct)
        assert preview["ok"]
        return SimpleNamespace(final_output=_candidate(correct))

    monkeypatch.setattr(openai_agent.Runner, "run", run)
    plan = asyncio.run(client.plan_quote(
        goal="Add another EQUIP-CHAIR-500 chair package. Keep its care scaled.",
        account_id="acct-riverfront", draft_order_id="draft-1", draft_version=2, current_order_lines=lines,
    ))
    assert len(calls) == 2
    assert plan.status.value == "ready"
    assert "preview_quote" in plan.scenarios[0].recommendation.metadata["tools_used"]
    assert next(line for line in plan.scenarios[0].recommendation.items if line.sku == "EQUIP-CHAIR-500").quantity == 3
    assert [line.model_dump() for line in lines] == original


def test_plan_repair_stops_after_one_failed_attempt(monkeypatch):
    client = _prepare_plan_run(monkeypatch)
    lines = _current()
    invalid = [QuoteEditAction(op="remove", sku=next(line.sku for line in lines if line.is_addon))]
    calls = []

    async def run(_agent, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(final_output=_candidate(invalid))

    monkeypatch.setattr(openai_agent.Runner, "run", run)
    with pytest.raises(openai_agent.QuoteScenarioValidationError, match="automatically paired and scaled"):
        asyncio.run(client.plan_quote(goal="Remove care from the chair.", account_id="acct-riverfront",
                                      draft_order_id="draft-1", draft_version=2, current_order_lines=lines))
    assert len(calls) == 2


def test_explicit_care_removal_can_repair_to_clarification_without_silently_changing_quote(monkeypatch):
    client = _prepare_plan_run(monkeypatch)
    lines = _current()
    invalid = [QuoteEditAction(op="remove", sku=next(line.sku for line in lines if line.is_addon))]
    calls = []

    async def run(_agent, **kwargs):
        calls.append(json.loads(kwargs["input"]))
        return SimpleNamespace(final_output=(
            _candidate(invalid) if len(calls) == 1 else QuotePlannerOutput(
                needs_input=True, clarifying_question="Should I retain the chair and leave its care unchanged?",
            )
        ))

    monkeypatch.setattr(openai_agent.Runner, "run", run)
    plan = asyncio.run(client.plan_quote(goal="Remove care from the chair.", account_id="acct-riverfront",
                                        draft_order_id="draft-1", draft_version=2, current_order_lines=lines))
    assert len(calls) == 2
    assert plan.status.value == "needs_input"
    assert plan.scenarios == []
    assert plan.action_proposal is None
    assert "do not" in calls[-1]["repair_instructions"].lower()


@pytest.mark.parametrize("failures", [1, 2])
def test_planner_retries_known_sdk_session_read_once_with_same_history_and_session(monkeypatch, failures):
    reads, calls, sleeps = [], [], []
    history = [{"role": "user", "content": "Existing quote conversation."}]

    class NativeSession:
        async def get_items(self, limit=None):
            reads.append(limit)
            if len(reads) <= failures:
                raise InternalError("Failed to list session items: temporary service error")
            return history

    session = NativeSession()
    result = object()

    async def run(agent, **kwargs):
        calls.append((agent, kwargs))
        prepared, _ = await prepare_input_with_session(kwargs["input"], kwargs["session"], None)
        assert prepared[0] == history[0]
        return result

    async def sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(openai_agent.Runner, "run", run)
    monkeypatch.setattr(openai_agent.asyncio, "sleep", sleep)
    agent = object()
    invocation = openai_agent._run_planner_with_session_retry(agent, input="Build three options.", session=session)
    if failures == 1:
        assert asyncio.run(invocation) is result
    else:
        with pytest.raises(InternalError, match="Failed to list session items"):
            asyncio.run(invocation)
    assert len(reads) == len(calls) == 2
    assert len(sleeps) == 1 and 0 < sleeps[0] <= 0.5
    assert all(call_agent is agent and kwargs["session"] is session for call_agent, kwargs in calls)
    assert calls[0][1]["input"] == calls[1][1]["input"]
    assert history == [{"role": "user", "content": "Existing quote conversation."}]


@pytest.mark.parametrize("error,from_session", [
    (InternalError("Failed to list session items: tool raised the same text"), False),
    (InternalError("Failed to append session items"), True),
    (RuntimeError("Failed to list session items"), True),
])
def test_planner_does_not_retry_other_errors_or_same_text_outside_sdk_read(monkeypatch, error, from_session):
    calls, sleeps = [], []

    class NativeSession:
        async def get_items(self, limit=None):
            raise error

    async def run(_agent, **kwargs):
        calls.append(kwargs)
        if from_session:
            await prepare_input_with_session(kwargs["input"], kwargs["session"], None)
        raise error

    async def sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(openai_agent.Runner, "run", run)
    monkeypatch.setattr(openai_agent.asyncio, "sleep", sleep)
    with pytest.raises(type(error)):
        asyncio.run(openai_agent._run_planner_with_session_retry(object(), input="Plan a quote.", session=NativeSession()))
    assert len(calls) == 1
    assert sleeps == []


def test_original_and_semantic_repair_planner_runs_reuse_native_session(monkeypatch):
    client = _prepare_plan_run(monkeypatch)
    lines = _current()
    session = object()
    sessions_created, runner_sessions = [], []
    correct = [QuoteEditAction(op="increment", sku="EQUIP-CHAIR-500", quantity=1)]

    def session_kwargs(purpose):
        sessions_created.append(purpose)
        return {"session": session}

    async def run(_agent, **kwargs):
        runner_sessions.append(kwargs["session"])
        if len(runner_sessions) > 1:
            assert (await _preview(kwargs["context"], correct))["ok"]
        return SimpleNamespace(final_output=_candidate(correct))

    monkeypatch.setattr(openai_agent, "session_kwargs", session_kwargs)
    monkeypatch.setattr(openai_agent.Runner, "run", run)
    plan = asyncio.run(client.plan_quote(goal="Add another chair.", account_id="acct-riverfront",
                                        draft_order_id="draft-1", draft_version=2, current_order_lines=lines))
    assert plan.status.value == "ready"
    assert sessions_created == ["planner"]
    assert len(runner_sessions) == 2 and all(value is session for value in runner_sessions)


def test_followup_snapshot_retains_care_pairs_and_scope_without_private_economics():
    lines = _current()
    payload = build_agent_input(
        query="Actually make that three operatories", account_id="acct-riverfront", draft_order_id="draft-1",
        current_order_lines=lines, conversation_history=[],
        last_recommendation={"summary": "Two-room package", "items": [], "apply_mode": "replace", "metadata": {
            "scope_assumptions": ["Two operatories; shared CBCT"], "quote_subtotal": 70000,
            "supplier_cost": 900, "quote_edit_actions": [{"op": "set_quantity", "sku": "EQUIP-CHAIR-500", "quantity": 2}],
        }},
    )
    assert payload["current_quote"]["care_pairs"]
    assert next(line for line in payload["current_order_lines"] if line["is_addon"])["covers_sku"]
    assert payload["last_recommendation"]["scope"]["scope_assumptions"] == ["Two operatories; shared CBCT"]
    assert "supplier_cost" not in json.dumps(payload)


def test_agent_input_includes_only_server_quote_lifecycle_fields():
    state = {"status": "quote-created", "quote_id": "quote-generated-7", "revision_number": 2, "version": 5,
             "supplier_cost": 1234, "unrelated": "internal details"}
    payload = build_agent_input(
        query="Review this quote before sending.", account_id="acct-riverfront", draft_order_id="draft-1",
        current_order_lines=_current(), conversation_history=None, last_recommendation=None,
        view_role="seller", quote_state=state,
    )
    assert payload["quote_state"] == {"status": "quote-created", "quote_id": "quote-generated-7", "revision_number": 2, "version": 5}
    assert payload["required_output_kind"] == "conversation"
    assert payload["audience_role"] == "seller"
    assert "supplier_cost" not in json.dumps(payload)
    payload["quote_state"]["status"] = "draft"
    assert state["status"] == "quote-created"
    without_lifecycle = build_agent_input(
        query="Review this quote.", account_id="acct-riverfront", draft_order_id="draft-1",
        current_order_lines=[], conversation_history=None, last_recommendation=None,
    )
    assert without_lifecycle["quote_state"] == {}


def test_generated_review_instructions_recognize_existing_pdf_and_read_only_lifecycle():
    instructions = openai_agent.AGENT_INSTRUCTIONS
    assert 'quote_state.status is "quote-created"' in instructions
    assert "its PDF already exists" in instructions
    assert "do not suggest generating the PDF again" in instructions
    assert "Changes require creating a" in instructions
    assert "working copy first" in instructions
    assert "A review is read-only and never changes the quote" in instructions


@pytest.mark.parametrize("mode", ["query", "stream", "plan"])
def test_sdk_transports_forward_authoritative_quote_state(monkeypatch, mode):
    client = _prepare_plan_run(monkeypatch)
    client._agent = object()
    quote_state = {"status": "quote-created", "quote_id": "quote-generated-7", "revision_number": 2, "version": 5}
    captured = []
    answer = AgentFinalOutput(kind="conversation", answer="This generated quote already has a PDF. Review is complete.")

    async def run(_agent, **kwargs):
        captured.append(json.loads(kwargs["input"]))
        return SimpleNamespace(final_output=(
            QuotePlannerOutput(needs_input=True, clarifying_question="Should I create a working copy for changes?")
            if mode == "plan" else answer
        ))

    class Streamed:
        final_output = answer

        async def stream_events(self):
            if False:
                yield None

    def run_streamed(_agent, **kwargs):
        captured.append(json.loads(kwargs["input"]))
        return Streamed()

    monkeypatch.setattr(openai_agent.Runner, "run", run)
    monkeypatch.setattr(openai_agent.Runner, "run_streamed", run_streamed)

    async def invoke():
        if mode == "plan":
            await client.plan_quote(goal="Change this quote.", account_id="acct-riverfront", draft_order_id="draft-1",
                                    draft_version=5, current_order_lines=_current(), quote_state=quote_state)
        elif mode == "query":
            with pytest.raises(openai_agent.ConversationalAgentOutput):
                await client.query(query="Review this quote before sending.", account_id="acct-riverfront",
                                   draft_order_id="draft-1", current_order_lines=_current(), quote_state=quote_state)
        else:
            events = [event async for event in client.stream(
                query="Review this quote before sending.", account_id="acct-riverfront", draft_order_id="draft-1",
                current_order_lines=_current(), quote_state=quote_state,
            )]
            assert events[-1]["kind"] == "conversation"

    asyncio.run(invoke())
    assert len(captured) == 1
    assert captured[0]["quote_state"] == quote_state
