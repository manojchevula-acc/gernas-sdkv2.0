"""``@gernas.trace`` — one decorator for every kind of operation.

The config file decides *what* a function is: the section its name appears in gives
the kind (``agents`` → ``agent.run``, ``tools`` → ``tool.call``, ``use_cases`` →
``use_case.request``, ``context`` → request context only, …) and the entry gives the
values. ``kind=`` overrides the file, and any other keyword argument is an explicit
value that overrides the file for this call site.

Every key of an entry is a span attribute (:mod:`gernas.keys`). The SDK fills each one
itself; a value in the file — fixed (``tool_type: api``), from an argument
(``$args.message.sessionId``) or from the result (``$result.status``) — overrides it.
``execution_status`` / ``error_category`` override the SDK's own failure detection
(:mod:`gernas.outcome`).

Request context (``session_id``, ``task_id``, ``channel``, ``user_id``,
``principal_type``, ``tenant``, ``department``) is bound around the call; inside a use
case it is **sticky** — it stays for the rest of that use case. At a ``use_cases`` /
``context`` entry the SDK finds it by itself (:mod:`gernas.discovery`) along with the
caller's trace headers; a value in the file wins.

Deprecated keys (``failed_when`` & co, ``transaction_id``, ``context_from``,
``sticky_context``, the retrieval ``*_field`` keys) still work for one release.

Resolution happens on the **first call**, not at decoration time: decorators run at
import, often before the file is read. When no catalogue is published yet, the first
call starts the SDK from ``GERNAS_CONFIG_PATH`` or ``./gernas-telemetry.yaml``
(:func:`gernas.settings.auto_configure`). The resolved wrapper is cached.

A name that resolves to no kind — not in the file and no ``kind=`` — produces **no
span** and one warning (``GERNAS_STRICT=true`` raises instead, for CI); a fallback span
would have to invent required attributes. ``gernas check`` reports the same
mistake before deployment.
"""

from __future__ import annotations

import contextvars
import functools
import inspect
import logging
import os
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from typing import Any, TypeVar

from gernas import discovery, settings
from gernas.declarative import (
    FROM_ARG,
    RuleFailure,
    dynamic_source,
    found,
    lookup,
    only_if_missing,
    read_value,
    result_resolver,
    rule_matches,
    value_arg_resolver,
    value_result_resolver,
)
from gernas.decorators.agent import _trace_agent
from gernas.decorators.delegation import _trace_delegation
from gernas.decorators.document import _trace_document
from gernas.decorators.llm import _trace_embedding, _trace_llm
from gernas.decorators.memory import _trace_memory
from gernas.decorators.planning import _trace_planning, _trace_step
from gernas.decorators.retrieval import _trace_retrieval
from gernas.decorators.safety import _trace_content_safety, _trace_guardrail
from gernas.decorators.tool import _trace_tool
from gernas.decorators.use_case import _trace_use_case

F = TypeVar("F", bound=Callable[..., Any])

_log = logging.getLogger("gernas")
_warned: set[tuple[str, str]] = set()

#: kind -> (the internal factory behind it, the parameter the traced name fills).
#: The name fills it only for kinds whose identity *is* the operation's name; for the
#: others (model, index, plan, document type, …) the value comes from its own key or the
#: call's arguments, as gernas.template.yaml documents — never from a function name.
_FACTORIES: dict[str, tuple[Callable[..., Any], str]] = {
    "agent": (_trace_agent, "agent_id"),
    "step": (_trace_step, "step_id"),
    "planning": (_trace_planning, ""),
    "delegation": (_trace_delegation, "child_agent_id"),  # the template: "default: the entry name"
    "llm": (_trace_llm, ""),
    "embedding": (_trace_embedding, ""),
    "tool": (_trace_tool, "tool_id"),
    "retrieval": (_trace_retrieval, ""),
    "memory": (_trace_memory, ""),
    "guardrail": (_trace_guardrail, "policy_id"),
    "content_safety": (_trace_content_safety, ""),
    "document": (_trace_document, ""),
    "use_case": (_trace_use_case, ""),  # use_case_id comes from application: unless set
}
#: kinds that bind request context but create no span
_NO_SPAN_KINDS = ("context",)

