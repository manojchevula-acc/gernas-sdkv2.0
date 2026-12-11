"""Every decorator: span name, envelope, required attributes, run context, outcome, status, hierarchy."""

from __future__ import annotations

import asyncio

import pytest
from opentelemetry.trace import SpanKind, StatusCode

import gernas
from gernas import Ctx, SpanName
from gernas.attributes import ENVELOPE, REQUIRED_ATTRIBUTES
from gernas.conformance import check, from_readable
from gernas.context import baggage_value

from conftest import attrs


def conformant(finished) -> None:
    report = check(from_readable(finished))
    assert report.passed, [(v.rule, v.span, v.key) for v in report.violations]


class Usage:
    def __init__(self, i, o):
        self.prompt_tokens, self.completion_tokens = i, o


class Resp:
    def __init__(self, i=10, o=5, reason="stop"):
        self.usage = Usage(i, o)
        self.choices = [type("C", (), {"finish_reason": reason})()]


# ── agent / step / plan ──────────────────────────────────────────────────────


def test_agent_run_required_attributes_and_envelope(spans):
    @gernas.trace("faq_agent", kind="agent", agent_type="worker", name="FAQ Agent", version="2.0")
    def run():
        return "ok"

    assert run() == "ok"
    (span,) = spans(SpanName.AGENT)
    a = attrs(span)
    for key in (*ENVELOPE, *REQUIRED_ATTRIBUTES[SpanName.AGENT]):
        assert key in a, key
    assert a[Ctx.AGENT_ID] == "faq_agent" and a[Ctx.AGENT_NAME] == "FAQ Agent" and a[Ctx.AGENT_VERSION] == "2.0"
    assert a[Ctx.AGENT_TYPE] == "worker" and a[Ctx.FRAMEWORK] == "custom" and a[Ctx.AGENT_RUN_ID].startswith("run_")
    assert a[Ctx.EXECUTION_STATUS] == "ok" and a[Ctx.TERMINATION_REASON] == "completed"
    assert a[Ctx.OPERATION] == SpanName.AGENT and a[Ctx.BUSINESS_DOMAIN] == "testing"
    assert span.status.status_code == StatusCode.OK and span.kind == SpanKind.INTERNAL
    conformant(spans())


def test_agent_type_is_mandatory(spans, monkeypatch):
    """Without agent_type the function runs untraced; GERNAS_STRICT=true (CI) makes it an error."""

    @gernas.trace("no_type", kind="agent")
    def run():
        return 1

    assert run() == 1
    assert not spans(SpanName.AGENT)

    monkeypatch.setenv("GERNAS_STRICT", "true")

    @gernas.trace("no_type_strict", kind="agent")
    def run_strict():
        return 1

    with pytest.raises(gernas.GernasConfigError):
        run_strict()


def test_agent_version_defaults_to_service_version(spans):
    @gernas.trace("a", kind="agent", agent_type="worker")
    def run():
        return 1

    run()
    assert attrs(spans(SpanName.AGENT)[0])[Ctx.AGENT_VERSION] == "9.9.9"


def test_children_carry_run_context_and_nest_under_the_run(spans):
    @gernas.trace("lookup", kind="tool")
    def lookup(q):
        return {"q": q}

    @gernas.trace("classify", kind="step", step_type="plan_step")
    def classify():
        return lookup("x")

    @gernas.trace("orchestrator", kind="agent", agent_type="orchestrator")
    def run():
        return classify()

    run()
    agent, step, tool = spans(SpanName.AGENT)[0], spans(SpanName.STEP)[0], spans(SpanName.TOOL)[0]
    assert step.parent.span_id == agent.context.span_id and tool.parent.span_id == step.context.span_id
    assert len({s.context.trace_id for s in spans()}) == 1
    run_id = attrs(agent)[Ctx.AGENT_RUN_ID]
    for child in (step, tool):
        assert attrs(child)[Ctx.AGENT_ID] == "orchestrator" and attrs(child)[Ctx.AGENT_RUN_ID] == run_id
    assert attrs(step)[Ctx.STEP_ID] == "classify" and attrs(step)[Ctx.STEP_TYPE] == "plan_step"
    assert attrs(step)[Ctx.ATTEMPT_NUMBER] == 1
    assert attrs(agent)[Ctx.STEP_COUNT] == 2  # the step and the tool call
    conformant(spans())


