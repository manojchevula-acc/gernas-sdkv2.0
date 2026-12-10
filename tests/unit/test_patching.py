"""Client patching: one span per model call, without a decorator and without breaking the caller."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from opentelemetry import trace

import gernas
from gernas.adapters import patching
from gernas.attributes import Ctx, SpanName


def openai_response(prompt_tokens=12, completion_tokens=5):
    return SimpleNamespace(
        usage=SimpleNamespace(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens),
        choices=[SimpleNamespace(finish_reason="stop")],
        model="gpt-4o-2024-08-06",
    )


def bedrock_response(input_tokens=12, output_tokens=5):
    return {"usage": {"inputTokens": input_tokens, "outputTokens": output_tokens}, "output": {"message": {}}}


@pytest.fixture(autouse=True)
def clean_patch_state(monkeypatch):
    """Each test starts from an unpatched state so the module globals stay honest."""
    monkeypatch.setattr(patching, "_patched", set())
    monkeypatch.setattr(patching, "_warned", set())


def test_the_wrapper_produces_a_model_span(spans):
    def original(self, *args, **kwargs):
        return openai_response()

    wrapped = patching._wrap(original, SpanName.LLM, "openai")
    result = wrapped(object(), model="gpt-4o")

    assert result.usage.prompt_tokens == 12  # the caller still gets the real response
    (span,) = spans("llm.call")
    assert span.attributes[Ctx.PROVIDER] == "openai"
    assert span.attributes[Ctx.MODEL_ID] == "gpt-4o-2024-08-06"  # the model that answered
    assert span.attributes[Ctx.DEPLOYMENT_ID] == "gpt-4o"  # what the code asked for
    assert span.attributes[Ctx.TOKEN_INPUT] == 12
    assert span.attributes[Ctx.TOKEN_OUTPUT] == 5
    assert span.attributes[Ctx.EXECUTION_STATUS] == "ok"
    assert span.attributes[Ctx.OPERATION] == SpanName.LLM
    # decision 5: a model call with no run carries no agent identity
    assert Ctx.AGENT_RUN_ID not in span.attributes
    assert Ctx.AGENT_ID not in span.attributes


def test_an_azure_openai_client_is_labelled_azure_openai(spans):
    openai = pytest.importorskip("openai")

    def original(self, *args, **kwargs):
        return openai_response()

    client = openai.AzureOpenAI(api_key="k", api_version="2024-06-01", azure_endpoint="https://x.openai.azure.com")
    resource = SimpleNamespace(_client=client)
    patching._wrap(original, SpanName.LLM, "openai")(resource, model="gpt-41-deployment")

    (span,) = spans("llm.call")
    assert span.attributes[Ctx.PROVIDER] == "azure_openai"
    assert span.attributes[Ctx.DEPLOYMENT_ID] == "gpt-41-deployment"


def test_a_patched_call_counts_as_a_run_step_and_records_call_metrics(spans, metric_points):
    from gernas.attributes import Metric

    def original(self, *args, **kwargs):
        return openai_response()

    @gernas.trace("patched_worker", kind="agent", agent_type="worker")
    def run():
        patching._wrap(original, SpanName.LLM, "openai")(object(), model="gpt-4o")
        patching._wrap(original, SpanName.LLM, "openai")(object(), model="gpt-4o")

    run()

    (agent,) = spans("agent.run")
    assert agent.attributes[Ctx.STEP_COUNT] == 2
    calls = metric_points()[Metric.LLM_CALLS]
    assert sum(value for attrs, value in calls if attrs.get(Ctx.MODEL_ID) == "gpt-4o-2024-08-06") == 2


def test_an_embedding_call_uses_the_embedding_operation(spans):
    def original(self, *args, **kwargs):
        return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=7))

    patching._wrap(original, SpanName.EMBEDDING, "openai")(object(), model="text-embedding-3-small")

    (span,) = spans("embedding.create")
    assert span.attributes[Ctx.TOKEN_INPUT] == 7


def test_a_failing_call_is_recorded_and_the_error_still_reaches_the_caller(spans):
    def original(self, *args, **kwargs):
        raise TimeoutError("upstream")

    with pytest.raises(TimeoutError):
        patching._wrap(original, SpanName.LLM, "openai")(object(), model="gpt-4o")

    (span,) = spans("llm.call")
    assert span.attributes[Ctx.EXECUTION_STATUS] == "error"
    assert span.attributes[Ctx.ERROR_CATEGORY] == "timeout"


def test_a_streaming_call_is_traced_until_the_stream_ends(spans):
    class FakeStream:
        def __init__(self, items):
            self._items = iter(items)
            self.closed = False

        def __iter__(self):
            return self

        def __next__(self):
            return next(self._items)

        def close(self):
            self.closed = True

    def original(self, *args, **kwargs):
        return FakeStream(
            [
                SimpleNamespace(choices=[SimpleNamespace(finish_reason=None)]),
                SimpleNamespace(
                    choices=[SimpleNamespace(finish_reason="stop")],
                    usage=SimpleNamespace(prompt_tokens=4, completion_tokens=2),
                ),
            ]
        )

    stream = patching._wrap(original, SpanName.LLM, "openai")(object(), model="gpt-4o", stream=True)

    assert spans() == []  # the span stays open while the stream is live
    assert len(list(stream)) == 2

    (span,) = spans("llm.call")
    assert span.attributes[Ctx.TOKEN_INPUT] == 4
    assert span.attributes[Ctx.TOKEN_OUTPUT] == 2
    assert span.attributes[Ctx.STOP_REASON] == "stop"
    assert Ctx.TTFT_MS in span.attributes


def test_closing_a_stream_ends_the_span_once(spans):
    class FakeStream:
        def __iter__(self):
            return iter(())

        def close(self):
            pass

    stream = patching._wrap(lambda self, **kw: FakeStream(), SpanName.LLM, "openai")(object(), model="m", stream=True)
    stream.close()
    stream.close()  # idempotent

    assert len(spans("llm.call")) == 1


def test_a_stream_used_as_a_context_manager_still_works(spans):
    class FakeStream:
        def __init__(self):
            self.entered = False

        def __iter__(self):
            return iter([SimpleNamespace(usage=SimpleNamespace(prompt_tokens=2, completion_tokens=1))])

        def __enter__(self):
            self.entered = True
            return self

        def __exit__(self, *exc):
            return False

    stream = patching._wrap(lambda self, **kw: FakeStream(), SpanName.LLM, "openai")(object(), model="m", stream=True)
    with stream as handle:
        assert handle is stream
        list(handle)

    assert stream.entered  # the provider's own context manager still ran
    assert len(spans("llm.call")) == 1


def test_an_async_stream_is_traced(spans):
    import asyncio

    class FakeAsyncStream:
        def __init__(self):
            self._items = iter(
                [
                    SimpleNamespace(choices=[SimpleNamespace(finish_reason=None)]),
                    SimpleNamespace(
                        choices=[SimpleNamespace(finish_reason="stop")],
                        usage=SimpleNamespace(prompt_tokens=6, completion_tokens=3),
                    ),
                ]
            )

        def __aiter__(self):
            return self

        async def __anext__(self):
            try:
                return next(self._items)
            except StopIteration:
                raise StopAsyncIteration from None

    async def original(self, *args, **kwargs):
        return FakeAsyncStream()

    async def drain():
        stream = await patching._wrap_async(original, SpanName.LLM, "openai")(object(), model="m", stream=True)
        return [item async for item in stream]

    assert len(asyncio.run(drain())) == 2
    (span,) = spans("llm.call")
    assert span.attributes[Ctx.TOKEN_OUTPUT] == 3


def test_a_call_inside_a_gernas_model_span_is_not_wrapped_again(spans):
    def original(self, *args, **kwargs):
        return openai_response()

    wrapped = patching._wrap(original, SpanName.LLM, "openai")
    tracer = trace.get_tracer("test")
    with tracer.start_as_current_span("llm.call") as outer:
        outer.set_attribute(Ctx.OPERATION, SpanName.LLM)
        wrapped(object(), model="gpt-4o")

    assert len(spans()) == 1  # only the outer span; the patch stood down


def test_async_clients_are_wrapped_too(spans):
    import asyncio

    async def original(self, *args, **kwargs):
        return openai_response()

    result = asyncio.run(patching._wrap_async(original, SpanName.LLM, "anthropic")(object(), model="claude"))
    assert result.usage.completion_tokens == 5
    (span,) = spans("llm.call")
    assert span.attributes[Ctx.PROVIDER] == "anthropic"


def test_the_real_client_classes_are_wrapped():
    patched = patching.patch_llm_clients(["openai", "anthropic"])

    from anthropic.resources.messages import AsyncMessages, Messages
    from openai.resources.chat.completions import AsyncCompletions, Completions
    from openai.resources.embeddings import Embeddings

    assert set(patched) == {"openai", "anthropic"}
    for cls in (Completions, AsyncCompletions, Embeddings):
        assert getattr(cls.create, "__gernas_patched__", None) == "openai"
    for cls in (Messages, AsyncMessages):
        assert getattr(cls.create, "__gernas_patched__", None) == "anthropic"


def test_patching_twice_changes_nothing():
    first = patching.patch_llm_clients(["openai"])
    method = __import__("openai.resources.chat.completions", fromlist=["Completions"]).Completions.create
    second = patching.patch_llm_clients(["openai"])

    assert first == second == ["openai"]
    assert __import__("openai.resources.chat.completions", fromlist=["Completions"]).Completions.create is method


def test_an_unsupported_version_is_skipped_with_one_warning(monkeypatch, caplog):
    monkeypatch.setitem(patching._MINIMUM, "openai", (99, 0))
    with caplog.at_level(logging.WARNING, logger="gernas"):
        assert patching.patch_llm_clients(["openai"]) == []
        assert patching.patch_llm_clients(["openai"]) == []

    assert patching.patched_providers() == ()
    messages = [record.message for record in caplog.records if "older than the tested" in record.message]
    assert len(messages) == 1


def test_an_unknown_provider_warns_and_is_ignored(caplog):
    with caplog.at_level(logging.WARNING, logger="gernas"):
        assert patching.patch_llm_clients(["mystery"]) == []
    assert any("unknown LLM provider" in record.message for record in caplog.records)


def test_bedrock_converse_reports_camel_case_tokens(spans):
    def original(self, operation_name, api_params):
        return bedrock_response()

    patching._wrap_make_api_call(original)(object(), "Converse", {"modelId": "anthropic.claude-3"})

    (span,) = spans("llm.call")
    assert span.attributes[Ctx.PROVIDER] == "bedrock"
    assert span.attributes[Ctx.MODEL_ID] == "anthropic.claude-3"
    assert span.attributes[Ctx.TOKEN_INPUT] == 12
    assert span.attributes[Ctx.TOKEN_OUTPUT] == 5


def test_bedrock_invoke_model_is_traced_and_its_body_is_replayed(spans):
    payload = b'{"usage": {"input_tokens": 11, "output_tokens": 3}, "content": []}'

    class FakeBody:
        def read(self):
            return payload

    def original(self, operation_name, api_params):
        return {"body": FakeBody(), "contentType": "application/json"}

    result = patching._wrap_make_api_call(original)(object(), "InvokeModel", {"modelId": "anthropic.claude-3"})

    assert result["body"].read() == payload  # the caller still gets the payload
    (span,) = spans("llm.call")
    assert span.attributes[Ctx.TOKEN_INPUT] == 11
    assert span.attributes[Ctx.TOKEN_OUTPUT] == 3


def test_bedrock_other_operations_are_passed_through(spans):
    seen = []

    def original(self, operation_name, api_params):
        seen.append(operation_name)
        return {"body": "payload"}

    result = patching._wrap_make_api_call(original)(object(), "GetObject", {"Bucket": "b"})

    assert result == {"body": "payload"}
    assert seen == ["GetObject"]
    assert spans() == []


def test_configure_patches_the_clients_named_in_the_file(tmp_path, monkeypatch):
    monkeypatch.setattr(patching, "_patched", set())
    path = tmp_path / "gernas-telemetry.yaml"
    path.write_text(
        "schema_version: 1\n"
        "application: {service_name: s, use_case_id: u, application_id: a, business_domain: b, environment: dev}\n"
        "export: {exporter: console}\n"
        "auto: {llm_clients: [anthropic]}\n",
        encoding="utf-8",
    )
    try:
        gernas.configure(path)
        assert patching.patched_providers() == ("anthropic",)
    finally:
        from gernas import settings

        settings.set_catalogue(None)


def test_an_async_embedding_call_is_traced(spans):
    import asyncio

    async def original(self, *args, **kwargs):
        return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=9))

    asyncio.run(patching._wrap_async(original, SpanName.EMBEDDING, "openai")(object(), model="embed-3"))

    (span,) = spans("embedding.create")
    assert span.attributes[Ctx.TOKEN_INPUT] == 9


def test_a_missing_library_is_skipped_silently(monkeypatch, caplog):
    import sys

    monkeypatch.setitem(sys.modules, "openai", None)
    with caplog.at_level(logging.WARNING, logger="gernas"):
        assert patching.patch_llm_clients(["openai"]) == []

    assert patching.patched_providers() == ()
    assert caplog.records == []  # not installed is normal, not a warning


def test_a_broken_span_never_breaks_the_call():
    class BrokenSpan:
        def set_attribute(self, *args, **kwargs):
            raise RuntimeError("span is gone")

        def set_status(self, *args, **kwargs):
            raise RuntimeError("span is gone")

        def end(self):
            raise RuntimeError("span is gone")

    patching._finish(BrokenSpan(), SpanName.LLM, "openai", "gpt-4o", openai_response(), None)  # must not raise


# ── the Responses API, parse(), and the model that answered ─────────────────


def responses_api_result(status="completed", reason=None):
    return SimpleNamespace(
        object="response",
        model="gpt-4o-2024-08-06",
        status=status,
        incomplete_details=SimpleNamespace(reason=reason) if reason else None,
        usage=SimpleNamespace(
            input_tokens=20, output_tokens=8, input_tokens_details=SimpleNamespace(cached_tokens=4)
        ),
    )


def test_a_responses_api_call_records_tokens_cache_and_status(spans):
    patching._wrap(lambda self, **kw: responses_api_result(), SpanName.LLM, "openai")(object(), model="gpt-4o")
    (span,) = spans("llm.call")
    a = span.attributes
    assert (a[Ctx.TOKEN_INPUT], a[Ctx.TOKEN_OUTPUT], a[Ctx.TOKEN_CACHED]) == (20, 8, 4)
    assert a[Ctx.STOP_REASON] == "completed" and a[Ctx.MODEL_ID] == "gpt-4o-2024-08-06"


def test_an_incomplete_response_records_why_it_stopped(spans):
    result = responses_api_result(status="incomplete", reason="max_output_tokens")
    patching._wrap(lambda self, **kw: result, SpanName.LLM, "openai")(object(), model="gpt-4o")
    assert spans("llm.call")[0].attributes[Ctx.STOP_REASON] == "max_output_tokens"


def test_a_streamed_responses_api_call_takes_usage_from_the_completed_event(spans):
    events = [
        SimpleNamespace(type="response.output_text.delta", delta="Hi"),
        SimpleNamespace(type="response.completed", response=responses_api_result()),
    ]
    stream = patching._wrap(lambda self, **kw: iter(events), SpanName.LLM, "openai")(
        object(), model="gpt-4o", stream=True
    )
    assert [e.type for e in stream] == ["response.output_text.delta", "response.completed"]
    a = spans("llm.call")[0].attributes
    assert (a[Ctx.TOKEN_INPUT], a[Ctx.TOKEN_OUTPUT]) == (20, 8)
    assert a[Ctx.MODEL_ID] == "gpt-4o-2024-08-06" and a[Ctx.STOP_REASON] == "completed"


def test_the_openai_patch_covers_responses_and_parse():
    openai = pytest.importorskip("openai")
    from openai.resources.chat.completions import Completions

    patching.patch_llm_clients(["openai"])
    assert patching._already_patched(Completions.parse)
    try:
        from openai.resources.responses import AsyncResponses, Responses
    except ImportError:
        pytest.skip(f"openai {openai.__version__} has no Responses API")
    for cls in (Responses, AsyncResponses):
        assert patching._already_patched(cls.create) and patching._already_patched(cls.parse)


def test_a_rate_card_entry_prices_its_dated_versions(rate_card):
    from gernas.cost import estimate_cost

    exact = estimate_cost("gpt-4o", "azure_openai", 1000, 1000, str(rate_card))
    assert exact is not None
    assert estimate_cost("gpt-4o-2024-08-06", "azure_openai", 1000, 1000, str(rate_card)) == exact
    assert estimate_cost("gpt-4o-0513", "azure_openai", 1000, 1000, str(rate_card)) == exact
    assert estimate_cost("gpt-4o-mini", "azure_openai", 1000, 1000, str(rate_card)) is None  # another model
    assert estimate_cost("gpt-4", "azure_openai", 1000, 1000, str(rate_card)) is None
