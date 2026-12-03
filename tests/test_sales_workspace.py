from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from server import lakebase, main, sales_workspace as sales
from server.auth import ActorContext
from server.databricks_api import account_lookup
from server.state import DraftConflict, DraftOrderStore


def headers(email="seller@example.com"):
    return {"x-forwarded-email": email}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(main, "store", DraftOrderStore())
    monkeypatch.setattr(main, "settings", replace(main.settings,
        manager_email_allowlist=frozenset({"manager@example.com", "dual@example.com"}),
        vp_email_allowlist=frozenset({"vp@example.com", "dual@example.com"})))
    return TestClient(main.app)


def draft(client, *, unit_price=4560, quantity=20):
    result = client.post("/api/draft-orders", headers=headers(), json={"account_id": "acct-riverfront",
        "line_items": [{"sku": "SENSOR-IO-20", "title": "Sensor", "category": "imaging",
                        "quantity": quantity, "unit_price": unit_price}]})
    assert result.status_code == 200, result.text
    return result.json()


def request_approval(client, order):
    response = client.post(f"/api/draft-orders/{order['draft_order_id']}/approval-requests", headers=headers(),
                           json={"expected_version": order["version"], "note": "Please review"})
    assert response.status_code == 200, response.text
    return response.json()


def decide(client, order, role="vp", email="vp@example.com", decision="approved"):
    return client.post(f"/api/approval-requests/{order['approval']['request_id']}/decision", headers=headers(email),
                       json={"expected_version": order["version"], "decision": decision,
                             "decision_role": role, "view_role": role, "note": "Reviewed"})


def test_new_account_is_immediately_operational_and_deduplicated(client):
    response = client.post("/api/accounts", headers=headers(), json={"account_name": "New Dental",
        "primary_contact_name": "Pat", "billing_address": "10 Main St", "city": "Austin"})
    assert response.status_code == 200, response.text
    account = response.json()
    assert account["segment"] == "mid-market"
    assert account_lookup()[account["account_id"]]["primary_contact_name"] == "Pat"
    assert account_lookup()[account["account_id"]]["account_record_type"] == "operational_account"
    duplicate = client.post("/api/accounts", headers=headers(), json={"account_name": " new dental "})
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"]["account_id"] == account["account_id"]
    forged = client.patch(f"/api/accounts/{account['account_id']}", headers=headers(),
                          json={"expected_version": 1, "segment": "enterprise"})
    assert forged.status_code == 403
    edit = client.patch(f"/api/accounts/{account['account_id']}", headers=headers(),
                        json={"expected_version": 1, "primary_contact_name": "Chris", "archived": True})
    assert edit.status_code == 200
    assert account["account_id"] not in account_lookup()
    stale = client.patch(f"/api/accounts/{account['account_id']}", headers=headers(),
                         json={"expected_version": 1, "city": "Dallas"})
    assert stale.status_code == 409


def test_vp_is_server_derived_and_manager_cannot_approve_vp_request(client):
    order = request_approval(client, draft(client))
    assert order["approval"]["required_role"] == "vp"
    assert client.get("/api/me", headers=headers("vp@example.com")).json()["allowed_views"] == ["seller", "vp"]
    assert decide(client, order, email="seller@example.com").status_code == 403
    assert decide(client, order, role="manager", email="manager@example.com").status_code == 403
    queue = client.get("/api/approval-requests?view_role=vp", headers=headers("vp@example.com")).json()
    assert queue["items"][0]["can_decide"] is True
    assert "snapshot" not in queue["items"][0]
    approved = decide(client, order)
    assert approved.status_code == 200, approved.text
    assert approved.json()["approval"]["decided_by"] == "vp@example.com"
    assert decide(client, order).status_code == 409


def test_manager_exception_approval_preserves_flags_and_allows_pdf(client):
    order = request_approval(client, draft(client, unit_price=3000, quantity=1))
    assert order["line_items"][0]["approval_required"] is True
    assert order["approval"]["required_role"] == "manager"
    assert client.post(f"/api/draft-orders/{order['draft_order_id']}/quote.pdf", headers=headers()).status_code == 409
    approved = decide(client, order, role="manager", email="manager@example.com")
    assert approved.status_code == 200, approved.text
    pdf = client.post(f"/api/draft-orders/{order['draft_order_id']}/quote.pdf", headers=headers())
    assert pdf.status_code == 200, pdf.text
    assert pdf.content.startswith(b"%PDF-")
    stored = main.store.get(order["draft_order_id"])
    assert stored.line_items[0].approval_required is True
    evidence = main.store.get_quote(stored.quote_id)["approval_evidence"]
    assert evidence["status"] == "approved"
    assert evidence["decision_role"] == "manager"


