from types import SimpleNamespace
import asyncio

import pytest

from server.models import EvidenceStatus, GenieEvidenceEnvelope, GenieSqlAttachment
from server.openai_agent import (
    AgentQuoteLine,
    AgentQuoteRecommendation,
    OpenAIAgentClient,
    QuoteAgentRunContext,
    QuotePlannerOutput,
    QuoteScenarioProposal,
)


@pytest.mark.parametrize("recommended", [0, 1, 2])
def test_identical_priced_options_collapse_without_losing_recommended_configuration(recommended):
    settings = SimpleNamespace(agent_model="databricks-gpt-5-6-terra")
    client = OpenAIAgentClient(settings)
    context = QuoteAgentRunContext(settings, object(), "draft-test", "seller")
    context.grounded_skus.add("IMAG-CBCT-210")
    context.completed_tools.append("genie_intelligence")
    context.evidence.append(GenieEvidenceEnvelope(
        status=EvidenceStatus.SUCCESS,
        sql_attachments=[GenieSqlAttachment(columns=["sku"], rows=[["IMAG-CBCT-210"]])],
    ))
    output = QuotePlannerOutput(
        summary="Governed imaging quote",
        recommended_scenario_index=recommended,
        scenarios=[QuoteScenarioProposal(
            title=f"Option {index + 1}",
            summary="A governed imaging configuration.",
            recommendation=AgentQuoteRecommendation(
                summary="Imaging configuration",
                items=[AgentQuoteLine(
                    sku="IMAG-CBCT-210", quantity=quantity, rationale="Requested imaging capacity."
                )],
            ),
        ) for index, quantity in enumerate([1, 1, 2])],
    )

    plan = client._translate_plan_output(
        output, goal="Build a CBCT quote.", account_id="acct-riverfront",
        draft_order_id="draft-test", draft_version=0, current_order_lines=[], run_context=context,
    )

    assert plan.status.value == "ready"
    assert len(plan.scenarios) == 2
    selected = [option for option in plan.scenarios if option.is_recommended]
    assert len(selected) == 1
    equipment = next(line for line in selected[0].recommendation.items if line.sku == "IMAG-CBCT-210")
    assert equipment.quantity == (2 if recommended == 2 else 1)
    assert equipment.unit_price == 17_575.0
    assert plan.selected_scenario_id == selected[0].scenario_id
    assert plan.action_proposal.scenario_id == selected[0].scenario_id


def test_unavailable_governed_research_never_becomes_a_request_for_user_supplied_skus(monkeypatch):
    settings = SimpleNamespace(
        agent_model="databricks-gpt-5-6-terra", agent_timeout_seconds=30,
        plans_enabled=True, genie_enabled=True,
    )
    client = OpenAIAgentClient(settings)
    client._workspace = object()
    client._plan_agent = object()
    model_calls = []

    async def unavailable(*_args, **_kwargs):
        return GenieEvidenceEnvelope(status=EvidenceStatus.UNAVAILABLE)

    async def model(*_args, **_kwargs):
        model_calls.append(True)
        raise AssertionError("An unavailable dependency must stop planning before the model.")

    monkeypatch.setattr(client, "_retrieve_intelligence", unavailable)
    monkeypatch.setattr("server.openai_agent.Runner.run", model)
    with pytest.raises(RuntimeError, match="research service is temporarily unavailable"):
        asyncio.run(client.plan_quote(
            goal="Build one chair quote.", account_id="acct-riverfront",
            draft_order_id="draft-test", draft_version=0, current_order_lines=[],
        ))
    assert not model_calls