#: config-file key -> the decorator parameter it feeds, where the names differ.
_ALIASES: dict[str, dict[str, str]] = {
    "agent": {"agent_name": "name", "agent_version": "version"},
    "retrieval": {"retrieval_strategy": "strategy"},
    "content_safety": {"safety_category": "category", "policy_triggered": "policy"},
    "memory": {"memory_operation": "operation"},
    "hitl": {"hitl_action": "action", "hitl_approver_role": "approver_role"},
}

#: decorator parameters that accept ``callable(*args, **kwargs)`` (so ``from_arg`` feeds them).
_ARG_PARAMS: dict[str, frozenset[str]] = {
    "agent": frozenset({"agent_id", "name"}),
    "step": frozenset({"step_id", "attempt_number", "plan_id"}),
    "planning": frozenset({"plan_id"}),
    "delegation": frozenset({"child_agent_id"}),
    "llm": frozenset({"model_id"}),
    "embedding": frozenset({"model_id"}),
    "tool": frozenset({"tool_id", "api_operation"}),
    "retrieval": frozenset({"index_id"}),
    "document": frozenset({"document_type"}),
    "use_case": frozenset({"request_type"}),
}

#: config-file key -> decorator parameter taking ``callable(result)`` (so ``from_result`` feeds it).
_RESULT_PARAMS: dict[str, dict[str, str]] = {
    "tool": {"authorization_decision": "authorization_decision"},
    "retrieval": {"query_rewritten": "query_rewritten", "authorization_decision": "authorization_decision"},
    "memory": {"memory_hit": "hit_from", "memory_stale": "stale_from"},
    "guardrail": {"policy_decision": "decision_from"},
    "content_safety": {"content_blocked": "result_from"},
    "document": {"document_status": "outcome_from", "chunk_count": "chunks_from"},
    "use_case": {"business_outcome": "outcome_from"},
    "hitl": {"hitl_ticket_id": "ticket_from", "hitl_outcome": "outcome_from"},
}

#: the attribute a kind cannot be traced without, when the file is the only source.
_REQUIRED: dict[str, str] = {
    "agent": "agent_type",
    "llm": "provider",
    "embedding": "provider",
    "step": "step_type",
    "memory": "memory_operation",
    "guardrail": "policy_id",
    "content_safety": "safety_category",
}

_RETRIEVAL_FIELDS = {"score_field": "score", "id_field": "source_id", "version_field": "document_version"}
#: overrides of the SDK's own failure detection, handed to the engine (Spec.status_override)
_OUTCOME_KEYS = ("execution_status", "error_category")
#: file keys that are handled by rules / context / mappers rather than passed through
_SKIP_KEYS = frozenset(
    {
        "context_from",
        "llm",
        "result_list",
        "status_field",
        "sticky_context",
        "capture_content",
        *_RETRIEVAL_FIELDS,
        *settings._RULE_KEYS,
        *_OUTCOME_KEYS,
    }
)
#: kinds whose entry is a request root: the SDK discovers request context and the carrier
_ROOT_KINDS = ("use_case", "context")


def _strict() -> bool:
    return os.environ.get("GERNAS_STRICT", "").strip().lower() == "true"


def _warn_once(name: str, reason: str) -> None:
    if _strict():
        raise settings.GernasConfigError(f"gernas: {name} — {reason}")
    if (name, reason) in _warned:
        return
    _warned.add((name, reason))
    _log.warning("gernas: %s — %s", name, reason)


def _hitl_factory() -> Callable[..., Any]:
    from gernas.hitl import _trace_hitl  # imported lazily: gernas.hitl is outside this package

    return _trace_hitl


