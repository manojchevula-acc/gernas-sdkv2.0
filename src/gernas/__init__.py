"""Gernas SDK — GERNAS Agent Telemetry SDK (``pip install gernas-telemetry``, ``import gernas``).

Implements the GERNAS Enterprise Telemetry & Observability Blueprint on OpenTelemetry:
the canonical telemetry context (Blueprint §2) on every signal, export to the GERNAS
OTel Collector (§1), and the agent / model / tool / knowledge / safety telemetry of
§3, §5 and §6 — the same model for Microsoft Agent Framework, LangChain, LangGraph and
custom Python agents::

    import gernas

    @gernas.trace                        # gernas-telemetry.yaml decides the kind:  agents: {run: {agent_type: worker}}
    async def run(question: str) -> str: ...

``@gernas.trace`` is the only decorator. The section a name appears in under
``gernas-telemetry.yaml`` (``agents``, ``tools``, ``llms``, ``use_cases``, …) decides what it records;
``@gernas.trace(kind="tool", tool_type="api")`` sets the same in code.
"""

from collections.abc import Mapping
from typing import Any

from gernas._version import __version__
from gernas.adapters.patching import patch_llm_clients
from gernas.attributes import Ctx, Metric, SpanName
from gernas.config import GernasConfig, GernasConfigError
from gernas.context import (
    attach_headers,
    correlation,
    extract_context,
    gernas_task,
    inject_context,
    request_context,
    wrap_in_context,
)
from gernas.decorators import mark_fallback, trace
from gernas.decorators._core import failed_on_http_status, failed_when
from gernas.evaluation import record_evaluation
from gernas.hitl import complete_hitl, start_hitl
from gernas.redaction import DROP, set_redaction_hook
from gernas.run_state import record_retry, set_termination_reason
from gernas.settings import configure
from gernas.tracer import GernasHandle, init_gernas, runtime
from gernas.tracking import track_agent_framework, track_langchain, track_langgraph


def annotate(attributes: Mapping[str, Any]) -> None:
    """Set registry attributes (``Ctx.*`` keys) on the current span, e.g. ``Ctx.COMPUTE_UNITS``.

    Values pass through the same redaction as SDK-written attributes; never raises.
    """
    from opentelemetry import trace

    from gernas.tracer import safe_set_many

    safe_set_many(trace.get_current_span(), attributes)


def _install_hooks() -> None:
    """FastAPI / Starlette apps get request spans with no code (``auto.asgi``); never raises."""
    try:
        from gernas import auto as _auto

        _auto.install_asgi_hook()
    except Exception:  # noqa: BLE001 - importing gernas must never fail because of a hook
        pass


_install_hooks()


__all__ = [
    "__version__",
    # setup
    "configure",
    "patch_llm_clients",
    "init_gernas",
    "GernasConfig",
    "GernasConfigError",
    "GernasHandle",
    # semantic conventions
    "Ctx",
    "SpanName",
    "Metric",
    # the decorator
    "trace",
    # framework entry points
    "track_langchain",
    "track_langgraph",
    "track_agent_framework",
    # run / call helpers
    "start_hitl",
    "complete_hitl",
    "record_retry",
    "set_termination_reason",
    "mark_fallback",
    "record_evaluation",
    "annotate",
    # declarative soft failure + process lifecycle
    "failed_when",
    "failed_on_http_status",
    "runtime",
    # context propagation
    "request_context",
    "correlation",
    "inject_context",
    "extract_context",
    "attach_headers",
    "gernas_task",
    "wrap_in_context",
    # privacy
    "set_redaction_hook",
    "DROP",
]