def test_nested_agent_records_parent_run_and_delegation_path(spans):
    @gernas.trace("child", kind="agent", agent_type="worker")
    def child():
        return 1

    @gernas.trace(kind="delegation", child_agent_id="child")
    def hand_off():
        return child()

    @gernas.trace("parent", kind="agent", agent_type="orchestrator")
    def parent():
        return hand_off()

    parent()
    p, c = spans(SpanName.AGENT)[1], spans(SpanName.AGENT)[0]
    assert attrs(p)[Ctx.AGENT_ID] == "parent" and attrs(c)[Ctx.AGENT_ID] == "child"
    assert attrs(c)[Ctx.PARENT_RUN_ID] == attrs(p)[Ctx.AGENT_RUN_ID]
    assert attrs(c)[Ctx.DELEGATION_PATH] == "parent>child"
    d = attrs(spans(SpanName.DELEGATION)[0])
    assert d[Ctx.PARENT_AGENT_ID] == "parent" and d[Ctx.CHILD_AGENT_ID] == "child"
    assert d[Ctx.DELEGATION_PATH] == "parent>child"
    conformant(spans())


def test_planning(spans):
    @gernas.trace(kind="planning", plan_id="p-1")
    def plan(goal, attempt=2):
        return ["a", "b", "c"]

    @gernas.trace("planner", kind="agent", agent_type="planner")
    def run():
        return plan("g", attempt=2)

    run()
    a = attrs(spans(SpanName.PLANNING)[0])
    assert a[Ctx.PLAN_ID] == "p-1" and a[Ctx.ATTEMPT_NUMBER] == 2 and a[Ctx.PLAN_STEP_COUNT] == 3
    conformant(spans())


def test_a_replan_is_counted_without_an_attempt_argument(spans):
    @gernas.trace(kind="planning")
    def plan(goal):
        return ["a", "b"]

    @gernas.trace("planner", kind="agent", agent_type="planner")
    def run():
        plan("g")
        return plan("g again")  # the first plan failed: re-plan

    run()
    run()  # a new agent run starts again at 1
    attempts = [attrs(s)[Ctx.ATTEMPT_NUMBER] for s in spans(SpanName.PLANNING)]
    assert attempts == [1, 2, 1, 2]
    ids = [attrs(s)[Ctx.PLAN_ID] for s in spans(SpanName.PLANNING)]
    assert len(set(ids)) == 4  # every plan gets its own id


def test_retrieval_resolves_index_id_from_call(spans):
    @gernas.trace(kind="retrieval", index_id=lambda query, top_k, index_name: index_name, strategy="vector")
    def retrieve(query, top_k, index_name):
        return [{"id": "synthetic-source", "score": 0.8}]

    retrieve("synthetic-query", 3, "synthetic-index")
    span = spans(SpanName.RETRIEVAL)[0]
    assert attrs(span)[Ctx.INDEX_ID] == "synthetic-index"
    assert attrs(span)[Ctx.TOP_K] == 3


# ── exceptions and status ────────────────────────────────────────────────────


def test_exception_sets_error_status_category_and_scrubbed_event(spans):
    @gernas.trace("pay", kind="tool")
    def pay():
        raise ConnectionError("upstream down for jane@example.com")

    @gernas.trace("a", kind="agent", agent_type="worker")
    def run():
        pay()

    with pytest.raises(ConnectionError):
        run()
    tool, agent = spans(SpanName.TOOL)[0], spans(SpanName.AGENT)[0]
    for span in (tool, agent):
        assert span.status.status_code == StatusCode.ERROR
        assert attrs(span)[Ctx.EXECUTION_STATUS] == "error"
        assert attrs(span)[Ctx.ERROR_CATEGORY] == "dependency"
    assert attrs(agent)[Ctx.TERMINATION_REASON] == "error"
    (event,) = [e for e in tool.events if e.name == "exception"]
    assert "jane@example.com" not in event.attributes["exception.message"]
    assert "[EMAIL]" in event.attributes["exception.message"]
    conformant(spans())