def _outcome_resolver(fn: Callable[..., Any], value: Any) -> Callable[[Any, Any], Any] | None:
    """``callable(call, result)`` for an ``execution_status`` / ``error_category`` value."""
    if value is None:
        return None
    if dynamic_source(value) is None:
        return lambda call, result, v=value: v
    return lambda call, result, v=value: read_value(fn, v, call.args, call.kwargs, result)


def _default_request_type(fn: Callable[..., Any], name: str) -> Callable[..., Any]:
    def resolve(*args: Any, **kwargs: Any) -> Any:
        return discovery.request_type(fn, args, kwargs) or name

    return resolve


def _attribute_key(kind: str, key: str) -> str | None:
    return settings._KEY_PREFIX + key if key in settings.kind_attributes(kind) else None


def _rule_kwargs(kind: str, values: Mapping[str, Any]) -> dict[str, Any]:
    """Decorator parameters produced by the file's declarative rules and field mappings."""
    out: dict[str, Any] = {}
    rule = values.get("failed_when")
    if isinstance(rule, Mapping):
        out["failure_from"] = RuleFailure(rule)
    outcome = values.get("outcome")
    if isinstance(outcome, Mapping):
        yes, no = ("success", "failure") if kind == "use_case" else ("parsed", "rejected")
        out["outcome_from"] = lambda result, r=dict(outcome): yes if rule_matches(r, result) else no
    for key, param, yes_value, no_value in (
        ("deny_when", "decision_from", "deny", "allow"),
        ("blocked_when", "result_from", True, False),
        ("stale_when", "stale_from", True, False),
    ):
        rule = values.get(key)
        if isinstance(rule, Mapping):
            out[param] = lambda result, r=dict(rule), y=yes_value, n=no_value: y if rule_matches(r, result) else n
    if kind == "document" and isinstance(values.get("status_field"), str):
        out.setdefault("outcome_from", result_resolver(values["status_field"]))
    if kind == "retrieval" and any(k in values for k in ("result_list", *_RETRIEVAL_FIELDS)):
        out["results_from"] = _results_mapper(values)
    return out


def _results_mapper(values: Mapping[str, Any]) -> Callable[[Any], Any]:
    """``results_from`` built from ``result_list`` / ``score_field`` / ``id_field`` / ``version_field``."""
    list_path = values.get("result_list")
    fields = {target: values[key] for key, target in _RETRIEVAL_FIELDS.items() if isinstance(values.get(key), str)}

    def mapper(result: Any) -> Any:
        items = result
        if isinstance(list_path, str) and list_path:
            items = lookup(result, list_path)
            if not found(items):
                return []
        if not fields or not isinstance(items, (list, tuple)):
            return items
        mapped = []
        for item in items:
            row = {}
            for target, path in fields.items():
                value = lookup(item, path)
                if found(value):
                    row[target] = value
            mapped.append(row)
        return mapped

    return mapper


