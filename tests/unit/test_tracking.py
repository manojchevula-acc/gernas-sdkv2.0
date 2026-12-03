"""The framework entry points, and decision 5: a model call outside a run has no agent_run_id."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

import gernas
from gernas.adapters.langchain import GernasCallbackHandler


class FakeRunnable:
    """Just enough of a LangChain runnable for ``instrument`` to bind a handler."""

    def __init__(self) -> None:
        self.config: dict = {}

    def with_config(self, **kwargs):
        self.config = kwargs
        return self


def test_a_model_root_keeps_the_agent_identity_it_was_bound_to(spans):
    """The callback path always has an agent_id (instrument() requires one), so the root
    model call belongs to that run. A model call with no run at all is the client patch's
    case, and that span carries no agent_run_id (see test_patching)."""
    handler = GernasCallbackHandler("faq_agent", agent_type="worker")
    run_id = uuid4()

    handler.on_llm_start(
        {"name": "ChatOpenAI"},
        ["hello"],
        run_id=run_id,
        parent_run_id=None,
        invocation_params={"model": "gpt-4o"},
        metadata={"ls_provider": "azure"},
    )
    handler.on_llm_end(
        SimpleNamespace(
            llm_output={"token_usage": {"prompt_tokens": 3, "completion_tokens": 2}},
            generations=[],
        ),
        run_id=run_id,
    )

    (agent,) = spans("agent.run")
    (span,) = spans("llm.call")
    assert span.attributes["gernas.model_id"] == "gpt-4o"
    assert span.attributes["gernas.use_case_id"] == "UC-TEST"  # the envelope is still there
    assert span.attributes["gernas.agent_run_id"] == agent.attributes["gernas.agent_run_id"]


def test_a_chain_root_still_opens_an_agent_run(spans):
    handler = GernasCallbackHandler("faq_agent", agent_type="worker")
    run_id = uuid4()

    handler.on_chain_start({"name": "RunnableSequence"}, {"q": "hello"}, run_id=run_id, parent_run_id=None)
    handler.on_chain_end({"answer": "hi"}, run_id=run_id)

    (span,) = spans("agent.run")
    assert span.attributes["gernas.agent_id"] == "faq_agent"
    assert span.attributes["gernas.agent_run_id"]


def test_track_langchain_binds_the_handler():
    runnable = FakeRunnable()
    result = gernas.track_langchain(runnable, agent_id="faq_agent", agent_type="worker")

    assert result is runnable
    (handler,) = runnable.config["callbacks"]
    assert isinstance(handler, GernasCallbackHandler)
    assert handler.framework == "langchain"


def test_track_langgraph_uses_the_langgraph_framework_name():
    graph = FakeRunnable()
    gernas.track_langgraph(graph, agent_id="onboarding_orchestrator", agent_type="orchestrator")

    (handler,) = graph.config["callbacks"]
    assert handler.framework == "langgraph"


def test_track_agent_framework_returns_middlewares_and_disables_native_spans(monkeypatch):
    pytest.importorskip("agent_framework")
    from gernas.adapters import agent_framework as adapter

    called = []
    monkeypatch.setattr(adapter, "disable_native_telemetry", lambda: called.append(True))

    middlewares = gernas.track_agent_framework("kyc_worker", agent_type="worker", provider="azure_openai")

    assert called == [True]
    assert len(middlewares) == 3
