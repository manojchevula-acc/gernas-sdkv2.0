"""Kind ``use_case`` of ``@gernas.trace`` — the outermost span of a business request (Blueprint §3 Use Case
Layer: use-case ID, application, channel, business domain, user/session, request type,
business outcome).

``business_outcome`` — the Blueprint §5 task-success and cost-per-successful-task KPI —
is always written: ``outcome_from(result)`` when given (``business_outcome:`` in
gernas-telemetry.yaml), else read from the result by :func:`gernas.outcome.business_outcome`
(``failure`` when the call failed, ``abandoned`` when cancelled, else ``success``).
A request with no session of its own gets the trace id as ``session_id`` / ``task_id``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from gernas._metrics import record
from gernas.attributes import Ctx, Metric, SpanName
from gernas.context import request_context
from gernas.decorators._core import Call, Spec, reset_use_case_id, resolve, set_use_case_id, wrap
from gernas.run_state import error_category
from gernas.tracer import get_config, safe_set

F = TypeVar("F", bound=Callable[..., Any])

OUTCOMES = ("success", "partial", "failure", "abandoned")


class UseCaseSpec(Spec):
    op = SpanName.USE_CASE
    kind = "SERVER"

    def __init__(
        self,
        use_case_id: str | None,
        channel: Any,
        request_type: Any,
        outcome_from: Callable[[Any], str] | None,
        new_trace: bool,
        session_id: Any,
        task_id: Any,
        transaction_id: Any = None,
        failure_from: Any = None,
    ) -> None:
        self.use_case_id, self.channel, self.request_type = use_case_id, channel, request_type
        self.outcome_from, self.new_trace = outcome_from, new_trace
        self.session_id, self.task_id = session_id, task_id
        self.transaction_id = transaction_id
        self.failure_from = failure_from

    def start(self, span: Any, call: Call) -> None:
        val = lambda v: resolve(v, call) if callable(v) else v  # noqa: E731
        safe_set(span, Ctx.USE_CASE_ID, self.use_case_id)  # per-request override of GERNAS_USE_CASE_ID
        safe_set(span, Ctx.CHANNEL, val(self.channel))
        safe_set(span, Ctx.REQUEST_TYPE, val(self.request_type))

    def activate(self, span: Any, call: Call) -> Any:
        value = lambda item: resolve(item, call) if callable(item) else item  # noqa: E731
        session_id = value(self.session_id)
        task_id = value(self.task_id)
        transaction_id = value(self.transaction_id)
        channel = value(self.channel)
        token = set_use_case_id(self.use_case_id) if self.use_case_id else None
        if not any((session_id, task_id, transaction_id)):
            from gernas.context import baggage_value

            if baggage_value(Ctx.SESSION_ID) is None and baggage_value(Ctx.TASK_ID) is None:
                # last resort: one session per request is better than no session at all
                trace_id = getattr(span.get_span_context(), "trace_id", 0)
                if trace_id:
                    transaction_id = format(trace_id, "032x")
                    safe_set(span, Ctx.SESSION_ID, transaction_id)
                    safe_set(span, Ctx.TASK_ID, transaction_id)
        if not any((session_id, task_id, transaction_id, channel)):
            return (None, token) if token is not None else None
        context = request_context(
            session_id=session_id, task_id=task_id, transaction_id=transaction_id, channel=channel
        )
        context.__enter__()
        return context, token

    def deactivate(self, call: Call, state: Any) -> None:
        if state is None:
            return
        context, token = state if isinstance(state, tuple) else (state, None)
        if context is not None:
            context.__exit__(None, None, None)
        if token is not None:
            reset_use_case_id(token)

    def success(self, span: Any, call: Call, result: Any) -> None:
        from gernas import outcome as conventions

        outcome = resolve(self.outcome_from, call, result) if self.outcome_from is not None else None
        if outcome not in OUTCOMES:
            outcome = conventions.business_outcome(result, bool(call.state.get("soft_failed")))
        safe_set(span, Ctx.BUSINESS_OUTCOME, outcome)

    def failure(self, span: Any, call: Call, exc: BaseException) -> bool:
        cancelled = error_category(exc) == "cancelled"
        safe_set(span, Ctx.BUSINESS_OUTCOME, "abandoned" if cancelled else "failure")
        return not cancelled

    def finish(self, span: Any, call: Call, exc: BaseException | None) -> None:
        attrs = getattr(span, "attributes", None) or {}
        cfg = get_config()
        status = (
            call.state.get("execution_status", "ok")
            if exc is None
            else ("cancelled" if error_category(exc) == "cancelled" else "error")
        )
        record(
            Metric.USE_CASE_REQUESTS,
            {
                Ctx.USE_CASE_ID: self.use_case_id or (cfg.use_case_id if cfg else None),
                Ctx.CHANNEL: attrs.get(Ctx.CHANNEL),
                Ctx.BUSINESS_OUTCOME: attrs.get(Ctx.BUSINESS_OUTCOME),
                Ctx.EXECUTION_STATUS: status,
            },
        )


def _trace_use_case(
    use_case_id: str | None = None,
    *,
    channel: str | Callable[..., str] | None = None,
    request_type: str | Callable[..., str] | None = None,
    outcome_from: Callable[[Any], str] | None = None,
    session_id: str | Callable[..., str] | None = None,
    task_id: str | Callable[..., str] | None = None,
    transaction_id: str | Callable[..., str] | None = None,
    new_trace: bool = False,
    failure_from: Any = None,
) -> Callable[[F], F]:
    """Trace a business request as ``use_case.request`` (the root of the request trace).

    ``use_case_id`` overrides ``GERNAS_USE_CASE_ID`` for services hosting several use
    cases. ``session_id`` and ``task_id`` may resolve values from the call arguments
    and are bound as request context for the use-case span and nested work.
    ``new_trace=True`` always starts a fresh trace.
    """

    def decorator(fn: F) -> F:
        return wrap(
            fn,
            UseCaseSpec(
                use_case_id,
                channel,
                request_type,
                outcome_from,
                new_trace,
                session_id,
                task_id,
                transaction_id,
                failure_from,
            ),
        )

    return decorator
