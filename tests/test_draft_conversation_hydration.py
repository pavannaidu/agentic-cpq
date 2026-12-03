"""Existing draft reads restore canonical, role-projected conversation turns."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from server import main
from server.models import ConversationTurn
from server.state import DraftOrderStore


_COMPLETE_REVIEW = (
    "Riverfront Dental Group's current quote totals $27,170. It contains one A-dec 500 operatory "
    "package and the associated Equipment Care line. This is a review of the quote already open "
    "in the workspace; no products, quantities, or prices have been changed.\n\n"
    "Equipment Care: the A-dec 500 is warranty-eligible, and the quote includes the associated "
    "Operatory Care line. Keep the coverage visible through acceptance so the account can review "
    "the equipment and service together. Confirm the selected package's exact configuration "
    "before arranging installation.\n\n"
    "Approval: no approval is currently required. The total is below the $80,000 quote threshold, "
    "and no selected line has an approval flag. Recheck approval if the equipment, quantity, "
    "or selling price changes before generating the final PDF.\n\n"
    "Before sending:\n"
    "1. Confirm whether this package supports the planned additional operatory or replaces an existing chair.\n"
    "2. Verify the delivery address, installation location, access requirements, and requested schedule.\n"
    "3. Check the installed base with the account so the proposed package does not duplicate existing equipment.\n"
    "4. Confirm that the account wants Equipment Care and understands which equipment line it covers.\n"
    "5. Review the final product description, quantity, selling price, and account details in the PDF before sharing it."
)


@pytest.fixture
def hydrated_api(monkeypatch):
    store = DraftOrderStore()
    settings = SimpleNamespace(
        is_databricks_app=True,
        databricks_app_name="cpq-test",
        default_account_id="acct-riverfront",
        manager_email_allowlist=frozenset({"manager@example.invalid"}),
    )
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "settings", settings)
    client = TestClient(main.app)

    def create(owner="alice@example.invalid", turns=None):
        draft = store.create("acct-riverfront", owner_email=owner)
        store.mark_saved(draft.draft_order_id)
        if turns:
            store.append_conversation_turns(draft.draft_order_id, turns)
        return draft

    return SimpleNamespace(store=store, client=client, create=create)


def _headers(email="alice@example.invalid"):
    return {"x-forwarded-email": email}


def _read(api, draft, transport="direct", *, view="seller", email="alice@example.invalid"):
    url = (
        f"/api/draft-orders/{draft.draft_order_id}?view_role={view}"
        if transport == "direct"
        else f"/api/draft-orders/resume?account_id={draft.account_id}&view_role={view}"
    )
    return api.client.get(url, headers=_headers(email))


@pytest.mark.parametrize("transport", ["direct", "resume"])
def test_seller_history_projection_preserves_safe_sentences_and_canonical_original(hydrated_api, transport):
    turns = [
        ConversationTurn(role="user", content="Review the current quote."),
        ConversationTurn(
            role="assistant",
            content="The quote is ready. Supplier cost is $12,580 and gross margin is 28.4%. Confirm delivery timing.",
        ),
    ]
    draft = hydrated_api.create(turns=turns)
    response = _read(hydrated_api, draft, transport)
    assert response.status_code == 200
    payload = response.json() if transport == "direct" else response.json()["draft"]
    assert payload["draft_order_id"] == draft.draft_order_id
    assert payload["conversation_history"] == [
        {"role": "user", "content": "Review the current quote."},
        {"role": "assistant", "content": "The quote is ready. Confirm delivery timing."},
    ]
    assert hydrated_api.store.get_conversation(draft.draft_order_id) == turns


def test_manager_get_preserves_original_history_when_authorized(hydrated_api):
    turns = [ConversationTurn(role="assistant", content="Supplier cost is $12,580; gross margin is 28.4%.")]
    draft = hydrated_api.create(turns=turns)
    response = _read(hydrated_api, draft, view="manager", email="manager@example.invalid")
    assert response.status_code == 200
    assert response.json()["conversation_history"] == [turn.model_dump() for turn in turns]


@pytest.mark.parametrize("transport", ["direct", "resume"])
def test_complete_long_answer_is_returned_without_invented_evidence(hydrated_api, transport):
    assert len(_COMPLETE_REVIEW) >= 1200
    turns = [
        ConversationTurn(role="user", content="Review this quote and give me the before-send checks."),
        ConversationTurn(role="assistant", content=_COMPLETE_REVIEW),
    ]
    draft = hydrated_api.create(turns=turns)
    response = _read(hydrated_api, draft, transport)
    assert response.status_code == 200
    payload = response.json() if transport == "direct" else response.json()["draft"]
    assert payload["conversation_history"] == [turn.model_dump() for turn in turns]
    assert payload["conversation_history"][-1]["content"].endswith("before sharing it.")
    assert all(set(turn) == {"role", "content"} for turn in payload["conversation_history"])
    assert "evidence" not in payload


@pytest.mark.parametrize("email,view", [("bob@example.invalid", "seller"), ("alice@example.invalid", "manager")])
def test_unauthorized_owner_or_view_cannot_read_history(hydrated_api, monkeypatch, email, view):
    draft = hydrated_api.create(turns=[ConversationTurn(role="assistant", content="Private quote review.")])
    history = Mock(wraps=hydrated_api.store.get_conversation)
    monkeypatch.setattr(hydrated_api.store, "get_conversation", history)
    response = _read(hydrated_api, draft, view=view, email=email)
    assert response.status_code == 403
    history.assert_not_called()
    assert "Private quote review" not in response.text


def test_resume_restores_only_the_current_owners_draft_history(hydrated_api):
    alice = hydrated_api.create(turns=[ConversationTurn(role="assistant", content="Alice's review.")])
    hydrated_api.create("bob@example.invalid", [ConversationTurn(role="assistant", content="Bob's review.")])
    response = _read(hydrated_api, alice, "resume")
    assert response.status_code == 200
    assert response.json()["draft"]["draft_order_id"] == alice.draft_order_id
    assert response.json()["draft"]["conversation_history"] == [
        {"role": "assistant", "content": "Alice's review."},
    ]
    assert "Bob's review" not in response.text


def test_resume_rechecks_candidate_ownership_before_loading_history(hydrated_api, monkeypatch):
    foreign = hydrated_api.create("bob@example.invalid")
    monkeypatch.setattr(hydrated_api.store, "find_resumable", lambda *_: foreign)
    history = Mock(wraps=hydrated_api.store.get_conversation)
    monkeypatch.setattr(hydrated_api.store, "get_conversation", history)
    response = _read(hydrated_api, foreign, "resume")
    assert response.status_code == 403
    history.assert_not_called()


def test_empty_new_draft_and_empty_resume_remain_backward_compatible(hydrated_api):
    assert hydrated_api.client.get(
        "/api/draft-orders/resume?account_id=acct-riverfront", headers=_headers(),
    ).json() == {"draft": None}
    created = hydrated_api.client.post(
        "/api/draft-orders", json={"account_id": "acct-riverfront"}, headers=_headers(),
    )
    assert created.status_code == 200
    assert created.json().get("conversation_history", []) == []
    hydrated = hydrated_api.client.get(
        f"/api/draft-orders/{created.json()['draft_order_id']}", headers=_headers(),
    )
    assert hydrated.status_code == 200
    assert hydrated.json()["conversation_history"] == []
