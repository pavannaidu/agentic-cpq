from __future__ import annotations

import asyncio
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

import pytest
from agents import Agent, SQLiteSession, function_tool
from agents.tool_context import ToolContext

from server.agent_execution import (
    ExecutionScope,
    current_execution,
    execution_scope,
    managed_agent,
    session_kwargs,
    trace_operation,
)
from server.openai_agent import OpenAIAgentClient


def _scope(**changes) -> ExecutionScope:
    return replace(
        ExecutionScope(
            invocation_id=str(uuid4()),
            session_id=f"trusted-user-a:acct-riverfront:draft-a:seller:{uuid4()}",
            actor_id="trusted-user-a",
            view_role="seller",
        ),
        **changes,
    )


@pytest.fixture
def local_agentkit(monkeypatch):
    """Use AgentKit's actual local transcript without workspace credentials."""
    import databricks_agentkit.openai as agentkit

    monkeypatch.delenv("AGENT_SESSION_STORE", raising=False)
    monkeypatch.setattr(agentkit, "memory_tools", lambda _actor: [])
    monkeypatch.setattr(agentkit, "genie_tools", lambda: [])
    return agentkit


def test_execution_scope_restores_parent_and_resets_after_errors() -> None:
    outer = _scope()
    inner = _scope(actor_id="trusted-user-b", view_role="manager", recovery=True)

    assert current_execution() is None
    with execution_scope(outer) as installed:
        assert installed is outer
        assert current_execution() is outer
        with pytest.raises(RuntimeError, match="failed attempt"):
            with execution_scope(inner):
                assert current_execution() is inner
                raise RuntimeError("failed attempt")
        assert current_execution() is outer
    assert current_execution() is None


def test_execution_scope_isolated_between_concurrent_requests() -> None:
    async def run():
        started = asyncio.Event()
        other_started = asyncio.Event()
        first, second = _scope(), _scope(actor_id="trusted-user-b", view_role="manager")

        async def request(scope, own_started, peer_started):
            with execution_scope(scope):
                own_started.set()
                await peer_started.wait()
                await asyncio.sleep(0)
                assert current_execution() is scope
            assert current_execution() is None

        await asyncio.gather(
            request(first, started, other_started),
            request(second, other_started, started),
        )

    asyncio.run(run())
    assert current_execution() is None


def test_unscoped_helpers_never_construct_managed_transcripts_or_tools(monkeypatch) -> None:
    import databricks_agentkit.openai as agentkit

    def forbidden(*_args, **_kwargs):
        pytest.fail("An unscoped request must not use AgentKit identity or stores")

    for helper in ("session_store", "memory_tools", "genie_tools", "start_trace"):
        monkeypatch.setattr(agentkit, helper, forbidden)
    agent = Agent(name="Base CPQ", model="test-model", instructions="Test only.")

    assert session_kwargs("planner") == {}
    assert session_kwargs("conversation") == {}
    assert managed_agent(agent) is agent
    with trace_operation("unscoped") as span:
        assert span is None


def test_local_transcripts_separate_purpose_and_trusted_quote_scopes(local_agentkit) -> None:
    base = _scope()
    # The authenticated runtime derives these IDs from actor, account, draft,
    # and authorized view. The helper must preserve that separation.
    alternatives = [
        replace(base, session_id=f"{base.session_id}:manager", view_role="manager"),
        replace(base, session_id=f"{base.session_id}:draft-b"),
        replace(base, session_id=f"{base.session_id}:account-b"),
        replace(base, session_id=f"{base.session_id}:user-b", actor_id="trusted-user-b"),
    ]

    async def verify():
        with execution_scope(base):
            planner = session_kwargs("planner")["session"]
            conversation = session_kwargs("conversation")["session"]
            assert isinstance(planner, SQLiteSession)
            assert isinstance(conversation, SQLiteSession)
            assert session_kwargs("planner")["session"] is planner
            assert planner.session_id != conversation.session_id
            await planner.add_items([{"role": "user", "content": "Plan draft A."}])
            assert await conversation.get_items() == []

        for scope in alternatives:
            with execution_scope(scope):
                separated = session_kwargs("planner")["session"]
                assert separated.session_id != planner.session_id
                assert await separated.get_items() == []

        with execution_scope(base):
            assert await session_kwargs("planner")["session"].get_items() == [
                {"role": "user", "content": "Plan draft A."}
            ]
            await planner.clear_session()

    asyncio.run(verify())
    assert session_kwargs("planner") == {}


def test_managed_session_receives_only_the_authenticated_actor(monkeypatch) -> None:
    import databricks_agentkit.openai as agentkit

    recorded = []
    sentinel = object()

    def capture(session_id, *, actor):
        recorded.append((session_id, actor))
        return sentinel

    monkeypatch.setattr(agentkit, "session_store", capture)
    scope = _scope()
    with execution_scope(scope):
        assert session_kwargs("planner") == {"session": sentinel}
    assert recorded == [
        (sha256(f"{scope.session_id}:planner".encode()).hexdigest(), scope.actor_id)
    ]


