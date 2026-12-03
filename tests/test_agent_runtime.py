"""Exercise the actual AgentKit invocation scheduler behind CPQ's adapter."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from databricks_agentkit import InvocationContext
from databricks_agentkit.runtime.types import InvocationAttemptContext

from server import agent_runtime
from server.agent_execution import current_execution
from server.auth import ActorContext, actor_from_request
from server.models import SellerQueryRequest


@pytest.fixture
def harness(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABRICKS_APP_NAME", raising=False)
    monkeypatch.setenv("DATABRICKS_AGENTBRICKS_RUNTIME_STORE_LOCAL", "true")
    monkeypatch.setenv("AGENTBRICKS_PROJECT_ROOT", str(tmp_path))
    (tmp_path / "agent.toml").write_text(
        'schema_version = 1\n[agent]\nframework = "openai"\nserver = "agentbricks"\n'
    )
    settings = SimpleNamespace(
        is_databricks_app=False,
        databricks_app_name="cpq-test",
        manager_email_allowlist=frozenset({"alice@example.invalid"}),
    )
    monkeypatch.setattr(agent_runtime, "get_settings", lambda: settings)
    state = SimpleNamespace(version=2, prepared=[], calls=[], lifecycle=[], settings=settings)

    @asynccontextmanager
    async def lifespan(_):
        state.lifecycle.append("start")
        yield
        state.lifecycle.append("stop")

    async def prepare(request, actor):
        state.prepared.append((request.query, actor.email))
        if actor.email != "alice@example.invalid":
            raise HTTPException(403, "This draft belongs to another user.")
        if request.expected_revision is not None and request.expected_revision != state.version:
            raise HTTPException(409, "The quote changed.")
        return "account-a", state.version

    async def worker(request, actor):
        state.calls.append((request, actor, current_execution()))
        yield {"event": "stage", "payload": {"label": "Checking governed data"}}
        yield {
            "event": "conversation",
            "payload": {
                "mode": "agent-conversation",
                "answer": f"Reviewed {request.draft_order_id}",
                "view_role": request.view_role,
            },
        }
        yield {"event": "done", "payload": {}}

    runtime = agent_runtime.CPQAgentRuntime(lifespan, worker, prepare)
    state.runtime = runtime

    @runtime.app.post("/cpq/query")
    async def query(request: SellerQueryRequest, http_request: Request):
        return await runtime.query(request, actor_from_request(http_request, settings))

    @runtime.app.post("/cpq/stream")
    async def stream(request: SellerQueryRequest, http_request: Request):
        return await runtime.stream(request, actor_from_request(http_request, settings))

    state.headers = {"x-forwarded-email": "alice@example.invalid"}
    state.request = {
        "query": "Review the existing quote.",
        "draft_order_id": "draft-a",
        "expected_revision": 2,
        "view_role": "seller",
    }
    return state


def test_native_invocation_reuses_original_snapshot_after_quote_changes(harness):
    run_id = str(uuid4())
    body = {"id": run_id, "input": harness.request, "session_id": "caller-controlled"}
    with TestClient(harness.runtime.app) as client:
        first = client.post("/api/invocations", json=body, headers=harness.headers)
        assert first.status_code == 200, first.text
        assert first.headers["x-agent-invocation-id"] == run_id
        harness.version = 3
        repeated = client.post("/api/invocations", json=body, headers=harness.headers)
        assert repeated.status_code == 200
        assert repeated.json() == first.json()
        changed = client.post(
            "/api/invocations",
            json={**body, "input": {**harness.request, "query": "A different request"}},
            headers=harness.headers,
        )
        assert changed.status_code == 409
        status = client.get(f"/api/invocations/{run_id}", headers=harness.headers)
        assert status.json()["output"] == first.json()["output"]
    assert len(harness.prepared) == 1
    assert len(harness.calls) == 1
    scope = harness.calls[0][2]
    assert scope.invocation_id == run_id
    assert scope.session_id.startswith("cpq-")
    assert scope.session_id != "caller-controlled"
    assert harness.lifecycle == ["start", "stop"]


def test_actor_spoof_cannot_read_or_reuse_another_users_invocation(harness):
    run_id = str(uuid4())
    body = {
        "id": run_id,
        "input": {
            "request": harness.request,
            "actor": {"email": "victim@example.invalid", "allowed_views": ["manager"]},
        },
    }
    with TestClient(harness.runtime.app) as client:
        assert client.post("/api/invocations", json=body, headers=harness.headers).status_code == 200
        assert harness.calls[0][1].email == "alice@example.invalid"
        bob = {"x-forwarded-email": "bob@example.invalid"}
        assert client.get(f"/api/invocations/{run_id}", headers=bob).status_code == 404
        assert client.get(f"/api/invocations/{run_id}/events", headers=bob).status_code == 404
        assert client.post("/api/invocations", json=body, headers=bob).status_code == 404
        assert client.post(
            "/api/invocations",
            json={"id": str(uuid4()), "input": {**harness.request, "view_role": "manager"}},
            headers=bob,
        ).status_code == 403
    assert len(harness.calls) == 1


@pytest.mark.parametrize("invalid", [{"extra": True}, {"stream": {}}, {"background": []}, {"id": "bad"}])
def test_invalid_native_transport_never_schedules_work(harness, invalid):
    with TestClient(harness.runtime.app) as client:
        response = client.post(
            "/api/invocations",
            json={"id": str(uuid4()), "input": harness.request, **invalid},
            headers=harness.headers,
        )
        assert response.status_code == 422
    assert not harness.prepared
    assert not harness.calls


def test_ui_stream_and_query_fallback_share_one_real_invocation(harness):
    run_id = str(uuid4())
    request = {**harness.request, "invocation_id": run_id}
    with TestClient(harness.runtime.app) as client:
        stream = client.post("/cpq/stream", json=request, headers=harness.headers)
        assert stream.status_code == 200
        assert stream.headers["x-agent-invocation-id"] == run_id
        assert "event: stage\n" in stream.text
        assert "event: conversation\n" in stream.text
        assert "event: done\n" in stream.text
        assert "cpq.result" not in stream.text
        harness.version = 4
        fallback = client.post("/cpq/query", json=request, headers=harness.headers)
        assert fallback.status_code == 200
        assert fallback.json()["answer"] == "Reviewed draft-a"
        stage = next(part for part in stream.text.split("\n\n") if "event: stage\n" in part)
        cursor = int(stage.splitlines()[0].removeprefix("id: "))
        replay = client.get(f"/api/invocations/{run_id}/events?after={cursor}", headers=harness.headers)
        assert replay.status_code == 200
        assert "event: stage\n" not in replay.text
        assert "event: conversation\n" in replay.text
    assert len(harness.calls) == 1


def test_seller_and_manager_use_separate_framework_sessions(harness):
    with TestClient(harness.runtime.app) as client:
        for role in ("seller", "manager"):
            response = client.post(
                "/cpq/query", json={**harness.request, "view_role": role}, headers=harness.headers
            )
            assert response.status_code == 200
    seller_scope = harness.calls[0][2]
    manager_scope = harness.calls[1][2]
    assert seller_scope.session_id != manager_scope.session_id
    assert seller_scope.actor_id == manager_scope.actor_id


def test_disconnecting_stream_does_not_cancel_the_background_worker(harness):
    async def check():
        release = asyncio.Event()
        calls = []

        async def worker(request, actor):
            calls.append(current_execution())
            yield {"event": "stage", "payload": {"label": "Started"}}
            await release.wait()
            yield {"event": "conversation", "payload": {"answer": "Finished after disconnect"}}

        harness.runtime._worker = worker
        actor = ActorContext("alice@example.invalid", "alice", True, ("seller", "manager"), "test-app")
        request = SellerQueryRequest(**harness.request, invocation_id=uuid4())
        async with harness.runtime.app.router.lifespan_context(harness.runtime.app):
            response = await harness.runtime.stream(request, actor)
            first = await anext(response.body_iterator)
            assert "event: stage" in first
            await response.body_iterator.aclose()
            release.set()
            result = await harness.runtime.query(request, actor)
            assert result["answer"] == "Finished after disconnect"
            assert len(calls) == 1

    asyncio.run(check())


def test_quiet_agent_stream_keeps_connection_alive_without_restarting_work(harness, monkeypatch):
    monkeypatch.setattr(agent_runtime, "_SSE_HEARTBEAT_SECONDS", 0)

    async def check():
        release = asyncio.Event()
        calls = []

        async def worker(request, actor):
            calls.append(current_execution())
            await release.wait()
            yield {"event": "conversation", "payload": {"answer": "Options are ready"}}
            yield {"event": "done", "payload": {}}

        harness.runtime._worker = worker
        actor = ActorContext("alice@example.invalid", "alice", True, ("seller",), "test-app")
        request = SellerQueryRequest(**harness.request, invocation_id=uuid4())
        async with harness.runtime.app.router.lifespan_context(harness.runtime.app):
            response = await harness.runtime.stream(request, actor)
            first = await anext(response.body_iterator)
            assert first == ": keep-alive\n\n"
            release.set()
            rest = "".join([chunk async for chunk in response.body_iterator])
            assert "event: conversation" in rest
            assert "Options are ready" in rest
            assert "event: done" in rest
            assert len(calls) == 1

    asyncio.run(check())


def test_deployed_startup_requires_a_persistent_runtime(harness, monkeypatch):
    monkeypatch.setenv("DATABRICKS_APP_NAME", "cpq-production")
    monkeypatch.delenv("DATABRICKS_AGENTBRICKS_RUNTIME_STORE_LOCAL", raising=False)
    with pytest.raises(RuntimeError, match="durable Agent Bricks Runtime Store"):
        with TestClient(harness.runtime.app):
            pass


def test_failure_is_persisted_without_repeating_or_exposing_internal_error(harness):
    calls = []

    async def failed(request, actor):
        calls.append(request)
        yield {"event": "stage", "payload": {"label": "Started"}}
        raise RuntimeError("private-upstream-error")

    harness.runtime._worker = failed
    request = {**harness.request, "invocation_id": str(uuid4())}
    with TestClient(harness.runtime.app) as client:
        first = client.post("/cpq/stream", json=request, headers=harness.headers)
        assert "event: error" in first.text
        assert "private-upstream-error" not in first.text
        fallback = client.post("/cpq/query", json=request, headers=harness.headers)
        assert fallback.status_code == 502
        assert "private-upstream-error" not in fallback.text
        state = client.get(f"/api/invocations/{request['invocation_id']}", headers=harness.headers)
        assert state.json()["status"] == "failed"
        assert "private-upstream-error" not in state.text
    assert len(calls) == 1


def test_recovery_reuses_completed_persisted_result(harness):
    async def check():
        actor = ActorContext("alice@example.invalid", "alice", True, ("seller", "manager"), "test-app")
        request = SellerQueryRequest(**harness.request, invocation_id=uuid4())
        async with harness.runtime.app.router.lifespan_context(harness.runtime.app):
            expected = await harness.runtime.query(request, actor)
            run_id, envelope, state = await harness.runtime._accept(request, actor)
            recovery_events = []

            async def emit(event):
                recovery_events.append(event)
                return len(recovery_events)

            context = InvocationContext(
                invocation_id=run_id,
                session_id=state.session_id,
                attempt=2,
                _attempt_context=InvocationAttemptContext(run_id, 2, _emit=emit),
            )
            actual = await harness.runtime._execute(envelope, context)
            assert actual == expected
            assert len(harness.calls) == 1
            assert recovery_events[-1]["type"] == "done"

    asyncio.run(check())


def test_thread_identity_is_part_of_trusted_sdk_and_runtime_scope(harness):
    with TestClient(harness.runtime.app) as client:
        for thread_id in ("thread-a", "thread-b"):
            response = client.post("/cpq/query", json={**harness.request, "conversation_thread_id": thread_id}, headers=harness.headers)
            assert response.status_code == 200, response.text
    first, second = [call[2] for call in harness.calls]
    assert first.session_id != second.session_id
    assert first.conversation_thread_id == "thread-a"
    assert second.conversation_thread_id == "thread-b"
    assert first.actor_email == "alice@example.invalid"


def test_canonical_thread_resolution_does_not_change_retry_input(harness):
    original_prepare = harness.runtime._prepare

    async def prepare(request, actor):
        result = await original_prepare(request, actor)
        request.conversation_thread_id = "thread-canonical"
        return result

    harness.runtime._prepare = prepare
    run_id = str(uuid4())
    body = {"id": run_id, "input": harness.request}
    with TestClient(harness.runtime.app) as client:
        first = client.post("/api/invocations", json=body, headers=harness.headers)
        assert first.status_code == 200, first.text
        harness.version = 3
        repeated = client.post("/api/invocations", json=body, headers=harness.headers)
        assert repeated.status_code == 200 and repeated.json() == first.json()
        other_thread = client.post("/api/invocations", json={"id": run_id, "input": {**harness.request, "conversation_thread_id": "thread-b"}}, headers=harness.headers)
        assert other_thread.status_code == 409
    assert len(harness.prepared) == 1
    assert harness.calls[0][0].conversation_thread_id == "thread-canonical"
    assert harness.calls[0][2].conversation_thread_id == "thread-canonical"


def test_pre_thread_envelope_retry_accepts_missing_optional_key_without_rebinding(harness, monkeypatch):
    run_id = str(uuid4())
    body = {"id": run_id, "input": harness.request}
    original_submit = harness.runtime._runtime.submit

    async def legacy_submit(invocation_id, request, **kwargs):
        # Persist the actual previous-version envelope, so both CPQ's boundary
        # and AgentKit's own duplicate-input check see the same old record.
        envelope = request["input"]
        envelope["client_request"].pop("conversation_thread_id", None)
        envelope["request"].pop("conversation_thread_id", None)
        return await original_submit(invocation_id, request, **kwargs)

    with TestClient(harness.runtime.app) as client:
        monkeypatch.setattr(harness.runtime._runtime, "submit", legacy_submit)
        first = client.post("/api/invocations", json=body, headers=harness.headers)
        assert first.status_code == 200, first.text
        monkeypatch.setattr(harness.runtime._runtime, "submit", original_submit)
        harness.version = 3
        retry = client.post("/api/invocations", json=body, headers=harness.headers)
        assert retry.status_code == 200 and retry.json() == first.json(), retry.text
        rebound = client.post("/api/invocations", json={"id": run_id, "input": {**harness.request, "conversation_thread_id": "thread-other"}}, headers=harness.headers)
        assert rebound.status_code == 409
    assert len(harness.prepared) == 1 and len(harness.calls) == 1
