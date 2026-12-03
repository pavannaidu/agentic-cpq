"""Framework-native execution scope shared by the CPQ agent and its runtime adapter.

Identity is installed by the authenticated HTTP adapter, never by a model or a
client-supplied actor field. Old quote History stays in CPQ's transactional store;
AgentKit sessions hold the SDK transcript for new invocations.
"""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from typing import Any, Iterator


@dataclass(frozen=True, slots=True)
class ExecutionScope:
    invocation_id: str
    session_id: str
    actor_id: str
    view_role: str
    recovery: bool = False
    actor_email: str | None = None
    actor_name: str | None = None
    conversation_thread_id: str | None = None


_execution: ContextVar[ExecutionScope | None] = ContextVar("cpq_agent_execution", default=None)


def current_execution() -> ExecutionScope | None:
    return _execution.get()


@contextmanager
def execution_scope(scope: ExecutionScope) -> Iterator[ExecutionScope]:
    token = _execution.set(scope)
    try:
        yield scope
    finally:
        _execution.reset(token)


def session_kwargs(purpose: str) -> dict[str, Any]:
    """Use separate SDK transcripts for the typed planner and conversational agent.

    The server-derived session already includes account, draft, conversation
    thread, actor and authorized view, so SDK context stays within that scope.
    """
    scope = current_execution()
    if scope is None:
        return {}
    from databricks_agentkit.openai import session_store

    session_id = sha256(f"{scope.session_id}:{purpose}".encode()).hexdigest()
    return {"session": session_store(session_id, actor=scope.actor_id)}


def current_snapshot_only(history: list[Any], new_input: list[Any]) -> list[Any]:
    """Keep old evidence snapshots out of the model's authoritative new turn.

    CPQ supplies its bounded conversation history, current draft and fresh Genie
    evidence in each input. The full SDK transcript is still appended to the
    managed store, but replaying old JSON snapshots would duplicate that history
    and reintroduce stale prices and approvals.
    """
    del history
    return new_input


def session_run_config() -> dict[str, Any]:
    if current_execution() is None:
        return {}
    from agents.memory import SessionSettings

    return {
        "session_settings": SessionSettings(limit=1),
        "session_input_callback": current_snapshot_only,
    }


def managed_agent(agent: Any) -> Any:
    """Build actor-scoped optional memory/Genie tools without sharing closures.

    No stores or native Genie bindings are enabled by this function. The CPQ
    mixed document/table tool remains the authoritative retrieval path. Native
    bindings, when explicitly added later, are supplementary tools.
    """
    scope = current_execution()
    if scope is None:
        return agent
    from databricks_agentkit.openai import genie_tools, memory_tools

    memory_actor = sha256(f"{scope.actor_id}:{scope.view_role}".encode()).hexdigest()
    additional = [*memory_tools(memory_actor), *genie_tools()]
    names = {getattr(tool, "name", "") for tool in agent.tools}
    return agent.clone(tools=[*agent.tools, *(t for t in additional if t.name not in names)])


def trace_operation(name: str, inputs: Any = None):
    scope = current_execution()
    if scope is None:
        return nullcontext(None)
    from databricks_agentkit.openai import start_trace

    return start_trace(name, inputs=inputs, session_id=scope.session_id)