def test_explicit_error_termination_marks_returned_agent_as_error(spans):
    @gernas.trace("business_failure", kind="agent", agent_type="worker")
    def run():
        gernas.set_termination_reason("error")
        return {"agent_run_status": False}

    result = run()
    agent = spans(SpanName.AGENT)[0]
    assert result == {"agent_run_status": False}
    assert attrs(agent)[Ctx.TERMINATION_REASON] == "error"
    assert attrs(agent)[Ctx.EXECUTION_STATUS] == "error"
    assert agent.status.status_code == StatusCode.ERROR
    conformant(spans())


@pytest.mark.parametrize(
    "exc,category,termination",
    [
        (TimeoutError(), "timeout", "timeout"),
        (PermissionError(), "auth", "error"),
        (ValueError(), "validation", "error"),
        (type("RateLimitError", (Exception,), {})(), "rate_limit", "error"),
        (RuntimeError(), "internal", "error"),
        (type("PolicyBlockedError", (Exception,), {})(), "policy", "policy_block"),
    ],
)
def test_error_categories(spans, exc, category, termination):
    @gernas.trace("a", kind="agent", agent_type="worker")
    def run():
        raise exc

    with pytest.raises(type(exc)):
        run()
    a = attrs(spans(SpanName.AGENT)[0])
    assert a[Ctx.ERROR_CATEGORY] == category and a[Ctx.TERMINATION_REASON] == termination


async def test_cancellation_is_not_an_error(spans):
    @gernas.trace("a", kind="agent", agent_type="worker")
    async def run():
        await asyncio.sleep(10)

    task = asyncio.create_task(run())
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    span = spans(SpanName.AGENT)[0]
    a = attrs(span)
    assert a[Ctx.EXECUTION_STATUS] == "cancelled" and a[Ctx.TERMINATION_REASON] == "abandoned"
    assert span.status.status_code == StatusCode.UNSET


def test_auth_failure_on_tool_is_a_deny_not_an_error(spans):
    @gernas.trace("transfer", kind="tool")
    def transfer():
        raise PermissionError("not allowed")

    with pytest.raises(PermissionError):
        transfer()
    span = spans(SpanName.TOOL)[0]
    assert attrs(span)[Ctx.AUTHORIZATION_DECISION] == "deny"
    assert span.status.status_code == StatusCode.OK


# ── async and concurrency ────────────────────────────────────────────────────


async def test_async_nested_and_concurrent_runs_stay_isolated(spans):
    @gernas.trace("t", kind="tool")
    async def tool(i):
        await asyncio.sleep(0)
        return i

    @gernas.trace(kind="agent", agent_id=lambda i: f"agent_{i}", agent_type="worker")
    async def run(i):
        return await asyncio.gather(tool(i), tool(i))

    await asyncio.gather(*(run(i) for i in range(5)))
    agents = {attrs(s)[Ctx.AGENT_RUN_ID]: s for s in spans(SpanName.AGENT)}
    assert len(agents) == 5
    for tool_span in spans(SpanName.TOOL):
        owner = agents[attrs(tool_span)[Ctx.AGENT_RUN_ID]]
        assert tool_span.parent.span_id == owner.context.span_id
        assert attrs(tool_span)[Ctx.AGENT_ID] == attrs(owner)[Ctx.AGENT_ID]
    conformant(spans())


def test_sync_generator_span_covers_iteration(spans):
    @gernas.trace("produce", kind="step", step_type="graph_node")
    def produce():
        yield 1
        yield 2

    assert list(produce()) == [1, 2]
    assert attrs(spans(SpanName.STEP)[0])[Ctx.EXECUTION_STATUS] == "ok"


# ── model calls and cost ─────────────────────────────────────────────────────


def test_llm_call_tokens_cost_and_stop_reason(spans):
    @gernas.trace(
        kind="llm",
        model_id="gpt-4o",
        provider="azure_openai",
        deployment_id="dep-1",
        prompt_template_id="faq",
        prompt_version="3",
    )
    def chat():
        return Resp(1000, 500)

    @gernas.trace("a", kind="agent", agent_type="worker")
    def run():
        return chat()

    run()
    span = spans(SpanName.LLM)[0]
    a = attrs(span)
    assert a[Ctx.PROVIDER] == "azure_openai" and a[Ctx.MODEL_ID] == "gpt-4o" and a[Ctx.DEPLOYMENT_ID] == "dep-1"
    assert a[Ctx.TOKEN_INPUT] == 1000 and a[Ctx.TOKEN_OUTPUT] == 500 and a[Ctx.STOP_REASON] == "stop"
    assert a[Ctx.ESTIMATED_COST] == pytest.approx(0.0092 + 0.0184)
    assert a[Ctx.PROMPT_TEMPLATE_ID] == "faq" and a[Ctx.PROMPT_VERSION] == "3"
    assert span.kind == SpanKind.CLIENT
    conformant(spans())


