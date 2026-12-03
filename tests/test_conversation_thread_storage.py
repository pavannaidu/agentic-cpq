"""Thread persistence semantics; optional PostgreSQL migration is rollback-only."""
from __future__ import annotations

import ast
from contextlib import contextmanager
import copy
import os
from pathlib import Path
import uuid

import pytest

from server import lakebase
from server.conversation_threads import legacy_thread_id
from server.models import ConversationTurn
from server.state import DraftConflict, DraftOrderStore


def turns(text):
    return [ConversationTurn(role="user",content=text),ConversationTurn(role="assistant",content="Answer "+text)]


def exercise_threads(store, first, second, quote_state):
    """Same shared quote across two real actors; no impersonated identity context."""
    before=quote_state(first)
    default=store.resolve_conversation_thread(first)
    assert default==legacy_thread_id(first)
    listed=store.list_conversation_threads(first)
    assert len(listed)==1 and listed[0]["thread_id"]==default
    alice=store.create_conversation_thread(first,"alice@example.invalid")
    bob=store.create_conversation_thread(first,"bob@example.invalid")
    a,b=alice["thread_id"],bob["thread_id"]
    assert a!=b and a!=default
    assert alice["created_by"]=="alice@example.invalid"
    assert store.get_conversation(first,thread_id=a)==[]
    assert store.get_thread_recommendation(first,a)=={}
    assert store.get_genie_conversation_id(first,thread_id=a,view_role="seller") is None
    store.append_conversation_turns(first,turns("Review scope"),thread_id=a,
        author_email="Alice@Example.Invalid",author_role="seller",author_name="Alice")
    store.append_conversation_turns(first,turns("Reviewer follow-up"),thread_id=a,
        author_email="bob@example.invalid",author_role="manager",author_name="Bob")
    page=store.get_thread_messages(first,a)
    assert [m["author_email"] for m in page["messages"]]==["alice@example.invalid",None,"bob@example.invalid",None]
    assert [m["author_role"] for m in page["messages"]]==["seller",None,"manager",None]
    assert store.get_conversation(first,thread_id=b)==[]
    # A fresh thread never inherits a previous role's upstream Genie context.
    store.set_genie_conversation_id(first,"alice-seller",thread_id=a,view_role="seller")
    store.set_genie_conversation_id(first,"bob-manager",thread_id=a,view_role="manager")
    assert store.get_genie_conversation_id(first,thread_id=a,view_role="seller")=="alice-seller"
    assert store.get_genie_conversation_id(first,thread_id=a,view_role="manager")=="bob-manager"
    assert store.get_genie_conversation_id(first,thread_id=a,view_role="vp") is None
    assert store.get_genie_conversation_id(first,thread_id=b,view_role="seller") is None
    # Assistant-only persistence has no proposed title; the nullable SQL value
    # must still have a concrete type and must not rename the empty thread.
    store.append_conversation_turns(first,[ConversationTurn(role="assistant",content="Shared review note")],thread_id=b)
    assert store.get_conversation_thread(first,b)["title"]=="New thread"
    # Retain >12 messages; limit applies only when preparing model context.
    store.append_conversation_turns(first,[ConversationTurn(role="user",content=f"Detail {i}") for i in range(120)],
        thread_id=a,author_email="alice@example.invalid",author_role="seller")
    assert len(store.get_conversation(first,thread_id=a))==124
    assert len(store.get_conversation(first,thread_id=a,limit=12))==12
    seen=[];cursor=None
    for _ in range(10):
        page=store.get_thread_messages(first,a,limit=50,before_id=cursor)
        seen=page["messages"]+seen
        if not page["has_more"]:
            break
        cursor=page["next_before_id"]
    else:
        raise AssertionError("Message paging did not finish within 10 pages.")
    assert len(seen)==124 and len({m["id"] for m in seen})==124
    assert seen[0]["content"]=="Review scope" and seen[-1]["content"]=="Detail 119"
    # Foreign quote/thread/message cursors are rejected at storage boundary too.
    foreign=store.create_conversation_thread(second,"alice@example.invalid")["thread_id"]
    for operation in (
        lambda:store.resolve_conversation_thread(second,a),
        lambda:store.get_thread_messages(first,foreign),
        lambda:store.append_conversation_turns(second,turns("foreign"),thread_id=a),
        lambda:store.list_conversation_threads(first,before_thread_id=foreign),
        lambda:store.get_thread_messages(first,b,before_id=seen[0]["id"]),
    ):
        with pytest.raises(KeyError):
            operation()
    # Transcript updates and thread creation leave the commercial record alone.
    assert quote_state(first)==before
    # Canonical results remain captured to their originating thread across retry.
    result=store.commit_agent_result(first,"run-a","conversation",{"answer":"Original"},turns("Result"),
        thread_id=a,author_email="alice@example.invalid",author_role="seller")
    count=len(store.get_conversation(first,thread_id=a))
    assert store.commit_agent_result(first,"run-a","conversation",{"answer":"Retry"},turns("Retry"),thread_id=a)==result
    assert len(store.get_conversation(first,thread_id=a))==count
    assert store.get_agent_result(first,"run-a",thread_id=a)==result
    with pytest.raises(DraftConflict,match="another conversation thread"):
        store.commit_agent_result(first,"run-a","conversation",{},[],thread_id=b)
    with pytest.raises(DraftConflict,match="another conversation thread"):
        store.get_agent_result(first,"run-a",thread_id=b)
    # New recommendations stay in their thread. Legacy empty capture stays empty.
    rec=store.set_latest_recommendation(first,{"summary":"Bob option"},thread_id=b)
    assert store.get_thread_recommendation(first,b)==rec
    assert store.get_thread_recommendation(first,default)=={}
    assert store.get_thread_recommendation(first,a)=={}
    newer=store.commit_agent_result(first,"run-rec","recommendation",{"summary":"Alice option"},[],thread_id=a)
    assert store.get_thread_recommendation(first,a)==newer["payload"]
    assert store.get_thread_recommendation(first,b)==rec
    assert quote_state(first)==before
    # Thread lists use keyset pagination rather than silently truncating at 50.
    for _ in range(54):
        store.create_conversation_thread(first,"alice@example.invalid")
    ids=[];cursor=None
    for _ in range(10):
        rows=store.list_conversation_threads(first,limit=20,before_thread_id=cursor)
        ids.extend(row["thread_id"] for row in rows)
        if len(rows)<20:
            break
        cursor=rows[-1]["thread_id"]
    else:
        raise AssertionError("Thread paging did not finish within 10 pages.")
    assert len(ids)==57 and len(set(ids))==57
    return {"thread_count":len(ids),"retained_message_count":count,"checks":"passed"}