def _build(fn: F, name: str, kind: str, values: Mapping[str, Any]) -> Callable[..., Any] | None:
    """Wrap *fn* with the existing decorator for *kind*, using the merged *values*."""
    if kind == "hitl":
        factory: Callable[..., Any] = _hitl_factory()
        name_param = "action"
    else:
        factory, name_param = _FACTORIES[kind]

    aliases = _ALIASES.get(kind, {})
    required = _REQUIRED.get(kind)
    # the file spells it ``memory_operation``; code may use the parameter name ``operation``
    if required and not (values.get(required) or values.get(aliases.get(required, ""))) and not (
        kind == "guardrail" and name
    ):
        _warn_once(name, f"traced as {kind} but {required!r} is not set in the config file")
        return None

    accepted = {
        p.name
        for p in inspect.signature(factory).parameters.values()
        if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)
    }
    kwargs: dict[str, Any] = {}
    static: list[tuple[str, Any]] = []
    from_args: list[tuple[str, Any]] = []
    from_result: list[tuple[str, Any]] = []
    for key, value in values.items():
        if key in settings.CONTEXT_KEYS or key in _SKIP_KEYS:
            continue
        param = aliases.get(key, key)
        source = dynamic_source(value)
        if source is None and kind == "hitl" and key in _RESULT_PARAMS["hitl"]:
            # the approval span is opened by the result: a fixed value still has to arrive that way
            kwargs[_RESULT_PARAMS["hitl"][key]] = lambda result, v=value: v
            continue
        if source is None:
            if param in accepted:
                kwargs[param] = value
            elif (attr := _attribute_key(kind, key)) is not None:
                static.append((attr, value))
            else:
                _warn_once(name, f"{key!r} is not a setting of a {kind} — it is ignored")
            continue
        if source == FROM_ARG:
            if param in _ARG_PARAMS.get(kind, ()) and param in accepted:
                kwargs[param] = value_arg_resolver(fn, value)
            elif (attr := _attribute_key(kind, key)) is not None:
                from_args.append((attr, value_arg_resolver(fn, value)))
            else:
                _warn_once(name, f"{key!r} is not a setting of a {kind} — it is ignored")
            continue
        target = _RESULT_PARAMS.get(kind, {}).get(key)
        if target is not None and target in accepted:
            kwargs[target] = value_result_resolver(value)
        elif (attr := _attribute_key(kind, key)) is not None:
            from_result.append((attr, value_result_resolver(value)))
        else:
            _warn_once(name, f"{key!r} is not a setting of a {kind} — it is ignored")

    for param, value in _rule_kwargs(kind, values).items():
        if param in accepted:
            kwargs.setdefault(param, value)
        else:
            _warn_once(name, f"the config rule for {param!r} is not supported for {kind}")

    if name_param and name_param in accepted and name_param not in kwargs:
        kwargs[name_param] = name
    if kind == "use_case" and "request_type" in accepted and "request_type" not in kwargs:
        kwargs["request_type"] = _default_request_type(fn, name)
    try:
        wrapped = factory(**{k: v for k, v in kwargs.items() if k in accepted})(fn)
    except (TypeError, ValueError) as exc:
        _warn_once(name, f"cannot be traced as {kind}: {exc}")
        return None
    status = _outcome_resolver(fn, values.get("execution_status"))
    category = _outcome_resolver(fn, values.get("error_category"))
    if values.get("capture_content") is False:  # behaviour, from code: this function's content stays out
        spec = getattr(wrapped, "__gernas_spec__", None)
        if spec is not None:
            spec.capture_content = False
    if static or from_args or from_result or status or category:
        spec = getattr(wrapped, "__gernas_spec__", None)
        if spec is None:
            _warn_once(name, f"extra attributes are not supported for {kind}; they are not recorded")
        else:
            spec.extras = (tuple(static), tuple(from_args), tuple(from_result))
            spec.status_override, spec.category_override = status, category
    return wrapped


# ── request context around the call ──────────────────────────────────────────

#: the context learned so far inside the current use case. Shared by reference with the
#: threads copied from it, so values found by an inner function stay for the rest of it.
_sticky: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar("gernas_sticky", default=None)


