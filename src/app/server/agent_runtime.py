"""Authenticated CPQ adapter for the pinned Agent Bricks 0.11 invocation runtime.

The only access to AgentKit's private ``_runtime`` member lives here. The HTTP
boundary installs identity and quote scope before anything is persisted; model
input, request-user credentials, and caller-provided actor fields cannot change
that authority.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Any
from uuid import UUID, uuid4

from databricks_agentkit import DurableAgentServer, InvocationContext
from databricks_agentkit.openai import configure_tracing
# The pinned transport model ensures an invalid native request cannot schedule
# work before DurableAgentServer performs its own request validation.
from databricks_agentkit.runtime.app import _InvocationRequest
from databricks_agentkit.runtime.errors import InvocationError, InvocationFailure
from databricks_agentkit.runtime.types import InvocationConflictError, InvocationFailedError
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import ValidationError
from starlette.types import ASGIApp, Receive, Scope, Send

from .agent_execution import ExecutionScope, current_execution, execution_scope
from .auth import ActorContext, actor_from_request
from .config import get_settings
from .models import SellerQueryRequest

logger = logging.getLogger(__name__)
_ROOT = "/api/invocations"
_FINAL_EVENTS = frozenset({"plan", "conversation", "recommendation"})
_PUBLIC_EVENTS = _FINAL_EVENTS | {"stage", "done", "error"}
_FAILURE = "Genie couldn't complete this request. Try again."
_MAX_NATIVE_BODY = 1_048_576
_SSE_HEARTBEAT_SECONDS = 15.0

Worker = Callable[[SellerQueryRequest, ActorContext], AsyncIterator[dict[str, Any]]]
Prepare = Callable[[SellerQueryRequest, ActorContext], Awaitable[tuple[str, int | None]]]


def _digest(*values: str) -> str:
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def _same_client_request(previous: Any, current: dict[str, Any]) -> bool:
    if not isinstance(previous, dict):
        return False
    # Envelopes accepted before threads existed have no key for this optional
    # field. A missing field and explicit null both mean the legacy quote thread;
    # any explicit thread rebinding still requires a different invocation ID.
    normalized = dict(previous)
    normalized.setdefault("conversation_thread_id", None)
    return normalized == current


def _sse(event: str, payload: Any, sequence: int | None = None) -> str:
    prefix = f"id: {sequence}\n" if sequence is not None else ""
    return f"{prefix}event: {event}\ndata: {json.dumps(payload)}\n\n"


class CPQAgentRuntime:
    """Keep the existing CPQ contracts while AgentKit owns invocation execution."""

    def __init__(self, lifespan: Any, worker: Worker, prepare: Prepare) -> None:
        self.app = DurableAgentServer()
        # This adapter preserves the app's existing execution identity. User-token
        # execution has different retry/recovery semantics and must be deliberate.
        if self.app.auth_policy.requires_user:
            raise RuntimeError("CPQ Agent Bricks tools must use app authorization.")
        self._runtime = self.app._runtime
        self._worker = worker
        self._prepare = prepare
        native_lifespan = self.app.router.lifespan_context

        @asynccontextmanager
        async def combined_lifespan(app: DurableAgentServer):
            local = os.getenv("DATABRICKS_AGENTBRICKS_RUNTIME_STORE_LOCAL", "").lower() == "true"
            if os.getenv("DATABRICKS_APP_NAME") and not self.is_durable and not local:
                raise RuntimeError("A deployed CPQ app requires a durable Agent Bricks Runtime Store.")
            configure_tracing()
            # Initialize CPQ before recovered work starts. Stop runtime workers
            # before closing CPQ's model client and database resources.
            async with lifespan(app):
                async with native_lifespan(app):
                    yield

        self.app.router.lifespan_context = combined_lifespan
        self.app.invoke(self._execute)
        self.app.recover(self._execute)
        self.app.add_middleware(_InvocationBoundary, adapter=self)

    @property
    def is_durable(self) -> bool:
        return self._runtime.is_durable

    @property
    def executing(self) -> bool:
        return current_execution() is not None

    @staticmethod
    def _envelope(state: Any) -> dict[str, Any]:
        request = state.request if state is not None else None
        envelope = request.get("input") if isinstance(request, dict) else None
        if not isinstance(envelope, dict) or not isinstance(envelope.get("actor"), dict):
            raise HTTPException(status_code=404, detail="Invocation not found.")
        return envelope

    def _authorize(self, state: Any, actor: ActorContext) -> dict[str, Any]:
        envelope = self._envelope(state)
        if envelope["actor"].get("email", "").casefold() != actor.email.casefold():
            raise HTTPException(status_code=404, detail="Invocation not found.")
        actor.authorize_view(envelope.get("view_role"))
        return envelope

    async def _accept(
        self, request: SellerQueryRequest, actor: ActorContext, invocation_id: str | None = None
    ) -> tuple[str, dict[str, Any], Any]:
        view = actor.authorize_view(request.view_role)
        run_id = str(UUID(invocation_id)) if invocation_id else str(request.invocation_id or uuid4())
        if request.invocation_id is not None and str(request.invocation_id) != run_id:
            raise HTTPException(status_code=409, detail="Invocation IDs do not match.")
        # The caller may reuse this same request for query fallback after an SSE
        # disconnect. Its UUID must remain the same across both transports.
        request.invocation_id = UUID(run_id)
        original = request.model_dump(mode="json", exclude={"invocation_id"})
        previous = await self._runtime.get_invocation(run_id)
        if previous is not None:
            envelope = self._authorize(previous, actor)
            if not _same_client_request(envelope.get("client_request"), original):
                raise HTTPException(status_code=409, detail="Invocation ID was used for another request.")
            return run_id, envelope, previous

        # Preparation resolves canonical quote/thread scope. Keep that out of
        # the original client request used to compare retries across transports.
        scoped_request = request.model_copy(deep=True)
        account_id, version = await self._prepare(scoped_request, actor)
        prepared = scoped_request.model_copy(
            update={"account_id": account_id, "expected_revision": version, "view_role": view}
        )
        session = "cpq-" + _digest(
            actor.email.casefold(), account_id, request.draft_order_id or "", view,
            prepared.conversation_thread_id or "",
        )
        envelope = {
            "client_request": original,
            "request": prepared.model_dump(mode="json"),
            "actor": asdict(actor),
            "actor_id": "cpq-" + _digest(actor.email.casefold()),
            "account_id": account_id,
            "draft_version": version,
            "view_role": view,
            "session_id": session,
        }
        try:
            state = await self._runtime.submit(run_id, {"input": envelope}, session_id=session)
        except InvocationConflictError as exc:
            # Two identical transports can race while preparing the first run.
            # Reuse whichever authoritative snapshot was accepted first.
            state = await self._runtime.get_invocation(run_id)
            accepted = self._authorize(state, actor)
            if not _same_client_request(accepted.get("client_request"), original):
                raise HTTPException(status_code=409, detail="Invocation ID was used for another request.") from exc
            envelope = accepted
        return run_id, envelope, state

    async def query(self, request: SellerQueryRequest, actor: ActorContext) -> dict[str, Any]:
        run_id, _, _ = await self._accept(request, actor)
        try:
            output = await self._runtime.wait(run_id)
        except InvocationFailedError as exc:
            status, detail = await self._failure(run_id)
            raise HTTPException(status_code=status, detail=detail) from exc
        if not isinstance(output, dict):
            raise HTTPException(status_code=502, detail=_FAILURE)
        return output

    async def stream(self, request: SellerQueryRequest, actor: ActorContext) -> StreamingResponse:
        run_id, _, _ = await self._accept(request, actor)

        async def events():
            cursor = 0
            errored = False
            loop = asyncio.get_running_loop()
            last_sent = loop.time()
            while True:
                # Read state before events, so terminal output cannot race past
                # the final event drain. Client cancellation never cancels work.
                state = await self._runtime.get_invocation(run_id)
                self._authorize(state, actor)
                for event in await self._runtime.get_events(run_id, after_sequence=cursor):
                    cursor = event.sequence_number
                    name = event.event.get("type")
                    if name in _PUBLIC_EVENTS:
                        errored = errored or name == "error"
                        yield _sse(name, event.event.get("payload", {}), cursor)
                        last_sent = loop.time()
                if state.is_terminal:
                    if state.status.value == "FAILED" and not errored:
                        _, detail = await self._failure(run_id)
                        yield _sse("error", {"detail": detail})
                    return
                if loop.time() - last_sent >= _SSE_HEARTBEAT_SECONDS:
                    # Multi-option planning can be quiet while the specialist
                    # searches and previews. Keep intermediaries connected;
                    # SSE comments do not create UI messages or runtime events.
                    yield ": keep-alive\n\n"
                    last_sent = loop.time()
                await asyncio.sleep(min(self._runtime.poll_seconds, 0.2))

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
                "X-Agent-Invocation-Id": run_id,
            },
        )

    async def _failure(self, run_id: str) -> tuple[int, str]:
        for event in reversed(await self._runtime.get_events(run_id)):
            if event.event.get("type") == "error":
                payload = event.event.get("payload", {})
                code = event.event.get("status_code", 502)
                return (code if isinstance(code, int) and 400 <= code <= 599 else 502,
                        str(payload.get("detail") or _FAILURE))
        return 502, _FAILURE

    async def _execute(self, value: Any, context: InvocationContext) -> dict[str, Any]:
        if not isinstance(value, dict) or not isinstance(value.get("actor"), dict):
            raise ValueError("A trusted CPQ invocation envelope is required.")
        actor_values = dict(value["actor"])
        actor_values["allowed_views"] = tuple(actor_values["allowed_views"])
        actor = ActorContext(**actor_values)
        request = SellerQueryRequest.model_validate(value["request"])
        scope = ExecutionScope(
            invocation_id=context.invocation_id,
            session_id=value["session_id"],
            actor_id=value["actor_id"],
            view_role=actor.authorize_view(value["view_role"]),
            recovery=context.is_recovery,
            actor_email=actor.email,
            actor_name=actor.username,
            conversation_thread_id=request.conversation_thread_id,
        )
        if context.is_recovery:
            previous = await self._runtime.get_events(context.invocation_id)
            for event in reversed(previous):
                if event.event.get("type") == "cpq.result":
                    await context.emit({"type": "done", "payload": {}})
                    return event.event["payload"]
            # A crash can occur between the worker's final done and our result
            # checkpoint. A completed public transcript is sufficient to reuse.
            if any(event.event.get("type") == "done" for event in previous):
                for event in reversed(previous):
                    if event.event.get("type") in _FINAL_EVENTS:
                        return event.event["payload"]

        final: dict[str, Any] | None = None
        done = False
        public_error = False
        try:
            with execution_scope(scope):
                async for event in self._worker(request, actor):
                    name = event.get("event")
                    payload = event.get("payload", {})
                    if name not in _PUBLIC_EVENTS:
                        raise ValueError("Unsupported CPQ worker event.")
                    await context.emit({"type": name, "payload": payload})
                    if name in _FINAL_EVENTS:
                        if not isinstance(payload, dict):
                            raise ValueError("CPQ final output must be an object.")
                        final = payload
                    elif name == "done":
                        done = True
                    elif name == "error":
                        public_error = True
                        raise InvocationError(InvocationFailure(
                            error={"code": "CPQ_AGENT_FAILED", "message": str(payload.get("detail") or _FAILURE)},
                            status_code=502,
                        ))
            if final is None:
                raise ValueError("CPQ worker returned no final output.")
            await context.emit({"type": "cpq.result", "payload": final})
            if not done:
                await context.emit({"type": "done", "payload": {}})
            return final
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if isinstance(exc, HTTPException):
                status, detail = exc.status_code, str(exc.detail)
            else:
                status = 502
                detail = "Genie timed out before completing this request. Try again." if isinstance(exc, TimeoutError) else _FAILURE
            if not public_error:
                await context.emit({"type": "error", "payload": {"detail": detail}, "status_code": status})
            if isinstance(exc, InvocationError):
                raise
            logger.exception("CPQ invocation failed: %s", context.invocation_id)
            raise InvocationError(InvocationFailure(
                error={"code": "CPQ_AGENT_FAILED", "message": detail}, status_code=status,
            )) from None


class _InvocationBoundary:
    """Replace caller context with authenticated CPQ context on native routes."""

    def __init__(self, app: ASGIApp, adapter: CPQAgentRuntime) -> None:
        self._app = app
        self._adapter = adapter

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "").rstrip("/")
        if scope["type"] != "http" or not (path == _ROOT or path.startswith(_ROOT + "/")):
            await self._app(scope, receive, send)
            return
        run_id: str | None = None
        try:
            actor = actor_from_request(Request(scope), get_settings())
            if scope["method"] == "POST" and path == _ROOT:
                chunks = bytearray()
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    chunks.extend(message.get("body", b""))
                    if len(chunks) > _MAX_NATIVE_BODY:
                        raise HTTPException(status_code=413, detail="Invocation request is too large.")
                    if not message.get("more_body", False):
                        break
                body = _InvocationRequest.model_validate(json.loads(chunks)).model_dump(mode="json")
                run_id = body["id"]
                payload = body.get("input", {})
                if not isinstance(payload, dict):
                    raise HTTPException(status_code=422, detail="CPQ input must be an object.")
                query = SellerQueryRequest.model_validate(payload.get("request", payload))
                run_id, envelope, _ = await self._adapter._accept(query, actor, run_id)
                body["input"] = envelope
                body["session_id"] = envelope["session_id"]
                encoded = json.dumps(body).encode()
                scope = dict(scope)
                scope["headers"] = [(k, v) for k, v in scope.get("headers", []) if k.lower() != b"content-length"]
                scope["headers"].append((b"content-length", str(len(encoded)).encode()))
                delivered = False
                original_receive = receive

                async def replacement_receive():
                    nonlocal delivered
                    if not delivered:
                        delivered = True
                        return {"type": "http.request", "body": encoded, "more_body": False}
                    return await original_receive()

                receive = replacement_receive
            elif scope["method"] == "GET":
                parts = path[len(_ROOT):].strip("/").split("/")
                if not parts or len(parts) > 2 or (len(parts) == 2 and parts[1] != "events"):
                    raise HTTPException(status_code=404, detail="Invocation not found.")
                run_id = str(UUID(parts[0]))
                state = await self._adapter._runtime.get_invocation(run_id)
                self._adapter._authorize(state, actor)
        except HTTPException as exc:
            await JSONResponse({"detail": exc.detail}, status_code=exc.status_code)(scope, receive, send)
            return
        except (KeyError, ValueError, TypeError, ValidationError):
            await JSONResponse({"detail": "Invalid CPQ invocation request."}, status_code=422)(scope, receive, send)
            return

        async def with_header(message):
            if message["type"] == "http.response.start" and run_id:
                message = dict(message)
                message["headers"] = [*message.get("headers", []), (b"x-agent-invocation-id", run_id.encode())]
            await send(message)

        await self._app(scope, receive, with_header)
