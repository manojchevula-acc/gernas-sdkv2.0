"""Shared wrapper engine behind every ``@trace_*`` decorator.

One implementation handles sync functions, coroutines, generators and async
generators, so each decorator only describes *what* to record (a :class:`Spec`).
Guarantees, for every decorator:

* the canonical envelope is set first (Blueprint §2), then — inside an agent run —
  ``agent_id`` / ``agent_run_id``, then operation attributes;
* every span ends with ``execution_status``; failures add ``error_category``;
* every write goes through :func:`gernas.tracer.safe_set` (redaction + isolation);
* a failure inside telemetry code never reaches the wrapped function — if a span
  cannot even be started the function simply runs untraced;
* spans always end — on return, exception, cancellation, generator exhaustion,
  ``close()`` or garbage collection (``finally``-based lifecycle);
* objects with ``async def __call__`` and sync callables that return a coroutine
  keep the span open until the coroutine completes (other awaitables, e.g. a
  ``Task``, are returned unchanged and timed only up to the return);
* exception messages are PII-scrubbed before they are recorded.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import inspect
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode

from gernas import content
from gernas.attributes import Ctx, SpanName
from gernas.run_state import current_run, error_category
from gernas.tracer import get_config, get_tracer, safe_set
from gernas.utils.hashing import fingerprint
from gernas.utils.http import http_status_category
from gernas.utils.sanitizer import scrub_pii

F = TypeVar("F", bound=Callable[..., Any])

# The per-request use case id while a use_case span is open. Not baggage: it must reach
# child spans in this process (cost attribution) and must not leak to remote services.
_use_case_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("gernas_use_case_id", default=None)


def set_use_case_id(value: str | None) -> contextvars.Token:
    """Bind the per-request use case id for child spans (see ``UseCaseSpec.activate``)."""
    return _use_case_id.set(value)


def reset_use_case_id(token: contextvars.Token) -> None:
    try:
        _use_case_id.reset(token)
    except ValueError:  # token from another context (e.g. a generator finalised elsewhere)
        _use_case_id.set(None)


def current_use_case_id() -> str | None:
    return _use_case_id.get()

_KINDS = {
    "INTERNAL": SpanKind.INTERNAL,
    "SERVER": SpanKind.SERVER,
    "CLIENT": SpanKind.CLIENT,
    "PRODUCER": SpanKind.PRODUCER,
    "CONSUMER": SpanKind.CONSUMER,
}


@functools.lru_cache(maxsize=4096)
def _param_names(fn: Callable[..., Any]) -> tuple[str, ...]:
    try:
        return tuple(inspect.signature(fn).parameters)
    except (TypeError, ValueError):
        return ()


@functools.lru_cache(maxsize=4096)
def _param_defaults(fn: Callable[..., Any]) -> dict[str, Any]:
    try:
        return {n: p.default for n, p in inspect.signature(fn).parameters.items() if p.default is not p.empty}
    except (TypeError, ValueError):
        return {}


@dataclass
class Call:
    """One invocation of a decorated function."""

    fn: Callable[..., Any]
    args: tuple
    kwargs: dict
    t0: float = field(default_factory=time.perf_counter)
    state: dict = field(default_factory=dict)

    def elapsed_ms(self) -> float:
        return round((time.perf_counter() - self.t0) * 1000.0, 3)

    def arg(self, name: str, position: int | None = None, default: Any = None) -> Any:
        """Fetch a named argument whether passed by keyword or position (else its signature default)."""
        if name in self.kwargs:
            return self.kwargs[name]
        params = _param_names(self.fn)
        if name in params:
            idx = params.index(name)
            if idx < len(self.args):
                return self.args[idx]
        if position is not None and position < len(self.args):
            return self.args[position]
        return _param_defaults(self.fn).get(name, default)

    def payload(self) -> Any:
        """The business input of the call (adapters supply it; a bound ``self`` is skipped)."""
        if "payload" in self.state:
            return self.state["payload"]
        args = self.args
        if args and hasattr(args[0], "__dict__") and getattr(self.fn, "__qualname__", "").count("."):
            args = args[1:]
        return {"args": [repr(a) for a in args], "kwargs": {k: repr(v) for k, v in self.kwargs.items()}}

    def input_fingerprint(self) -> str:
        return fingerprint(self.payload())


class Spec:
    """What a decorator records. Subclasses override the hooks they need."""

    op: str = ""  # canonical operation (SpanName constant value)
    kind: str = "INTERNAL"
    new_trace: bool = False  # start a fresh trace (never inherit a parent)
    failure_from: Any = None  # FailurePredicate applied to the returned result (soft failure)
    #: with no ``failure_from``, read the result with the SDK conventions (gernas.outcome).
    #: False for kinds where a negative result is normal behaviour (deny, block, miss, empty).
    infer_failure: bool = True
    #: a 401/403 response counts as a failure (tools record it as an authorization deny instead)
    auth_is_failure: bool = True
    #: attribute overrides from the config file, set by ``@gernas.trace``:
    #: ``(static, from_args, from_result)`` — stamped at start and again last, so they always win
    extras: Any = None
    #: ``execution_status`` / ``error_category`` overrides: ``callable(call, result) -> value``
    status_override: Any = None
    category_override: Any = None
    #: ``@gernas.trace(capture_content=False)``: never capture this function's content
    capture_content: Any = None

    def span_name(self, call: Call) -> str:
        return self.op

    # content capture (privacy.capture_content) — what this kind records, as ``{key: value}``;
    # the engine scrubs and writes it (gernas.content). Kinds with an OTel GenAI key override these.
    def content_input(self, call: Call) -> dict[str, Any]:
        return {Ctx.INPUT: content.bound_input(call)}

    def content_output(self, call: Call, result: Any) -> dict[str, Any]:
        return {Ctx.OUTPUT: result}

    # lifecycle hooks — all guarded by the engine
    def start(self, span: Any, call: Call) -> None: ...
    def success(self, span: Any, call: Call, result: Any) -> None: ...
    def failure(self, span: Any, call: Call, exc: BaseException) -> bool:
        """Record *exc*; return True if the span status must be ERROR."""
        return not isinstance(exc, (asyncio.CancelledError, GeneratorExit))

    def finish(self, span: Any, call: Call, exc: BaseException | None) -> None: ...
    def on_item(self, span: Any, call: Call, item: Any, index: int) -> None: ...
    def on_stream_end(self, span: Any, call: Call, outcome: str) -> None: ...
    # context hooks around each resume of the wrapped code (bind ContextVars)
    def activate(self, span: Any, call: Call) -> Any:
        return None

    def deactivate(self, call: Call, token: Any) -> None: ...


# ── guarded primitives ───────────────────────────────────────────────────────


def _guard(fn: Callable[..., Any], *args: Any) -> Any:
    try:
        return fn(*args)
    except Exception:  # noqa: BLE001 - telemetry must never break the agent
        return None


def record_exception(span: Any, exc: BaseException) -> None:
    """Record *exc* on *span* with PII-scrubbed message and stack trace."""
    try:
        message = scrub_pii(str(exc))
        stack = scrub_pii("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
        span.record_exception(exc, attributes={"exception.message": message, "exception.stacktrace": stack})
    except Exception:  # noqa: BLE001
        pass


def _begin(spec: Spec, call: Call) -> tuple[Any, Any]:
    parent = otel_context.Context() if spec.new_trace else None
    span = get_tracer().start_span(spec.span_name(call), context=parent, kind=_KINDS.get(spec.kind, SpanKind.INTERNAL))
    token = otel_context.attach(trace.set_span_in_context(span))
    stamp_context(span, spec.op)
    _guard(spec.start, span, call)
    _guard(capture_input, spec, span, call)
    if spec.extras is not None:
        _guard(_stamp_start_extras, spec, span, call)
    return span, token


def capture_input(spec: Spec, span: Any, call: Call) -> None:
    if content.enabled(spec):
        content.record_many(span, spec.content_input(call), spec)


def capture_output(spec: Spec, span: Any, call: Call, result: Any) -> None:
    if content.enabled(spec):
        content.record_many(span, spec.content_output(call, result), spec)


def _stream_result(call: Call) -> Any:
    """What a completed stream produced, for content capture: the collected items."""
    items = call.state.get("content_items")
    return items if items is not None else call.state.get("last_item")


def _collect(spec: Spec, call: Call, item: Any) -> None:
    if content.enabled(spec):
        items = call.state.setdefault("content_items", [])
        if len(items) < 500:
            items.append(item)


def _stamp_start_extras(spec: Spec, span: Any, call: Call) -> None:
    static, from_args, _ = spec.extras
    known: dict[str, Any] = dict(static)
    for key, resolver in from_args:
        known[key] = resolve(resolver, call)
    call.state["overrides"] = known
    for key, value in known.items():
        _stamp(spec, span, key, value)


def _stamp_result_extras(spec: Spec, span: Any, call: Call, result: Any) -> None:
    """Config-file overrides, written last so they win over what the decorator inferred."""
    for key, value in call.state.get("overrides", {}).items():
        _stamp(spec, span, key, value)
    for key, resolver in spec.extras[2]:
        _stamp(spec, span, key, resolve(resolver, call, result))


def _stamp(spec: Spec, span: Any, key: str, value: Any) -> None:
    """One file override; ``input`` / ``output`` mappings are content: captured only when on, scrubbed."""
    if key in content.CONTENT_KEYS:
        content.record(span, key, value, spec)
    else:
        safe_set(span, key, value)


_NO_RUN_CONTEXT = (SpanName.AGENT, SpanName.USE_CASE, SpanName.HTTP)


def stamp_context(span: Any, op: str, run: Any = None) -> None:
    """Envelope + operation + (inside a run) agent_id / agent_run_id. Used by every span producer.

    ``run`` is passed explicitly by framework callbacks, where no RunState is bound.
    """
    try:
        cfg = get_config()
        if cfg is not None:
            for key, value in cfg.envelope.items():
                safe_set(span, key, value)
        override = current_use_case_id()
        if override:
            safe_set(span, Ctx.USE_CASE_ID, override)
        safe_set(span, Ctx.OPERATION, op)
        run = run if run is not None else current_run()
        if run is not None and op != SpanName.AGENT:
            safe_set(span, Ctx.AGENT_ID, run.agent_id)
            safe_set(span, Ctx.AGENT_RUN_ID, run.agent_run_id)
        elif run is None and op not in _NO_RUN_CONTEXT:
            # executed on behalf of a run in another process (MCP server, remote tool):
            # the calling run arrives as baggage (GernasBaggagePropagator)
            from gernas.context import baggage_value

            safe_set(span, Ctx.AGENT_ID, baggage_value(Ctx.PARENT_AGENT_ID))
            safe_set(span, Ctx.AGENT_RUN_ID, baggage_value(Ctx.PARENT_RUN_ID))
    except Exception:  # noqa: BLE001
        pass


def stamp_outcome(span: Any, exc: BaseException | None) -> None:
    """Blueprint §2 outcome: execution_status always, error_category on failure."""
    if exc is None:
        safe_set(span, Ctx.EXECUTION_STATUS, "ok")
        return
    category = error_category(exc)
    safe_set(span, Ctx.EXECUTION_STATUS, "cancelled" if category == "cancelled" else "error")
    safe_set(span, Ctx.ERROR_CATEGORY, category)


_marked: set[int] = set()


def _end(spec: Spec, span: Any, call: Call, exc: BaseException | None, token: Any) -> None:
    try:
        _guard(spec.finish, span, call, exc)
        if "execution_status" not in call.state:
            stamp_outcome(span, exc)
        if exc is None:
            if id(span) not in _marked:
                _guard(span.set_status, Status(StatusCode.OK))
        else:
            is_error = _guard(spec.failure, span, call, exc)
            if is_error is None:
                is_error = True
            if is_error:
                record_exception(span, exc)
                _guard(span.set_status, Status(StatusCode.ERROR, scrub_pii(f"{type(exc).__name__}: {exc}")[:256]))
            elif id(span) not in _marked and error_category(exc) != "cancelled":
                # expected outcome (policy deny, auth deny): OK. Cancellation stays UNSET.
                _guard(span.set_status, Status(StatusCode.OK))
    finally:
        _marked.discard(id(span))
        _guard(span.end)
        if token is not None:
            try:
                otel_context.detach(token)
            except Exception:  # noqa: BLE001
                pass


def mark_status(span: Any, code: StatusCode, description: str | None = None) -> None:
    """Set an explicit status that the engine will not overwrite at span end."""
    try:
        span.set_status(Status(code, description))
        _marked.add(id(span))
    except Exception:  # noqa: BLE001
        pass


def _default_failure(spec: Spec) -> Any:
    if not spec.infer_failure:
        return None
    from gernas.outcome import DEFAULT_FAILURE, TOOL_FAILURE

    return DEFAULT_FAILURE if spec.auth_is_failure else TOOL_FAILURE


def _override(resolver: Any, call: Call, result: Any) -> Any:
    if resolver is None:
        return None
    try:
        return resolver(call, result)
    except Exception:  # noqa: BLE001
        return None


def apply_failure(spec: Spec, span: Any, call: Call, result: Any) -> bool:
    """Decide whether a *returned* value is a failure; stamp it and return True when it is.

    ``failure_from`` (code) wins, else the SDK conventions (:mod:`gernas.outcome`). An
    ``execution_status`` / ``error_category`` override from the config file wins over both.
    Called by the engine on every return path before the decorator's own ``success`` hook,
    which reads ``call.state["soft_failed"]``.
    """
    predicate = spec.failure_from if spec.failure_from is not None else _default_failure(spec)
    matched, category = predicate.evaluate(result) if predicate is not None else (False, None)
    status = _override(spec.status_override, call, result)
    if isinstance(status, str) and status.strip().lower() in ("ok", "error"):
        matched = status.strip().lower() == "error"
        if not matched:
            category = None
    own_category = _override(spec.category_override, call, result)
    if matched and own_category:
        category = str(own_category)
    call.state["soft_failed"] = matched
    if not matched:
        return False
    call.state["execution_status"] = "error"
    safe_set(span, Ctx.EXECUTION_STATUS, "error")
    if category:
        safe_set(span, Ctx.ERROR_CATEGORY, category)
    run = call.state.get("run")
    if run is not None:
        run.set_termination("error")
    mark_status(span, StatusCode.ERROR, category or "error")
    return True


def settle(spec: Spec, span: Any, call: Call, result: Any) -> None:
    """A normal return: failure first, then the decorator's inference, then the overrides."""
    _guard(apply_failure, spec, span, call, result)
    _guard(spec.success, span, call, result)
    _guard(capture_output, spec, span, call, result)
    if spec.extras is not None:
        _guard(_stamp_result_extras, spec, span, call, result)