@dataclass
class _Plan:
    """What one decorated function does on every call."""

    fn: Callable[..., Any]  # the traced wrapper (the function itself for ``context``)
    kind: str
    original: Callable[..., Any]
    context: dict[str, Any] = field(default_factory=dict)
    carrier: Any = None  # the context_from value (deprecated: the carrier is found by itself)
    sticky: bool = True  # use case only: values learned inside stay for the rest of it

    @property
    def root(self) -> bool:
        return self.kind in _ROOT_KINDS

    @property
    def needs_scope(self) -> bool:
        return bool(self.context or self.carrier is not None or self.root) or _sticky.get() is not None

    def _own_entries(self, args: tuple, kwargs: Mapping[str, Any]) -> dict[str, str]:
        """This call's context entries; ``only_if_missing`` values never replace one the request carries."""
        from gernas.context import baggage_value, context_entries

        resolved: dict[str, Any] = {}
        weak: dict[str, Any] = {}
        if self.root:
            # found by the SDK: never replaces a value the file names or the request carries
            found = discovery.discover(self.original, args, kwargs)
            weak.update({k: v for k, v in found.items() if k not in self.context})
        for key, value in self.context.items():
            target = weak if only_if_missing(value) else resolved
            if dynamic_source(value) == FROM_ARG:
                value = read_value(self.original, value, args, kwargs)
            elif callable(value):  # code form: session_id=lambda message: message.id
                try:
                    value = value(*args, **kwargs)
                except Exception:  # noqa: BLE001 - telemetry must never break the call
                    value = None
            if value is not None and value != "":
                target[key] = str(value)
        for first, second in (("session_id", "task_id"), ("task_id", "session_id")):
            for target in (resolved, weak):
                if first in target and second not in resolved and second not in weak and "transaction_id" not in target:
                    weak[second] = target[first]
        entries = {k: v for k, v in (context_entries(**weak) if weak else {}).items() if baggage_value(k) is None}
        entries.update(context_entries(**resolved) if resolved else {})
        return entries

    @contextmanager
    def scope(self, args: tuple, kwargs: Mapping[str, Any]) -> Iterator[None]:
        stack = ExitStack()
        try:
            try:
                from gernas.context import attach_headers, bind_entries, carrier_headers

                source = (
                    read_value(self.original, self.carrier, args, kwargs)
                    if self.carrier is not None
                    else (discovery.carrier(self.original, args, kwargs) if self.root else None)
                )
                if source is not None:
                    headers = carrier_headers(source)
                    if headers:
                        stack.enter_context(attach_headers(headers))
                store = _sticky.get()
                if self.kind == "use_case":
                    # a batch use case (sticky_context: false) shares nothing between its items
                    store = {} if self.sticky else None
                    token = _sticky.set(store)
                    stack.callback(_sticky.reset, token)
                entries = self._own_entries(args, kwargs)
                if store is not None:
                    from gernas.context import baggage_value

                    # the first value learned in the use case sticks (a parallel sibling cannot
                    # overwrite it); a value already in the current context — set by code with
                    # request_context() or by an enclosing scope — always wins over the store
                    for key, value in entries.items():
                        store.setdefault(key, value)
                    for key, value in list(store.items()):
                        if key not in entries and baggage_value(key) is None:
                            entries[key] = value
                if entries:
                    stack.enter_context(bind_entries(entries))
            except Exception as exc:  # noqa: BLE001 - telemetry must never break the call
                _log.debug("gernas: request context not bound: %s", exc)
            yield
        finally:
            stack.close()


def _names(fn: Callable[..., Any]) -> tuple[str, ...]:
    """Candidate config names for *fn*: ``Class.method`` first, then the plain name."""
    plain = str(getattr(fn, "__name__", "anonymous"))
    parts = [p for p in str(getattr(fn, "__qualname__", plain)).split(".") if p != "<locals>"]
    qualified = ".".join(parts[-2:]) if len(parts) >= 2 else ""
    return tuple(dict.fromkeys(n for n in (qualified, plain) if n))


def _resolve(fn: F, name: str | None, kind: str | None, explicit: Mapping[str, Any]) -> _Plan | None:
    catalogue = settings.current()
    if catalogue is None:
        catalogue = settings.auto_configure()
    candidates = (name,) if name else _names(fn)
    matched = catalogue.find(*candidates) if catalogue is not None else None
    resolved_name = matched or candidates[-1]
    resolved_kind: str | None = kind
    if resolved_kind is None and matched is not None and catalogue is not None:
        resolved_kind = catalogue.kind_of(matched)
    if resolved_kind is None:
        _warn_once(
            resolved_name,
            "not in the config file and no kind= was given — the function runs untraced",
        )
        return None
    if resolved_kind not in _FACTORIES and resolved_kind not in ("hitl", *_NO_SPAN_KINDS):
        _warn_once(resolved_name, f"unknown kind {resolved_kind!r}")
        return None
    values = catalogue.merged(matched, explicit) if catalogue is not None and matched else dict(explicit)
    context = {k: v for k, v in values.items() if k in settings.CONTEXT_KEYS}
    carrier_value = values.get("context_from")
    carrier = carrier_value if dynamic_source(carrier_value) == FROM_ARG else None
    if resolved_kind in _NO_SPAN_KINDS:
        wrapped: Callable[..., Any] | None = fn
    else:
        wrapped = _build(fn, resolved_name, resolved_kind, values)
        if wrapped is None:
            return None
    plan = _Plan(wrapped, resolved_kind, fn, context, carrier, values.get("sticky_context", True) is not False)
    if (context or carrier is not None) and (inspect.isgeneratorfunction(fn) or inspect.isasyncgenfunction(fn)):
        _warn_once(resolved_name, "request context from the config file is not applied to generators")
        plan.context, plan.carrier = {}, None
    return plan


