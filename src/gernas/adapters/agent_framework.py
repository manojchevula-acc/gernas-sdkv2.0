"""Microsoft Agent Framework (MAF) adapter — maps MAF execution onto the common GERNAS model.

| MAF concept                    | GERNAS span   | Middleware                  |
|--------------------------------|---------------|-----------------------------|
| agent invocation               | ``agent.run`` | :class:`GernasAgentMiddleware` |
| chat-client request            | ``llm.call``  | :class:`GernasChatMiddleware`  |
| function / MCP tool execution  | ``tool.call`` | :class:`GernasFunctionMiddleware` |
| workflow executor              | ``agent.step``| ``@gernas.trace`` (``steps:`` entry) on the executor handler |

Streamed runs (``agent.run(..., stream=True)``) keep ``agent.run`` and ``llm.call`` open until
the stream has been read, and record usage from its final response: the spans end through the
``ResponseStream`` result / cleanup hooks, and everything the stream does while it is read
(the model call, tool calls) nests under them through its pull context.

    from gernas.adapters.agent_framework import gernas_middleware
    Agent(client, name="DataAgent", middleware=[*gernas_middleware("data_agent", agent_type="worker",
                                                                    provider="azure_openai", mcp_server="crm_mcp")])

Requires ``agent-framework`` (``pip install gernas-telemetry[agent-framework]``).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from typing import Any

from agent_framework import (
    AgentContext,
    AgentMiddleware,
    ChatContext,
    ChatMiddleware,
    FunctionInvocationContext,
    FunctionMiddleware,
)
from opentelemetry import context as otel_context
from opentelemetry import trace

from gernas import content
from gernas.attributes import Ctx
from gernas.decorators._core import Call, Spec, _begin, _end, _guard, settle, wrap
from gernas.decorators.agent import AgentSpec
from gernas.decorators.llm import LLMSpec
from gernas.decorators.tool import ToolSpec
from gernas.run_state import bind, unbind
from gernas.tracer import safe_set

Next = Callable[[], Awaitable[None]]


@contextmanager
def _inside(span: Any, run: Any) -> Iterator[None]:
    """*span* (and *run*) current for one pull of a stream, so what it runs nests under them."""
    token = otel_context.attach(trace.set_span_in_context(span))
    run_token = bind(run) if run is not None else None
    try:
        yield
    finally:
        if run_token is not None:
            unbind(run_token)
        otel_context.detach(token)


async def _process(spec: Spec, run_sync: Callable[..., Awaitable[Any]], context: Any, call_next: Next) -> None:
    """Run one middleware step; a streamed step's span ends when its stream does, not on return."""
    stream_mode = bool(getattr(context, "stream", False))
    if not stream_mode:
        await run_sync(context, call_next)
        return
    call = Call(run_sync, (context, call_next), {})
    try:
        span, token = _begin(spec, call)
    except Exception:  # noqa: BLE001 - a span that cannot start leaves the step untraced
        await call_next()
        return
    activation = _guard(spec.activate, span, call)
    try:
        await call_next()
    except BaseException as exc:
        _guard(spec.deactivate, call, activation)
        _end(spec, span, call, exc, token)
        raise
    _guard(spec.deactivate, call, activation)
    otel_context.detach(token)  # the stream is read later, by the caller, outside this call
    stream = getattr(context, "result", None)
    if not all(hasattr(stream, h) for h in ("with_result_hook", "with_cleanup_hook", "with_pull_context_manager")):
        _end(spec, span, call, None, None)  # not a ResponseStream: nothing to wait for
        return
    run = call.state.get("run")
    ended: list[bool] = []

    def finish(final: Any, exc: BaseException | None) -> None:
        if ended:
            return
        ended.append(True)
        if exc is None and final is not None:
            settle(spec, span, call, final)
        _end(spec, span, call, exc, None)

    def first_update(update: Any) -> Any:
        if "ttft" not in call.state:
            call.state["ttft"] = call.elapsed_ms()
            safe_set(span, Ctx.TTFT_MS, call.state["ttft"])
        return update

    def on_result(final: Any) -> Any:
        finish(final, None)
        return final

    def on_cleanup() -> None:
        error = getattr(stream, "_stream_error", None)  # set by ResponseStream when reading failed
        if error is not None:
            finish(None, error)

    try:
        stream.with_pull_context_manager(lambda: _inside(span, run))
        if isinstance(spec, LLMSpec) and hasattr(stream, "with_transform_hook"):
            stream.with_transform_hook(first_update)
        stream.with_result_hook(on_result)
        stream.with_cleanup_hook(on_cleanup)
    except Exception:  # noqa: BLE001 - an unexpected stream type: end now rather than never
        finish(None, None)


def _context_messages(call: Call) -> dict[str, Any]:
    """The messages of an Agent Framework agent / chat context, with their roles (privacy.capture_content)."""
    context = call.args[0]
    out: dict[str, Any] = {}
    options = getattr(context, "options", None)
    instructions = options.get("instructions") if isinstance(options, dict) else getattr(options, "instructions", None)
    system = content.system_instructions(instructions)
    if system:
        out[content.SYSTEM_INSTRUCTIONS] = system
    found = content.messages(list(getattr(context, "messages", None) or []))
    if found:
        out[content.INPUT_MESSAGES] = found
    return out