# ── wrappers ─────────────────────────────────────────────────────────────────


def wrap(fn: F, spec: Spec) -> F:
    if inspect.isasyncgenfunction(fn):
        return _wrap_async_gen(fn, spec)  # type: ignore[return-value]
    if inspect.isgeneratorfunction(fn):
        return _wrap_gen(fn, spec)  # type: ignore[return-value]
    # objects with ``async def __call__`` are coroutine callables too (B004: not a callable() test)
    if inspect.iscoroutinefunction(fn) or inspect.iscoroutinefunction(getattr(type(fn), "__call__", None)):  # noqa: B004
        return _wrap_async(fn, spec)  # type: ignore[return-value]
    return _wrap_sync(fn, spec)  # type: ignore[return-value]


async def _await_in_span(spec: Spec, span: Any, call: Call, awaitable: Any) -> Any:
    """Finish the span of a sync callable that returned a coroutine, once it completes."""
    token = otel_context.attach(trace.set_span_in_context(span))
    ctx_token = _guard(spec.activate, span, call)
    exc: BaseException | None = None
    try:
        result = await awaitable
        settle(spec, span, call, result)
        return result
    except BaseException as e:
        exc = e
        raise
    finally:
        _guard(spec.deactivate, call, ctx_token)
        _end(spec, span, call, exc, token)