def test_memory_threads_shared_history_paging_and_isolation():
    store=DraftOrderStore()
    first=store.create("account-one",owner_email="alice@example.invalid").draft_order_id
    second=store.create("account-two",owner_email="bob@example.invalid").draft_order_id
    def state(did):
        return store.get(did).model_dump(),store._updated_at[did]
    exercise_threads(store,first,second,state)


def test_memory_legacy_authors_unknown_and_old_genie_is_not_reused():
    store=DraftOrderStore();did=store.create("account").draft_order_id
    store._conversation[did]=turns("Old retained exchange")
    store._genie_conversation_ids[did]="unknown-old-role"
    # Simulate the old quote-global recommendation before any thread existed.
    store._recommendations["old-rec"]={"recommendation_id":"old-rec","summary":"Earlier option"}
    store._latest_recommendation_id[did]="old-rec"
    tid=store.resolve_conversation_thread(did)
    meta=store.get_conversation_thread(did,tid)
    assert meta["title"]=="Earlier conversation" and meta["created_by"] is None
    assert all(m["author_email"] is None and m["author_role"] is None for m in store.get_thread_messages(did,tid)["messages"])
    assert store.get_genie_conversation_id(did,thread_id=tid,view_role="seller") is None
    assert store.get_genie_conversation_id(did,thread_id=tid,view_role="manager") is None
    fresh=store.create_conversation_thread(did,"alice@example.invalid")["thread_id"]
    store.set_latest_recommendation(did,{"summary":"Fresh option"},thread_id=fresh)
    assert store.get_thread_recommendation(did,tid)["recommendation_id"]=="old-rec"
    assert store.resolve_conversation_thread(did)==tid
    assert len(store.get_conversation(did,thread_id=tid))==2


def test_memory_delete_draft_cascades_threads_and_context():
    store=DraftOrderStore();did=store.create("account").draft_order_id
    tid=store.create_conversation_thread(did,"alice@example.invalid")["thread_id"]
    store.append_conversation_turns(did,turns("message"),thread_id=tid)
    store.set_genie_conversation_id(did,"genie",thread_id=tid)
    store.commit_agent_result(did,"run","conversation",{},[],thread_id=tid)
    store.delete_draft(did)
    assert tid not in store._threads.threads and tid not in store._threads.messages
    assert not store._threads.genie and not store._threads.result_threads


class _BorrowedConnection:
    def __init__(self,conn):self.conn=conn
    def __enter__(self):return self
    def __exit__(self,*_):return False
    def transaction(self):return self.conn.transaction()
    def cursor(self):return self.conn.cursor()