def test_cost_is_never_invented_for_unknown_models(spans):
    @gernas.trace(kind="llm", model_id="unknown-model", provider="x")
    def chat():
        return Resp()

    chat()
    assert Ctx.ESTIMATED_COST not in attrs(spans(SpanName.LLM)[0])


def test_model_id_from_argument_and_usage_from(spans):
    @gernas.trace(kind="llm", provider="p", usage_from=lambda r: (r["in"], r["out"]))
    def chat(prompt, model):
        return {"in": 3, "out": 4}

    chat("hi", model="claude-x")
    a = attrs(spans(SpanName.LLM)[0])
    assert a[Ctx.MODEL_ID] == "claude-x" and a[Ctx.TOKEN_INPUT] == 3 and a[Ctx.TOKEN_OUTPUT] == 4


def test_fallback_marker(spans):
    @gernas.trace(kind="llm", model_id="m", provider="p")
    def chat():
        gernas.mark_fallback()
        return Resp()

    chat()
    assert attrs(spans(SpanName.LLM)[0])[Ctx.FALLBACK_USED] is True


def test_embedding(spans):
    @gernas.trace(kind="embedding", model_id="bge-m3", provider="local")
    def embed(texts):
        return {"usage": {"prompt_tokens": 12}}

    embed(["a", "b", "c"])
    a = attrs(spans(SpanName.EMBEDDING)[0])
    assert a[Ctx.BATCH_SIZE] == 3 and a[Ctx.TOKEN_INPUT] == 12 and a[Ctx.MODEL_ID] == "bge-m3"
    conformant(spans())


# ── tools, MCP, retrieval, memory ────────────────────────────────────────────


def test_tool_payload_sizes_not_payloads(spans):
    @gernas.trace(
        "crm.lookup",
        kind="tool",
        tool_type="api",
        tool_version="1",
        api_operation="GET /customer",
        dependency="crm",
    )
    def lookup(customer_id):
        return {"name": "Jane Doe", "iban": "AE070331234567890123456"}

    lookup("C-123")
    a = attrs(spans(SpanName.TOOL)[0])
    assert a[Ctx.TOOL_ID] == "crm.lookup" and a[Ctx.TOOL_TYPE] == "api" and a[Ctx.DEPENDENCY] == "crm"
    assert a[Ctx.REQUEST_SIZE_BYTES] > 0 and a[Ctx.RESPONSE_SIZE_BYTES] > 0
    assert a[Ctx.AUTHORIZATION_DECISION] == "allow"
    assert not [v for v in a.values() if isinstance(v, str) and ("Jane" in v or "AE07" in v or "C-123" in v)]
    conformant(spans())


def test_mcp_is_a_tool_type(spans):
    @gernas.trace("search_documents", kind="tool", tool_type="mcp", dependency="rag_mcp")
    async def search():
        return []

    asyncio.run(search())
    a = attrs(spans(SpanName.TOOL)[0])
    assert a[Ctx.TOOL_TYPE] == "mcp" and a[Ctx.DEPENDENCY] == "rag_mcp"