def test_optional_tool_closures_never_leak_between_actors_or_roles(monkeypatch) -> None:
    import databricks_agentkit.openai as agentkit

    @function_tool
    async def genie_intelligence() -> str:
        return "authoritative CPQ evidence"

    base = Agent(
        name="CPQ manager",
        model="test-model",
        instructions="Test only.",
        tools=[genie_intelligence],
    )
    captured_actors = []

    def actor_memory_tools(actor):
        captured_actors.append(actor)

        @function_tool
        async def recall() -> str:
            return actor

        return [recall]

    # A supplemental binding must not replace the authoritative CPQ tool.
    monkeypatch.setattr(agentkit, "memory_tools", actor_memory_tools)
    monkeypatch.setattr(agentkit, "genie_tools", lambda: [genie_intelligence])
    seller = _scope()
    manager = replace(seller, view_role="manager")
    other = replace(seller, actor_id="trusted-user-b")
    clones = []
    for scope in (seller, manager, other):
        with execution_scope(scope):
            clone = managed_agent(base)
        assert clone is not base
        assert [tool.name for tool in clone.tools] == ["genie_intelligence", "recall"]
        assert clone.tools[0] is genie_intelligence
        clones.append(clone)

    expected = [
        sha256(f"{scope.actor_id}:{scope.view_role}".encode()).hexdigest()
        for scope in (seller, manager, other)
    ]
    assert captured_actors == expected
    assert len(set(expected)) == 3

    async def invoke_tools():
        return [
            await clone.tools[1].on_invoke_tool(
                ToolContext(
                    context=None,
                    tool_name="recall",
                    tool_call_id=f"call-{index}",
                    tool_arguments="{}",
                ),
                "{}",
            )
            for index, clone in enumerate(clones)
        ]

    assert asyncio.run(invoke_tools()) == expected
    assert base.tools == [genie_intelligence]
    assert managed_agent(base) is base


def test_trace_operation_uses_the_current_invocation_session(monkeypatch) -> None:
    import databricks_agentkit.openai as agentkit

    calls = []
    marker = object()

    @contextmanager
    def tracing(name, *, inputs, session_id):
        calls.append((name, inputs, session_id))
        yield marker

    monkeypatch.setattr(agentkit, "start_trace", tracing)
    scope = _scope()
    with execution_scope(scope):
        with trace_operation("Genie governed subagent", {"tool": "genie_intelligence"}) as span:
            assert span is marker
    assert calls == [
        ("Genie governed subagent", {"tool": "genie_intelligence"}, scope.session_id)
    ]


@pytest.mark.parametrize("mode", ["plan", "query", "stream"])
@pytest.mark.parametrize("scoped", [False, True])
def test_openai_runner_uses_transcripts_only_inside_invocation(
    monkeypatch, local_agentkit, mode: str, scoped: bool
) -> None:
    """The existing transports all hand the real AgentKit session to the SDK."""
    settings = SimpleNamespace(
        agent_model="test-model",
        agent_timeout_seconds=10,
        plans_enabled=True,
        genie_enabled=True,
    )
    client = OpenAIAgentClient(settings)
    client._workspace = object()
    agent = Agent(name="CPQ test", model="test-model", instructions="Test only.")
    client._agent = agent
    client._plan_agent = agent
    calls = []
    output = {"answer": "Governed test answer"}

    async def prefetch(*_args, **_kwargs):
        return "genie_intelligence"

    async def run(selected_agent, **kwargs):
        calls.append((selected_agent, kwargs))
        final_output = (
            {"needs_input": True, "clarifying_question": "Which operatory should this quote cover?"}
            if mode == "plan" else output
        )
        return SimpleNamespace(final_output=final_output)

    class Streamed:
        final_output = output

        async def stream_events(self):
            if False:
                yield None

    def run_streamed(selected_agent, **kwargs):
        calls.append((selected_agent, kwargs))
        return Streamed()

    monkeypatch.setattr(client, "_prefetch_primary_intelligence", prefetch)
    monkeypatch.setattr(client, "_translate_output", lambda *_args, **_kwargs: output)
    monkeypatch.setattr(client, "_translate_plan_output", lambda *_args, **_kwargs: output)
    monkeypatch.setattr("server.openai_agent.Runner.run", run)
    monkeypatch.setattr("server.openai_agent.Runner.run_streamed", run_streamed)
    scope = _scope()

    async def invoke():
        with execution_scope(scope) if scoped else nullcontext():
            if mode == "plan":
                result = await client.plan_quote(
                    goal="Build a quote.",
                    account_id="acct-riverfront",
                    draft_order_id="draft-a",
                    draft_version=0,
                    current_order_lines=[],
                )
            else:
                kwargs = {
                    "query": "Review this quote.",
                    "account_id": "acct-riverfront",
                    "draft_order_id": "draft-a",
                    "current_order_lines": [],
                }
                if mode == "query":
                    result = await client.query(**kwargs)
                else:
                    events = [event async for event in client.stream(**kwargs)]
                    result = events[-1]["payload"]
            assert result == output
            assert len(calls) == 1
            if scoped:
                purpose = "planner" if mode == "plan" else "conversation"
                expected_session = session_kwargs(purpose)["session"]
                assert isinstance(calls[0][1]["session"], SQLiteSession)
                assert calls[0][1]["session"] is expected_session
            else:
                assert "session" not in calls[0][1]

    asyncio.run(invoke())
    assert current_execution() is None
