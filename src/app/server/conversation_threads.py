"""Shared quote conversation threads, separate from bounded model context.

HTTP authorization remains at the quote boundary. These helpers validate every
thread/cursor against its draft and never change commercial quote state.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from hashlib import sha256
import uuid
from typing import Any

from .models import ConversationTurn


def legacy_thread_id(draft_order_id: str) -> str:
    return "thread-legacy-" + sha256(draft_order_id.encode()).hexdigest()[:32]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Any) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else value


def _limit(value: int, *, maximum: int = 101) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise ValueError(f"Page size must be between 1 and {maximum}.")
    return value


def _role(value: str) -> str:
    if value not in {"seller", "manager", "vp"}:
        raise ValueError("A valid conversation view role is required.")
    return value


def _author(email=None, role=None, name=None) -> dict[str, str | None]:
    email = str(email or "").strip().casefold() or None
    return {"author_email": email, "author_role": _role(role) if email and role else None,
            "author_name": str(name or "").strip() or None if email else None}


def _metadata(row: dict[str, Any]) -> dict[str, Any]:
    return {key: _iso(row.get(key)) for key in
            ("thread_id", "draft_order_id", "title", "created_by", "created_at", "updated_at", "message_count")}


def _message(row: dict[str, Any]) -> dict[str, Any]:
    return {key: _iso(row.get(key)) for key in ("id", "thread_id", "draft_order_id", "role", "content",
            "created_at", "author_email", "author_role", "author_name")}


class MemoryThreads:
    """All methods ending in _locked require the parent store lock."""
    def __init__(self, store):
        self.store = store
        self.threads: dict[str, dict[str, Any]] = {}
        self.messages: dict[str, list[dict[str, Any]]] = {}
        self.genie: dict[tuple[str, str], str] = {}
        self.result_threads: dict[tuple[str, str], str] = {}
        self.recommendations: dict[str, dict[str, Any]] = {}
        self.next_message_id = 1

    def resolve_locked(self, draft_id, thread_id=None):
        if draft_id not in self.store._orders:
            raise KeyError(draft_id)
        if thread_id is not None:
            row = self.threads.get(thread_id)
            if row is None or row["draft_order_id"] != draft_id:
                raise KeyError(thread_id)
            return thread_id
        tid = legacy_thread_id(draft_id)
        if tid not in self.threads:
            prior = self.store._conversation.get(draft_id, [])
            stamp = self.store._updated_at.get(draft_id) or _now()
            self.threads[tid] = {"thread_id": tid, "draft_order_id": draft_id,
                "title": "Earlier conversation" if prior else "New thread", "created_by": None,
                "created_at": stamp, "updated_at": stamp}
            self.messages[tid] = []
            prior_id = self.store._latest_recommendation_id.get(draft_id)
            self.recommendations[tid] = copy.deepcopy(self.store._recommendations.get(prior_id or "", {}))
            self.append_locked(draft_id, tid, prior, preserve_title=True)
            self.store._conversation[draft_id] = []
            for key in self.store._agent_results:
                if key[0] == draft_id:
                    self.result_threads.setdefault(key, tid)
        return tid

    def metadata_locked(self, draft_id, tid):
        tid = self.resolve_locked(draft_id, tid)
        return _metadata({**self.threads[tid], "message_count": len(self.messages[tid])})

    def create_locked(self, draft_id, actor_email):
        self.resolve_locked(draft_id)
        actor = str(actor_email or "").strip().casefold()
        if not actor:
            raise ValueError("A signed-in thread creator is required.")
        tid, stamp = "thread-" + uuid.uuid4().hex, _now()
        self.threads[tid] = {"thread_id": tid, "draft_order_id": draft_id, "title": "New thread",
                            "created_by": actor, "created_at": stamp, "updated_at": stamp}
        self.messages[tid] = []
        return self.metadata_locked(draft_id, tid)

    def list_locked(self, draft_id, limit=50, before_thread_id=None):
        self.resolve_locked(draft_id)
        limit = _limit(limit)
        rows = [row for row in self.threads.values() if row["draft_order_id"] == draft_id]
        if before_thread_id:
            self.resolve_locked(draft_id, before_thread_id)
            cursor = self.threads[before_thread_id]
            rows = [row for row in rows if (row["updated_at"], row["thread_id"]) <
                    (cursor["updated_at"], cursor["thread_id"])]
        rows.sort(key=lambda row: (row["updated_at"], row["thread_id"]), reverse=True)
        return [self.metadata_locked(draft_id, row["thread_id"]) for row in rows[:limit]]

    def append_locked(self, draft_id, tid, turns, *, author_email=None, author_role=None, author_name=None, preserve_title=False):
        tid = self.resolve_locked(draft_id, tid)
        author = _author(author_email, author_role, author_name)
        stamp = _now()
        added = []
        for turn in turns:
            if not turn.content.strip():
                continue
            added.append({"id": self.next_message_id, "thread_id": tid, "draft_order_id": draft_id,
                "role": turn.role, "content": turn.content, "created_at": stamp,
                **(author if turn.role == "user" else _author())})
            self.next_message_id += 1
        self.messages[tid].extend(added)
        if added:
            self.threads[tid]["updated_at"] = stamp
            first_user = next((row["content"] for row in added if row["role"] == "user"), None)
            if first_user and self.threads[tid]["title"] == "New thread" and not preserve_title:
                self.threads[tid]["title"] = " ".join(first_user.split())[:100]

    def page_locked(self, draft_id, tid, limit=50, before_id=None):
        self.resolve_locked(draft_id, tid)
        limit = _limit(limit, maximum=100)
        rows = self.messages[tid]
        if before_id is not None:
            if not any(row["id"] == before_id for row in rows):
                raise KeyError(before_id)
            rows = [row for row in rows if row["id"] < before_id]
        page = rows[-limit:]
        more = len(rows) > limit
        return {"messages": [_message(copy.deepcopy(row)) for row in page], "has_more": more,
                "next_before_id": page[0]["id"] if more else None}

    def delete_locked(self, draft_id):
        tids = {tid for tid,row in self.threads.items() if row["draft_order_id"] == draft_id}
        for tid in tids:
            self.threads.pop(tid, None); self.messages.pop(tid, None); self.recommendations.pop(tid, None)
        for key in [key for key in self.genie if key[0] in tids]:
            self.genie.pop(key, None)
        for key in [key for key in self.result_threads if key[0] == draft_id]:
            self.result_threads.pop(key, None)


class PostgresThreads:
    def __init__(self, connect):
        self.connect = connect

    def resolve(self, cur, draft_id, thread_id=None):
        cur.execute("SELECT 1 FROM draft_orders WHERE draft_order_id = %s", (draft_id,))
        if cur.fetchone() is None:
            raise KeyError(draft_id)
        if thread_id is not None:
            cur.execute("SELECT thread_id FROM conversation_threads WHERE draft_order_id = %s AND thread_id = %s",
                        (draft_id, thread_id))
            if cur.fetchone() is None:
                raise KeyError(thread_id)
            return thread_id
        tid = legacy_thread_id(draft_id)
        cur.execute("INSERT INTO conversation_threads (thread_id,draft_order_id,title,created_at,updated_at,latest_recommendation_id,legacy_recommendation) "
            "SELECT %s,d.draft_order_id,CASE WHEN EXISTS (SELECT 1 FROM conversations c WHERE c.draft_order_id=d.draft_order_id AND c.thread_id IS NULL) "
            "THEN 'Earlier conversation' ELSE 'New thread' END, "
            "COALESCE((SELECT min(created_at) FROM conversations WHERE draft_order_id=%s AND thread_id IS NULL),d.created_at), "
            "COALESCE((SELECT max(created_at) FROM conversations WHERE draft_order_id=%s AND thread_id IS NULL),d.created_at), "
            "r.payload ->> 'recommendation_id', r.payload "
            "FROM draft_orders d LEFT JOIN recommendations r ON r.draft_order_id=d.draft_order_id WHERE d.draft_order_id=%s ON CONFLICT(thread_id) DO NOTHING",
            (tid,draft_id,draft_id,draft_id))
        self.resolve(cur, draft_id, tid)
        cur.execute("UPDATE conversations SET thread_id=%s WHERE draft_order_id=%s AND thread_id IS NULL", (tid,draft_id))
        cur.execute("UPDATE agent_invocation_results SET thread_id=%s WHERE draft_order_id=%s AND thread_id IS NULL", (tid,draft_id))
        return tid

    def metadata(self, cur, draft_id, tid):
        self.resolve(cur,draft_id,tid)
        cur.execute("SELECT t.thread_id,t.draft_order_id,t.title,t.created_by,t.created_at,t.updated_at,"
                    "(SELECT count(*) FROM conversations c WHERE c.thread_id=t.thread_id AND c.draft_order_id=t.draft_order_id) AS message_count "
                    "FROM conversation_threads t WHERE t.draft_order_id=%s AND t.thread_id=%s", (draft_id,tid))
        return _metadata(cur.fetchone())

    def append(self, cur, draft_id, tid, turns, *, author_email=None, author_role=None, author_name=None):
        self.resolve(cur,draft_id,tid)
        author = _author(author_email,author_role,author_name)
        added = [turn for turn in turns if turn.content.strip()]
        for turn in added:
            values = author if turn.role == 'user' else _author()
            cur.execute("INSERT INTO conversations (draft_order_id,role,content,thread_id,author_email,author_role,author_name) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                        (draft_id,turn.role,turn.content,tid,values['author_email'],values['author_role'],values['author_name']))
        if added:
            first = next((" ".join(turn.content.split())[:100] for turn in added if turn.role=='user'),None)
            cur.execute("UPDATE conversation_threads SET updated_at=now(),title=CASE WHEN title='New thread' AND %s::TEXT IS NOT NULL THEN %s::TEXT ELSE title END "
                        "WHERE draft_order_id=%s AND thread_id=%s", (first,first,draft_id,tid))

    def genie_id(self, cur, draft_id, thread_id, view_role):
        tid = self.resolve(cur,draft_id,thread_id)
        cur.execute("SELECT genie_conversation_id FROM thread_genie_context WHERE thread_id=%s AND view_role=%s", (tid,_role(view_role)))
        row = cur.fetchone()
        if row:
            return row['genie_conversation_id']
        return None

    def set_genie(self, cur, draft_id, tid, view_role, value):
        self.resolve(cur,draft_id,tid)
        cur.execute("INSERT INTO thread_genie_context (thread_id,view_role,genie_conversation_id) VALUES(%s,%s,%s) "
                    "ON CONFLICT(thread_id,view_role) DO UPDATE SET genie_conversation_id=EXCLUDED.genie_conversation_id,updated_at=now()",
                    (tid,_role(view_role),value))

    def list(self,draft_id,limit=50,before_thread_id=None):
        limit=_limit(limit)
        with self.connect() as conn,conn.transaction(),conn.cursor() as cur:
            self.resolve(cur,draft_id)
            predicate,params='', [draft_id]
            if before_thread_id:
                self.resolve(cur,draft_id,before_thread_id)
                predicate=" AND (t.updated_at,t.thread_id) < (SELECT updated_at,thread_id FROM conversation_threads WHERE draft_order_id=%s AND thread_id=%s)"
                params.extend([draft_id,before_thread_id])
            params.append(limit)
            cur.execute("SELECT t.thread_id,t.draft_order_id,t.title,t.created_by,t.created_at,t.updated_at,"
                "(SELECT count(*) FROM conversations c WHERE c.thread_id=t.thread_id AND c.draft_order_id=t.draft_order_id) AS message_count "
                "FROM conversation_threads t WHERE t.draft_order_id=%s"+predicate+" ORDER BY t.updated_at DESC,t.thread_id DESC LIMIT %s",tuple(params))
            return [_metadata(row) for row in cur.fetchall()]

    def create(self,draft_id,actor_email):
        actor=str(actor_email or '').strip().casefold()
        if not actor:
            raise ValueError('A signed-in thread creator is required.')
        with self.connect() as conn,conn.transaction(),conn.cursor() as cur:
            self.resolve(cur,draft_id)
            tid='thread-'+uuid.uuid4().hex
            cur.execute("INSERT INTO conversation_threads (thread_id,draft_order_id,title,created_by) VALUES(%s,%s,'New thread',%s)", (tid,draft_id,actor))
            return self.metadata(cur,draft_id,tid)

    def page(self,draft_id,tid,limit=50,before_id=None):
        limit=_limit(limit,maximum=100)
        with self.connect() as conn,conn.transaction(),conn.cursor() as cur:
            self.resolve(cur,draft_id,tid)
            params=[draft_id,tid]
            predicate=''
            if before_id is not None:
                cur.execute("SELECT id FROM conversations WHERE draft_order_id=%s AND thread_id=%s AND id=%s",(draft_id,tid,before_id))
                if cur.fetchone() is None:
                    raise KeyError(before_id)
                predicate=' AND id < %s';params.append(before_id)
            params.append(limit+1)
            cur.execute("SELECT id,thread_id,draft_order_id,role,content,created_at,author_email,author_role,author_name "
                "FROM conversations WHERE draft_order_id=%s AND thread_id=%s"+predicate+" ORDER BY id DESC LIMIT %s",tuple(params))
            rows=cur.fetchall();more=len(rows)>limit;rows=list(reversed(rows[:limit]))
            return {'messages':[_message(row) for row in rows],'has_more':more,'next_before_id':rows[0]['id'] if more else None}
