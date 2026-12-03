"""Safe projection contract and optional full-rollback PostgreSQL lifecycle test.

Set QUOTE_ANALYTICS_TEST_DSN to run the integration checks. They create isolated
synthetic schemas inside one transaction and always roll everything back.
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import uuid

import pytest


_PATH = Path(__file__).resolve().parents[1] / "src/bootstrap/quote_analytics_source.py"
_SPEC = importlib.util.spec_from_file_location("quote_analytics_source", _PATH)
source = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(source)


def test_public_contract_has_only_curated_fields_and_stable_keys():
    assert set(source.PROJECTIONS) == {
        "quote_workspaces", "quote_lines", "generated_quotes", "generated_quote_lines",
        "approval_requests", "accounts",
    }
    forbidden = {"payload", "content", "supplier_cost", "gross_margin_pct", "note", "notes",
                 "snapshot", "owner_email", "requested_by", "decided_by", "confirmation_token_id"}
    for manifest in source.PROJECTIONS.values():
        assert not forbidden.intersection(manifest["columns"])
        assert set(manifest["primary_key"]).issubset(manifest["columns"])
    assert source.PROJECTIONS["generated_quote_lines"]["primary_key"] == ("quote_id", "position")


@pytest.mark.parametrize("bad_name", ["cpq;DROP SCHEMA public", "with-hyphen", "MixedCase", "", "a" * 64])
def test_schema_inputs_cannot_change_sql_scope(bad_name):
    with pytest.raises(ValueError):
        source.build_source_sql(analytics_schema=bad_name)


def test_installer_refuses_to_reuse_business_or_reference_schema():
    with pytest.raises(ValueError):
        source.build_source_sql(analytics_schema="cpq")
    with pytest.raises(ValueError):
        source.build_source_sql(analytics_schema="agentic_cpq_ref")


@pytest.fixture
def postgres_projection():
    dsn = os.environ.get("QUOTE_ANALYTICS_TEST_DSN")
    if not dsn:
        pytest.skip("Set QUOTE_ANALYTICS_TEST_DSN for the full-rollback PostgreSQL integration check.")
    import psycopg
    from psycopg.rows import dict_row
    token = uuid.uuid4().hex[:12]
    src, dst, ref = (f"qa_{kind}_{token}" for kind in ("src", "dst", "ref"))
    conn = psycopg.connect(dsn, autocommit=False, row_factory=dict_row)
    try:
        conn.execute(f"""