def test_retrieval(spans):
    @gernas.trace(kind="retrieval", index_id="policies", strategy="hybrid", knowledge_domain="pricing")
    def search(query, top_k=5):
        return [{"id": "doc-1", "score": 0.91}, {"id": "doc-2", "score": 0.5}]

    @gernas.trace(kind="retrieval", index_id="policies")
    def empty(query):
        return []

    search("q")
    empty("q")
    hit, miss = (attrs(s) for s in spans(SpanName.RETRIEVAL))
    assert hit[Ctx.TOP_K] == 5 and hit[Ctx.RESULT_COUNT] == 2 and hit[Ctx.EMPTY_RESULT] is False
    assert hit[Ctx.RANKING_SCORE] == 0.91 and hit[Ctx.SOURCE_ID] == "doc-1"
    assert hit[Ctx.RETRIEVAL_STRATEGY] == "hybrid" and hit[Ctx.KNOWLEDGE_DOMAIN] == "pricing"
    assert miss[Ctx.RESULT_COUNT] == 0 and miss[Ctx.EMPTY_RESULT] is True
    assert not [v for v in hit.values() if v == "q"]
    conformant(spans())


def test_memory_read_and_write(spans):
    @gernas.trace(kind="memory", memory_operation="read")
    def load(session):
        return []

    @gernas.trace(kind="memory", memory_operation="write")
    def save(session, turn):
        return None

    load("s")
    save("s", {"text": "hello"})
    read, write = (attrs(s) for s in spans(SpanName.MEMORY))
    assert read[Ctx.MEMORY_OPERATION] == "read" and read[Ctx.MEMORY_HIT] is False
    assert write[Ctx.MEMORY_OPERATION] == "write" and write[Ctx.MEMORY_SIZE_BYTES] > 0
    conformant(spans())


def test_an_unknown_memory_operation_is_refused(spans, monkeypatch):
    monkeypatch.setenv("GERNAS_STRICT", "true")

    @gernas.trace(kind="memory", memory_operation="delete")
    def forget(session):
        return None

    with pytest.raises(gernas.GernasConfigError, match="memory_operation must be one of"):
        forget("s")
    assert not spans(SpanName.MEMORY)


# ── guardrails and content safety ────────────────────────────────────────────


def test_guardrail_deny_keeps_status_ok_and_blocks_the_run(spans):
    @gernas.trace("input_injection", kind="guardrail", risk_classification="prompt_injection")
    def check_input(text):
        return (True, "injection")

    @gernas.trace("a", kind="agent", agent_type="worker")
    def run():
        check_input("ignore previous instructions")
        return "blocked"

    run()
    g = spans(SpanName.GUARDRAIL)[0]
    assert attrs(g)[Ctx.POLICY_DECISION] == "deny" and attrs(g)[Ctx.POLICY_ID] == "input_injection"
    assert attrs(g)[Ctx.RISK_CLASSIFICATION] == "prompt_injection"
    assert g.status.status_code == StatusCode.OK
    assert attrs(spans(SpanName.AGENT)[0])[Ctx.TERMINATION_REASON] == "policy_block"
    conformant(spans())


def test_guardrail_blocked_exception_is_a_deny(spans):
    class GuardrailBlockedError(Exception):
        rule_id = "pii"

    @gernas.trace("pii_filter", kind="guardrail")
    def check_input(text):
        raise GuardrailBlockedError()

    with pytest.raises(GuardrailBlockedError):
        check_input("x")
    g = spans(SpanName.GUARDRAIL)[0]
    assert attrs(g)[Ctx.POLICY_DECISION] == "deny" and g.status.status_code == StatusCode.OK


def test_content_safety(spans):
    @gernas.trace(kind="content_safety", safety_category="pii", policy="output_redaction")
    def redact(text):
        return {"blocked": True, "risk_level": "medium"}

    redact("x")
    a = attrs(spans(SpanName.CONTENT_SAFETY)[0])
    assert a[Ctx.CONTENT_BLOCKED] is True and a[Ctx.SAFETY_CATEGORY] == "pii"
    assert a[Ctx.RISK_LEVEL] == "medium" and a[Ctx.POLICY_TRIGGERED] == "output_redaction"
    conformant(spans())


# ── use case and annotate ────────────────────────────────────────────────────


def test_use_case_is_the_root_with_business_outcome(spans):
    @gernas.trace("a", kind="agent", agent_type="worker")
    def run():
        return {"status": "answered"}

    @gernas.trace(
        kind="use_case",
        channel="web",
        request_type="pricing_query",
        outcome_from=lambda r: "success" if r["status"] == "answered" else "failure",
    )
    def handle():
        return run()

    handle()
    uc, agent = spans(SpanName.USE_CASE)[0], spans(SpanName.AGENT)[0]
    assert uc.parent is None and agent.parent.span_id == uc.context.span_id
    a = attrs(uc)
    assert a[Ctx.CHANNEL] == "web" and a[Ctx.REQUEST_TYPE] == "pricing_query" and a[Ctx.BUSINESS_OUTCOME] == "success"
    assert uc.kind == SpanKind.SERVER
    conformant(spans())