def test_vp_review_uses_pending_snapshot_and_selected_role_capabilities(client):
    order = draft(client, unit_price=3000, quantity=30)
    draft_id = order["draft_order_id"]
    url = f"/api/draft-orders/{draft_id}"
    saved = client.post(url + "/save", headers=headers())
    assert saved.status_code == 200, saved.text
    order = saved.json()
    assert order["grand_total"] > 80_000
    assert order["line_items"][0]["approval_required"] is True
    assert order["approval"]["required_role"] == "vp"
    ready = client.get(url + "?view_role=vp", headers=headers("dual@example.com")).json()
    assert ready["approval"]["status"] == "not_requested"
    assert ready["approval"]["can_request"] is True
    assert ready["approval"]["can_decide"] is False

    response = client.post(url + "/approval-requests", headers=headers("dual@example.com"),
                           json={"expected_version": ready["version"], "note": "Expansion justified", "view_role": "vp"})
    assert response.status_code == 200, response.text
    pending = response.json()
    assert pending["version"] == ready["version"]
    assert pending["approval"]["can_request"] is False
    assert pending["approval"]["can_decide"] is True
    record = sales.repository(main.store).state(draft_id)["approval"]
    assert record["requested_by"] == "dual@example.com"
    assert record["note"] == "Expansion justified"
    assert record["draft_version"] == pending["version"]
    assert record["snapshot"]["line_items"] == main.store.get(draft_id).model_dump(mode="json")["line_items"]
    assert record["snapshot_digest"] == sales.digest(record["snapshot"])

    for view in ("seller", "manager"):
        projected = client.get(url + f"?view_role={view}", headers=headers("dual@example.com")).json()
        assert projected["approval"]["required_role"] == "vp"
        assert projected["approval"]["can_decide"] is False
        history = client.get(f"/api/history?account_id={order['account_id']}&view_role={view}", headers=headers("dual@example.com")).json()
        item = next(row for row in history["items"] if row["draft_order_id"] == draft_id)
        assert item["approval"]["can_decide"] is False
    assert decide(client, pending, role="manager", email="dual@example.com").status_code == 403
    mismatch = client.post(f"/api/approval-requests/{pending['approval']['request_id']}/decision", headers=headers("dual@example.com"),
                           json={"expected_version": pending["version"], "decision": "approved", "decision_role": "vp", "view_role": "manager"})
    assert mismatch.status_code == 403
    approved_response = decide(client, pending, email="dual@example.com")
    assert approved_response.status_code == 200, approved_response.text
    approved = approved_response.json()
    assert approved["version"] == pending["version"]
    assert approved["approval"]["status"] == "approved"
    assert approved["approval"]["decision_role"] == "vp"
    assert approved["approval"]["decided_by"] == "dual@example.com"
    assert approved["approval"]["can_request"] is False
    assert approved["approval"]["can_decide"] is False


def test_repeating_request_preserves_matching_approved_snapshot(client):
    import copy
    requested = request_approval(client, draft(client))
    approved_response = decide(client, requested)
    assert approved_response.status_code == 200, approved_response.text
    approved = approved_response.json()
    draft_id = approved["draft_order_id"]
    state_before = copy.deepcopy(main.store._sales_state[draft_id])
    touched_at = main.store._updated_at[draft_id]
    requests_before = sales.repository(main.store).requests()
    repeated = request_approval(client, approved)
    assert repeated["approval"] == approved["approval"]
    assert repeated["version"] == approved["version"]
    assert repeated["approval"]["can_request"] is False
    assert main.store._sales_state[draft_id] == state_before
    assert main.store._updated_at[draft_id] == touched_at
    assert sales.repository(main.store).requests() == requests_before