def _wrap_sync(fn: Callable[..., Any], spec: Spec) -> Callable[..., Any]:
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        call = Call(fn, args, kwargs)
        try:
            span, token = _begin(spec, call)
        except Exception:  # noqa: BLE001
            return fn(*args, **kwargs)
        ctx_token = _guard(spec.activate, span, call)
        exc: BaseException | None = None
        deferred = False
        try:
            result = fn(*args, **kwargs)
            if inspect.iscoroutine(result):
                # the work runs when the caller awaits: keep the span open until then
                deferred = True
                return _await_in_span(spec, span, call, result)
            settle(spec, span, call, result)
            return result
        except BaseException as e:
            exc = e
            raise
        finally:
            _guard(spec.deactivate, call, ctx_token)
            if deferred:
                try:
                    otel_context.detach(token)
                except Exception:  # noqa: BLE001
                    pass
            else:
                _end(spec, span, call, exc, token)

    wrapper.__gernas_spec__ = spec  # type: ignore[attr-defined]
    return wrapper


def _wrap_async(fn: Callable[..., Any], spec: Spec) -> Callable[..., Any]:
    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        call = Call(fn, args, kwargs)
        try:
            span, token = _begin(spec, call)
        except Exception:  # noqa: BLE001
            return await fn(*args, **kwargs)
        ctx_token = _guard(spec.activate, span, call)
        exc: BaseException | None = None
        try:
            result = await fn(*args, **kwargs)
            settle(spec, span, call, result)
            return result
        except BaseException as e:
            exc = e
            raise
        finally:
            _guard(spec.deactivate, call, ctx_token)
            _end(spec, span, call, exc, token)

    wrapper.__gernas_spec__ = spec  # type: ignore[attr-defined]
    return wrapper


