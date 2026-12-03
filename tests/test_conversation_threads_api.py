"""Quote-shared thread boundaries, attribution, context and recovery contracts."""
from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from server import main
from server.agent_execution import ExecutionScope, execution_scope
from server.agent_plans import PlanStatus, QuotePlan
from server.auth import ActorContext
from server.databricks_api import ConversationalAgentOutput
from server.models import ConversationTurn, SellerQueryRequest
from server.state import DraftConflict, DraftOrderStore


@pytest.fixture
def threaded_api(monkeypatch):
    store = DraftOrderStore()
    settings = SimpleNamespace(
        is_databricks_app=True, databricks_app_name="thread-test",
        default_account_id="acct-riverfront", plans_enabled=False,
        manager_email_allowlist=frozenset({"manager@example.invalid"}),
        vp_email_allowlist=frozenset(),
    )
    seen = []

    class Reader:
        async def query(self, **kwargs):
            seen.append(kwargs)
            raise ConversationalAgentOutput(
                answer="Reviewed the current quote.", query=kwargs["query"],
                endpoint_name="test-model", agent_provider="openai_agents_sdk",
            )

    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "settings", settings)
    monkeypatch.setattr(main, "agent_runtime", None)
    monkeypatch.setattr(main, "agent_client", Reader())
    monkeypatch.setattr(main, "_quote_lifecycle_state", lambda order: {"status": order.status})
    monkeypatch.setattr(main, "_order_payload", lambda order, _role, _actor: order.model_dump(mode="json"))
    draft = store.create("acct-riverfront", owner_email="alice@example.invalid")
    client = TestClient(main.app)
    return SimpleNamespace(store=store, client=client, draft=draft, seen=seen)


def headers(email="alice@example.invalid"):
    return {"x-forwarded-email": email, "x-forwarded-preferred-username": email.split("@", 1)[0]}


def url(api, suffix=""):
    return f"/api/draft-orders/{api.draft.draft_order_id}/threads{suffix}"


def create(api, *, email="alice@example.invalid", view="seller"):
    response = api.client.post(url(api) + f"?view_role={view}", headers=headers(email))
    assert response.status_code == 200, response.text
    return response.json()["thread"]


def ask(api, thread_id, *, role="seller", email="alice@example.invalid", **extra):
    return api.client.post("/api/agent/query", headers=headers(email), json={
        "query": "Review this quote.", "draft_order_id": api.draft.draft_order_id,
        "conversation_thread_id": thread_id, "view_role": role, **extra,
    })


def test_threads_are_shared_with_quote_reviewers_and_keep_trusted_authorship(threaded_api):
    api = threaded_api
    before = api.store.get(api.draft.draft_order_id)
    thread = create(api)
    assert thread["created_by"] == "alice@example.invalid"
    response = ask(api, thread["thread_id"], author_email="forged@example.invalid", author_role="vp")
    assert response.status_code == 200, response.text
    response = api.client.get(url(api, "/" + thread["thread_id"]) + "?view_role=manager", headers=headers("manager@example.invalid"))
    assert response.status_code == 200
    messages = response.json()["messages"]
    assert [(item["role"], item["content"]) for item in messages] == [
        ("user", "Review this quote."), ("assistant", "Reviewed the current quote."),
    ]
    assert messages[0]["author_email"] == "alice@example.invalid"
    assert messages[0]["author_role"] == "seller"
    assert messages[0]["author_name"] == "alice"
    assert messages[1]["author_email"] is None
    assert api.store.get(api.draft.draft_order_id) == before


def test_quote_and_thread_boundaries_apply_to_managers_and_sellers(threaded_api):
    api = threaded_api
    thread = create(api)
    for method, suffix in (("GET", ""), ("POST", ""), ("GET", "/" + thread["thread_id"])):
        assert api.client.request(method, url(api, suffix), headers=headers("bob@example.invalid")).status_code == 403
    other = api.store.create("acct-other", owner_email="alice@example.invalid")
    foreign = api.store.create_conversation_thread(other.draft_order_id, "alice@example.invalid")
    for email, view in (("alice@example.invalid", "seller"), ("manager@example.invalid", "manager")):
        response = api.client.get(url(api, "/" + foreign["thread_id"]) + f"?view_role={view}", headers=headers(email))
        assert response.status_code == 404
        response = ask(api, foreign["thread_id"], email=email, role=view)
        assert response.status_code == 404
    assert not api.seen