@pytest.mark.parametrize("cause", ["rejected", "changes_requested", "stale"])
def test_rejected_or_stale_request_can_be_renewed_and_decided(client, cause):
    original = request_approval(client, draft(client, unit_price=3000, quantity=1))
    url = f"/api/draft-orders/{original['draft_order_id']}"
    if cause == "stale":
        current = client.put(url + "/details", headers=headers(), json={
            "expected_version": original["version"], "quote_name": "Updated scope"}).json()
    else:
        decision = decide(client, original, role="manager", email="manager@example.com", decision=cause)
        assert decision.status_code == 200, decision.text
        current = decision.json()
    assert current["approval"]["status"] == cause
    assert current["approval"]["can_request"] is True
    assert current["approval"]["can_decide"] is False
    renewed = request_approval(client, current)
    assert renewed["approval"]["request_id"] != original["approval"]["request_id"]
    assert renewed["approval"]["status"] == "pending"
    assert decide(client, original, role="manager", email="manager@example.com").status_code == 409
    assert decide(client, renewed, role="manager", email="manager@example.com").status_code == 200


def test_pending_request_can_be_renewed_when_policy_changes_reviewer_role(client):
    original = request_approval(client, draft(client, unit_price=3000, quantity=30))
    assert original["approval"]["required_role"] == "vp"
    settings = main.store.get_admin_settings()
    settings.behavior.approval_threshold = 1_000_000
    main.store.save_admin_settings(settings, updated_by="manager@example.com")
    current = client.get(f"/api/draft-orders/{original['draft_order_id']}", headers=headers()).json()
    assert current["version"] == original["version"]
    assert current["approval"]["status"] == "stale"
    assert current["approval"]["required_role"] == "manager"
    assert current["approval"]["can_request"] is True
    renewed = request_approval(client, current)
    assert renewed["approval"]["required_role"] == "manager"
    assert renewed["approval"]["request_id"] != original["approval"]["request_id"]
    assert decide(client, original).status_code == 409
    assert decide(client, renewed, role="manager", email="manager@example.com").status_code == 200


def test_details_change_invalidates_approval_and_revision_copies_details_only(client):
    order = draft(client)
    url = f"/api/draft-orders/{order['draft_order_id']}"
    details = client.put(url + "/details", headers=headers(), json={"expected_version": order["version"],
        "quote_name": "North remodel", "payment_terms": "Net 30", "bill_to": "10 Main"}).json()
    assert details["version"] == order["version"] + 1
    order = request_approval(client, details)
    approved = decide(client, order).json()
    changed = client.put(url + "/details", headers=headers(), json={"expected_version": approved["version"],
        "quote_name": "North remodel", "payment_terms": "Net 60"})
    assert changed.status_code == 200
    assert changed.json()["approval"]["status"] == "stale"
    assert decide(client, order).status_code == 409
    assert client.post(url + "/quote.pdf", headers=headers()).status_code == 409
    order = request_approval(client, changed.json())
    assert decide(client, order).status_code == 200
    assert client.post(url + "/quote.pdf", headers=headers()).status_code == 200
    generated = client.get(url, headers=headers()).json()
    accepted = client.post(url + "/customer-status", headers=headers(), json={"expected_version": generated["version"],
        "status": "accepted", "po_reference": "PO-123"})
    assert accepted.status_code == 200
    revision = client.post(url + "/revisions", headers=headers(), json={}).json()
    assert revision["quote_details"]["payment_terms"] == "Net 60"
    assert revision["approval"]["status"] == "not_requested"
    assert revision["customer_status"] == "not_sent"
    assert revision["po_reference"] == ""
    history = client.get("/api/history?q=North&status=accepted", headers=headers()).json()["items"]
    assert len(history) == 1
    assert history[0]["po_reference"] == "PO-123"


