"""Invocation completion survives a retry without repeating CPQ side effects."""

from __future__ import annotations

import copy
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from server import lakebase
from server.models import ConversationTurn
from server.state import DraftConflict, DraftOrderStore


class _Database:
    """Small transactional SQL fake exercising the actual Lakebase methods."""

    def __init__(self):
        self.data = {
            "drafts": {"draft-a": {"version": 0}, "draft-b": {"version": 0}},
            "results": {}, "revisions": {}, "latest": {}, "turns": {},
            "threads": {}, "genie": {},
        }
        self.in_transaction = False
        self.fail_result_insert = False
        self.statements = []
        self.connections = 0

    def connect(self):
        self.connections += 1
        return _Connection(self)


class _Connection:
    def __init__(self, database):
        self.database = database

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    @contextmanager
    def transaction(self):
        assert not self.database.in_transaction
        previous = copy.deepcopy(self.database.data)
        self.database.in_transaction = True
        try:
            yield
        except BaseException:
            self.database.data = previous
            raise
        finally:
            self.database.in_transaction = False

    def cursor(self):
        return _Cursor(self.database)


class _Cursor:
    def __init__(self, database):
        self.database = database
        self.rows = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, query, params):
        sql = " ".join(query.split())
        db = self.database
        data = db.data
        db.statements.append((sql, params, db.in_transaction))
        self.rows = []
        if sql.startswith("SELECT version FROM draft_orders"):
            assert db.in_transaction and sql.endswith("FOR UPDATE")
            row = data["drafts"].get(params[0])
            self.rows = [copy.deepcopy(row)] if row else []
        elif sql.startswith("SELECT 1 FROM draft_orders"):
            self.rows = [{"?column?": 1}] if params[0] in data["drafts"] else []
        elif sql.startswith("SELECT event, payload") and "FROM agent_invocation_results" in sql:
            row = data["results"].get(tuple(params))
            self.rows = [copy.deepcopy(row)] if row else []
        elif sql.startswith("SELECT COALESCE(max(revision), 0)"):
            self.rows = [{"revision": max(
                (row["payload"]["revision"] for row in data["revisions"].values()
                 if row["draft_order_id"] == params[0]), default=0,
            )}]
        elif sql.startswith("INSERT INTO recommendation_revisions"):
            assert db.in_transaction
            rec_id, draft_id, _, _, payload = params
            if rec_id in data["revisions"]:
                raise lakebase.psycopg.errors.UniqueViolation("Recommendation ID is in use")
            data["revisions"][rec_id] = {
                "draft_order_id": draft_id, "payload": copy.deepcopy(payload.obj),
            }
        elif sql.startswith("INSERT INTO recommendations"):
            assert db.in_transaction
            data["latest"][params[0]] = copy.deepcopy(params[1].obj)
        elif sql.startswith("INSERT INTO conversations"):
            assert db.in_transaction
            data["turns"].setdefault(params[0], []).append({"role": params[1], "content": params[2],
                "thread_id": params[3], "author_email": params[4], "author_role": params[5], "author_name": params[6]})
        elif sql.startswith("DELETE FROM conversations"):
            assert db.in_transaction
            data["turns"][params[0]] = data["turns"].get(params[0], [])[-params[2]:]
        elif sql.startswith("UPDATE draft_orders SET genie_conversation_id"):
            assert db.in_transaction
            data["drafts"][params[1]]["genie_conversation_id"] = params[0]
        elif sql.startswith("UPDATE draft_orders SET updated_at"):
            assert db.in_transaction
        elif sql.startswith("INSERT INTO agent_invocation_results"):
            assert db.in_transaction
            if db.fail_result_insert:
                raise RuntimeError("Interrupted before result commit")
            draft_id, invocation_id, event, payload, thread_id = params
            data["results"][(draft_id, invocation_id)] = {
                "event": event, "payload": copy.deepcopy(payload.obj), "thread_id": thread_id,
            }
        elif sql.startswith("SELECT role, content FROM conversations"):
            rows = [row for row in data["turns"].get(params[0], []) if row.get("thread_id") == params[1]]
            if "DESC LIMIT" in sql:
                rows = list(reversed(rows))[:params[2]]
            self.rows = [{"role": row["role"], "content": row["content"]} for row in rows]
        elif sql.startswith("SELECT genie_conversation_id FROM draft_orders"):
            self.rows = [copy.deepcopy(data["drafts"][params[0]])]
        elif sql.startswith("INSERT INTO conversation_threads"):
            tid, draft = params[0], params[-1]
            data["threads"].setdefault(tid, {"thread_id": tid, "draft_order_id": draft,
                "latest_recommendation_id": data["latest"].get(draft, {}).get("recommendation_id"),
                "legacy_recommendation": copy.deepcopy(data["latest"].get(draft))})
        elif sql.startswith("UPDATE conversations SET thread_id"):
            for row in data["turns"].get(params[1], []):
                if row.get("thread_id") is None:
                    row["thread_id"] = params[0]
        elif sql.startswith("UPDATE agent_invocation_results SET thread_id"):
            for (draft, _), row in data["results"].items():
                if draft == params[1] and row.get("thread_id") is None:
                    row["thread_id"] = params[0]
        elif sql.startswith("SELECT thread_id FROM conversation_threads"):
            row = data["threads"].get(params[1])
            self.rows = [{"thread_id": params[1]}] if row and row["draft_order_id"] == params[0] else []
        elif sql.startswith("UPDATE conversation_threads SET updated_at"):
            assert data["threads"][params[-1]]["draft_order_id"] == params[-2]
        elif sql.startswith("UPDATE conversation_threads SET latest_recommendation_id"):
            row = data["threads"][params[2]]
            assert row["draft_order_id"] == params[1]
            row.update(latest_recommendation_id=params[0], legacy_recommendation=None)
        elif sql.startswith("INSERT INTO thread_genie_context"):
            data["genie"][(params[0], params[1])] = params[2]
        elif sql.startswith("SELECT genie_conversation_id FROM thread_genie_context"):
            value = data["genie"].get(tuple(params))
            self.rows = [{"genie_conversation_id": value}] if value else []
        elif sql.startswith("SELECT payload FROM recommendation_revisions"):
            if "recommendation_id = %s" in sql:
                row = data["revisions"].get(params[1])
                self.rows = [copy.deepcopy(row)] if row and row["draft_order_id"] == params[0] else []
            else:
                rows = [row for row in data["revisions"].values() if row["draft_order_id"] == params[0]]
                self.rows = sorted(copy.deepcopy(rows), key=lambda row: row["payload"]["revision"], reverse=True)[:1]
        elif sql.startswith("SELECT payload FROM recommendations"):
            row = data["latest"].get(params[0])
            self.rows = [{"payload": copy.deepcopy(row)}] if row else []
        else:
            raise AssertionError(f"Unexpected SQL: {sql}")

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None

    def fetchall(self):
        rows, self.rows = self.rows, []
        return rows