def _start_detached(spec: Spec, call: Call) -> Any:
    """Start a span for a generator: made current only while the generator runs."""
    span, token = _begin(spec, call)
    otel_context.detach(token)
    return span


def _wrap_gen(fn: Callable[..., Any], spec: Spec) -> Callable[..., Any]:
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        call = Call(fn, args, kwargs)
        try:
            span = _start_detached(spec, call)
        except Exception:  # noqa: BLE001
            yield from fn(*args, **kwargs)
            return
        yield from iterate_sync(spec, span, call, fn(*args, **kwargs))

    wrapper.__gernas_spec__ = spec  # type: ignore[attr-defined]
    return wrapper


def _wrap_async_gen(fn: Callable[..., Any], spec: Spec) -> Callable[..., Any]:
    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        call = Call(fn, args, kwargs)
        try:
            span = _start_detached(spec, call)
        except Exception:  # noqa: BLE001
            async for item in fn(*args, **kwargs):
                yield item
            return
        inner = iterate_async(spec, span, call, fn(*args, **kwargs))
        try:
            async for item in inner:
                yield item
        finally:
            await inner.aclose()  # propagate aclose()/cancellation so the span closes now, not at GC

    wrapper.__gernas_spec__ = spec  # type: ignore[attr-defined]
    return wrapper