def test_account_edits_invalidate_approval_and_cannot_change_generated_pdf(client, monkeypatch):
    order = request_approval(client, draft(client))
    assert decide(client, order).status_code == 200
    edited = client.patch("/api/accounts/acct-riverfront", headers=headers(), json={"expected_version": 0,
        "primary_contact_name": "First contact", "billing_address": "First address"})
    assert edited.status_code == 200
    url = f"/api/draft-orders/{order['draft_order_id']}"
    current = client.get(url, headers=headers()).json()
    assert current["approval"]["status"] == "stale"
    order = request_approval(client, current)
    assert decide(client, order).status_code == 200
    captured = []
    monkeypatch.setattr(main, "build_quote_pdf", lambda **kwargs: captured.append(kwargs) or b"%PDF-test")
    assert client.post(url + "/quote.pdf", headers=headers()).status_code == 200
    assert client.patch("/api/accounts/acct-riverfront", headers=headers(), json={"expected_version": 1,
        "primary_contact_name": "Later contact", "billing_address": "Later address"}).status_code == 200
    assert client.get(url + "/quote.pdf", headers=headers()).status_code == 200
    assert captured[0]["account"] == captured[1]["account"]
    assert captured[1]["account"]["billing_address"] == "First address"


def test_commit_rechecks_approval_and_account_under_store_lock(client):
    order = request_approval(client, draft(client))
    assert decide(client, order).status_code == 200
    actor = ActorContext("seller@example.com", "seller", True, ("seller",), "app")
    prepared, payload = main._prepare_quote_payload(order["draft_order_id"], actor, "seller")
    main.store._sales_state[order["draft_order_id"]]["approval"]["status"] = "rejected"
    with pytest.raises(DraftConflict):
        main.store.commit_quote(order["draft_order_id"], payload, expected_version=prepared.version - 1, line_items=prepared.line_items)
    assert main.store.get(order["draft_order_id"]).status == "draft"


def test_competing_decisions_have_one_winner_and_dual_roles_are_allowed(client):
    order = request_approval(client, draft(client))
    actor = ActorContext("dual@example.com", "dual", True, ("seller", "manager", "vp"), "app")
    request = sales.ApprovalDecision(expected_version=order["version"], decision="approved", decision_role="vp")
    repo = sales.repository(main.store)
    def attempt():
        try:
            return repo.decide(order["approval"]["request_id"], request, actor)
        except HTTPException as exc:
            return exc.status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))
    assert results.count(order["draft_order_id"]) == 1
    assert results.count(409) == 1


def test_customer_outcome_and_handoff_require_generated_accepted_quote(client):
    order = draft(client, quantity=1)
    url = f"/api/draft-orders/{order['draft_order_id']}"
    assert client.get(url + "/handoff", headers=headers()).status_code == 409
    assert client.post(url + "/customer-status", headers=headers(), json={"expected_version": order["version"], "status": "accepted"}).status_code == 409
    assert client.post(url + "/quote.pdf", headers=headers()).status_code == 200
    generated = client.get(url, headers=headers()).json()
    assert client.get(url + "/handoff", headers=headers()).status_code == 409
    accepted = client.post(url + "/customer-status", headers=headers(), json={"expected_version": generated["version"],
        "status": "accepted", "po_reference": "PO-77"})
    assert accepted.status_code == 200
    result = client.get(url + "/handoff", headers=headers())
    assert result.status_code == 200
    assert result.json()["po_reference"] == "PO-77"
    assert result.json()["line_items"][0]["supplier_cost"] is None
    assert "commercial_snapshot" not in result.json()
    assert client.patch(url, headers=headers(), json={"line_items": []}).status_code == 409


def test_nested_account_fields_cannot_inject_governed_pricing(client):
    for extra in ({"profile": {"segment": "enterprise"}},
                  {"contacts": [{"name": "Pat", "supplier_cost": 1}]},
                  {"sites": [{"name": "Clinic", "installed_base": ["FAKE"]}]}):
        response = client.post("/api/accounts", headers=headers(), json={"account_name": "Unsafe nested account", **extra})
        assert response.status_code == 422


def test_source_account_contact_overlay_keeps_fresh_reference_facts(client, monkeypatch):
    edited = client.patch("/api/accounts/acct-riverfront", headers=headers(),
                          json={"expected_version": 0, "primary_contact_name": "Pat"})
    assert edited.status_code == 200
    overlay = main.store._sales_accounts["acct-riverfront"]
    assert "segment" not in overlay
    assert "installed_base" not in overlay
    base = [dict(row) for row in lakebase.get_accounts()]
    source = next(row for row in base if row["account_id"] == "acct-riverfront")
    source.update(segment="enterprise", installed_base=["FRESH-SYNCED-SKU"], annual_spend_usd=999999)
    monkeypatch.setattr(lakebase, "get_accounts", lambda: base)
    merged = account_lookup()["acct-riverfront"]
    assert merged["segment"] == "enterprise"
    assert merged["installed_base"] == ["FRESH-SYNCED-SKU"]
    assert merged["primary_contact_name"] == "Pat"
    assert merged["annual_spend_usd"] == 999999


