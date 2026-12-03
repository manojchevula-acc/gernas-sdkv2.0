"""``@gernas.trace``: the kind comes from the config file, the wrapper keeps the function."""

from __future__ import annotations

import inspect
import logging

import gernas
from gernas import settings

CATALOGUE = """schema_version: 1
agents:
  kyc_worker:
    agent_name: KycWorker
    agent_type: worker
    framework: agent_framework
tools:
  fetch_profile:
    tool_type: api
    tool_version: "2.1"
    dependency: core-banking
steps:
  validate_application: {step_type: validation}
"""


def catalogue(tmp_path):
    path = tmp_path / "gernas.yaml"
    path.write_text(CATALOGUE, encoding="utf-8")
    return settings.load(path)


def test_the_kind_comes_from_the_file(tmp_path, spans):
    cat = catalogue(tmp_path)

    with settings.use_catalogue(cat):

        @gernas.trace
        def kyc_worker(x):
            return x

        kyc_worker(1)

    (span,) = spans("agent.run")
    assert span.attributes["gernas.agent_id"] == "kyc_worker"
    assert span.attributes["gernas.agent_type"] == "worker"
    assert span.attributes["gernas.agent_name"] == "KycWorker"
    assert span.attributes["gernas.framework"] == "agent_framework"


def test_explicit_kind_and_values_win(tmp_path, spans):
    cat = catalogue(tmp_path)

    with settings.use_catalogue(cat):

        @gernas.trace("fetch_profile", tool_type="mcp")
        def fetch_profile(customer_id):
            return {"ok": True}

        fetch_profile("C-1")

    (span,) = spans("tool.call")
    assert span.attributes["gernas.tool_id"] == "fetch_profile"
    assert span.attributes["gernas.tool_type"] == "mcp"  # explicit beats the file's "api"
    assert span.attributes["gernas.dependency"] == "core-banking"  # the file still applies


def test_a_name_absent_from_the_file_runs_untraced_and_warns_once(spans, caplog):
    with settings.use_catalogue(None), caplog.at_level(logging.WARNING, logger="gernas"):

        @gernas.trace("never_declared_function")
        def never_declared_function():
            return "ran"

        assert never_declared_function() == "ran"
        assert never_declared_function() == "ran"

    assert spans() == []
    messages = [r.message for r in caplog.records if "never_declared_function" in r.message]
    assert len(messages) == 1  # warned once, not per call


def test_the_function_nature_is_preserved():
    async def coro():
        return 1

    def gen():
        yield 1

    async def agen():
        yield 1

    def plain():
        return 1

    assert inspect.iscoroutinefunction(gernas.trace(coro))
    assert inspect.isgeneratorfunction(gernas.trace(gen))
    assert inspect.isasyncgenfunction(gernas.trace(agen))
    assert not inspect.iscoroutinefunction(gernas.trace(plain))
    assert gernas.trace(plain).__name__ == "plain"


def test_decorating_before_the_catalogue_exists_still_works(tmp_path, spans):
    @gernas.trace
    def validate_application():
        return True

    with settings.use_catalogue(catalogue(tmp_path)):
        validate_application()

    (span,) = spans("agent.step")
    assert span.attributes["gernas.step_type"] == "validation"


def test_async_functions_are_awaited_inside_the_span(tmp_path, spans):
    cat = catalogue(tmp_path)

    with settings.use_catalogue(cat):

        @gernas.trace
        async def kyc_worker(value):
            return value * 2

        import asyncio

        assert asyncio.run(kyc_worker(21)) == 42

    (span,) = spans("agent.run")
    assert span.attributes["gernas.termination_reason"] == "completed"


def test_the_same_span_as_the_old_decorator(tmp_path, spans):
    cat = catalogue(tmp_path)

    def body():
        return True

    old = gernas.trace_agent("kyc_worker", agent_type="worker", name="KycWorker", framework="agent_framework")(body)
    with settings.use_catalogue(cat):
        new = gernas.trace("kyc_worker")(body)
        old()
        new()

    first, second = spans("agent.run")
    keys = ("gernas.agent_id", "gernas.agent_name", "gernas.agent_type", "gernas.framework", "gernas.operation")
    assert {k: first.attributes[k] for k in keys} == {k: second.attributes[k] for k in keys}


def test_an_unknown_kind_is_refused(spans, caplog):
    with settings.use_catalogue(None), caplog.at_level(logging.WARNING, logger="gernas"):

        @gernas.trace("teleporting_function", kind="teleport")
        def teleporting_function():
            return 1

        assert teleporting_function() == 1

    assert spans() == []
    assert any("unknown kind" in record.message for record in caplog.records)


def test_a_kind_missing_its_required_value_is_untraced(spans, caplog):
    with settings.use_catalogue(None), caplog.at_level(logging.WARNING, logger="gernas"):

        @gernas.trace("agent_without_a_type", kind="agent")
        def agent_without_a_type():
            return 1

        assert agent_without_a_type() == 1

    assert spans() == []
    assert any("agent_type" in record.message for record in caplog.records)


def test_generators_are_traced(tmp_path, spans):
    import asyncio

    cat = catalogue(tmp_path)

    with settings.use_catalogue(cat):

        @gernas.trace
        def kyc_worker():
            yield 1
            yield 2

        @gernas.trace("kyc_worker")
        async def kyc_worker_stream():
            yield 1

        assert list(kyc_worker()) == [1, 2]

        async def drain():
            return [item async for item in kyc_worker_stream()]

        assert asyncio.run(drain()) == [1]

    assert len(spans("agent.run")) == 2


def test_the_hitl_kind_opens_and_closes_an_approval(spans):
    with settings.use_catalogue(None):

        @gernas.trace("credit_limit_override", kind="hitl")
        def request_approval():
            return "apr-1"

        assert request_approval() == "apr-1"

    assert gernas.complete_hitl("apr-1", "approved") is True
    (span,) = spans("hitl.approval")
    assert span.attributes["gernas.hitl_outcome"] == "approved"


def test_a_failed_when_rule_in_the_file_becomes_a_soft_failure(tmp_path, spans):
    path = tmp_path / "rules.yaml"
    path.write_text(
        "schema_version: 1\n"
        "agents:\n"
        "  kyc_worker:\n"
        "    agent_type: worker\n"
        "    failed_when: {field: agent_run_status, equals: false}\n",
        encoding="utf-8",
    )
    cat = settings.load(path)

    with settings.use_catalogue(cat):

        @gernas.trace
        def kyc_worker():
            return {"agent_run_status": False}

        kyc_worker()

    (span,) = spans("agent.run")
    assert span.attributes["gernas.execution_status"] == "error"
    assert span.attributes["gernas.termination_reason"] == "error"