def _decorate(fn: F, name: str | None, kind: str | None, explicit: Mapping[str, Any]) -> F:
    """Resolve lazily on the first call, keeping the function's own nature.

    The plan is cached per catalogue: when ``configure()`` publishes a file after the
    first call (or a test swaps it), the function is resolved again instead of keeping
    an "untraced" decision made before the file was read.
    """
    cache: dict[str, Any] = {}

    def target() -> _Plan | None:
        if "plan" not in cache or cache["catalogue"] is not settings.current():
            cache["plan"] = _resolve(fn, name, kind, explicit)
            cache["catalogue"] = settings.current()  # read after _resolve, which may load the file
        return cache["plan"]

    if inspect.isasyncgenfunction(fn):

        @functools.wraps(fn)
        async def async_gen_wrapper(*args: Any, **kwargs: Any):
            plan = target()
            source = fn if plan is None else plan.fn
            async for item in source(*args, **kwargs):
                yield item

        return async_gen_wrapper  # type: ignore[return-value]

    if inspect.isgeneratorfunction(fn):

        @functools.wraps(fn)
        def gen_wrapper(*args: Any, **kwargs: Any):
            plan = target()
            source = fn if plan is None else plan.fn
            yield from source(*args, **kwargs)

        return gen_wrapper  # type: ignore[return-value]

    if inspect.iscoroutinefunction(fn) or inspect.iscoroutinefunction(getattr(type(fn), "__call__", None)):  # noqa: B004

        @functools.wraps(fn)
        async def async_wrapper(*args: Any, **kwargs: Any):
            plan = target()
            if plan is None:
                return await fn(*args, **kwargs)
            if not plan.needs_scope:
                return await plan.fn(*args, **kwargs)
            with plan.scope(args, kwargs):
                return await plan.fn(*args, **kwargs)

        return async_wrapper  # type: ignore[return-value]

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any):
        plan = target()
        if plan is None:
            return fn(*args, **kwargs)
        if not plan.needs_scope:
            return plan.fn(*args, **kwargs)
        with plan.scope(args, kwargs):
            return plan.fn(*args, **kwargs)

    return wrapper  # type: ignore[return-value]


def trace(name: str | Callable[..., Any] | None = None, /, *, kind: str | None = None, **values: Any) -> Any:
    """Trace a function using the config file's entry for its name — the only Gernas decorator.

    ``@gernas.trace`` uses the function name (``Class.method`` is tried first, then the
    plain name); ``@gernas.trace("kyc_worker")`` uses an explicit name. ``kind=``
    overrides the kind the file assigns. Every other keyword argument is an explicit
    value that wins over the file, e.g. ``@gernas.trace(kind="tool", tool_type="mcp")``.

    The traced name is positional-only, so ``name=`` is free to be an ordinary value
    (an agent's display name, also spelled ``agent_name=`` as in the file).
    """
    if callable(name) and not isinstance(name, str):
        return _decorate(name, None, kind, values)

    def decorator(fn: F) -> F:
        return _decorate(fn, name, kind, values)

    return decorator


__all__ = ["trace"]