def test_approval_request_refreshes_canonical_metadata_after_segment_change(client):
    order = draft(client)
    old_recommendation = main.store.get(order["draft_order_id"]).line_items[0].recommended_price
    edited = client.patch("/api/accounts/acct-riverfront", headers=headers("manager@example.com"),
                          json={"expected_version": 0, "segment": "enterprise"})
    assert edited.status_code == 200
    refreshed = request_approval(client, order)
    assert refreshed["version"] == order["version"] + 1
    assert main.store.get(order["draft_order_id"]).line_items[0].recommended_price != old_recommendation
    assert refreshed["approval"]["status"] == "pending"
    assert decide(client, refreshed).status_code == 200
    assert client.post(f"/api/draft-orders/{order['draft_order_id']}/quote.pdf", headers=headers()).status_code == 200


def test_pdf_commit_rejects_policy_change_during_render(client):
    order = draft(client, quantity=1)
    actor = ActorContext("seller@example.com", "seller", True, ("seller",), "app")
    prepared, payload = main._prepare_quote_payload(order["draft_order_id"], actor, "seller")
    policy = main.store.get_admin_settings()
    policy.behavior.max_seller_discount_pct = 1
    main.store.save_admin_settings(policy, updated_by="manager@example.com")
    with pytest.raises(DraftConflict, match="approval policy changed"):
        main.store.commit_quote(order["draft_order_id"], payload, expected_version=prepared.version - 1, line_items=prepared.line_items)


def test_overlay_catalog_uses_explicit_segment_and_keeps_bounds_before_limit(client, monkeypatch):
    account = client.post("/api/accounts", headers=headers("manager@example.com"),
                          json={"account_name": "New Enterprise", "segment": "enterprise"}).json()
    statements = []
    class Connection:
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def cursor(self): return self
        def execute(self, sql, params): statements.append((sql, params))
        def fetchall(self): return []
    monkeypatch.setattr(lakebase, "_connect", lambda: Connection())
    monkeypatch.setattr(lakebase, "_ref_schema", lambda: "cpq_ref")
    lakebase.search_products("sensor", account_id=account["account_id"], min_price=1000, max_price=5000)
    query, params = statements[-1]
    assert params[:2] == [account["account_id"], "enterprise"]
    assert "SELECT %s::text AS account_id, %s::text AS segment" in query
    assert query.index(">= %s") < query.index("LIMIT %s")
    assert query.index("<= %s") < query.index("LIMIT %s")
    # A contact-only source overlay retains the governed account segment join.
    assert client.patch("/api/accounts/acct-orchard", headers=headers(),
                        json={"expected_version": 0, "primary_contact_name": "Pat"}).status_code == 200
    lakebase.search_products("sensor", account_id="acct-orchard", max_price=5000)
    query, params = statements[-1]
    assert 'LEFT JOIN "cpq_ref".accounts a ON a.account_id = %s' in query
    assert params[0] == "acct-orchard"


@pytest.mark.parametrize("change", ["account", "policy"])
def test_quote_preparation_captures_inputs_before_canonicalization(client, monkeypatch, change):
    order = draft(client, quantity=1)
    actor = ActorContext("seller@example.com", "seller", True, ("seller",), "app")
    original = main._rehydrate_catalog_lines
    def mutate_during_canonicalization(*args, **kwargs):
        lines = original(*args, **kwargs)
        if change == "account":
            sales.repository(main.store).write_account(sales.AccountWrite(expected_version=0, primary_contact_name="Concurrent contact"),
                actor, lakebase.get_accounts(), "acct-riverfront")
        else:
            policy = main.store.get_admin_settings()
            policy.behavior.max_seller_discount_pct = 1
            main.store.save_admin_settings(policy, updated_by=actor.email)
        return lines
    monkeypatch.setattr(main, "_rehydrate_catalog_lines", mutate_during_canonicalization)
    prepared, payload = main._prepare_quote_payload(order["draft_order_id"], actor, "seller")
    with pytest.raises((HTTPException, DraftConflict)):
        main.store.commit_quote(order["draft_order_id"], payload, expected_version=prepared.version - 1, line_items=prepared.line_items)
    assert not main.store._quotes