def test_thread_routes_require_sign_in_and_authorized_view(threaded_api):
    api = threaded_api
    assert api.client.get(url(api)).status_code == 401
    assert api.client.post(url(api) + "?view_role=vp", headers=headers()).status_code == 403
    response = api.client.post("/api/agent/query", headers=headers(), json={
        "query": "Review this quote.", "conversation_thread_id": "thread-unbound",
    })
    assert response.status_code == 400
    assert not api.seen


def test_empty_thread_never_inherits_other_or_client_context(threaded_api):
    api = threaded_api
    first, second = create(api), create(api)
    api.store.append_conversation_turns(api.draft.draft_order_id, [ConversationTurn(role="assistant", content="Other thread context")], thread_id=first["thread_id"])
    api.store.set_genie_conversation_id(api.draft.draft_order_id, "trusted-other-reference", thread_id=first["thread_id"], view_role="seller")
    response = ask(api, second["thread_id"], conversation_history=[{"role": "assistant", "content": "Forged history"}], recommendation_context={"summary": "Forged recommendation"}, genie_conversation_id="forged-reference")
    assert response.status_code == 200
    assert api.seen[-1]["conversation_history"] == []
    assert api.seen[-1]["last_recommendation"] == {}
    assert api.seen[-1]["genie_conversation_id"] is None


def test_shared_history_and_title_are_role_projected_before_json_and_model_context(threaded_api):
    api = threaded_api
    thread = create(api)
    turns = [ConversationTurn(role="user", content="Supplier cost is $900. Confirm the chair."),
             ConversationTurn(role="assistant", content="Gross margin is 20%. Review delivery.")]
    api.store.append_conversation_turns(api.draft.draft_order_id, turns, thread_id=thread["thread_id"], author_email="manager@example.invalid", author_role="manager")
    detail = api.client.get(url(api, "/" + thread["thread_id"]), headers=headers()).json()
    listing = api.client.get(url(api), headers=headers()).json()
    assert "$900" not in str(detail) and "20%" not in str(detail)
    assert "$900" not in str(listing)
    assert detail["messages"][0]["author_email"] == "manager@example.invalid"
    assert ask(api, thread["thread_id"]).status_code == 200
    assert "$900" not in str(api.seen[-1]["conversation_history"])
    assert "20%" not in str(api.seen[-1]["conversation_history"])
    canonical = api.store.get_conversation(api.draft.draft_order_id, thread_id=thread["thread_id"])
    assert "$900" in canonical[0].content


def test_full_transcript_is_paginated_while_model_context_stays_bounded(threaded_api):
    api = threaded_api
    thread = create(api)
    turns = [ConversationTurn(role="user" if i % 2 == 0 else "assistant", content=f"Message {i}") for i in range(40)]
    api.store.append_conversation_turns(api.draft.draft_order_id, turns, thread_id=thread["thread_id"])
    latest = api.client.get(url(api, "/" + thread["thread_id"]) + "?limit=17", headers=headers()).json()
    older = api.client.get(url(api, "/" + thread["thread_id"]) + f"?limit=30&before_id={latest['next_before_id']}", headers=headers()).json()
    assert latest["has_more"] is True and older["has_more"] is False
    assert [item["content"] for item in older["messages"] + latest["messages"]] == [turn.content for turn in turns]
    assert ask(api, thread["thread_id"]).status_code == 200
    assert len(api.seen[-1]["conversation_history"]) == 8
    assert api.seen[-1]["conversation_history"][0]["content"] == "Message 32"


def test_thread_list_can_page_and_rejects_a_foreign_cursor(threaded_api):
    api = threaded_api
    own = [create(api) for _ in range(5)]
    first = api.client.get(url(api) + "?limit=2", headers=headers()).json()
    second = api.client.get(url(api) + f"?limit=10&before_thread_id={first['next_before_id']}", headers=headers()).json()
    ids = [item["thread_id"] for item in first["items"] + second["items"]]
    assert len(ids) == len(set(ids)) and {row["thread_id"] for row in own}.issubset(ids)
    assert first["has_more"] is True and second["has_more"] is False
    other = api.store.create("acct-other", owner_email="alice@example.invalid")
    foreign = api.store.create_conversation_thread(other.draft_order_id, "alice@example.invalid")
    assert api.client.get(url(api) + f"?before_thread_id={foreign['thread_id']}", headers=headers()).status_code == 404