@pytest.fixture(params=["memory", "postgres"])
def backend(request, monkeypatch):
    if request.param == "memory":
        store = DraftOrderStore()
        draft_a = store.create("account-a").draft_order_id
        draft_b = store.create("account-b").draft_order_id
        return SimpleNamespace(store=store, first=draft_a, second=draft_b, database=None)
    database = _Database()
    monkeypatch.setattr(lakebase, "_connect", database.connect)
    return SimpleNamespace(
        store=lakebase.LakebaseDraftOrderStore(), first="draft-a", second="draft-b", database=database,
    )


def _turns(text="Review this quote"):
    return [
        ConversationTurn(role="user", content=text),
        ConversationTurn(role="assistant", content="Reviewed the current quote."),
    ]


@pytest.mark.parametrize("event", ["conversation", "plan", "recommendation"])
def test_retry_after_lost_response_reuses_original_result_and_history(backend, event):
    store, draft = backend.store, backend.first
    payload = {"answer": "Original result", "items": []}
    first = store.commit_agent_result(
        draft, "invocation-1", event, payload, _turns(),
        draft_version=7, genie_conversation_id="genie_agent_mode:original",
    )
    # The process can lose its response after the database commit. A recovered
    # invocation must retain the original canonical payload, even if rerun output differs.
    repeated = store.commit_agent_result(
        draft, "invocation-1", "conversation", {"answer": "New model output"},
        _turns("Do not append this again"), genie_conversation_id="genie_agent_mode:replacement",
    )
    assert repeated == first
    assert store.get_agent_result(draft, "invocation-1") == first
    assert store.get_conversation(draft) == _turns()
    assert store.get_genie_conversation_id(draft) == "genie_agent_mode:original"
    assert payload == {"answer": "Original result", "items": []}


def test_recommendation_result_is_canonical_and_keeps_captured_draft_version(backend):
    store, draft = backend.store, backend.first
    first = store.commit_agent_result(draft, "first", "recommendation", {"items": []}, _turns())
    assert first["payload"]["recommendation_id"].startswith("rec-")
    assert first["payload"]["revision"] == 1
    assert first["payload"]["draft_version"] == 0
    second = store.commit_agent_result(
        draft, "second", "recommendation", {"recommendation_id": "rec-explicit", "items": []},
        _turns(), draft_version=9,
    )
    assert second["payload"]["recommendation_id"] == "rec-explicit"
    assert second["payload"]["revision"] == 2
    assert second["payload"]["draft_version"] == 9
    assert store.get_latest_recommendation(draft) == second["payload"]
    assert store.get_recommendation(draft, first["payload"]["recommendation_id"]) == first["payload"]
    assert store.get_agent_result(draft, "first") == first


