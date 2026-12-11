"""Kind ``tool`` of ``@gernas.trace`` — tool, API and MCP invocations (Blueprint §2 tool context, §3 Skills/Tools:
invocation count, latency, success/failure, authorization decision, payload size, dependency).

MCP is a ``tool_type`` (Blueprint Fig. 1 "API & Tool Layer — APIs / MCP / Skills"), not a
separate schema. Payloads are captured only with ``privacy.capture_content``
(``gen_ai.tool.call.arguments`` / ``.result``, PII-scrubbed); otherwise only their sizes. An authorization
denial is recorded as ``authorization_decision=deny`` and keeps span status OK.
"""

from __future__ import annotations

import contextvars
import re
from collections.abc import Callable
from typing import Any, TypeVar

from gernas import content
from gernas._metrics import record
from gernas.attributes import Ctx, Metric, SpanName
from gernas.decorators._core import Call, Spec, resolve, wrap
from gernas.run_state import current_run, error_category
from gernas.tracer import safe_set
from gernas.utils.hashing import payload_size

F = TypeVar("F", bound=Callable[..., Any])

#: the tool span still waiting for its dependency / api_operation: ``(span, state)``.
#: The patched HTTP clients (gernas.auto) fill both from the first call made inside it.
_open_tool: contextvars.ContextVar[tuple[Any, dict] | None] = contextvars.ContextVar("gernas_open_tool", default=None)

#: path segments that are ids, not routes — replaced by ``{id}`` to keep api_operation bounded
_ID_SEGMENT = re.compile(
    r"^(\d+|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|[0-9a-fA-F]{16,}|[A-Za-z0-9_-]{24,})$"
)


def templated_path(path: str) -> str:
    """``/customers/123/orders/9f1c…`` -> ``/customers/{id}/orders/{id}``."""
    parts = [("{id}" if _ID_SEGMENT.match(p) else p) for p in (path or "/").split("?")[0].split("/")]
    return "/".join(parts) or "/"


def observe_http(method: str, host: str, path: str) -> None:
    """Called by the patched HTTP clients: name the dependency and operation of the open tool span."""
    try:
        slot = _open_tool.get()
        if slot is None:
            return
        span, state = slot
        if host and "dependency" not in state:
            state["dependency"] = host
            safe_set(span, Ctx.DEPENDENCY, host)
        if method and "api_operation" not in state:
            state["api_operation"] = f"{method.upper()} {templated_path(path)}"[:128]
            safe_set(span, Ctx.API_OPERATION, state["api_operation"])
    except Exception:  # noqa: BLE001 - telemetry must never break the request
        pass


class ToolSpec(Spec):
    op = SpanName.TOOL
    kind = "CLIENT"
    auth_is_failure = False  # a 401/403 is an authorization deny, not a failure

    def __init__(
        self,
        tool_id: Any,
        tool_type: str,
        tool_version: str | None,
        api_operation: Any,
        dependency: str | None,
        authorization_decision: Any,
        failure_from: Any = None,
    ) -> None:
        self.tool_id, self.tool_type, self.tool_version = tool_id, tool_type, tool_version
        self.api_operation, self.dependency, self.authorization_decision = (
            api_operation,
            dependency,
            authorization_decision,
        )
        self.failure_from = failure_from

    def content_input(self, call: Call) -> dict[str, Any]:
        return {content.TOOL_ARGUMENTS: content.bound_input(call)}

    def content_output(self, call: Call, result: Any) -> dict[str, Any]:
        return {content.TOOL_RESULT: result}

    def start(self, span: Any, call: Call) -> None:
        tool_id = str(
            (resolve(self.tool_id, call) if callable(self.tool_id) else self.tool_id)
            or getattr(call.fn, "__name__", "tool")
        )
        call.state["tool_id"] = tool_id
        payload = call.payload()
        safe_set(span, Ctx.TOOL_ID, tool_id)
        safe_set(span, Ctx.TOOL_TYPE, self.tool_type)
        safe_set(span, Ctx.TOOL_VERSION, self.tool_version)
        operation = resolve(self.api_operation, call) if callable(self.api_operation) else self.api_operation
        safe_set(span, Ctx.API_OPERATION, operation)
        if operation:
            call.state["api_operation"] = operation
        safe_set(span, Ctx.DEPENDENCY, self.dependency)
        if self.dependency:
            call.state["dependency"] = self.dependency

        safe_set(span, Ctx.REQUEST_SIZE_BYTES, payload_size(payload))
        safe_set(span, Ctx.AUTHORIZATION_DECISION, "not_evaluated")
        run = current_run()
        if run is not None:
            run.on_tool_call(tool_id, call.input_fingerprint())

    def activate(self, span: Any, call: Call) -> Any:
        if "dependency" in call.state and "api_operation" in call.state:
            return None
        return _open_tool.set((span, call.state))

    def deactivate(self, call: Call, token: Any) -> None:
        if token is not None:
            try:
                _open_tool.reset(token)
            except ValueError:  # token from another context (generator finalised elsewhere)
                _open_tool.set(None)

    def success(self, span: Any, call: Call, result: Any) -> None:
        from gernas import outcome

        safe_set(span, Ctx.RESPONSE_SIZE_BYTES, payload_size(result))
        decision = (
            (
                resolve(self.authorization_decision, call, result)
                if callable(self.authorization_decision)
                else self.authorization_decision
            )
            or outcome.authorization_decision(result)
            or "allow"
        )
        call.state["decision"] = str(decision)
        safe_set(span, Ctx.AUTHORIZATION_DECISION, str(decision))

    def failure(self, span: Any, call: Call, exc: BaseException) -> bool:
        if error_category(exc) == "auth":
            call.state["decision"] = "deny"
            safe_set(span, Ctx.AUTHORIZATION_DECISION, "deny")
            return False
        call.state["decision"] = "allow"
        safe_set(span, Ctx.AUTHORIZATION_DECISION, "allow")
        return super().failure(span, call, exc)

    def finish(self, span: Any, call: Call, exc: BaseException | None) -> None:
        dims = {Ctx.TOOL_ID: call.state.get("tool_id"), Ctx.TOOL_TYPE: self.tool_type}
        record(
            Metric.TOOL_CALLS,
            {
                **dims,
                Ctx.EXECUTION_STATUS: call.state.get("execution_status") or ("error" if exc else "ok"),
                Ctx.AUTHORIZATION_DECISION: call.state.get("decision", "not_evaluated"),
            },
            histogram=Metric.TOOL_DURATION,
            duration_ms=call.elapsed_ms(),
        )


def _trace_tool(
    tool_id: str | Callable[..., str] | None = None,
    *,
    tool_type: str = "function",
    tool_version: str | None = None,
    api_operation: str | Callable[..., str] | None = None,
    dependency: str | None = None,
    authorization_decision: str | Callable[[Any], str] | None = None,
    failure_from: Any = None,
) -> Callable[[F], F]:
    """Trace a tool / API / MCP call as ``tool.call`` (``tool_id`` defaults to the function name).

    For MCP tools use ``tool_type="mcp", dependency="<mcp server>"``.
    """

    def decorator(fn: F) -> F:
        return wrap(
            fn,
            ToolSpec(
                tool_id, tool_type, tool_version, api_operation, dependency, authorization_decision, failure_from
            ),
        )

    return decorator