def test_legacy_generated_pdf_uses_saved_header_without_live_account(client, monkeypatch):
    order = draft(client, quantity=1)
    url = f"/api/draft-orders/{order['draft_order_id']}"
    assert client.post(url + "/quote.pdf", headers=headers()).status_code == 200
    generated = main.store.get(order["draft_order_id"])
    payload = main.store._quotes[generated.quote_id]
    for key in ("account_snapshot", "commercial_snapshot", "quote_details", "approval_evidence"):
        payload.pop(key, None)
    captured = []
    monkeypatch.setattr(main, "build_quote_pdf", lambda **kwargs: captured.append(kwargs) or b"%PDF-legacy")
    assert client.get(url + "/quote.pdf", headers=headers()).status_code == 200
    assert client.patch("/api/accounts/acct-riverfront", headers=headers(), json={"expected_version": 0,
        "account_name": "Changed customer", "primary_contact_name": "New contact", "billing_address": "New address"}).status_code == 200
    assert client.get(url + "/quote.pdf", headers=headers()).status_code == 200
    assert captured[0]["account"] == captured[1]["account"]
    assert captured[1]["account"]["name"] == "Riverfront Dental Group"
    assert "primary_contact_name" not in captured[1]["account"]


def test_identical_quote_details_preserve_approval_version_and_timestamp(client):
    import copy
    order = draft(client)
    draft_id = order["draft_order_id"]
    url = f"/api/draft-orders/{draft_id}"
    details = {**order["quote_details"], "quote_name": "Unchanged approved details", "payment_terms": "Net 30"}
    saved = client.put(url + "/details", headers=headers(), json={"expected_version": order["version"], **details}).json()
    requested = request_approval(client, saved)
    approved = decide(client, requested).json()
    touched_at = main.store._updated_at[draft_id]
    sales_before = copy.deepcopy(main.store._sales_state[draft_id])
    response = client.put(url + "/details", headers=headers(), json={"expected_version": approved["version"], **details})
    assert response.status_code == 200, response.text
    assert response.json()["version"] == approved["version"]
    assert response.json()["approval"]["status"] == "approved"
    assert main.store._updated_at[draft_id] == touched_at
    assert main.store._sales_state[draft_id] == sales_before
    assert client.post(url + "/quote.pdf", headers=headers()).status_code == 200


def test_identical_details_still_require_current_version_and_editable_quote(client):
    order = draft(client, quantity=1)
    draft_id = order["draft_order_id"]
    url = f"/api/draft-orders/{draft_id}"
    touched_at = main.store._updated_at[draft_id]
    unchanged = client.put(url + "/details", headers=headers(), json={"expected_version": order["version"], **order["quote_details"]})
    assert unchanged.status_code == 200
    assert unchanged.json()["version"] == order["version"]
    assert main.store._updated_at[draft_id] == touched_at
    assert draft_id not in main.store._sales_state
    stale = client.put(url + "/details", headers=headers(), json={"expected_version": order["version"] + 1, **order["quote_details"]})
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "stale_version"
    assert client.post(url + "/quote.pdf", headers=headers()).status_code == 200
    generated = client.get(url, headers=headers()).json()
    immutable = client.put(url + "/details", headers=headers(), json={"expected_version": generated["version"], **generated["quote_details"]})
    assert immutable.status_code == 409
    assert immutable.json()["detail"]["code"] == "immutable_quote"


def test_concurrent_identical_details_saves_do_not_conflict(client):
    order = draft(client, quantity=1)
    url = f"/api/draft-orders/{order['draft_order_id']}/details"
    body = {"expected_version": order["version"], **order["quote_details"]}
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: client.put(url, headers=headers(), json=body), range(2)))
    assert [response.status_code for response in responses] == [200, 200]
    assert [response.json()["version"] for response in responses] == [order["version"], order["version"]]