def test_results_and_returned_values_cannot_cross_draft_or_mutate_stored_data(backend):
    store = backend.store
    first = store.commit_agent_result(
        backend.first, "same-invocation", "conversation", {"answer": {"text": "Account A"}}, _turns(),
    )
    assert store.get_agent_result(backend.second, "same-invocation") is None
    second = store.commit_agent_result(
        backend.second, "same-invocation", "conversation", {"answer": {"text": "Account B"}}, _turns(),
    )
    first["payload"]["answer"]["text"] = "Changed locally"
    assert store.get_agent_result(backend.first, "same-invocation")["payload"]["answer"]["text"] == "Account A"
    second["payload"]["answer"]["text"] = "Changed locally"
    assert store.get_agent_result(backend.second, "same-invocation")["payload"]["answer"]["text"] == "Account B"


def test_recommendation_id_conflict_does_not_append_turns_or_result(backend):
    store = backend.store
    store.commit_agent_result(
        backend.first, "first", "recommendation", {"recommendation_id": "rec-shared"}, _turns(),
    )
    with pytest.raises(DraftConflict):
        store.commit_agent_result(
            backend.second, "second", "recommendation", {"recommendation_id": "rec-shared"}, _turns(),
            genie_conversation_id="genie_agent_mode:not-committed",
        )
    assert store.get_agent_result(backend.second, "second") is None
    assert store.get_conversation(backend.second) == []
    assert store.get_genie_conversation_id(backend.second) is None


def test_invalid_or_missing_draft_commit_has_no_partial_side_effects(backend):
    store, draft = backend.store, backend.first
    with pytest.raises(KeyError):
        store.get_agent_result("missing-draft", "invocation-1")
    with pytest.raises(KeyError):
        store.commit_agent_result("missing-draft", "invocation-1", "conversation", {}, _turns())
    with pytest.raises(ValueError, match="negative"):
        store.commit_agent_result(draft, "invalid", "recommendation", {}, _turns(), draft_version=-1)
    with pytest.raises(ValueError, match="Unsupported"):
        store.commit_agent_result(draft, "invalid", "error", {}, _turns())
    assert store.get_conversation(draft) == []
    assert store.get_agent_result(draft, "invalid") is None


def test_full_history_is_retained_while_model_context_can_be_bounded(backend):
    store, draft = backend.store, backend.first
    for number in range(8):
        store.commit_agent_result(
            draft, f"run-{number}", "conversation", {"answer": str(number)},
            [*_turns(str(number)), ConversationTurn(role="assistant", content="   ")],
        )
    history = store.get_conversation(draft)
    assert len(history) == 16
    assert history[0].content == "0"
    assert len(store.get_conversation(draft, limit=12)) == 12
    assert store.get_conversation(draft, limit=12)[0].content == "2"
    store.commit_agent_result(draft, "run-0", "conversation", {}, _turns("Retry"))
    assert store.get_conversation(draft) == history


def test_postgres_failure_before_result_insert_rolls_back_all_cpq_effects(monkeypatch):
    database = _Database()
    monkeypatch.setattr(lakebase, "_connect", database.connect)
    store = lakebase.LakebaseDraftOrderStore()
    previous = copy.deepcopy(database.data)
    database.fail_result_insert = True
    with pytest.raises(RuntimeError, match="Interrupted"):
        store.commit_agent_result(
            "draft-a", "run-1", "recommendation", {"items": []}, _turns(),
            genie_conversation_id="genie_agent_mode:original",
        )
    assert database.data == previous
    assert database.connections == 1
    assert all(in_transaction for _, _, in_transaction in database.statements)
    database.fail_result_insert = False
    first = store.commit_agent_result("draft-a", "run-1", "recommendation", {"items": []}, _turns())
    assert first["payload"]["revision"] == 1
    assert len(store.get_conversation("draft-a")) == 2


def test_concurrent_in_memory_retries_make_only_one_commit():
    store = DraftOrderStore()
    draft = store.create("account-a").draft_order_id
    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(
            lambda _: store.commit_agent_result(draft, "same-run", "recommendation", {}, _turns()),
            range(20),
        ))
    assert all(result == results[0] for result in results)
    assert results[0]["payload"]["revision"] == 1
    assert len(store.get_conversation(draft)) == 2


def test_deleting_in_memory_draft_removes_its_invocation_results():
    store = DraftOrderStore()
    draft = store.create("account-a").draft_order_id
    store.commit_agent_result(draft, "run-1", "conversation", {}, [])
    store.delete_draft(draft)
    assert not any(key[0] == draft for key in store._agent_results)


def test_result_table_is_created_before_legacy_alter_migrations():
    assert lakebase._SCHEMA_SQL.index("CREATE TABLE IF NOT EXISTS agent_invocation_results") < lakebase._SCHEMA_SQL.index("ALTER TABLE")
    assert "PRIMARY KEY (draft_order_id, invocation_id)" in lakebase._SCHEMA_SQL
