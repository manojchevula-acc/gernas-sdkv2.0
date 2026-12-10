"""The SDK fills every span attribute itself; gernas-telemetry.yaml only overrides.

* failure and outcome from the returned value (gernas.outcome) — no rule in the file
* request context and the caller's trace found at the request root (gernas.discovery)
* tool dependency / api_operation from the HTTP call made inside
* every key in the file is an override that wins over the SDK's value
* deprecated keys still work, with a warning
"""

from __future__ import annotations

import textwrap

import pytest

import gernas
from gernas import outcome, settings
from gernas.attributes import Ctx


def load(tmp_path, text: str, **kwargs):
    path = tmp_path / "gernas-telemetry.yaml"
    path.write_text("schema_version: 1\n" + textwrap.dedent(text), encoding="utf-8")
    return settings.load(path, **kwargs)


# ── result conventions ───────────────────────────────────────────────────────


class _Response:
    def __init__(self, status_code):
        self.status_code = status_code


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ({"status_code": 503}, (True, "dependency")),
        (_Response(429), (True, "rate_limit")),
        ({"status_code": 404}, (True, "validation")),
        ({"status_code": 200}, (False, None)),
        ({"agent_run_status": False}, (True, "internal")),
        ({"success": False, "error_category": "timeout"}, (True, "timeout")),
        ({"ok": False}, (True, "internal")),
        ({"status": "FAILED"}, (True, "internal")),
        ({"error": "boom"}, (True, "internal")),
        ({"errors": []}, (False, None)),
        ({"status": "completed", "error": None}, (False, None)),
        ("plain text", (False, None)),
        ([1, 2], (False, None)),
        (None, (False, None)),
    ],
)
def test_a_returned_value_is_read_with_the_conventions(result, expected):
    assert outcome.soft_failure(result) == expected


def test_a_tool_401_is_a_deny_not_a_failure():
    assert outcome.soft_failure({"status_code": 401}, auth_is_failure=False) == (False, None)
    assert outcome.authorization_decision({"status_code": 403}) == "deny"


def test_an_agent_returning_a_failed_status_ends_in_error_with_no_rule(tmp_path, spans):
    cat = load(tmp_path, "agents:\n  worker: {agent_type: worker}\n")
    with settings.use_catalogue(cat):

        @gernas.trace
        def worker():
            return {"agent_run_status": False}

        worker()
    (run,) = spans("agent.run")
    assert run.attributes[Ctx.EXECUTION_STATUS] == "error"
    assert run.attributes[Ctx.ERROR_CATEGORY] == "internal"
    assert run.attributes[Ctx.TERMINATION_REASON] == "error"


def test_negative_results_are_normal_for_decisions_and_lookups(tmp_path, spans):
    cat = load(
        tmp_path,
        """
        guardrails:
          screen: {policy_id: P-1}
        retrievers:
          search: {}
        memory:
          recall: {memory_operation: read}
        """,
    )
    with settings.use_catalogue(cat):

        @gernas.trace
        def screen():
            return {"allowed": False, "error": "pii found"}

        @gernas.trace
        def search():
            return []

        @gernas.trace
        def recall():
            return {"found": False, "status": "error"}

        screen(), search(), recall()
    for name in ("guardrail.check", "retrieval.search", "memory.access"):
        (span,) = spans(name)
        assert span.attributes[Ctx.EXECUTION_STATUS] == "ok", name
    (guard,) = spans("guardrail.check")
    assert guard.attributes[Ctx.POLICY_DECISION] == "deny"
    assert guard.attributes[Ctx.RISK_LEVEL] == "high"
    (memory,) = spans("memory.access")
    assert memory.attributes[Ctx.MEMORY_HIT] is False


def test_the_use_case_outcome_is_always_recorded(tmp_path, spans):
    cat = load(tmp_path, "use_cases:\n  ok_request: {}\n  bad_request: {}\n  partial_request: {}\n")
    with settings.use_catalogue(cat):

        @gernas.trace
        def ok_request():
            return {"answer": 42}

        @gernas.trace
        def bad_request():
            return {"status": "failed"}

        @gernas.trace
        def partial_request():
            return {"outcome": "partial"}

        ok_request(), bad_request(), partial_request()
    outcomes = sorted(s.attributes[Ctx.BUSINESS_OUTCOME] for s in spans("use_case.request"))
    assert outcomes == ["failure", "partial", "success"]