def test_identical_details_in_postgres_lock_do_not_write_state_or_timestamps(monkeypatch):
    from types import SimpleNamespace
    statements = []
    header = {"draft_order_id": "draft-no-op", "account_id": "acct-riverfront", "status": "saved",
              "subtotal": 0, "grand_total": 0, "quote_id": None, "owner_email": "seller@example.com", "version": 4}
    state = {"quote_details": {"quote_name": "Kept name"}}
    class Connection:
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def transaction(self): return self
        def cursor(self): return self
        def execute(self, statement, params=None):
            statements.append((statement, params))
            self.row = header if statement.startswith("SELECT * FROM draft_orders") else {"payload": state}
        def fetchone(self): return self.row
        def fetchall(self): return []
    monkeypatch.setattr(lakebase, "_connect", lambda: Connection())
    store = SimpleNamespace(_to_order=lakebase.LakebaseDraftOrderStore._to_order)
    repository = sales.SalesRepository(store)
    repository.update_details("draft-no-op", sales.DetailsUpdate(expected_version=4, quote_name="Kept name"))
    assert any("draft_orders" in sql and "FOR UPDATE" in sql for sql, _ in statements)
    assert all(sql.startswith("SELECT") for sql, _ in statements)
    with pytest.raises(HTTPException) as error:
        repository.update_details("draft-no-op", sales.DetailsUpdate(expected_version=3, quote_name="Kept name"))
    assert error.value.status_code == 409
    assert all(sql.startswith("SELECT") for sql, _ in statements)
    repository.update_details("draft-no-op", sales.DetailsUpdate(expected_version=4, quote_name="Changed name"))
    writes = [(sql, params) for sql, params in statements if not sql.startswith("SELECT")]
    assert len(writes) == 2
    assert writes[-1][0].startswith("UPDATE draft_orders")
    assert writes[-1][1][0] == 5


def test_archived_account_blocks_commercial_work_but_keeps_history_and_outcomes(client):
    account = client.post("/api/accounts", headers=headers("manager@example.com"),
                          json={"account_name": "Archived commercial guard", "segment": "enterprise"}).json()
    created = client.post("/api/draft-orders", headers=headers(), json={"account_id": account["account_id"],
        "line_items": [{"sku": "SENSOR-IO-20", "title": "Sensor", "category": "imaging", "quantity": 1, "unit_price": 4416}]}).json()
    source_url = f"/api/draft-orders/{created['draft_order_id']}"
    assert client.post(source_url + "/quote.pdf", headers=headers()).status_code == 200
    generated = client.get(source_url, headers=headers()).json()
    revision = client.post(source_url + "/revisions", headers=headers(), json={}).json()
    url = f"/api/draft-orders/{revision['draft_order_id']}"
    before = main.store.get(revision["draft_order_id"])
    archive = client.patch(f"/api/accounts/{account['account_id']}", headers=headers(),
                           json={"expected_version": account["version"], "archived": True})
    assert archive.status_code == 200
    mutations = [
        ("POST", "/api/draft-orders", {"account_id": account["account_id"]}),
        ("POST", source_url + "/revisions", {}),
        ("PATCH", url, {"expected_version": revision["version"], "line_items": revision["line_items"]}),
        ("PUT", url + "/details", {"expected_version": revision["version"], "quote_name": "Blocked"}),
        ("POST", "/api/quote/add-line", {"draft_order_id": revision["draft_order_id"], "sku": "SENSOR-IO-20", "expected_version": revision["version"]}),
        ("POST", "/api/quote/set-price", {"draft_order_id": revision["draft_order_id"], "sku": "SENSOR-IO-20", "unit_price": 4416, "expected_version": revision["version"]}),
        ("POST", url + "/undo-agent-edit", {"expected_version": revision["version"], "idempotency_key": "archive-undo"}),
        ("POST", url + "/quote.pdf", None),
        ("POST", "/api/cpq/quote-drafts", {"draft_order_id": revision["draft_order_id"]}),
        ("POST", url + "/approval-requests", {"expected_version": revision["version"]}),
    ]
    for method, path, body in mutations:
        result = client.request(method, path, headers=headers(), json=body)
        assert result.status_code == 409, (method, path, result.text)
        assert result.json()["detail"]["code"] == "account_archived", (method, path, result.text)
        assert "Restore" in result.json()["detail"]["message"]
    assert main.store.get(revision["draft_order_id"]) == before
    assert client.get(url, headers=headers()).status_code == 200
    assert client.get(source_url + "/quote.pdf", headers=headers()).status_code == 200
    accepted = client.post(source_url + "/customer-status", headers=headers(), json={
        "expected_version": generated["version"], "status": "accepted", "po_reference": "ARCHIVED-PO-1"})
    assert accepted.status_code == 200, accepted.text
    assert client.get(source_url + "/handoff", headers=headers()).json()["po_reference"] == "ARCHIVED-PO-1"
    restored = client.patch(f"/api/accounts/{account['account_id']}", headers=headers(), json={
        "expected_version": archive.json()["version"], "archived": False})
    assert restored.status_code == 200
    repriced = client.post("/api/quote/set-price", headers=headers(), json={
        "draft_order_id": revision["draft_order_id"], "sku": "SENSOR-IO-20", "unit_price": 4416, "expected_version": revision["version"]})
    assert repriced.status_code == 200
    assert repriced.json()["line_items"][0]["recommended_price"] == 4416


