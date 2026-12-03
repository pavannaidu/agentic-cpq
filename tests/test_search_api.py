from __future__ import annotations

from fastapi.testclient import TestClient
from unittest.mock import Mock

from server import main
from server.main import app
from server.models import DraftLineItem
from server.state import DraftOrderStore


class FakeSearchClient:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    async def search_governed_candidates(self, **kwargs):
        self.calls.append(kwargs)
        candidates = kwargs["candidates"]
        return {
            "results": list(reversed(candidates))[: kwargs["limit"]],
            "mode": "semantic",
            "fallback_used": False,
        }


def test_product_search_uses_shared_live_search_and_owned_draft_context(monkeypatch) -> None:
    memory = DraftOrderStore()
    draft = memory.create("acct-riverfront", line_items=[DraftLineItem(
        sku="CAM-2", title="Camera", category="imaging", quantity=2, unit_price=200,
    )], owner_email="local-seller@example.invalid")
    monkeypatch.setattr(main, "store", memory)
    expected = {"results": [{"sku": "CAM-2", "unit_price": 200, "in_quote_quantity": 2}], "source": "lakebase"}
    search = Mock(return_value=expected)
    monkeypatch.setattr(main, "search_catalog", search)
    monkeypatch.setattr(main.lakebase, "get_products", Mock(side_effect=AssertionError("No cached catalog")))

    response = TestClient(app).get(f"/api/products/search?q=mouth+camera+under+$20k&draft_order_id={draft.draft_order_id}")

    assert response.status_code == 200
    assert response.json() == expected
    search.assert_called_once_with(
        "mouth camera under $20k", account_id="acct-riverfront", category=None,
        current_order_lines=draft.line_items, limit=24,
    )


def test_product_search_forwards_category_and_account(monkeypatch) -> None:
    search = Mock(return_value={"results": []})
    monkeypatch.setattr(main, "search_catalog", search)
    monkeypatch.setattr(main.lakebase, "get_accounts", lambda: [{"account_id": "acct-riverfront"}])
    response = TestClient(app).get("/api/products/search?q=clinic&category=Imaging&account_id=acct-riverfront")
    assert response.status_code == 200
    search.assert_called_once_with("clinic", account_id="acct-riverfront", category="Imaging", current_order_lines=[], limit=24)


def test_product_search_rejects_account_mismatch_before_query(monkeypatch) -> None:
    memory = DraftOrderStore()
    draft = memory.create("acct-riverfront", owner_email="local-seller@example.invalid")
    monkeypatch.setattr(main, "store", memory)
    search = Mock()
    monkeypatch.setattr(main, "search_catalog", search)
    response = TestClient(app).get(f"/api/products/search?q=chair&draft_order_id={draft.draft_order_id}&account_id=other")
    assert response.status_code == 400
    search.assert_not_called()


def test_product_search_rejects_foreign_draft_before_query(monkeypatch) -> None:
    memory = DraftOrderStore()
    draft = memory.create("acct-riverfront", owner_email="owner@example.invalid")
    monkeypatch.setattr(main, "store", memory)
    search = Mock()
    monkeypatch.setattr(main, "search_catalog", search)
    response = TestClient(app).get(f"/api/products/search?q=chair&draft_order_id={draft.draft_order_id}", headers={"x-forwarded-email": "other@example.invalid"})
    assert response.status_code == 403
    search.assert_not_called()


def test_product_search_returns_invalid_query_as_actionable_error(monkeypatch) -> None:
    monkeypatch.setattr(main.lakebase, "get_accounts", lambda: [{"account_id": "acct-riverfront"}])
    monkeypatch.setattr(main, "search_catalog", Mock(side_effect=ValueError("The catalog price range is empty.")))
    response = TestClient(app).get("/api/products/search?q=chair&account_id=acct-riverfront")
    assert response.status_code == 400
    assert "price range" in response.json()["detail"]


def test_account_search_returns_only_ranked_governed_rows(monkeypatch) -> None:
    fake = FakeSearchClient()
    accounts = [
        {"account_id": "acct-one", "name": "One Dental", "state": "IL"},
        {"account_id": "acct-two", "name": "Two Dental", "state": "TX"},
    ]
    monkeypatch.setattr(main, "agent_client", fake)
    monkeypatch.setattr(main.lakebase, "get_accounts", lambda: accounts)

    response = TestClient(app).get("/api/accounts/search?q=texas+practice")

    assert response.status_code == 200
    payload = response.json()
    assert [row["account_id"] for row in payload["results"]] == ["acct-two", "acct-one"]
    assert payload["metadata"] == {"mode": "semantic", "fallback_used": False}
    assert fake.calls[0] == {
        "kind": "accounts",
        "query": "texas practice",
        "candidates": accounts,
        "limit": 20,
    }
