"""Cover the crash gap between CPQ's result commit and runtime event emission."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager, nullcontext
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest
from agents import RunConfig, SQLiteSession
from agents.run_internal.session_persistence import (
    prepare_input_with_session,
    save_result_to_session,
)
from fastapi.testclient import TestClient

from server import agent_runtime, main
from server.agent_execution import ExecutionScope, execution_scope, session_run_config
from server.agent_plans import PlanStatus, QuotePlan
from server.auth import ActorContext
from server.databricks_api import ConversationalAgentOutput
from server.models import CartRecommendation, SellerQueryRequest
from server.state import DraftOrderStore


@pytest.fixture
def cpq_worker(monkeypatch):
    settings = SimpleNamespace(
        plans_enabled=False,
        is_databricks_app=False,
        manager_email_allowlist=frozenset(),
        databricks_app_name="cpq-recovery-test",
        environment="test",
        default_account_id="acct-riverfront",
        use_mock_fallback=False,
    )
    actor = ActorContext(
        email="seller@example.invalid",
        username="seller",
        authenticated=True,
        allowed_views=("seller",),
        execution_identity="local-databricks-profile",
    )
    store = DraftOrderStore()
    draft = store.create("acct-riverfront", owner_email=actor.email)
    scope = ExecutionScope(
        invocation_id=str(uuid4()),
        session_id=f"cpq-session-{uuid4()}",
        actor_id="trusted-seller",
        view_role="seller",
    )
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "settings", settings)
    monkeypatch.setattr(main, "trace_operation", lambda *_args, **_kwargs: nullcontext(None))
    return SimpleNamespace(settings=settings, actor=actor, store=store, draft=draft, scope=scope)


@pytest.mark.parametrize("kind", ["conversation", "conversation-exception", "recommendation"])
def test_recovery_reuses_committed_cpq_result_before_any_runtime_checkpoint(
    cpq_worker, monkeypatch, kind: str
) -> None:
    state = cpq_worker
    final_event = "conversation" if kind.startswith("conversation") else "recommendation"

    class AgentClient:
        def __init__(self):
            self.calls = []

        async def stream(self, **kwargs):
            self.calls.append(kwargs)
            yield {"kind": "stage", "key": "genie_intelligence", "status": "active"}
            if kind == "conversation-exception":
                raise ConversationalAgentOutput(
                    answer="Riverfront's selected quote is still empty.",
                    query=kwargs["query"],
                    endpoint_name="offline-test-model",
                    details={
                        "genie_conversation_source": "genie_agent_mode",
                        "genie_conversation_id": "trusted-genie-conversation",
                    },
                )
            if kind == "conversation":
                payload = {
                    "mode": "agent-conversation",
                    "answer": "Riverfront's selected quote is still empty.",
                    "genie_conversation_source": "genie_agent_mode",
                    "genie_conversation_id": "trusted-genie-conversation",
                }
            else:
                line = main.build_catalog_line(
                    "SOFT-PRACTICE-12", quantity=1, account_id=kwargs["account_id"]
                )
                assert line is not None
                line["rationale"] = "Adds the requested practice software."
                payload = CartRecommendation(
                    mode="openai_agents_sdk",
                    summary="Software quote option",
                    items=[line],
                    metadata={
                        "genie_conversation_source": "genie_agent_mode",
                        "genie_conversation_id": "trusted-genie-conversation",
                    },
                ).model_dump(mode="json")
            yield {"kind": final_event, "payload": payload}

    agent = AgentClient()
    monkeypatch.setattr(main, "agent_client", agent)
    request = SellerQueryRequest(
        query="Review this quote." if final_event == "conversation" else "Recommend practice software.",
        invocation_id=state.scope.invocation_id,
        account_id=state.draft.account_id,
        draft_order_id=state.draft.draft_order_id,
        expected_revision=state.draft.version,
    )

    async def crash_then_replay():
        # Consume the real CPQ worker only until its final event is handed to
        # the runtime. No runtime emitter or checkpoint has run at this point.
        with execution_scope(state.scope):
            worker = main._runtime_worker(request, state.actor)
            first = None
            async for event in worker:
                if event["event"] == final_event:
                    first = event
                    break
            assert first is not None
            await worker.aclose()

        stored = state.store.get_agent_result(state.draft.draft_order_id, state.scope.invocation_id)
        assert stored is not None
        assert stored["event"] == final_event
        assert len(state.store.get_conversation(state.draft.draft_order_id)) == 2

        # A replay must return that first result even after an unrelated edit
        # changes the current quote version; it must not rerun the model.
        state.store.update_lines(state.draft.draft_order_id, [], expected_version=0)
        with execution_scope(replace(state.scope, recovery=True)):
            replay = [event async for event in main._runtime_worker(request, state.actor)]
        assert replay == [first, {"event": "done", "payload": {}}]
        return first, stored

    first, stored = asyncio.run(crash_then_replay())

    assert len(agent.calls) == 1
    turns = state.store.get_conversation(state.draft.draft_order_id)
    assert [turn.role for turn in turns] == ["user", "assistant"]
    assert turns[0].content == request.query
    assert state.store.get_agent_result(state.draft.draft_order_id, state.scope.invocation_id) == stored
    _, genie_reference = state.store.get_agent_snapshot(state.draft.draft_order_id)
    assert genie_reference == "genie_agent_mode:trusted-genie-conversation"
    if final_event == "recommendation":
        latest = state.store.get_latest_recommendation(state.draft.draft_order_id)
        assert latest["recommendation_id"] == first["payload"]["recommendation_id"]
        assert latest["revision"] == first["payload"]["revision"] == 1
        assert latest["draft_version"] == 0
        assert first["payload"]["items"][0]["supplier_cost"] is None
        assert latest["items"][0]["supplier_cost"] is not None
    else:
        assert state.store.get_latest_recommendation(state.draft.draft_order_id) == {}
        assert turns[1].content == first["payload"]["answer"]


@pytest.mark.parametrize("transport", ["native", "query"])
@pytest.mark.parametrize("mismatch", ["draft", "account"])
def test_resume_plan_rejects_wrong_target_before_model_or_scheduling(
    cpq_worker, monkeypatch, tmp_path, transport: str, mismatch: str
) -> None:
    state = cpq_worker
    monkeypatch.delenv("DATABRICKS_APP_NAME", raising=False)
    monkeypatch.setenv("DATABRICKS_AGENTBRICKS_RUNTIME_STORE_LOCAL", "true")
    monkeypatch.setenv("AGENTBRICKS_PROJECT_ROOT", str(tmp_path))
    (tmp_path / "agent.toml").write_text(
        'schema_version = 1\n[agent]\nframework = "openai"\nserver = "agentbricks"\n'
    )
    monkeypatch.setattr(agent_runtime, "get_settings", lambda: state.settings)
    monkeypatch.setattr(agent_runtime, "configure_tracing", lambda: None)

    class ForbiddenAgent:
        def should_create_plan(self, *_args, **_kwargs):
            pytest.fail("The mismatched clarification must be rejected before agent routing")

        async def plan_quote(self, **_kwargs):
            pytest.fail("The mismatched clarification must not run a model")

        async def stream(self, **_kwargs):
            pytest.fail("The mismatched clarification must not run a model")
            yield  # pragma: no cover - keep the fake method an async generator

    monkeypatch.setattr(main, "agent_client", ForbiddenAgent())
    plan = state.store.create_plan(
        QuotePlan(
            account_id=state.draft.account_id,
            draft_order_id=state.draft.draft_order_id,
            draft_version=0,
            goal="Build an operatory quote.",
            status=PlanStatus.NEEDS_INPUT,
            metadata={"clarifying_question": "How many operatories?"},
        ),
        actor_email=state.actor.email,
    )
    other = state.store.create(state.draft.account_id, owner_email=state.actor.email)
    request = SellerQueryRequest(
        query="Two operatories.",
        account_id="acct-wrong" if mismatch == "account" else plan.account_id,
        draft_order_id=other.draft_order_id if mismatch == "draft" else plan.draft_order_id,
        expected_revision=0,
        resume_plan={"plan_id": plan.plan_id, "expected_plan_revision": plan.revision},
    )

    @asynccontextmanager
    async def lifespan(_app):
        yield

    runtime = agent_runtime.CPQAgentRuntime(
        lifespan=lifespan,
        worker=main._runtime_worker,
        prepare=main._prepare_runtime_request,
    )

    @runtime.app.post("/test/query")
    async def query(value: SellerQueryRequest):
        return await runtime.query(value, state.actor)

    run_id = str(uuid4())
    with TestClient(runtime.app) as client:
        if transport == "native":
            response = client.post(
                "/api/invocations",
                json={"id": run_id, "input": request.model_dump(mode="json")},
                headers={"x-forwarded-email": state.actor.email},
            )
        else:
            response = client.post(
                "/test/query", json={**request.model_dump(mode="json"), "invocation_id": run_id}
            )
        assert client.portal.call(runtime._runtime.get_invocation, run_id) is None

    assert response.status_code == 409, response.text
    assert response.json()["detail"] == "The clarification must use its plan's quote and account."
    assert state.store.get_plan(plan.plan_id).status == PlanStatus.NEEDS_INPUT
    assert state.store.get_conversation(state.draft.draft_order_id) == []
    assert state.store.get_conversation(other.draft_order_id) == []


def test_sdk_prepares_only_current_snapshot_but_persists_each_new_turn() -> None:
    """Use the SDK's real input/persistence pipeline, not a callback-only test."""
    scope = ExecutionScope(str(uuid4()), f"snapshot-test-{uuid4()}", "trusted-seller", "seller")
    session = SQLiteSession(scope.session_id)
    stale_snapshot = json.dumps(
        {
            "account": "stale-account",
            "current_quote": {"version": 1, "total": 999_999},
            "governed_intelligence": "obsolete evidence " * 10_000,
        }
    )

    async def verify():
        await session.add_items([
            {"role": "user", "content": stale_snapshot},
            {"role": "assistant", "content": "Old draft answer."},
        ])
        for prior_item_count, version in enumerate((8, 9), start=2):
            current = json.dumps(
                {
                    "account": "acct-riverfront",
                    "current_quote": {"version": version, "total": 24_700 + version},
                    "governed_intelligence": "Fresh evidence from this turn.",
                }
            )
            with execution_scope(scope):
                config = RunConfig(**session_run_config())
            prepared, new_items = await prepare_input_with_session(
                current,
                session,
                config.session_input_callback,
                config.session_settings,
            )
            assert len(prepared) == len(new_items) == 1
            assert prepared[0]["content"] == current
            assert new_items[0]["content"] == current
            assert "obsolete evidence" not in json.dumps(prepared)
            assert "Old draft answer." not in json.dumps(prepared)
            before = await session.get_items()
            assert len(before) == prior_item_count
            await save_result_to_session(session, new_items, [])

        history = await session.get_items()
        assert len(history) == 4
        assert history[0]["content"] == stale_snapshot
        assert [json.loads(item["content"])["current_quote"]["version"] for item in history[-2:]] == [8, 9]
        await session.clear_session()

    asyncio.run(verify())
    assert session_run_config() == {}