def test_a_document_status_and_chunks_come_from_the_result(tmp_path, spans):
    cat = load(tmp_path, "documents:\n  parse: {document_type: invoice}\n  check: {document_type: invoice}\n")
    with settings.use_catalogue(cat):

        @gernas.trace
        def parse():
            return {"chunks": [1, 2, 3]}

        @gernas.trace
        def check():
            return {"valid": False}

        parse(), check()
    by_status = {s.attributes[Ctx.DOCUMENT_STATUS]: s for s in spans("document.process")}
    assert set(by_status) == {"parsed", "rejected"}
    assert by_status["parsed"].attributes[Ctx.CHUNK_COUNT] == 3


# ── overrides ────────────────────────────────────────────────────────────────


def test_execution_status_in_the_file_overrides_the_conventions(tmp_path, spans):
    cat = load(
        tmp_path,
        """
        tools:
          strict_call:
            tool_type: api
            execution_status: {from: $result.state, map: {REJECTED: error}, default: ok}
            error_category: validation
          lenient_call:
            tool_type: api
            execution_status: ok
        """,
    )
    with settings.use_catalogue(cat):

        @gernas.trace
        def strict_call():
            return {"state": "rejected"}

        @gernas.trace
        def lenient_call():
            return {"status": "failed"}

        strict_call(), lenient_call()
    by_id = {s.attributes[Ctx.TOOL_ID]: s for s in spans("tool.call")}
    assert by_id["strict_call"].attributes[Ctx.EXECUTION_STATUS] == "error"
    assert by_id["strict_call"].attributes[Ctx.ERROR_CATEGORY] == "validation"
    assert by_id["lenient_call"].attributes[Ctx.EXECUTION_STATUS] == "ok"


def test_an_attribute_in_the_file_wins_over_what_the_sdk_inferred(tmp_path, spans):
    cat = load(
        tmp_path,
        """
        retrievers:
          search:
            ranking_score: $result.hits.0.relevance
            source_id: $result.hits.0.key
        tools:
          call: {tool_type: api, authorization_decision: not_evaluated}
        """,
    )
    with settings.use_catalogue(cat):

        @gernas.trace
        def search():
            return {"hits": [{"relevance": 0.9, "key": "doc-7", "score": 0.1, "id": "wrong"}]}

        @gernas.trace
        def call():
            return {"decision": "allow"}

        search(), call()
    (retrieval,) = spans("retrieval.search")
    assert retrieval.attributes[Ctx.RANKING_SCORE] == 0.9
    assert retrieval.attributes[Ctx.SOURCE_ID] == "doc-7"
    (tool,) = spans("tool.call")
    assert tool.attributes[Ctx.AUTHORIZATION_DECISION] == "not_evaluated"


def test_a_fixed_hitl_outcome_is_recorded(tmp_path, spans):
    cat = load(tmp_path, "hitl:\n  approve: {hitl_outcome: approved, hitl_approver_role: officer}\n")
    with settings.use_catalogue(cat):

        @gernas.trace
        def approve():
            return {"decision": "whatever"}

        approve()
    (span,) = spans("hitl.approval")
    assert span.attributes[Ctx.HITL_OUTCOME] == "approved"


# ── discovery at the request root ────────────────────────────────────────────


def test_the_session_and_user_are_found_in_the_arguments(tmp_path, spans, monkeypatch):
    cat = load(tmp_path, "use_cases:\n  handle_message: {}\ntools:\n  fetch: {tool_type: api}\n")
    with settings.use_catalogue(cat):

        @gernas.trace
        def fetch():
            return 1

        @gernas.trace
        def handle_message(message):
            return fetch()

        handle_message({"transactionId": "TXN-9", "tenant": "fab"})
    (root,) = spans("use_case.request")
    (tool,) = spans("tool.call")
    assert root.attributes[Ctx.SESSION_ID] == "TXN-9"
    assert tool.attributes[Ctx.TASK_ID] == "TXN-9"  # mirrors the session
    assert tool.attributes[Ctx.TENANT] == "fab"
    assert root.attributes[Ctx.PRINCIPAL_TYPE] == "service"
    assert root.attributes[Ctx.REQUEST_TYPE] == "handle_message"  # the entry name, last resort