def test_archived_accounts_cannot_fall_back_to_default_pricing_or_approve(client):
    from server.databricks_api import build_catalog_line, reprice_catalog_line
    order = request_approval(client, draft(client))
    assert client.patch("/api/accounts/acct-riverfront", headers=headers(),
                        json={"expected_version": 0, "archived": True}).status_code == 200
    for price in (lambda: build_catalog_line("SENSOR-IO-20", quantity=1, account_id="acct-riverfront"),
                  lambda: reprice_catalog_line("SENSOR-IO-20", unit_price=4560, quantity=1, account_id="acct-riverfront")):
        with pytest.raises(HTTPException) as error:
            price()
        assert error.value.status_code == 409
        assert error.value.detail["code"] == "account_archived"
    decision = decide(client, order)
    assert decision.status_code == 409
    assert decision.json()["detail"]["code"] == "account_archived"
    current = client.get(f"/api/draft-orders/{order['draft_order_id']}", headers=headers()).json()
    assert current["approval"]["can_request"] is False
    assert current["approval"]["can_decide"] is False


def test_archive_during_pdf_preparation_rejects_commit_with_restore_instruction(client):
    order = draft(client, quantity=1)
    actor = ActorContext("seller@example.com", "seller", True, ("seller",), "app")
    prepared, payload = main._prepare_quote_payload(order["draft_order_id"], actor, "seller")
    assert client.patch("/api/accounts/acct-riverfront", headers=headers(),
                        json={"expected_version": 0, "archived": True}).status_code == 200
    with pytest.raises(HTTPException) as error:
        main._commit_quote(prepared, payload)
    assert error.value.status_code == 409
    assert error.value.detail["code"] == "account_archived"
    assert main.store.get(order["draft_order_id"]).status == "draft"


@pytest.mark.parametrize("approved", [False, True])
def test_generated_approval_projection_keeps_frozen_policy_evidence(client, approved):
    order = draft(client, quantity=20 if approved else 1)
    if approved:
        order = request_approval(client, order)
        assert decide(client, order).status_code == 200
    url = f"/api/draft-orders/{order['draft_order_id']}"
    assert client.post(url + "/quote.pdf", headers=headers()).status_code == 200
    generated = client.get(url, headers=headers()).json()
    frozen = generated["approval"]
    policy = main.store.get_admin_settings()
    policy.behavior.approval_threshold = 1_000_000 if approved else 1000
    main.store.save_admin_settings(policy, updated_by="manager@example.com")
    assert client.patch("/api/accounts/acct-riverfront", headers=headers(),
                        json={"expected_version": 0, "primary_contact_name": "Later contact"}).status_code == 200
    read = client.get(url, headers=headers()).json()
    assert read["approval"] == frozen
    assert frozen["status"] == ("approved" if approved else "not_required")
    assert frozen["required_role"] == ("vp" if approved else None)
    assert frozen["can_request"] is False and frozen["can_decide"] is False
    history = client.get("/api/history", headers=headers()).json()["items"]
    assert next(row for row in history if row["draft_order_id"] == order["draft_order_id"])["approval"] == frozen
    assert main._quote_lifecycle_state(main.store.get(order["draft_order_id"]))["approval"] == frozen