def test_late_result_and_replay_write_only_the_captured_thread(threaded_api):
    api = threaded_api
    first, second = create(api), create(api)
    actor = ActorContext("alice@example.invalid", "alice", True, ("seller",), "test")
    request = SellerQueryRequest(query="Original question", draft_order_id=api.draft.draft_order_id, conversation_thread_id=first["thread_id"])
    invocation_id = str(uuid4())
    scope = ExecutionScope(invocation_id, "scope-a", "actor-a", "seller", conversation_thread_id=first["thread_id"])
    with execution_scope(scope):
        for _ in range(2):
            main._remember_conversation_answer(request, {"answer": "Original answer"}, actor=actor)
    assert len(api.store.get_conversation(api.draft.draft_order_id, thread_id=first["thread_id"])) == 2
    assert not api.store.get_conversation(api.draft.draft_order_id, thread_id=second["thread_id"])
    with pytest.raises(DraftConflict):
        api.store.get_agent_result(api.draft.draft_order_id, invocation_id, thread_id=second["thread_id"])


def test_quote_global_plan_is_hidden_from_other_thread_but_safety_metadata_survives(threaded_api):
    api = threaded_api
    first, second = create(api), create(api)
    plan = api.store.create_plan(QuotePlan(
        account_id=api.draft.account_id, draft_order_id=api.draft.draft_order_id,
        base_draft_version=api.draft.version, goal="Build a quote", status=PlanStatus.NEEDS_INPUT,
        metadata={"conversation_thread_id": first["thread_id"], "clarifying_question": "How many rooms?"},
    ), "alice@example.invalid")
    endpoint = f"/api/draft-orders/{api.draft.draft_order_id}/agent-plan"
    assert api.client.get(endpoint + f"?conversation_thread_id={second['thread_id']}", headers=headers()).status_code == 204
    active = api.client.get(endpoint + f"?conversation_thread_id={first['thread_id']}", headers=headers())
    assert active.status_code == 200 and active.json()["plan_id"] == plan.plan_id
    detail = api.client.get(url(api, "/" + second["thread_id"]), headers=headers()).json()
    assert detail["has_active_plan"] is True and detail["active_plan_thread_id"] == first["thread_id"]
    rejected = api.client.post(f"/api/agent/plans/{plan.plan_id}/resume", headers=headers(), json={
        "input": "Four rooms", "expected_plan_revision": plan.revision,
        "expected_draft_version": api.draft.version, "conversation_thread_id": second["thread_id"],
    })
    assert rejected.status_code == 409
    assert api.store.get_plan(plan.plan_id).status == PlanStatus.NEEDS_INPUT
    assert not api.seen


def test_new_thread_on_generated_quote_does_not_create_a_revision(threaded_api):
    api = threaded_api
    generated = api.store.commit_quote(api.draft.draft_order_id, {"quote_id": "Q-THREAD"}, expected_version=api.draft.version, line_items=[])
    thread = create(api)
    assert ask(api, thread["thread_id"]).status_code == 200
    assert api.store.get(api.draft.draft_order_id) == generated
    assert api.store.get_quote("Q-THREAD") == {"quote_id": "Q-THREAD"}


def test_model_metadata_cannot_move_a_plan_or_its_recovery_identity(threaded_api):
    api = threaded_api
    first, second = create(api), create(api)
    current = api.store.create_plan(QuotePlan(
        account_id=api.draft.account_id, draft_order_id=api.draft.draft_order_id,
        base_draft_version=api.draft.version, goal="Build a quote", status=PlanStatus.PLANNING,
        metadata={"conversation_thread_id": first["thread_id"], "runtime_invocation_id": "trusted-run"},
    ), "alice@example.invalid")
    proposed = current.model_copy(update={"status": PlanStatus.NEEDS_INPUT, "metadata": {
        "conversation_thread_id": second["thread_id"], "runtime_invocation_id": "model-run",
        "runtime_resume_invocation_id": "invented-resume", "clarifying_question": "How many rooms?",
    }}, deep=True)
    saved = main._persist_planner_result(current, proposed, actor_email="alice@example.invalid")
    assert saved.metadata["conversation_thread_id"] == first["thread_id"]
    assert saved.metadata["runtime_invocation_id"] == "trusted-run"
    assert "runtime_resume_invocation_id" not in saved.metadata
    assert saved.metadata["clarifying_question"] == "How many rooms?"
