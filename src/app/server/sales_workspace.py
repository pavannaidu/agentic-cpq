"""App-owned customer and sales lifecycle records, with memory/Postgres parity.

Reference accounts remain read-only. Commercial writes share the draft lock used
by line edits and PDF commits; approvals never grant authority to a client role.
"""
from __future__ import annotations

import copy
import hashlib
import json
import uuid
from contextlib import contextmanager
from datetime import UTC, date, datetime
from typing import Any, Callable, Literal

from fastapi import HTTPException, Request
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .models import DraftLineItem, DraftOrder
from .state import DraftConflict


class QuoteDetails(BaseModel):
    model_config = ConfigDict(extra="forbid", str_max_length=4000)
    quote_name: str = ""
    project_reference: str = ""
    customer_reference: str = ""
    contact_name: str = ""
    contact_email: str = ""
    contact_phone: str = ""
    bill_to: str = ""
    ship_to: str = ""
    valid_until: str = ""
    requested_delivery: str = ""
    payment_terms: str = ""
    notes: str = ""

    @field_validator("valid_until", "requested_delivery")
    @classmethod
    def valid_date(cls, value: str) -> str:
        if value:
            date.fromisoformat(value)
        return value


class DetailsUpdate(QuoteDetails):
    expected_version: int = Field(ge=0)
    view_role: str = "seller"


class ApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=0)
    note: str = Field(default="", max_length=4000)
    view_role: str = "seller"


class ApprovalDecision(ApprovalRequest):
    decision: Literal["approved", "rejected", "changes_requested"]
    decision_role: Literal["manager", "vp"]


class CustomerStatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=0)
    status: Literal["sent", "accepted", "declined"]
    po_reference: str = Field(default="", max_length=240)
    view_role: str = "seller"


class AccountContact(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, str_max_length=320)
    name: str = Field(min_length=1, max_length=240)
    email: str = ""
    phone: str = ""
    title: str = ""
    is_primary: bool = False


class AccountSite(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, str_max_length=2000)
    name: str = Field(min_length=1, max_length=240)
    address: str = ""
    is_primary: bool = False


class AccountProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, str_max_length=4000)
    website: str = ""
    description: str = ""
    notes: str = ""
    specialty: str = ""
    business_type: str = ""
    preferred_payment_terms: str = ""


class AccountWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", str_max_length=4000)
    account_id: str | None = None
    account_name: str | None = Field(default=None, min_length=1, max_length=240)
    name: str | None = Field(default=None, min_length=1, max_length=240)
    industry: str | None = None
    segment: Literal["growth", "mid-market", "enterprise"] | None = None
    region: str | None = None
    city: str | None = None
    state: str | None = None
    relationship_status: Literal["prospect", "customer"] | None = None
    primary_contact_name: str | None = None
    primary_contact_email: str | None = None
    primary_contact_phone: str | None = None
    billing_address: str | None = None
    shipping_address: str | None = None
    site_name: str | None = None
    contacts: list[AccountContact] | None = Field(default=None, max_length=50)
    sites: list[AccountSite] | None = Field(default=None, max_length=50)
    profile: AccountProfile | None = None
    archived: bool | None = None
    expected_version: int | None = Field(default=None, ge=0)


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sales_accounts (
    account_id TEXT PRIMARY KEY,
    name_key TEXT NOT NULL UNIQUE,
    payload JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS sales_order_state (
    draft_order_id TEXT PRIMARY KEY REFERENCES draft_orders(draft_order_id) ON DELETE CASCADE,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS sales_approval_requests (
    request_id TEXT PRIMARY KEY,
    draft_order_id TEXT NOT NULL REFERENCES draft_orders(draft_order_id) ON DELETE CASCADE,
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS sales_approval_requests_draft ON sales_approval_requests(draft_order_id);
"""

_store_provider: Callable[[], Any] | None = None


def configure_store(provider: Callable[[], Any]) -> None:
    global _store_provider
    _store_provider = provider


def repository(store: Any | None = None) -> "SalesRepository":
    if store is None:
        if _store_provider is None:
            raise RuntimeError("Sales workspace store is not configured.")
        store = _store_provider()
    return SalesRepository(store)


def now() -> str:
    return datetime.now(UTC).isoformat()


def fail(code: str, message: str, status: int = 409, **extra: Any) -> None:
    raise HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def merge_accounts(rows: list[dict[str, Any]], *, include_archived: bool = False) -> list[dict[str, Any]]:
    overlays = repository().accounts() if _store_provider is not None else []
    combined = {str(row["account_id"]): copy.deepcopy(row) for row in rows}
    for overlay in overlays:
        key = overlay["account_id"]
        combined[key] = {**combined.get(key, {}), **overlay}
    return sorted(
        [row for row in combined.values() if include_archived or not row.get("archived")],
        key=lambda row: str(row.get("name", "")).casefold(),
    )


def account_snapshot(account_id: str) -> dict[str, Any]:
    from . import lakebase
    account = next((row for row in merge_accounts(lakebase.get_accounts(), include_archived=True)
                    if row["account_id"] == account_id), None)
    if account is None:
        fail("account_not_found", "Account not found.", 404)
    return jsonable_encoder(account)


def ensure_active_account(account_id: str, *, account: dict[str, Any] | None = None) -> dict[str, Any]:
    account = account if account is not None else account_snapshot(account_id)
    if account.get("archived"):
        fail("account_archived", "Restore this account before creating or changing commercial quote work.")
    return account


def required_role(order: DraftOrder, threshold: float) -> str | None:
    if order.grand_total > threshold:
        return "vp"
    return "manager" if any(line.approval_required for line in order.line_items) else None


def commercial_snapshot(order: DraftOrder, details: dict[str, Any], account: dict[str, Any]) -> dict[str, Any]:
    return {"draft_order_id": order.draft_order_id, "draft_version": order.version,
            "revision_number": order.revision_number, "account": copy.deepcopy(account),
            "quote_details": QuoteDetails.model_validate(details).model_dump(),
            "line_items": [line.model_dump(mode="json") for line in order.line_items],
            "grand_total": order.grand_total}


def digest(snapshot: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


class SalesRepository:
    def __init__(self, store: Any):
        self.store = store
        self.memory = hasattr(store, "_orders")
        if self.memory:
            # Store construction is process-local; setdefault also tolerates test stores.
            for key in ("_sales_accounts", "_sales_state", "_sales_approvals"):
                if not hasattr(store, key):
                    setattr(store, key, {})

    def accounts(self) -> list[dict[str, Any]]:
        if self.memory:
            return copy.deepcopy(list(self.store._sales_accounts.values()))
        from .lakebase import _connect
        with _connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT payload FROM sales_accounts")
            return [row["payload"] for row in cur.fetchall()]

    def write_account(self, request: AccountWrite, actor: Any, base_rows: list[dict[str, Any]], account_id: str | None = None) -> dict[str, Any]:
        values = request.model_dump(exclude_unset=True, exclude_none=True)
        if "segment" in values and not actor.can_manage:
            fail("forbidden_segment", "Manager or VP access is required to change the pricing segment.", 403)
        rows = {row["account_id"]: row for row in merge_accounts(base_rows, include_archived=True)}
        creating = account_id is None
        key = account_id or values.pop("account_id", None) or f"acct-{uuid.uuid4().hex[:12]}"
        values.pop("account_id", None)
        expected = values.pop("expected_version", None)
        if not creating and expected is None:
            fail("expected_version_required", "Account edits require expected_version.", 422)
        name = values.pop("account_name", None) or values.get("name")
        if name:
            values["name"] = name.strip()
        existing = rows.get(key)
        if creating and existing:
            fail("duplicate_account", "This account already exists.", account_id=key)
        if not creating and not existing:
            fail("account_not_found", "Account not found.", 404)
        record = {"account_id": key, "name": "", "segment": "mid-market", "installed_base": [],
                  "relationship_status": "prospect", "archived": False, **(existing or {}), **values}
        if creating:
            record.update(source="app", account_record_type="operational_account")
        if not str(record.get("name", "")).strip():
            fail("account_name_required", "An account name is required.", 422)
        name_key = str(record["name"]).strip().casefold()
        for other in rows.values():
            if other["account_id"] != key and str(other.get("name", "")).strip().casefold() == name_key:
                fail("duplicate_account", "An account with this name already exists.", account_id=other["account_id"])
        def prepare(current: dict[str, Any] | None) -> dict[str, Any]:
            if creating and current:
                fail("duplicate_account", "This account already exists.", account_id=key)
            version = int((current or existing or {}).get("version", 0))
            if expected is not None and version != expected:
                fail("stale_version", "The account changed. Reload before saving.")
            if creating or record.get("account_record_type") == "operational_account":
                stored = record
            else:
                # Source-account overlays own only fields explicitly edited in
                # this application. Fresh synced commercial facts keep flowing.
                editable = set(AccountWrite.model_fields) - {"expected_version", "account_id", "account_name"}
                stored = {key: value for key, value in (current or {}).items() if key in editable}
                stored.update(values, account_id=key)
            result = jsonable_encoder({**stored, "version": version + 1, "updated_by": actor.email, "updated_at": now()})
            if "name" in result:
                result["account_name"] = result["name"]
            return result
        if self.memory:
            with self.store._lock:
                # Repeat uniqueness under the same lock as account writes.
                for other in self.store._sales_accounts.values():
                    if other["account_id"] != key and str(other.get("name", "")).strip().casefold() == name_key:
                        fail("duplicate_account", "An account with this name already exists.", account_id=other["account_id"])
                result = prepare(self.store._sales_accounts.get(key))
                self.store._sales_accounts[key] = result
                return copy.deepcopy({**record, **result})
        from .lakebase import _connect, Jsonb
        import psycopg
        try:
            with _connect() as conn, conn.transaction(), conn.cursor() as cur:
                self._account_lock(cur, key)
                cur.execute("SELECT payload FROM sales_accounts WHERE account_id = %s FOR UPDATE", (key,))
                row = cur.fetchone()
                result = prepare(row["payload"] if row else None)
                cur.execute("INSERT INTO sales_accounts(account_id,name_key,payload) VALUES(%s,%s,%s) "
                            "ON CONFLICT(account_id) DO UPDATE SET name_key=EXCLUDED.name_key,payload=EXCLUDED.payload,updated_at=now()",
                            (key, name_key, Jsonb(result)))
            return {**record, **result}
        except psycopg.errors.UniqueViolation as exc:
            raise HTTPException(409, detail={"code": "duplicate_account", "message": "An account with this name already exists."}) from exc

    @staticmethod
    def _account_lock(cur: Any, account_id: str) -> None:
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"cpq-account:{account_id}",))

    def state(self, draft_id: str) -> dict[str, Any]:
        if self.memory:
            return copy.deepcopy(self.store._sales_state.get(draft_id, {}))
        from .lakebase import _connect
        with _connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT payload FROM sales_order_state WHERE draft_order_id=%s", (draft_id,))
            row = cur.fetchone()
            return row["payload"] if row else {}

    @contextmanager
    def locked(self, draft_id: str, expected_version: int | None = None, *, editable: bool = True, skip_unchanged: bool = False):
        if self.memory:
            with self.store._lock:
                order = self.store._orders[draft_id].model_copy(deep=True)
                self._check(order, expected_version, editable)
                if editable:
                    ensure_active_account(order.account_id)
                state = copy.deepcopy(self.store._sales_state.get(draft_id, {}))
                before_state = copy.deepcopy(state) if skip_unchanged else None
                yield order, state, None
                if skip_unchanged and order == self.store._orders[draft_id] and state == before_state:
                    return
                self.store._orders[draft_id] = order
                self.store._sales_state[draft_id] = copy.deepcopy(state)
                self.store._touch(draft_id)
            return
        from .lakebase import _connect, _LINE_COLUMNS, Jsonb
        with _connect() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute("SELECT * FROM draft_orders WHERE draft_order_id=%s FOR UPDATE", (draft_id,))
            header = cur.fetchone()
            if header is None:
                raise KeyError(draft_id)
            cur.execute(f"SELECT {', '.join(_LINE_COLUMNS)} FROM draft_line_items WHERE draft_order_id=%s ORDER BY position", (draft_id,))
            order = self.store._to_order(header, cur.fetchall())
            self._check(order, expected_version, editable)
            if editable:
                self._check_account_snapshot(ensure_active_account(order.account_id), cur)
            cur.execute("SELECT payload FROM sales_order_state WHERE draft_order_id=%s FOR UPDATE", (draft_id,))
            row = cur.fetchone()
            state = copy.deepcopy(row["payload"] if row else {})
            before_order = order.model_copy(deep=True) if skip_unchanged else None
            before_state = copy.deepcopy(state) if skip_unchanged else None
            yield order, state, cur
            if skip_unchanged and order == before_order and state == before_state:
                return
            cur.execute("INSERT INTO sales_order_state(draft_order_id,payload) VALUES(%s,%s) ON CONFLICT(draft_order_id) DO UPDATE SET payload=EXCLUDED.payload,updated_at=now()", (draft_id, Jsonb(state)))
            cur.execute("UPDATE draft_orders SET version=%s,status=%s,updated_at=now() WHERE draft_order_id=%s", (order.version, order.status, draft_id))

    @staticmethod
    def _check(order: DraftOrder, expected: int | None, editable: bool) -> None:
        if editable and order.status == "quote-created":
            fail("immutable_quote", "Generated quotes are immutable. Create a revision before making changes.")
        if expected is not None and order.version != expected:
            fail("stale_version", f"Draft version {expected} is stale; current version is {order.version}.")

    def update_details(self, draft_id: str, request: DetailsUpdate) -> None:
        values = request.model_dump(exclude={"expected_version", "view_role"})
        with self.locked(draft_id, request.expected_version, skip_unchanged=True) as (order, state, _cur):
            if QuoteDetails.model_validate(state.get("quote_details", {})).model_dump() == values:
                return
            state["quote_details"] = values
            if values.get("quote_name", "").strip() and order.status == "draft":
                order.status = "saved"
            order.version += 1

    def copy_details(self, source: str, destination: str) -> None:
        details = self.state(source).get("quote_details", {})
        with self.locked(destination) as (_order, state, _cur):
            state["quote_details"] = copy.deepcopy(details)

    def approval(self, order: DraftOrder, actor: Any | None = None, *, view_role: str | None = None, state: dict[str, Any] | None = None, account: dict[str, Any] | None = None, threshold: float | None = None) -> dict[str, Any]:
        state = self.state(order.draft_order_id) if state is None else state
        if order.status == "quote-created" and order.quote_id:
            try:
                payload = self.store.get_quote(order.quote_id)
            except KeyError:
                payload = {}
            evidence = payload.get("approval_evidence")
            if not isinstance(evidence, dict) and payload.get("quote_document", {}).get("pricing_controls", {}).get("approval_status") == "clear":
                evidence = {"status": "not_required", "required_role": None}
            if isinstance(evidence, dict):
                frozen = {"status": "not_required", "required_role": None, "request_id": None,
                          "request_note": "", **{key: None for key in ("requested_at", "requested_by", "decided_at", "decided_by", "decision_role", "decision_note", "snapshot_digest")}}
                frozen.update({key: copy.deepcopy(evidence[key]) for key in frozen if key in evidence})
                return {**frozen, "can_request": False, "can_decide": False}
        if threshold is None:
            threshold = self.store.get_admin_settings().behavior.approval_threshold
        role = required_role(order, threshold)
        request = state.get("approval", {})
        if order.status == "quote-created" and request:
            role = request.get("required_role")
        status = request.get("status", "not_requested" if role else "not_required")
        current_account = account or account_snapshot(order.account_id)
        account_active = not current_account.get("archived")
        if request and order.status != "quote-created":
            snapshot = commercial_snapshot(order, state.get("quote_details", {}), current_account)
            if request.get("snapshot_digest") != digest(snapshot) or request.get("required_role") != role:
                status = "stale"
        allowed = getattr(actor, "allowed_views", ())
        return {"status": status, "required_role": role, "request_id": request.get("request_id"),
                "can_request": bool(account_active and role and order.line_items and order.status != "quote-created"
                                    and status in {"not_requested", "stale", "rejected", "changes_requested"}),
                "can_decide": bool(account_active and status == "pending" and role in allowed
                                   and (view_role is None or view_role == role)),
                "request_note": request.get("note", ""),
                **{key: request.get(key) for key in ("requested_at", "requested_by", "decided_at", "decided_by", "decision_role", "decision_note", "snapshot_digest")}}

    def enrich(self, order: DraftOrder, actor: Any | None = None, *, view_role: str | None = None) -> DraftOrder:
        state = self.state(order.draft_order_id)
        result = order.model_copy(deep=True)
        result.quote_details = QuoteDetails.model_validate(state.get("quote_details", {})).model_dump()
        result.approval = self.approval(order, actor, view_role=view_role, state=state)
        for key, default in (("customer_status", "not_sent"), ("po_reference", ""), ("customer_status_at", None)):
            setattr(result, key, state.get(key, default))
        return result

    def _put_request(self, request: dict[str, Any], cur: Any = None) -> None:
        if self.memory:
            self.store._sales_approvals[request["request_id"]] = copy.deepcopy(request)
        else:
            from .lakebase import Jsonb
            cur.execute("INSERT INTO sales_approval_requests(request_id,draft_order_id,payload) VALUES(%s,%s,%s) ON CONFLICT(request_id) DO UPDATE SET payload=EXCLUDED.payload", (request["request_id"], request["draft_order_id"], Jsonb(request)))

    def request_approval(self, draft_id: str, request: ApprovalRequest, actor: Any, *, canonical_lines: list[DraftLineItem] | None = None, account: dict[str, Any] | None = None) -> None:
        account = account or account_snapshot(self.store.get(draft_id).account_id)
        threshold = self.store.get_admin_settings().behavior.approval_threshold
        with self.locked(draft_id, request.expected_version, skip_unchanged=True) as (order, state, cur):
            self._check_account_snapshot(account, cur)
            refreshed = canonical_lines is not None and canonical_lines != order.line_items
            if refreshed:
                order.line_items = copy.deepcopy(canonical_lines)
                self.store._recalculate(order)
                order.version += 1
                if cur is not None:
                    cur.execute("DELETE FROM draft_line_items WHERE draft_order_id=%s", (draft_id,))
                    self.store._write_lines(cur, draft_id, canonical_lines)
                    cur.execute("UPDATE draft_orders SET subtotal=%s,grand_total=%s WHERE draft_order_id=%s", (order.subtotal, order.grand_total, draft_id))
            role = required_role(order, threshold)
            if not order.line_items:
                fail("approval_not_required", "This quote does not require approval.")
            if not role:
                if refreshed:
                    state.pop("approval", None)
                    return
                fail("approval_not_required", "This quote does not require approval.")
            snapshot = commercial_snapshot(order, state.get("quote_details", {}), account)
            previous = state.get("approval", {})
            matching_request = previous.get("snapshot_digest") == digest(snapshot) and previous.get("required_role") == role
            if matching_request and previous.get("status") == "approved":
                return
            if matching_request and previous.get("status") == "pending":
                fail("approval_already_pending", "This quote already has a pending approval request.")
            record = {"request_id": f"approval-{uuid.uuid4().hex[:16]}", "draft_order_id": draft_id,
                      "account_id": order.account_id, "account_name": account.get("name", ""),
                      "quote_name": state.get("quote_details", {}).get("quote_name", ""), "total": order.grand_total,
                      "required_role": role, "status": "pending", "requested_at": now(), "requested_by": actor.email,
                      "note": request.note, "draft_version": order.version, "snapshot_digest": digest(snapshot), "snapshot": snapshot}
            state["approval"] = record
            self._put_request(record, cur)

    def requests(self) -> list[dict[str, Any]]:
        if self.memory:
            return copy.deepcopy(list(self.store._sales_approvals.values()))
        from .lakebase import _connect
        with _connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT payload FROM sales_approval_requests ORDER BY created_at DESC")
            return [row["payload"] for row in cur.fetchall()]

    def decide(self, request_id: str, request: ApprovalDecision, actor: Any) -> str:
        if request.decision_role not in actor.allowed_views:
            fail("forbidden_role", "The signed-in user is not authorized for this decision role.", 403)
        record = next((row for row in self.requests() if row["request_id"] == request_id), None)
        if record is None:
            fail("approval_not_found", "Approval request not found.", 404)
        draft_id = record["draft_order_id"]
        account = account_snapshot(record["account_id"])
        threshold = self.store.get_admin_settings().behavior.approval_threshold
        with self.locked(draft_id, request.expected_version) as (order, state, cur):
            current = state.get("approval", {})
            if current.get("request_id") != request_id or current.get("status") != "pending":
                fail("stale_approval", "This approval request is no longer pending.")
            self._check_account_snapshot(account, cur)
            if current.get("snapshot_digest") != digest(commercial_snapshot(order, state.get("quote_details", {}), account)) or current.get("required_role") != required_role(order, threshold):
                fail("stale_approval", "The commercial quote changed. Request approval again.")
            if request.decision_role != current["required_role"]:
                fail("forbidden_role", f"This request requires the {current['required_role']} role.", 403)
            current.update(status=request.decision, decided_at=now(), decided_by=actor.email,
                           decision_role=request.decision_role, decision_note=request.note)
            state["approval"] = current
            self._put_request(current, cur)
        return draft_id

    def _check_account_snapshot(self, snapshot: dict[str, Any], cur: Any = None) -> None:
        key = snapshot["account_id"]
        if self.memory:
            overlay = self.store._sales_accounts.get(key)
        else:
            self._account_lock(cur, key)
            cur.execute("SELECT payload FROM sales_accounts WHERE account_id=%s", (key,))
            row = cur.fetchone()
            overlay = row["payload"] if row else None
        if int((overlay or {}).get("version", 0)) != int(snapshot.get("version", 0)):
            if overlay and overlay.get("archived"):
                ensure_active_account(key, account=overlay)
            fail("stale_approval", "The account changed while the commercial quote was being saved.")
        if overlay and overlay.get("archived"):
            ensure_active_account(key, account=overlay)

    def customer_status(self, draft_id: str, request: CustomerStatusUpdate, actor: Any) -> None:
        with self.locked(draft_id, request.expected_version, editable=False) as (order, state, _cur):
            if order.status != "quote-created" or not order.quote_id:
                fail("quote_not_generated", "Generate the quote before recording a customer outcome.")
            state.update(customer_status=request.status, po_reference=request.po_reference,
                         customer_status_at=now(), customer_status_by=actor.email)
            state.setdefault("customer_status_audit", []).append({"status": request.status, "po_reference": request.po_reference, "at": state["customer_status_at"], "actor_email": actor.email})
            order.version += 1


def validate_quote_commit(store: Any, order: DraftOrder, payload: dict[str, Any], *, state: dict[str, Any] | None = None, cur: Any = None, threshold: float | None = None, behavior: dict[str, Any] | None = None) -> None:
    """Called inside the canonical store lock/transaction, immediately before commit."""
    if "commercial_snapshot" not in payload:
        # Direct legacy store clients predate sales approvals; API always supplies it.
        return
    if behavior is None:
        behavior = store._admin_settings.behavior.model_dump(mode="json")
    if payload.get("approval_policy") != behavior:
        raise DraftConflict("The approval policy changed while the PDF was being generated. Review this quote again.")
    repo = repository(store)
    if state is None:
        if repo.memory:
            state = store._sales_state.get(order.draft_order_id, {})
        else:
            cur.execute("SELECT payload FROM sales_order_state WHERE draft_order_id=%s FOR UPDATE", (order.draft_order_id,))
            row = cur.fetchone()
            state = row["payload"] if row else {}
    account = payload["commercial_snapshot"]["account"]
    repo._check_account_snapshot(account, cur)
    snapshot = commercial_snapshot(order, state.get("quote_details", {}), account)
    if digest(snapshot) != digest(payload["commercial_snapshot"]):
        raise DraftConflict("The commercial quote changed while the PDF was being committed.")
    if threshold is None:
        threshold = store._admin_settings.behavior.approval_threshold
    role = required_role(order, threshold)
    approval = state.get("approval", {})
    if role and not (approval.get("status") == "approved" and approval.get("required_role") == role
                     and approval.get("snapshot_digest") == digest(snapshot)
                     and approval.get("decision_role") == role):
        raise DraftConflict(f"A matching {role} approval is required before generating this quote.")


def install_routes(app: Any, *, actor_for: Callable, owned_order: Callable, order_payload: Callable, canonicalize_lines: Callable) -> None:
    from fastapi import Request
    from fastapi.responses import JSONResponse
    from . import lakebase
    from .redaction import redact_line_items_for_view

    @app.post("/api/accounts")
    def create_account(request: AccountWrite, http_request: Request):
        actor = actor_for(http_request)
        return repository().write_account(request, actor, lakebase.get_accounts())

    @app.patch("/api/accounts/{account_id}")
    def edit_account(account_id: str, request: AccountWrite, http_request: Request):
        actor = actor_for(http_request)
        return repository().write_account(request, actor, lakebase.get_accounts(), account_id)

    def response(draft_id: str, actor: Any, view: str):
        return order_payload(owned_order(draft_id, actor), view, actor.email)

    @app.get("/api/draft-orders/{draft_order_id}/details")
    def get_details(draft_order_id: str, http_request: Request, view_role: str = "seller"):
        actor = actor_for(http_request)
        return response(draft_order_id, actor, actor.authorize_view(view_role))

    @app.put("/api/draft-orders/{draft_order_id}/details")
    def put_details(draft_order_id: str, request: DetailsUpdate, http_request: Request, view_role: str = "seller"):
        actor = actor_for(http_request)
        view = actor.authorize_view(request.view_role or view_role)
        owned_order(draft_order_id, actor)
        repository().update_details(draft_order_id, request)
        return response(draft_order_id, actor, view)

    @app.post("/api/draft-orders/{draft_order_id}/approval-requests")
    def request_approval(draft_order_id: str, request: ApprovalRequest, http_request: Request, view_role: str = "seller"):
        actor = actor_for(http_request)
        view = actor.authorize_view(request.view_role or view_role)
        order = owned_order(draft_order_id, actor)
        account = account_snapshot(order.account_id)
        try:
            lines = canonicalize_lines(order.line_items, account_id=order.account_id)
        except ValueError as exc:
            raise HTTPException(400, detail=str(exc)) from exc
        repository().request_approval(draft_order_id, request, actor, canonical_lines=lines, account=account)
        return response(draft_order_id, actor, view)

    @app.get("/api/approval-requests")
    def approval_queue(http_request: Request, view_role: str = "manager", status: str = "pending"):
        actor = actor_for(http_request)
        view = actor.authorize_view(view_role)
        if view not in {"manager", "vp"}:
            fail("forbidden_role", "Manager or VP access is required to view the approval queue.", 403)
        repo = repository()
        items = []
        for row in repo.requests():
            order = repo.store.get(row["draft_order_id"])
            effective = repo.approval(order, actor, view_role=view)
            if effective["request_id"] != row["request_id"]:
                continue
            if row["required_role"] != view or (status and effective["status"] != status):
                continue
            item = {key: value for key, value in row.items() if key != "snapshot"}
            item.update(status=effective["status"], can_decide=effective["can_decide"])
            items.append(item)
        return {"items": sorted(items, key=lambda row: row["requested_at"], reverse=True), "allowed_roles": list(actor.allowed_views)}

    @app.post("/api/approval-requests/{request_id}/decision")
    def approval_decision(request_id: str, request: ApprovalDecision, http_request: Request):
        actor = actor_for(http_request)
        view = actor.authorize_view(request.view_role)
        if view != request.decision_role:
            fail("forbidden_role", "Select the matching reviewer role before recording an approval decision.", 403)
        draft_id = repository().decide(request_id, request, actor)
        return response(draft_id, actor, view)

    @app.post("/api/draft-orders/{draft_order_id}/customer-status")
    def update_customer_status(draft_order_id: str, request: CustomerStatusUpdate, http_request: Request, view_role: str = "seller"):
        actor = actor_for(http_request)
        view = actor.authorize_view(request.view_role or view_role)
        owned_order(draft_order_id, actor)
        repository().customer_status(draft_order_id, request, actor)
        return response(draft_order_id, actor, view)

    @app.get("/api/draft-orders/{draft_order_id}/handoff")
    def handoff(draft_order_id: str, http_request: Request):
        actor = actor_for(http_request)
        order = owned_order(draft_order_id, actor)
        repo = repository()
        state = repo.state(draft_order_id)
        if order.status != "quote-created" or not order.quote_id or state.get("customer_status") != "accepted":
            fail("quote_not_accepted", "Only an accepted generated quote can be handed off.")
        payload = repo.store.get_quote(order.quote_id)
        snapshot = payload.get("commercial_snapshot", {})
        lines = snapshot.get("line_items", [line.model_dump(mode="json") for line in order.line_items])
        public_lines = redact_line_items_for_view({"line_items": lines}, "seller")["line_items"]
        result = {"quote_id": order.quote_id, "draft_order_id": draft_order_id,
                  "revision_number": order.revision_number, "account": payload.get("account_snapshot", {}),
                  "quote_details": payload.get("quote_details", {}), "line_items": public_lines,
                  "grand_total": snapshot.get("grand_total", order.grand_total),
                  "approval": payload.get("approval_evidence", {}), "customer_status": "accepted",
                  "po_reference": state.get("po_reference", ""), "accepted_at": state.get("customer_status_at"),
                  "accepted_by": state.get("customer_status_by")}
        return JSONResponse(result, headers={"Content-Disposition": f'attachment; filename="handoff-{order.quote_id}.json"', "Cache-Control": "no-store"})