def test_use_case_binds_request_ids_to_root_and_nested_spans(spans):
    @gernas.trace("worker", kind="agent", agent_type="worker")
    def run():
        return 1

    @gernas.trace(
        kind="use_case",
        session_id=lambda request: request["requestId"],
        task_id=lambda request: request["transactionId"],
    )
    def handle(request):
        return run()

    assert handle({"requestId": "request-1", "transactionId": "txn-1"}) == 1
    use_case = spans(SpanName.USE_CASE)[0]
    agent = spans(SpanName.AGENT)[0]
    for span in (use_case, agent):
        attributes = attrs(span)
        assert attributes[Ctx.SESSION_ID] == "request-1"
        assert attributes[Ctx.TASK_ID] == "txn-1"
    assert baggage_value(Ctx.SESSION_ID) is None
    assert baggage_value(Ctx.TASK_ID) is None


def test_trace_request_context_decorator_propagates_and_detaches(spans):
    @gernas.trace(
        kind="context",
        session_id=lambda request: request["requestId"],
        task_id=lambda request: request["transactionId"],
    )
    @gernas.trace("worker", kind="agent", agent_type="worker")
    def run(request):
        return 1

    assert run({"requestId": "request-2", "transactionId": "txn-2"}) == 1
    agent = spans(SpanName.AGENT)[0]
    assert attrs(agent)[Ctx.SESSION_ID] == "request-2"
    assert attrs(agent)[Ctx.TASK_ID] == "txn-2"
    assert baggage_value(Ctx.SESSION_ID) is None


def test_async_trace_request_context_decorator(spans):
    @gernas.trace(kind="context", session_id=lambda request: request["requestId"])
    @gernas.trace("async_worker", kind="agent", agent_type="worker")
    async def run(request):
        return 1

    assert asyncio.run(run({"requestId": "request-3"})) == 1
    agent = spans(SpanName.AGENT)[0]
    assert attrs(agent)[Ctx.SESSION_ID] == "request-3"
    assert baggage_value(Ctx.SESSION_ID) is None


def test_annotate_sets_registry_attributes_through_redaction(spans):
    @gernas.trace("t", kind="tool")
    def tool():
        gernas.annotate({Ctx.COMPUTE_UNITS: 2.5, Ctx.API_OPERATION: "token=abc123secret"})

    tool()
    a = attrs(spans(SpanName.TOOL)[0])
    assert a[Ctx.COMPUTE_UNITS] == 2.5 and "abc123secret" not in a[Ctx.API_OPERATION]


def test_decorated_function_signature_and_return_are_preserved():
    @gernas.trace("t", kind="tool")
    def tool(a: int, b: int = 2) -> int:
        """Docs."""
        return a + b

    assert tool(1) == 3 and tool.__name__ == "tool" and tool.__doc__ == "Docs."


async def test_cancelled_child_span_is_unset_not_ok(spans):
    @gernas.trace("slow", kind="tool")
    async def slow():
        await asyncio.sleep(10)

    task = asyncio.create_task(slow())
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    span = spans(SpanName.TOOL)[0]
    assert span.status.status_code == StatusCode.UNSET
    assert attrs(span)[Ctx.EXECUTION_STATUS] == "cancelled" and attrs(span)[Ctx.ERROR_CATEGORY] == "cancelled"


# ── content capture (privacy.capture_content) ────────────────────────────────

import json  # noqa: E402

from gernas import content, redaction  # noqa: E402
from gernas.tracer import get_config  # noqa: E402

PII = "mail jane@example.com, card 4111 1111 1111 1111, IBAN AE070331234567890123456, EID 784-1990-1234567-1"


@pytest.fixture()
def capture(monkeypatch):
    """Content capture on for one test (the session config has it off, as in production)."""
    cfg = get_config()
    monkeypatch.setattr(cfg, "capture_content", True)
    monkeypatch.setattr(cfg, "max_content_chars", 8192)
    monkeypatch.setattr(cfg, "mask_keys", ())
    return cfg