def iterate_sync(spec: Spec, span: Any, call: Call, iterator: Any):
    """Drive *iterator* inside *span*; the span closes on every exit path."""
    outcome, exc, index = "cancelled", None, 0
    ctx = trace.set_span_in_context(span)
    it = iter(iterator)
    try:
        while True:
            token = otel_context.attach(ctx)
            ctx_token = _guard(spec.activate, span, call)
            try:
                item = next(it)
            except StopIteration:
                outcome = "completed"
                return
            finally:
                _guard(spec.deactivate, call, ctx_token)
                otel_context.detach(token)
            _guard(spec.on_item, span, call, item, index)
            _guard(_collect, spec, call, item)
            call.state["last_item"] = item
            index += 1
            yield item
    except GeneratorExit:
        outcome = "cancelled"
        raise
    except BaseException as e:
        outcome, exc = "error", e
        raise
    finally:
        close = getattr(it, "close", None)
        if close is not None:
            _guard(close)
        if outcome == "completed":
            _guard(apply_failure, spec, span, call, call.state.get("last_item"))
        _guard(spec.on_stream_end, span, call, outcome)
        if outcome == "completed":
            _guard(capture_output, spec, span, call, _stream_result(call))
        if outcome == "completed" and spec.extras is not None:
            _guard(_stamp_result_extras, spec, span, call, call.state.get("last_item"))
        _end(spec, span, call, exc, None)


async def iterate_async(spec: Spec, span: Any, call: Call, iterator: Any):
    outcome, index = "cancelled", 0
    exc: BaseException | None = None
    ctx = trace.set_span_in_context(span)
    it = iterator.__aiter__()
    try:
        while True:
            token = otel_context.attach(ctx)
            ctx_token = _guard(spec.activate, span, call)
            try:
                item = await it.__anext__()
            except StopAsyncIteration:
                outcome = "completed"
                return
            finally:
                _guard(spec.deactivate, call, ctx_token)
                otel_context.detach(token)
            _guard(spec.on_item, span, call, item, index)
            _guard(_collect, spec, call, item)
            call.state["last_item"] = item
            index += 1
            yield item
    except GeneratorExit:
        outcome = "cancelled"
        raise
    except asyncio.CancelledError as e:
        outcome, exc = "cancelled", e
        raise
    except BaseException as e:
        outcome, exc = "error", e
        raise
    finally:
        aclose = getattr(it, "aclose", None)
        if aclose is not None and outcome != "completed":
            try:
                await aclose()
            except BaseException:  # noqa: BLE001
                pass
        if outcome == "completed":
            _guard(apply_failure, spec, span, call, call.state.get("last_item"))
        _guard(spec.on_stream_end, span, call, outcome)
        if outcome == "completed":
            _guard(capture_output, spec, span, call, _stream_result(call))
        if outcome == "completed" and spec.extras is not None:
            _guard(_stamp_result_extras, spec, span, call, call.state.get("last_item"))
        _end(spec, span, call, exc, None)