CREATE SCHEMA {src}; CREATE SCHEMA {ref};
CREATE TABLE {src}.draft_orders (
 draft_order_id TEXT PRIMARY KEY, account_id TEXT, status TEXT DEFAULT 'draft',
 subtotal NUMERIC DEFAULT 0, grand_total NUMERIC DEFAULT 0, quote_id TEXT,
 version BIGINT DEFAULT 0, revision_number BIGINT DEFAULT 1,
 parent_draft_order_id TEXT, source_quote_id TEXT,
 created_at TIMESTAMPTZ DEFAULT now(), updated_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE {src}.draft_line_items (
 id BIGINT PRIMARY KEY, draft_order_id TEXT REFERENCES {src}.draft_orders ON DELETE CASCADE,
 position INTEGER DEFAULT 0, sku TEXT, title TEXT, category TEXT, quantity INTEGER,
 unit_price NUMERIC, total_price NUMERIC, supplier_cost NUMERIC,
 approval_required BOOLEAN, warranty_eligible BOOLEAN, is_addon BOOLEAN, covers_sku TEXT);
CREATE TABLE {src}.sales_order_state (
 draft_order_id TEXT PRIMARY KEY REFERENCES {src}.draft_orders ON DELETE CASCADE,
 payload JSONB, updated_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE {src}.quotes (quote_id TEXT PRIMARY KEY, draft_order_id TEXT, account_id TEXT,
 payload JSONB, created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE {src}.sales_accounts (account_id TEXT PRIMARY KEY, payload JSONB);
CREATE TABLE {src}.sales_approval_requests (
 request_id TEXT PRIMARY KEY, draft_order_id TEXT REFERENCES {src}.draft_orders ON DELETE CASCADE,
 payload JSONB, created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE {ref}.accounts (account_id TEXT PRIMARY KEY, name TEXT, segment TEXT,
 city TEXT, state TEXT, region TEXT, account_record_type TEXT, archived BOOLEAN);
INSERT INTO {ref}.accounts VALUES
 ('account-1','Reference name','enterprise','Austin','TX','Central','reference_account',FALSE);
""", prepare=False)
        yield conn, src, dst, ref
    finally:
        conn.rollback()
        conn.close()


def test_postgres_projection_lifecycle_and_no_private_fields(postgres_projection):
    conn, src, dst, ref = postgres_projection
    install = source.build_source_sql(src, dst, ref)
    # Installer and backfill are idempotent without dropping source triggers.
    conn.execute(install, prepare=False)
    conn.execute(install, prepare=False)
    conn.execute(f"INSERT INTO {src}.draft_orders(draft_order_id,account_id,grand_total,subtotal) "
                 "VALUES ('draft-1','account-1',123.45,123.45)")
    state = {"quote_details": {"quote_name": "Chair upgrade", "valid_until": "2030-01-02",
                               "notes": "PRIVATE-CONTENT"},
             "customer_status": "sent", "customer_status_at": "2026-12-01T12:00:00Z",
             "approval": {"status": "approved", "snapshot": "PRIVATE-CONTENT"}}
    conn.execute(f"INSERT INTO {src}.sales_order_state(draft_order_id,payload) VALUES (%s,%s::jsonb)",
                 ("draft-1", json.dumps(state)))
    conn.execute(f"INSERT INTO {src}.draft_line_items(id,draft_order_id,sku,title,quantity,unit_price,"
                 "total_price,supplier_cost,is_addon) VALUES (101,'draft-1','SAFE-SKU','Chair',2,20,40,9999,FALSE)")
    modern_line = {"sku": "FROZEN-SKU", "title": "Frozen chair", "quantity": 2,
                   "unit_price": 20, "total_price": 40, "supplier_cost": 9999,
                   "gross_margin_pct": 99, "approval_reason": "PRIVATE-CONTENT"}
    payload = {"commercial_snapshot": {"revision_number": 4, "grand_total": 40,
                                       "line_items": [modern_line]},
               "approval_evidence": {"status": "approved", "decided_by": "PRIVATE-CONTENT"},
               "quote_document": {"equipment_lines": [{"product_code": "WRONG-LEGACY-SKU"}]}}
    conn.execute(f"INSERT INTO {src}.quotes(quote_id,draft_order_id,account_id,payload) VALUES (%s,%s,%s,%s::jsonb)",
                 ("quote-1", "draft-1", "account-1", json.dumps(payload)))
    approval = {"account_id": "account-1", "status": "pending", "required_role": "manager",
                "requested_at": "not-a-date", "decided_at": "bad-timestamp", "note": "PRIVATE-CONTENT"}
    conn.execute(f"INSERT INTO {src}.sales_approval_requests(request_id,draft_order_id,payload) "
                 "VALUES ('approval-1','draft-1',%s::jsonb)", (json.dumps(approval),))
    conn.execute(f"INSERT INTO {src}.sales_accounts VALUES ('account-1',%s::jsonb)",
                 (json.dumps({"name": "", "city": None, "archived": None,
                              "account_record_type": None, "notes": "PRIVATE-CONTENT"}),))

    header = conn.execute(f"SELECT * FROM {dst}.quote_workspaces WHERE draft_order_id='draft-1'").fetchone()
    assert header["quote_name"] == "Chair upgrade"
    assert header["customer_status"] == "sent"
    assert str(header["valid_until"]) == "2030-01-02"
    assert header["recorded_approval_status"] == "approved"
    quote = conn.execute(f"SELECT * FROM {dst}.generated_quotes WHERE quote_id='quote-1'").fetchone()
    assert quote["frozen_total"] == 40 and quote["revision_number"] == 4
    assert quote["frozen_approval_status"] == "approved"
    frozen = conn.execute(f"SELECT * FROM {dst}.generated_quote_lines WHERE quote_id='quote-1'").fetchall()
    assert len(frozen) == 1 and frozen[0]["sku"] == "FROZEN-SKU" and frozen[0]["position"] == 0
    account = conn.execute(f"SELECT * FROM {dst}.accounts WHERE account_id='account-1'").fetchone()
    assert account["name"] == "" and account["city"] is None
    assert account["archived"] is None and account["account_record_type"] is None
    assert account["segment"] == "enterprise" and account["region"] == "Central"
    request = conn.execute(f"SELECT * FROM {dst}.approval_requests WHERE request_id='approval-1'").fetchone()
    assert request["requested_at"] is not None and request["decided_at"] is None

    for table, manifest in source.PROJECTIONS.items():
        rows = conn.execute(f'SELECT * FROM {dst}."{table}"').fetchall()
        assert "PRIVATE-CONTENT" not in json.dumps(rows, default=str)
        assert all(set(row) == set(manifest["columns"]) for row in rows)
    identities = conn.execute("SELECT c.relreplident FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                              "WHERE n.nspname=%s AND c.relkind='r'", (dst,)).fetchall()
    assert len(identities) == 6 and all(row["relreplident"] == "f" for row in identities)
    # Definer functions must not be executable through PostgreSQL's PUBLIC role.
    public_functions = conn.execute("SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
                                    "CROSS JOIN LATERAL aclexplode(p.proacl) acl "
                                    "WHERE n.nspname=%s AND acl.grantee=0 AND acl.privilege_type='EXECUTE'",
                                    (dst,)).fetchall()
    assert not public_functions

    # Empty modern snapshot wins over populated legacy lines; no accidental mix.
    payload["commercial_snapshot"]["line_items"] = []
    conn.execute(f"UPDATE {src}.quotes SET payload=%s::jsonb WHERE quote_id='quote-1'", (json.dumps(payload),))
    assert conn.execute(f"SELECT count(*) AS n FROM {dst}.generated_quote_lines").fetchone()["n"] == 0
    payload.pop("commercial_snapshot")
    payload["quote_document"]["equipment_lines"] = [{"product_code": "LEGACY-SKU", "net_price": "invalid",
                                                     "extended_price": "NaN", "quantity": "bad-integer"}]
    conn.execute(f"UPDATE {src}.quotes SET payload=%s::jsonb WHERE quote_id='quote-1'", (json.dumps(payload),))
    legacy = conn.execute(f"SELECT * FROM {dst}.generated_quote_lines").fetchone()
    assert legacy["sku"] == "LEGACY-SKU" and legacy["unit_price"] is None
    assert legacy["total_price"] is None and legacy["quantity"] is None

    # App line replacement removes old physical IDs, and draft cascade deletes
    # remove all operational workspace/line/approval projections.
    conn.execute(f"DELETE FROM {src}.draft_line_items WHERE id=101")
    conn.execute(f"INSERT INTO {src}.draft_line_items(id,draft_order_id,sku) VALUES (102,'draft-1','REPLACED')")
    assert conn.execute(f"SELECT id FROM {dst}.quote_lines").fetchall() == [{"id": 102}]
    conn.execute(f"DELETE FROM {src}.draft_orders WHERE draft_order_id='draft-1'")
    for table in ("quote_workspaces", "quote_lines", "approval_requests"):
        assert conn.execute(f"SELECT count(*) AS n FROM {dst}.{table}").fetchone()["n"] == 0
    # Generated artifacts stay frozen after source draft deletion.
    assert conn.execute(f"SELECT count(*) AS n FROM {dst}.generated_quotes").fetchone()["n"] == 1
    conn.execute(f"DELETE FROM {src}.quotes WHERE quote_id='quote-1'")
    for table in ("generated_quotes", "generated_quote_lines"):
        assert conn.execute(f"SELECT count(*) AS n FROM {dst}.{table}").fetchone()["n"] == 0
    conn.execute(f"DELETE FROM {src}.sales_accounts WHERE account_id='account-1'")
    assert conn.execute(f"SELECT name FROM {dst}.accounts").fetchone()["name"] == "Reference name"

    # Existing safe table names cannot conceal raw extra fields from schema CDF.
    import psycopg
    with pytest.raises(psycopg.errors.RaiseException, match="safe column/type/key contract"):
        with conn.transaction():
            conn.execute(f"ALTER TABLE {dst}.quote_workspaces ADD COLUMN payload JSONB")
            conn.execute(install, prepare=False)
    with pytest.raises(psycopg.errors.RaiseException, match="another projection"):
        with conn.transaction():
            conn.execute(source.build_source_sql(src, dst + "_other", ref), prepare=False)
    conn.execute(install, prepare=False)