def _content_keys(span) -> set[str]:
    return set(attrs(span)) & content.CONTENT_KEYS


def _no_pii(text: str) -> None:
    for raw in ("jane@example.com", "4111 1111 1111 1111", "AE070331234567890123456", "784-1990-1234567-1"):
        assert raw not in text, raw


def test_content_is_off_by_default(spans):
    @gernas.trace("lookup", kind="tool", tool_type="api")
    def lookup(query):
        return {"answer": PII}

    lookup(PII)
    (span,) = spans(SpanName.TOOL)
    assert not _content_keys(span)


def test_a_tool_records_scrubbed_otel_arguments_and_result(spans, capture):
    @gernas.trace("lookup", kind="tool", tool_type="api")
    def lookup(query, password, headers):
        return {"answer": PII, "account_number": "12345678901234"}

    lookup(PII, password="hunter2", headers={"Authorization": "Bearer abc.def.ghi"})
    a = attrs(spans(SpanName.TOOL)[0])
    arguments = json.loads(a[content.TOOL_ARGUMENTS])
    assert arguments["password"] == "[REDACTED]" and arguments["headers"]["Authorization"] == "[REDACTED]"
    assert "[EMAIL]" in arguments["query"] and "[CARD]" in arguments["query"] and "[EMIRATES_ID]" in arguments["query"]
    result = json.loads(a[content.TOOL_RESULT])
    assert result["account_number"] == "[REDACTED]" and "[IBAN]" in result["answer"]
    _no_pii(a[content.TOOL_ARGUMENTS] + a[content.TOOL_RESULT])
    conformant(spans())