def as_list(value: Any) -> list | None:
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        return list(value)
    for attr in ("results", "documents", "items", "data", "points", "hits"):
        inner = getattr(value, attr, None) if not isinstance(value, dict) else value.get(attr)
        if isinstance(inner, (list, tuple)):
            return list(inner)
    return None


def get_field(obj: Any, *names: str, default: Any = None) -> Any:
    """Duck-typed lookup across attributes and mapping keys."""
    for name in names:
        if obj is None:
            return default
        if isinstance(obj, dict):
            if name in obj and obj[name] is not None:
                return obj[name]
        else:
            value = getattr(obj, name, None)
            if value is not None:
                return value
    return default


def resolve(value: Any, call: Call, *extra: Any) -> Any:
    """Static value, or callable(call.args, call.kwargs) / callable(result)."""
    if callable(value):
        try:
            return value(*extra) if extra else value(*call.args, **call.kwargs)
        except Exception:  # noqa: BLE001
            return None
    return value


# ── soft failure predicates ──────────────────────────────────────────────────


class FailurePredicate:
    """Declarative test deciding whether a *returned* result is a failure.

    Supplied through ``failed_when:`` in gernas-telemetry.yaml (or ``failure_from=``) so a use
    case never inspects a result and never calls ``set_termination_reason`` itself.
    """

    def matches(self, result: Any) -> bool:  # pragma: no cover - interface
        return False

    def category(self, result: Any) -> str | None:  # pragma: no cover - interface
        return None

    def evaluate(self, result: Any) -> tuple[bool, str | None]:
        try:
            if not self.matches(result):
                return False, None
        except Exception:  # noqa: BLE001 - telemetry must never break the agent
            return False, None
        try:
            return True, self.category(result)
        except Exception:  # noqa: BLE001
            return True, None


def _lookup(obj: Any, path: str) -> tuple[bool, Any]:
    """Resolve a dotted path across attributes and mapping keys."""
    current = obj
    for part in path.split("."):
        if current is None:
            return False, None
        if isinstance(current, dict):
            if part not in current:
                return False, None
            current = current[part]
        else:
            if not hasattr(current, part):
                return False, None
            current = getattr(current, part)
    return True, current


class FailedWhen(FailurePredicate):
    """Failure signalled by the result's own data — e.g. ``agent_run_status=False``."""

    def __init__(self, *paths: str, value: Any = False) -> None:
        self.paths, self.value = paths, value

    def matches(self, result: Any) -> bool:
        for path in self.paths:
            found, resolved = _lookup(result, path)
            if not found:
                continue
            if self.value is False:
                if resolved is False:
                    return True
            elif resolved == self.value:
                return True
        return False


def failed_when(*paths: str, value: Any = False) -> FailedWhen:
    """Declare a soft failure from the returned result.

    ``failed_when("agent_run_status")`` matches when that attribute (or dict key)
    resolves to exactly ``False``. A missing attribute never matches.
    """
    return FailedWhen(*paths, value=value)


def _http_status(result: Any) -> int | None:
    value: Any = None
    if isinstance(result, dict):
        value = result.get("status_code")
    elif result is not None:
        value = getattr(result, "status_code", None)
        if value is None:
            response = getattr(result, "response", None)
            value = getattr(response, "status_code", None) if response is not None else None
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


class FailedOnHttpStatus(FailurePredicate):
    """Failure signalled by the HTTP status code carried on the returned response."""

    def __init__(self, min_status: int = 500) -> None:
        self.min_status = min_status

    def matches(self, result: Any) -> bool:
        status = _http_status(result)
        return status is not None and status >= self.min_status

    def category(self, result: Any) -> str | None:
        status = _http_status(result)
        if status is None:
            return None
        return http_status_category(status)


def failed_on_http_status(min_status: int = 500) -> FailedOnHttpStatus:
    """Declare a soft failure when ``status_code >= min_status``.

    The category mapping matches :func:`gernas.run_state.error_category`:
    429 rate_limit, 401/403 auth, 5xx dependency, other 4xx validation.
    """
    return FailedOnHttpStatus(min_status)