def run_postgres_thread_lifecycle(conn,monkeypatch,legacy_schema_sql=None):
    """Use one caller-owned outer transaction; never commit or close it."""
    schema="thread_test_"+uuid.uuid4().hex[:16]
    conn.execute(f'CREATE SCHEMA "{schema}"')
    conn.execute(f'SET LOCAL search_path="{schema}",public')
    if legacy_schema_sql is None:
        # Earliest relevant legacy shape; new migrations install every other table.
        legacy_schema_sql="""
CREATE TABLE draft_orders(draft_order_id TEXT PRIMARY KEY,account_id TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'draft',
 subtotal NUMERIC NOT NULL DEFAULT 0,grand_total NUMERIC NOT NULL DEFAULT 0,quote_id TEXT,
 owner_email TEXT NOT NULL DEFAULT '',version BIGINT NOT NULL DEFAULT 0,revision_number BIGINT NOT NULL DEFAULT 1,
 parent_draft_order_id TEXT,source_quote_id TEXT,genie_conversation_id TEXT,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),updated_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE conversations(id BIGSERIAL PRIMARY KEY,draft_order_id TEXT NOT NULL REFERENCES draft_orders ON DELETE CASCADE,
 role TEXT NOT NULL,content TEXT NOT NULL,created_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE recommendations(draft_order_id TEXT PRIMARY KEY REFERENCES draft_orders ON DELETE CASCADE,payload JSONB NOT NULL,
 updated_at TIMESTAMPTZ NOT NULL DEFAULT now());
"""
    conn.execute(legacy_schema_sql,prepare=False)
    conn.execute("INSERT INTO draft_orders(draft_order_id,account_id,genie_conversation_id) VALUES('legacy','legacy-account','unknown-old-role')")
    conn.execute("INSERT INTO conversations(draft_order_id,role,content) VALUES('legacy','user','Historical request'),('legacy','assistant','Historical answer')")
    conn.execute("INSERT INTO recommendations(draft_order_id,payload) VALUES('legacy','{\"recommendation_id\":\"legacy-option\",\"summary\":\"Legacy\"}')")
    conn.execute(lakebase._SCHEMA_SQL,prepare=False)
    # Idempotence and migrated manifest, without production writes.
    conn.execute(lakebase._SCHEMA_SQL,prepare=False)
    monkeypatch.setattr(lakebase,"_APP_SCHEMA",schema)
    monkeypatch.setattr(lakebase,"_connect",lambda:_BorrowedConnection(conn))
    assert lakebase._missing_schema_objects(conn.cursor())==[]
    store=lakebase.LakebaseDraftOrderStore()
    tid=store.resolve_conversation_thread("legacy")
    page=store.get_thread_messages("legacy",tid)
    assert len(page["messages"])==2
    assert all(m["author_email"] is None and m["author_role"] is None for m in page["messages"])
    assert store.get_conversation_thread("legacy",tid)["title"]=="Earlier conversation"
    assert store.get_genie_conversation_id("legacy",thread_id=tid,view_role="seller") is None
    fresh=store.create_conversation_thread("legacy","bob@example.invalid")["thread_id"]
    store.set_latest_recommendation("legacy",{"summary":"Fresh"},thread_id=fresh)
    assert store.get_thread_recommendation("legacy",tid)["summary"]=="Legacy"
    assert store.resolve_conversation_thread("legacy")==tid
    first=store.create("account-one",owner_email="alice@example.invalid").draft_order_id
    second=store.create("account-two",owner_email="bob@example.invalid").draft_order_id
    def quote_state(did):
        return conn.execute("SELECT version,updated_at,status,subtotal,grand_total FROM draft_orders WHERE draft_order_id=%s",(did,)).fetchone()
    report=exercise_threads(store,first,second,quote_state)
    store.delete_draft(first)
    assert conn.execute("SELECT count(*) AS n FROM conversation_threads WHERE draft_order_id=%s",(first,)).fetchone()["n"]==0
    assert conn.execute("SELECT count(*) AS n FROM conversations WHERE draft_order_id=%s",(first,)).fetchone()["n"]==0
    assert conn.execute("SELECT count(*) AS n FROM agent_invocation_results WHERE draft_order_id=%s",(first,)).fetchone()["n"]==0
    return {"schema":schema,"legacy_messages_preserved":2,"legacy_authors":"unknown","migration_idempotent":True,**report}


def test_postgres_migration_and_lifecycle_rollback_only(monkeypatch):
    dsn=os.environ.get("CONVERSATION_THREAD_TEST_DSN")
    if not dsn:
        pytest.skip("Set CONVERSATION_THREAD_TEST_DSN for isolated rollback-only PostgreSQL test.")
    import psycopg
    from psycopg.rows import dict_row
    baseline=os.environ.get("CONVERSATION_THREAD_TEST_BASELINE")
    ddl=None
    if baseline:
        tree=ast.parse(Path(baseline).read_text())
        ddl=next(ast.literal_eval(node.value) for node in tree.body if isinstance(node,ast.Assign)
                 and any(isinstance(target,ast.Name) and target.id=="_SCHEMA_SQL" for target in node.targets))
    conn=psycopg.connect(dsn,autocommit=False,row_factory=dict_row)
    try:
        run_postgres_thread_lifecycle(conn,monkeypatch,ddl)
    finally:
        conn.rollback();conn.close()