class _AgentSpec(AgentSpec):
    def content_input(self, call: Call) -> dict[str, Any]:
        return _context_messages(call)

    def start(self, span: Any, call: Call) -> None:
        context: AgentContext = call.args[0]
        call.state["payload"] = [getattr(m, "text", str(m)) for m in (getattr(context, "messages", None) or [])]
        super().start(span, call)


class GernasAgentMiddleware(AgentMiddleware):
    """One ``agent.run`` span per MAF agent invocation."""

    def __init__(self, agent_id: str, *, agent_type: str, version: str | None = None) -> None:
        def agent_name(context: AgentContext, call_next: Next) -> str:
            return getattr(context.agent, "name", None) or agent_id

        self._spec = _AgentSpec(agent_id, agent_name, version, agent_type, "agent_framework")
        self._run = wrap(self._invoke, self._spec)

    @staticmethod
    async def _invoke(context: AgentContext, call_next: Next) -> Any:
        await call_next()
        return context.result

    async def process(self, context: AgentContext, call_next: Next) -> None:
        await _process(self._spec, self._run, context, call_next)


class _ChatSpec(LLMSpec):
    def content_input(self, call: Call) -> dict[str, Any]:
        return _context_messages(call)

    def _model(self, call: Call) -> str | None:
        context: ChatContext = call.args[0]
        options = getattr(context, "options", None) or {}
        model = (options.get("model_id") or options.get("model")) if isinstance(options, dict) else None
        client = getattr(context, "client", None)
        model = model or self.model_id or getattr(client, "model_id", None) or getattr(client, "model", None)
        return None if model is None else str(model)


class GernasChatMiddleware(ChatMiddleware):
    """One ``llm.call`` span per chat-client request (tokens from ``usage_details``)."""

    def __init__(
        self,
        *,
        provider: str,
        deployment_id: str | None = None,
        prompt_template_id: str | None = None,
        prompt_version: str | None = None,
    ) -> None:
        self._spec = _ChatSpec(None, provider, deployment_id, prompt_template_id, prompt_version, None)
        self._run = wrap(self._invoke, self._spec)

    @staticmethod
    async def _invoke(context: ChatContext, call_next: Next) -> Any:
        await call_next()
        return context.result

    async def process(self, context: ChatContext, call_next: Next) -> None:
        await _process(self._spec, self._run, context, call_next)


class _FunctionSpec(ToolSpec):
    def start(self, span: Any, call: Call) -> None:
        arguments = getattr(call.args[0], "arguments", None)
        dump = getattr(arguments, "model_dump", None)
        call.state["payload"] = dump() if callable(dump) else arguments
        super().start(span, call)


def _function_name(context: FunctionInvocationContext, call_next: Next) -> str:
    return str(getattr(context.function, "name", None) or "function")


class GernasFunctionMiddleware(FunctionMiddleware):
    """One ``tool.call`` span per real tool execution (``tool_type="mcp"`` with an MCP server)."""

    def __init__(self, *, mcp_server: str | None = None) -> None:
        tool_type = "mcp" if mcp_server else "function"
        self._run = wrap(self._invoke, _FunctionSpec(_function_name, tool_type, None, None, mcp_server, None))

    @staticmethod
    async def _invoke(context: FunctionInvocationContext, call_next: Next) -> Any:
        await call_next()
        return context.result

    async def process(self, context: FunctionInvocationContext, call_next: Next) -> None:
        await self._run(context, call_next)


def disable_native_telemetry() -> None:
    """Switch off Agent Framework's built-in OTel instrumentation for this process.

    MAF otherwise emits its own ``invoke_agent`` / ``chat`` / ``execute_tool`` /
    ``workflow.*`` spans (and, with ``ENABLE_SENSITIVE_DATA``, raw prompts) next to the
    GERNAS spans — a second instrumentation path for the same operations. Call once at
    startup when the Gernas middlewares are the instrumentation of record. Sticky
    (see ``agent_framework.observability.disable_instrumentation``).
    """
    from agent_framework.observability import disable_instrumentation

    disable_instrumentation()


def gernas_middleware(
    agent_id: str,
    *,
    agent_type: str,
    provider: str,
    mcp_server: str | None = None,
    version: str | None = None,
    trace_functions: bool = True,
) -> list[Any]:
    """Agent + Chat (+ Function) middlewares for ``Agent(middleware=[...])``.

    Set ``trace_functions=False`` when the agent's function tools already carry
    ``@gernas.trace`` as ``tools:`` entries (avoids duplicate tool spans).
    """
    mws: list[Any] = [
        GernasAgentMiddleware(agent_id, agent_type=agent_type, version=version),
        GernasChatMiddleware(provider=provider),
    ]
    if trace_functions:
        mws.append(GernasFunctionMiddleware(mcp_server=mcp_server))
    return mws
