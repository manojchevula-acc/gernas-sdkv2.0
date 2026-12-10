"""Kinds ``step`` and ``planning`` of ``@gernas.trace`` — the "Step" level of the Blueprint §10 drill-down
(Use Case → Agent → Agent Version → Run → Step → Span) and Blueprint §2 planning context.

``agent.step`` is the single step model for every framework: a MAF workflow
executor, a LangGraph node and a custom plan step all produce the same span.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from opentelemetry.trace import SpanKind, Status, StatusCode

from gernas._metrics import observe
from gernas.attributes import Ctx, Metric, SpanName
from gernas.decorators._core import (
    Call,
    Spec,
    as_list,
    get_field,
    record_exception,
    resolve,
    stamp_context,
    stamp_outcome,
    wrap,
)
from gernas.run_state import current_run, error_category
from gernas.tracer import get_tracer, safe_set

F = TypeVar("F", bound=Callable[..., Any])


def _stamp_step(span: Any, step_id: str, step_type: str, attempt: int, plan_id: str | None, run: Any = None) -> None:
    safe_set(span, Ctx.STEP_ID, step_id)
    safe_set(span, Ctx.STEP_TYPE, step_type)
    safe_set(span, Ctx.ATTEMPT_NUMBER, attempt)
    safe_set(span, Ctx.PLAN_ID, plan_id)
    run = run if run is not None else current_run()
    if run is not None:
        run.record_step()


class StepSpec(Spec):
    op = SpanName.STEP

    def __init__(
        self, step_id: Any, step_type: str, attempt_number: Any, plan_id: Any, failure_from: Any = None
    ) -> None:
        self.step_id, self.step_type, self.attempt_number, self.plan_id = step_id, step_type, attempt_number, plan_id
        self.failure_from = failure_from

    def start(self, span: Any, call: Call) -> None:
        val = lambda v: resolve(v, call) if callable(v) else v  # noqa: E731
        attempt = val(self.attempt_number)
        if attempt is None:
            attempt = call.arg("attempt", default=call.arg("attempt_number"))
        plan_id = val(self.plan_id) or call.arg("plan_id")
        run = current_run()
        if not plan_id and run is not None and run.plan_id:
            plan_id = run.plan_id  # the step belongs to the run's latest plan
            safe_set(span, Ctx.PLAN_STEP_COUNT, run.plan_step_count)
        _stamp_step(
            span,
            str(val(self.step_id) or getattr(call.fn, "__name__", "step")),
            self.step_type,
            attempt if isinstance(attempt, int) else 1,
            plan_id,
        )


def _trace_step(
    step_id: str | Callable[..., str] | None = None,
    *,
    step_type: str,
    attempt_number: int | Callable[..., int] = 1,
    plan_id: str | Callable[..., str] | None = None,
    failure_from: Any = None,
) -> Callable[[F], F]:
    """Trace one executed step (workflow executor, graph node, plan step) as ``agent.step``."""

    def decorator(fn: F) -> F:
        return wrap(fn, StepSpec(step_id, step_type, attempt_number, plan_id, failure_from))

    return decorator


@dataclass
class OpenStep:
    """A step opened by a framework callback (LangGraph node); caller must ``.end()``."""

    span: Any

    def end(self, exc: BaseException | None = None) -> None:
        try:
            stamp_outcome(self.span, exc)
            if exc is not None and error_category(exc) != "cancelled":
                record_exception(self.span, exc)
                self.span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            elif exc is None:
                self.span.set_status(Status(StatusCode.OK))
        except Exception:  # noqa: BLE001
            pass
        finally:
            self.span.end()


def open_step(
    step_id: str,
    step_type: str,
    *,
    parent: Any = None,
    attempt_number: int = 1,
    plan_id: str | None = None,
    run: Any = None,
) -> OpenStep:
    """Open an ``agent.step`` span without a decorator (framework callbacks); caller must ``.end()``."""
    span = get_tracer().start_span(SpanName.STEP, context=parent, kind=SpanKind.INTERNAL)
    stamp_context(span, SpanName.STEP, run)
    _stamp_step(span, step_id, step_type, attempt_number, plan_id, run)
    return OpenStep(span)


class PlanningSpec(Spec):
    op = SpanName.PLANNING

    def __init__(
        self, plan_id: Any, attempt_arg: str, steps_from: Callable[[Any], Any] | None, failure_from: Any = None
    ) -> None:
        self.plan_id, self.attempt_arg, self.steps_from = plan_id, attempt_arg, steps_from
        self.failure_from = failure_from

    def start(self, span: Any, call: Call) -> None:
        plan_id = (
            (resolve(self.plan_id, call) if callable(self.plan_id) else self.plan_id)
            or call.arg("plan_id")
            or f"plan_{uuid.uuid4().hex[:16]}"
        )
        # the SDK counts the plans of the agent run itself: the n-th plan is attempt n, so a re-plan
        # needs no argument. An attempt argument (the caller's own count) wins; else 1 outside a run.
        run = current_run()
        counted = run.record_plan() if run is not None else None
        attempt = call.arg(self.attempt_arg)
        attempt = attempt if isinstance(attempt, int) else counted
        call.state["plan_id"] = str(plan_id)
        safe_set(span, Ctx.PLAN_ID, str(plan_id))
        safe_set(span, Ctx.ATTEMPT_NUMBER, attempt if isinstance(attempt, int) else 1)

    def success(self, span: Any, call: Call, result: Any) -> None:
        steps = (
            resolve(self.steps_from, call, result)
            if self.steps_from
            else (result if isinstance(result, (list, tuple)) else get_field(result, "steps"))
        )
        items = as_list(steps) if steps is not None else None
        if items is not None:
            safe_set(span, Ctx.PLAN_STEP_COUNT, len(items))
        run = current_run()
        if run is not None:
            run.plan_id, run.plan_step_count = call.state.get("plan_id"), (len(items) if items is not None else None)

    def finish(self, span: Any, call: Call, exc: BaseException | None) -> None:
        run = current_run()
        observe(Metric.AGENT_PLAN_DURATION, call.elapsed_ms(), {Ctx.AGENT_ID: run.agent_id if run else None})


def _trace_planning(
    *,
    plan_id: str | Callable[..., str] | None = None,
    attempt_arg: str = "attempt",
    steps_from: Callable[[Any], Any] | None = None,
    failure_from: Any = None,
) -> Callable[[F], F]:
    """Trace plan generation as ``agent.plan`` (planning latency = span duration)."""

    def decorator(fn: F) -> F:
        return wrap(fn, PlanningSpec(plan_id, attempt_arg, steps_from, failure_from))

    return decorator
