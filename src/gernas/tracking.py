"""One-line entry points for the framework adapters.

Each function is a thin alias over the adapter it names — the same handler, the same
spans, the same attributes — so a use case does not have to remember which module
holds which function::

    chain = gernas.track_langchain(chain, agent_id="faq_agent", agent_type="worker")
    graph = gernas.track_langgraph(graph, agent_id="onboarding_orchestrator", agent_type="orchestrator")
    agent = Agent(client, middleware=gernas.track_agent_framework(
        "kyc_worker", agent_type="worker", provider="azure_openai"))

The framework package stays optional: nothing here imports it until the function is
called.
"""

from __future__ import annotations

import logging
from typing import Any

_log = logging.getLogger("gernas")


def track_langchain(
    runnable: Any,
    *,
    agent_id: str,
    agent_type: str,
    provider: str | None = None,
    agent_name: str | None = None,
    agent_version: str | None = None,
    trace_tools: bool = True,
) -> Any:
    """Attach the GERNAS callback handler to a LangChain runnable."""
    from gernas.adapters.langchain import instrument

    return instrument(
        runnable,
        agent_id=agent_id,
        agent_type=agent_type,
        provider=provider,
        agent_name=agent_name,
        agent_version=agent_version,
        framework="langchain",
        trace_tools=trace_tools,
    )


def track_langgraph(
    graph: Any,
    *,
    agent_id: str,
    agent_type: str,
    provider: str | None = None,
    agent_name: str | None = None,
    agent_version: str | None = None,
    trace_tools: bool = True,
) -> Any:
    """Attach the GERNAS callback handler to a compiled LangGraph graph."""
    from gernas.adapters.langgraph import instrument_graph

    return instrument_graph(
        graph,
        agent_id=agent_id,
        agent_type=agent_type,
        provider=provider,
        agent_name=agent_name,
        agent_version=agent_version,
        trace_tools=trace_tools,
    )


def track_agent_framework(
    agent_id: str,
    *,
    agent_type: str,
    provider: str,
    mcp_server: str | None = None,
    version: str | None = None,
    trace_functions: bool = True,
    disable_native: bool = True,
) -> list[Any]:
    """Middlewares for ``Agent(client, middleware=...)``, with MAF's own spans switched off.

    ``disable_native=True`` calls ``disable_native_telemetry()`` so Agent Framework
    does not emit a second set of ``invoke_agent`` / ``chat`` / ``execute_tool`` spans
    (and, with sensitive-data capture on, the raw prompts) next to the GERNAS spans.
    """
    from gernas.adapters.agent_framework import disable_native_telemetry, gernas_middleware

    if disable_native:
        try:
            disable_native_telemetry()
        except Exception as exc:  # noqa: BLE001 - a telemetry failure must never break the agent
            _log.warning("gernas: could not disable Agent Framework's native telemetry: %s", exc)
    return gernas_middleware(
        agent_id,
        agent_type=agent_type,
        provider=provider,
        mcp_server=mcp_server,
        version=version,
        trace_functions=trace_functions,
    )


__all__ = ["track_agent_framework", "track_langchain", "track_langgraph"]