def test_a_model_call_records_otel_input_and_output_messages(spans, capture):
    @gernas.trace("chat", kind="llm", provider="openai")
    def chat(messages, model="gpt-4o"):
        return {
            "model": "gpt-4o",
            "choices": [{"message": {"role": "assistant", "content": "Call +971 50 123 4567"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3},
        }

    chat([{"role": "system", "content": "You are helpful."}, {"role": "user", "content": PII}])
    a = attrs(spans(SpanName.LLM)[0])
    sent = json.loads(a[content.INPUT_MESSAGES])
    assert [m["role"] for m in sent] == ["system", "user"]
    assert sent[1]["parts"][0]["type"] == "text" and "[EMAIL]" in sent[1]["parts"][0]["content"]
    answer = json.loads(a[content.OUTPUT_MESSAGES])
    assert answer == [
        {"role": "assistant", "parts": [{"type": "text", "content": "Call [PHONE]"}], "finish_reason": "stop"}
    ]
    _no_pii(a[content.INPUT_MESSAGES])


def test_a_streamed_model_call_records_the_whole_answer(spans, capture):
    @gernas.trace("stream_chat", kind="llm", provider="openai")
    def stream_chat(messages):
        for text in ("Your card ", "4111 1111 1111 1111", " is fine"):
            yield {"choices": [{"delta": {"content": text}}]}

    list(stream_chat([{"role": "user", "content": "hi"}]))
    answer = json.loads(attrs(spans(SpanName.LLM)[0])[content.OUTPUT_MESSAGES])
    assert answer[0]["parts"][0]["content"] == "Your card [CARD] is fine"


def test_other_spans_record_gernas_input_and_output(spans, capture):
    @gernas.trace("handle", kind="use_case")
    def handle(request, attachment):
        return {"reply": PII}

    handle({"question": PII, "iban": "AE070331234567890123456", "user_oid": "8f0c-raw"}, attachment=b"%PDF-1.7 ...")
    a = attrs(spans(SpanName.USE_CASE)[0])
    sent = json.loads(a[Ctx.INPUT])
    assert sent["request"]["iban"] == "[REDACTED]" and "[EMAIL]" in sent["request"]["question"]
    assert sent["request"]["user_oid"] == "[REDACTED]"  # a raw user id never leaves, only the HMAC token
    assert sent["attachment"] == {"type": "blob", "size": 12}  # bytes are never copied
    assert "[CARD]" in json.loads(a[Ctx.OUTPUT])["reply"]
    _no_pii(a[Ctx.INPUT] + a[Ctx.OUTPUT])


def test_extra_mask_keys_and_truncation_after_scrubbing(spans, capture, monkeypatch):
    monkeypatch.setattr(capture, "mask_keys", ("customer_name",))
    monkeypatch.setattr(capture, "max_content_chars", 120)

    @gernas.trace("handle", kind="use_case")
    def handle(customer_name, note):
        return None

    handle("Jane Doe", "x" * 80 + " 4111 1111 1111 1111 " + "y" * 200)
    value = attrs(spans(SpanName.USE_CASE)[0])[Ctx.INPUT]
    assert len(value) <= 120 and value.endswith(content.TRUNCATED)
    assert "Jane Doe" not in value and "[REDACTED]" in value
    assert "4111" not in value  # scrubbed before the cut: no half card survives


def test_one_function_can_opt_out(spans, capture):
    @gernas.trace("secret_tool", kind="tool", tool_type="api", capture_content=False)
    def secret_tool(query):
        return query

    secret_tool("anything")
    assert not _content_keys(spans(SpanName.TOOL)[0])


def test_the_redaction_hook_still_drops_content(spans, capture):
    redaction.set_redaction_hook(lambda key, value: redaction.DROP if key == Ctx.INPUT else value)
    try:

        @gernas.trace("handle", kind="use_case")
        def handle(question):
            return "ok"

        handle("hello")
    finally:
        redaction.set_redaction_hook(None)
    a = attrs(spans(SpanName.USE_CASE)[0])
    assert Ctx.INPUT not in a and Ctx.OUTPUT in a


def test_content_written_by_another_library_is_dropped_or_scrubbed(monkeypatch):
    framework_value = json.dumps([{"role": "user", "content": PII, "metadata": {"token": "t-123"}}])
    assert redaction.redact(content.INPUT_MESSAGES, framework_value) == (redaction.DROP, True)  # capture off
    cfg = get_config()
    monkeypatch.setattr(cfg, "capture_content", True)
    value, changed = redaction.redact(content.INPUT_MESSAGES, framework_value)
    assert changed and "[EMAIL]" in value and '"token": "[REDACTED]"' in value
    _no_pii(value)
    # a list of strings on any other key is scrubbed item by item
    items, changed = redaction.redact("framework.tags", ("ok", "jane@example.com"))
    assert changed and items == ("ok", "[EMAIL]")


def test_provider_request_shapes_are_normalised(capture):
    from gernas.adapters.patching import _record_request

    class Span:
        def __init__(self):
            self.attributes, self.end_time = {}, None

        def set_attribute(self, key, value):
            self.attributes[key] = value

    anthropic = Span()
    _record_request(anthropic, SpanName.LLM, {"system": "Be brief.", "messages": [{"role": "user", "content": [{"type": "text", "text": PII}]}]})
    assert json.loads(anthropic.attributes[content.SYSTEM_INSTRUCTIONS]) == [{"type": "text", "content": "Be brief."}]
    assert "[EMAIL]" in anthropic.attributes[content.INPUT_MESSAGES]
    bedrock = Span()
    body = json.dumps({"messages": [{"role": "user", "content": [{"text": "hi jane@example.com"}]}]}).encode()
    _record_request(bedrock, SpanName.LLM, {"modelId": "m", "body": body})
    assert json.loads(bedrock.attributes[content.INPUT_MESSAGES])[0]["parts"][0]["content"] == "hi [EMAIL]"


def test_the_file_can_capture_one_field_instead_of_the_whole_call(spans, capture, tmp_path):
    from gernas import settings

    path = tmp_path / "gernas-telemetry.yaml"
    path.write_text(
        "schema_version: 1\nuse_cases:\n  ask:\n    input: $args.request.question\n    output: $result.answer\n",
        encoding="utf-8",
    )
    with settings.use_catalogue(settings.load(path)):

        @gernas.trace
        def ask(request):
            return {"answer": "mail jane@example.com", "internal": "not this"}

        ask({"question": "card 4111 1111 1111 1111?", "account": "secret"})
    a = attrs(spans(SpanName.USE_CASE)[0])
    assert a[Ctx.INPUT] == "card [CARD]?" and a[Ctx.OUTPUT] == "mail [EMAIL]"