def test_a_value_in_the_file_wins_over_discovery(tmp_path, spans):
    cat = load(tmp_path, "use_cases:\n  handle: {session_id: $args.message.ref}\n")
    with settings.use_catalogue(cat):

        @gernas.trace
        def handle(message):
            return 1

        handle({"ref": "R-1", "session_id": "S-other"})
    (root,) = spans("use_case.request")
    assert root.attributes[Ctx.SESSION_ID] == "R-1"


def test_a_request_with_no_session_gets_its_trace_id(tmp_path, spans):
    cat = load(tmp_path, "use_cases:\n  job: {}\n")
    with settings.use_catalogue(cat):

        @gernas.trace
        def job():
            return 1

        job()
    (root,) = spans("use_case.request")
    assert root.attributes[Ctx.SESSION_ID] == format(root.context.trace_id, "032x")


def test_the_callers_trace_is_continued_without_context_from(tmp_path, spans):
    cat = load(tmp_path, "use_cases:\n  on_message: {}\n")
    parent = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
    with settings.use_catalogue(cat):

        @gernas.trace
        def on_message(body, application_properties=None):
            return 1

        on_message({"x": 1}, application_properties={b"traceparent": parent.encode()})
    (root,) = spans("use_case.request")
    assert format(root.context.trace_id, "032x") == "0af7651916cd43dd8448eb211c80319c"


# ── tool dependency from the HTTP call made inside ───────────────────────────


def test_a_tool_names_its_dependency_from_the_http_call_inside(tmp_path, spans):
    requests = pytest.importorskip("requests")
    from requests.adapters import BaseAdapter

    from gernas import auto

    class _Offline(BaseAdapter):  # answers every request without a network
        def send(self, request, **kwargs):
            response = requests.Response()
            response.status_code, response.request, response.url = 200, request, request.url
            return response

        def close(self):
            pass

    auto.enable(threads=False, http_clients=["requests"], servicebus=False)
    cat = load(tmp_path, "tools:\n  get_customer: {tool_type: api}\n")
    with settings.use_catalogue(cat):

        @gernas.trace
        def get_customer():
            with requests.Session() as session:
                session.mount("https://", _Offline())
                return session.get("https://core-banking.internal/customers/12345/accounts")

        get_customer()
    (tool,) = spans("tool.call")
    assert tool.attributes[Ctx.DEPENDENCY] == "core-banking.internal"
    assert tool.attributes[Ctx.API_OPERATION] == "GET /customers/{id}/accounts"


# ── the file ─────────────────────────────────────────────────────────────────


def test_short_forms_and_the_translated_form_load(tmp_path):
    cat = load(
        tmp_path,
        """
        use_cases:
          handle:
            session_id: $args.message.id
            business_outcome: {from: $result.state, map: {DONE: success}, default: failure}
        """,
    )
    values = cat.get("handle").values
    assert values["session_id"] == {"from_arg": "message.id"}
    assert values["business_outcome"] == {"from_result": "state", "map": {"DONE": "success"}, "default": "failure"}


def test_a_measured_attribute_is_refused(tmp_path):
    with pytest.raises(settings.SettingsError, match="token_input: set by the SDK"):
        load(tmp_path, "llms:\n  chat: {provider: openai, token_input: 3}\n")


def test_a_deprecated_key_still_works_with_a_warning(tmp_path, spans):
    cat = load(tmp_path, "agents:\n  worker: {agent_type: worker, failed_when: {result: done, equals: false}}\n")
    assert any("failed_when: deprecated" in d for d in cat.deprecations)
    with settings.use_catalogue(cat):

        @gernas.trace
        def worker():
            return {"done": False}

        worker()
    (run,) = spans("agent.run")
    assert run.attributes[Ctx.EXECUTION_STATUS] == "error"


def test_a_missing_required_key_drops_only_that_entry_at_runtime(tmp_path):
    cat = load(tmp_path, "tools:\n  good: {tool_type: api}\n  bad: {}\n", lenient=True)
    assert cat.names() == ("good",)
    assert "tools.bad.tool_type: required for a tool entry" in cat.dropped["bad"]
    with pytest.raises(settings.SettingsError):
        load(tmp_path, "tools:\n  good: {tool_type: api}\n  bad: {}\n")
