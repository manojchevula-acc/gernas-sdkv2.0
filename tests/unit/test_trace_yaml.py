"""``@gernas.trace`` + gernas-telemetry.yaml as the whole instrumentation: values from arguments and
results, rules, request context (sticky inside a use case), incoming trace headers,
``Class.method`` names, and the automatic thread / HTTP propagation."""

from __future__ import annotations

import concurrent.futures
import json
import textwrap

import pytest

import gernas
from gernas import auto, settings
from gernas.attributes import Ctx
from gernas.declarative import rule_matches

from conftest import run_python


def load(tmp_path, text: str):
    path = tmp_path / "gernas-telemetry.yaml"
    path.write_text("schema_version: 1\n" + textwrap.dedent(text), encoding="utf-8")
    return settings.load(path)


def test_a_use_case_takes_its_values_and_request_context_from_the_arguments(tmp_path, spans):
    cat = load(
        tmp_path,
        """
        use_cases:
          handle_message:
            transaction_id: {from_arg: message.transactionId}
            request_type: {from_arg: message.request_data.requested_process}
        tools:
          fetch_report: {tool_type: api}
        """,
    )
    with settings.use_catalogue(cat):

        @gernas.trace
        def fetch_report():
            return {"ok": True}

        @gernas.trace
        def handle_message(message, tokenizer=None):
            return fetch_report()

        handle_message({"transactionId": "TXN-1", "request_data": {"requested_process": "doc_check"}})

    (root,) = spans("use_case.request")
    (tool,) = spans("tool.call")
    assert root.attributes[Ctx.USE_CASE_ID] == "UC-TEST"  # the application's id, not the function name
    assert root.attributes[Ctx.REQUEST_TYPE] == "doc_check"
    assert root.attributes[Ctx.SESSION_ID] == "TXN-1"
    assert tool.attributes[Ctx.SESSION_ID] == "TXN-1"
    assert tool.attributes[Ctx.TASK_ID] == "TXN-1"
    assert tool.parent.span_id == root.context.span_id


def test_context_learned_inside_a_use_case_stays_for_the_rest_of_it(tmp_path, spans):
    cat = load(
        tmp_path,
        """
        use_cases:
          handle_message:
            transaction_id: {from_arg: txn}
        context:
          process:
            channel: {from_arg: channel}
            user_id: {from_arg: user_id}
        tools:
          appian_callback_post: {tool_type: api}
        """,
    )
    with settings.use_catalogue(cat):

        @gernas.trace
        def process(txn, channel=None, user_id=None):
            return "report"

        @gernas.trace
        def appian_callback_post():
            return {"status_code": 200}

        @gernas.trace
        def handle_message(txn):
            process(txn, channel="APPIAN", user_id="user-7")
            return appian_callback_post()  # runs after process() has returned

        handle_message("TXN-2")
        appian_callback_post()  # outside the use case: nothing sticks

    inside, outside = spans("tool.call")
    assert inside.attributes[Ctx.CHANNEL] == "APPIAN"
    assert inside.attributes[Ctx.SESSION_ID] == "TXN-2"
    assert Ctx.TOKENIZED_USER_ID in inside.attributes and "user-7" not in str(dict(inside.attributes))
    assert Ctx.CHANNEL not in outside.attributes
    assert Ctx.SESSION_ID not in outside.attributes


def test_context_from_continues_the_trace_in_service_bus_properties(tmp_path, spans):
    cat = load(
        tmp_path,
        """
        use_cases:
          handle_message:
            context_from: {from_arg: application_properties}
        """,
    )
    trace_id = "5b8efff798038103d269b633813fc60c"
    properties = {b"traceparent": f"00-{trace_id}-eee19b7ec3c1b174-01".encode()}
    with settings.use_catalogue(cat):

        @gernas.trace
        def handle_message(message, application_properties=None):
            return True

        handle_message({}, application_properties=properties)

    (root,) = spans("use_case.request")
    assert format(root.context.trace_id, "032x") == trace_id


def test_failed_when_on_an_http_status_is_a_soft_failure_with_a_category(tmp_path, spans):
    cat = load(
        tmp_path,
        """
        tools:
          appian_callback_post:
            tool_type: api
            failed_when: {field: status_code, gte: 500}
        """,
    )

    class Response:
        def __init__(self, status_code):
            self.status_code = status_code

    with settings.use_catalogue(cat):

        @gernas.trace
        def appian_callback_post(status):
            return Response(status)

        appian_callback_post(503)
        appian_callback_post(200)

    failed, ok = spans("tool.call")
    assert failed.attributes[Ctx.EXECUTION_STATUS] == "error"
    assert failed.attributes[Ctx.ERROR_CATEGORY] == "dependency"
    assert ok.attributes[Ctx.EXECUTION_STATUS] == "ok"


@pytest.mark.parametrize(
    ("rule", "value", "expected"),
    [
        ({"field": "a", "not_equals": 1}, {"a": 2}, True),
        ({"field": "a", "in": ["x", "y"]}, {"a": "y"}, True),
        ({"field": "a", "present": True}, {"b": 1}, False),
        ({"field": "a", "empty": True}, {"a": []}, True),
        ({"field": "a.b", "lte": 3}, {"a": {"b": 3}}, True),
        ({"field": "a", "gte": 1}, {"a": "not a number"}, False),
    ],
)
def test_every_rule_condition(rule, value, expected):
    assert rule_matches(rule, value) is expected


def test_retriever_field_names_come_from_the_file(tmp_path, spans):
    cat = load(
        tmp_path,
        """
        retrievers:
          dense_retrieval:
            index_id: trade-index
            score_field: similarity_score
            id_field: id
        """,
    )
    with settings.use_catalogue(cat):

        @gernas.trace
        def dense_retrieval(query, top_k=5):
            return [{"id": "doc-9", "similarity_score": 0.87}, {"id": "doc-2", "similarity_score": 0.5}]

        dense_retrieval("q")

    (span,) = spans("retrieval.search")
    assert span.attributes[Ctx.RANKING_SCORE] == 0.87
    assert span.attributes[Ctx.SOURCE_ID] == "doc-9"
    assert span.attributes[Ctx.RESULT_COUNT] == 2
    assert span.attributes[Ctx.TOP_K] == 5


def test_rules_drive_guardrail_decisions_and_use_case_outcomes(tmp_path, spans):
    cat = load(
        tmp_path,
        """
        guardrails:
          pii_screen:
            policy_id: PDPL-IN-001
            deny_when: {field: flagged, equals: true}
        use_cases:
          answer:
            outcome: {field: success, equals: true}
        """,
    )
    with settings.use_catalogue(cat):

        @gernas.trace
        def pii_screen(text):
            return {"flagged": True}

        @gernas.trace
        def answer():
            pii_screen("x")
            return {"success": False}

        answer()

    (guard,) = spans("guardrail.check")
    (root,) = spans("use_case.request")
    assert guard.attributes[Ctx.POLICY_DECISION] == "deny"
    assert root.attributes[Ctx.BUSINESS_OUTCOME] == "failure"


def test_values_from_the_result_become_attributes(tmp_path, spans):
    cat = load(
        tmp_path,
        """
        documents:
          parse_document:
            document_type: {from_arg: kind}
            status_field: status
            chunk_count: {from_result: chunks}
        """,
    )
    with settings.use_catalogue(cat):

        @gernas.trace
        def parse_document(path, kind):
            return {"status": "rejected", "chunks": 4}

        parse_document("x.pdf", kind="invoice")

    (span,) = spans("document.process")
    assert span.attributes[Ctx.DOCUMENT_TYPE] == "invoice"
    assert span.attributes[Ctx.DOCUMENT_STATUS] == "rejected"
    assert span.attributes[Ctx.CHUNK_COUNT] == 4


def test_a_method_is_found_by_its_class_qualified_name(tmp_path, spans):
    cat = load(
        tmp_path,
        """
        agents:
          ComplianceAgent.run: {agent_type: worker, agent_id: lc_compliance}
          TradeRuleAgent.run: {agent_type: worker, agent_id: lc_trade_rule}
        """,
    )
    with settings.use_catalogue(cat):

        class ComplianceAgent:
            @gernas.trace
            def run(self):
                return 1

        class TradeRuleAgent:
            @gernas.trace
            def run(self):
                return 2

        ComplianceAgent().run()
        TradeRuleAgent().run()

    assert [s.attributes[Ctx.AGENT_ID] for s in spans("agent.run")] == ["lc_compliance", "lc_trade_rule"]


def test_worker_threads_keep_the_trace_without_wrap_in_context(tmp_path, spans):
    auto.enable(threads=True, http_clients=[])
    cat = load(
        tmp_path,
        """
        agents:
          orchestrator: {agent_type: orchestrator}
        tools:
          extract: {tool_type: api}
        """,
    )
    with settings.use_catalogue(cat):

        @gernas.trace
        def extract():
            return 1

        @gernas.trace
        def orchestrator():
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                return pool.submit(extract).result()

        orchestrator()

    (run,) = spans("agent.run")
    (tool,) = spans("tool.call")
    assert tool.context.trace_id == run.context.trace_id
    assert tool.attributes[Ctx.AGENT_RUN_ID] == run.attributes[Ctx.AGENT_RUN_ID]


def test_outgoing_httpx_requests_carry_traceparent_and_baggage_only_inside_the_cluster(tmp_path, spans):
    httpx = pytest.importorskip("httpx")
    auto.enable(threads=False, http_clients=["httpx"])
    seen = {}

    def handler(request):
        seen[request.url.host] = dict(request.headers)
        return httpx.Response(200)

    cat = load(tmp_path, "tools:\n  call_api: {tool_type: api}\n")
    with settings.use_catalogue(cat):

        @gernas.trace
        def call_api():
            with gernas.request_context(transaction_id="TXN-9"):
                with httpx.Client(transport=httpx.MockTransport(handler)) as client:
                    client.get("http://data-extraction.ns.svc.cluster.local/x")
                    client.get("https://example.openai.azure.com/x")

        call_api()

    (tool,) = spans("tool.call")
    internal = seen["data-extraction.ns.svc.cluster.local"]
    external = seen["example.openai.azure.com"]
    assert internal["traceparent"].split("-")[1] == format(tool.context.trace_id, "032x")
    assert "TXN-9" in internal["baggage"]
    assert "traceparent" in external and "baggage" not in external


def test_parallel_workers_keep_their_own_context_and_code_wins_over_the_file(tmp_path, spans):
    auto.enable(threads=True, http_clients=[])
    cat = load(
        tmp_path,
        """
        use_cases:
          batch:
            transaction_id: {from_arg: batch_id}
        context:
          item:
            channel: {from_arg: channel}
        tools:
          leaf: {tool_type: api}
          after: {tool_type: api}
        """,
    )
    import time

    with settings.use_catalogue(cat):

        @gernas.trace
        def leaf():
            return 1

        @gernas.trace
        def after():
            return 2

        @gernas.trace
        def item(channel, delay):
            time.sleep(delay)
            return leaf()

        @gernas.trace
        def batch(batch_id):
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(item, "A", 0.0)
                first.result()
                pool.submit(item, "B", 0.0).result()
            with gernas.request_context(task_id="ITEM-7"):  # explicit code value
                after()
            return after()

        batch("B-1")

    leaves = spans("tool.call")
    channels = [s.attributes.get(Ctx.CHANNEL) for s in leaves if s.attributes[Ctx.TOOL_ID] == "leaf"]
    assert channels == ["A", "B"]  # each worker keeps its own value
    explicit, later = [s for s in leaves if s.attributes[Ctx.TOOL_ID] == "after"]
    assert explicit.attributes[Ctx.TASK_ID] == "ITEM-7"  # request_context() in code beats the file
    assert later.attributes[Ctx.TASK_ID] == "B-1"
    assert later.attributes[Ctx.CHANNEL] == "A"  # the first value learned sticks


def test_the_requests_patch_leaves_an_explicitly_propagated_request_alone():
    requests = pytest.importorskip("requests")
    auto.enable(threads=False, http_clients=["requests"])
    request = requests.Request("GET", "http://10.1.2.3/x", headers={"traceparent": "00-x-y-01", "baggage": "k=v"})
    prepared = request.prepare()
    sent = {}

    class Adapter(requests.adapters.BaseAdapter):
        def send(self, request, **kwargs):
            sent.update(request.headers)
            response = requests.Response()
            response.status_code = 200
            return response

        def close(self):
            pass

    session = requests.Session()
    session.mount("http://", Adapter())
    session.send(prepared)
    assert sent["baggage"] == "k=v" and sent["traceparent"] == "00-x-y-01"


def test_required_keys_must_be_fixed_values(tmp_path):
    path = tmp_path / "gernas-telemetry.yaml"
    path.write_text(
        "schema_version: 1\n"
        "agents:\n  a1: {agent_type: {from_arg: t}}\n"
        "steps:\n  s1: {step_type: {from_arg: t}}\n"
        "llms:\n  l1: {provider: {from_arg: p}}\n",
        encoding="utf-8",
    )
    problems = "\n".join(settings.validate(path))
    for key in ("agents.a1.agent_type", "steps.s1.step_type", "llms.l1.provider"):
        assert f"{key}: must be a fixed value" in problems


def test_value_options_map_default_fallbacks_and_only_if_missing(tmp_path, spans):
    cat = load(
        tmp_path,
        """
        retrievers:
          dense_retrieval:
            index_id: {from_arg: product, map: {collections: collections-index}, default: trade-index}
        use_cases:
          extract:
            transaction_id: [{from_arg: request.data.transaction_id}, {from_arg: request.event.0.transaction_id}]
            request_type: {from_arg: mode, default: ingestion}
        context:
          screen:
            task_id: {from_arg: request_id, only_if_missing: true}
        tools:
          leaf: {tool_type: api}
        """,
    )
    with settings.use_catalogue(cat):

        @gernas.trace
        def dense_retrieval(query, product=None):
            return []

        @gernas.trace
        def leaf():
            return 1

        @gernas.trace
        def screen(request_id):
            return leaf()

        @gernas.trace
        def extract(request, mode=None):
            return screen("REQ-OWN")

        dense_retrieval("q", product="Collections ")
        dense_retrieval("q", product="lc")
        dense_retrieval("q")
        extract({"data": None, "event": [{"transaction_id": "TXN-EV"}]})
        screen("REQ-OWN")

    assert [s.attributes[Ctx.INDEX_ID] for s in spans("retrieval.search")] == [
        "collections-index",
        "trade-index",
        "trade-index",
    ]
    (root,) = spans("use_case.request")
    assert root.attributes[Ctx.SESSION_ID] == "TXN-EV"  # the second source was used
    assert root.attributes[Ctx.REQUEST_TYPE] == "ingestion"
    inside, alone = spans("tool.call")
    assert inside.attributes[Ctx.TASK_ID] == "TXN-EV"  # the request's own task id is kept
    assert alone.attributes[Ctx.TASK_ID] == "REQ-OWN"  # nothing to keep: the fallback applies


def test_a_fastapi_app_gets_request_spans_with_no_code(tmp_path, spans):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    assert auto.install_asgi_hook()
    cat = load(
        tmp_path,
        """
        use_cases:
          submit:
            transaction_id: {from_arg: body.transactionId}
        """,
    )
    app = FastAPI()

    @app.post("/submit")
    @gernas.trace
    async def submit(body: dict):
        return {"ok": True}

    with settings.use_catalogue(cat), TestClient(app) as client:
        response = client.post("/submit", json={"transactionId": "TXN-HTTP"})

    assert response.json() == {"ok": True}
    (server,) = [s for s in spans() if s.name == "POST /submit"]
    (root,) = spans("use_case.request")
    assert root.parent.span_id == server.context.span_id
    assert root.attributes[Ctx.SESSION_ID] == "TXN-HTTP"


def test_a_plain_starlette_app_gets_request_spans_with_no_code(tmp_path, spans):
    """FastAPI and Starlette each build their own middleware stack: both are patched."""
    pytest.importorskip("starlette")
    from starlette.applications import Starlette
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route
    from starlette.testclient import TestClient

    assert auto.install_asgi_hook()
    app = Starlette(routes=[Route("/ping", lambda request: PlainTextResponse("pong"))])

    with settings.use_catalogue(load(tmp_path, "tools:\n  x: {tool_type: api}\n")), TestClient(app) as client:
        assert client.get("/ping").text == "pong"

    assert len([s for s in spans() if s.name == "GET /ping"]) == 1


def test_service_bus_messages_carry_the_trace(monkeypatch, tmp_path, spans):
    servicebus = pytest.importorskip("azure.servicebus")
    sent = []
    monkeypatch.setattr(servicebus.ServiceBusSender, "send_messages", lambda self, message, **kw: sent.append(message))
    assert auto._patch_servicebus()
    cat = load(tmp_path, "tools:\n  publish: {tool_type: api}\n")
    with settings.use_catalogue(cat):

        @gernas.trace
        def publish():
            servicebus.ServiceBusSender.send_messages(object(), servicebus.ServiceBusMessage("body"))

        publish()

    (tool,) = spans("tool.call")
    props = sent[0].application_properties
    traceparent = next(v for k, v in props.items() if (k.decode() if isinstance(k, bytes) else k) == "traceparent")
    traceparent = traceparent.decode() if isinstance(traceparent, bytes) else traceparent
    assert traceparent.split("-")[1] == format(tool.context.trace_id, "032x")


def test_a_batch_use_case_does_not_carry_one_items_context_into_the_next(tmp_path, spans):
    cat = load(
        tmp_path,
        """
        use_cases:
          sweep: {request_type: poll_sweep, sticky_context: false}
        context:
          fetch: {transaction_id: {from_arg: txn_id}}
        tools:
          finalize: {tool_type: api}
        """,
    )
    with settings.use_catalogue(cat):

        @gernas.trace
        def fetch(txn_id):
            return 1

        @gernas.trace
        def finalize():
            return 2

        @gernas.trace
        def sweep():
            fetch("TXN-A")
            return finalize()

        sweep()

    (tool,) = spans("tool.call")
    # TXN-A did not stick to the rest of the sweep (the sweep's own session is its trace id)
    assert tool.attributes.get(Ctx.SESSION_ID) != "TXN-A"


def test_an_app_that_already_adds_the_middleware_gets_one_request_span(tmp_path, spans):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from gernas.adapters.asgi import GernasASGIMiddleware

    auto.install_asgi_hook()
    app = FastAPI()
    app.add_middleware(GernasASGIMiddleware)

    @app.get("/ping")
    def ping():
        return "pong"

    with settings.use_catalogue(load(tmp_path, "tools:\n  x: {tool_type: api}\n")), TestClient(app) as client:
        client.get("/ping")

    assert len([s for s in spans() if s.name == "GET /ping"]) == 1


def test_invalid_values_are_reported_per_kind(tmp_path):
    path = tmp_path / "gernas-telemetry.yaml"
    path.write_text(
        "schema_version: 1\n"
        "tools:\n"
        "  fetch: {tool_type: api, top_k: 5, failed_when: {field: status_code, gte: high}}\n"
        "use_cases:\n"
        "  handle: {session_id: {from_result: id}}\n"
        "auto:\n"
        "  thread: true\n",
        encoding="utf-8",
    )
    problems = settings.validate(path)
    text = "\n".join(problems)
    assert "tools.fetch.top_k: unknown attribute for a tool entry" in text and "retrievers" in text
    assert "tools.fetch.failed_when.gte: must be a number" in text
    assert "use_cases.handle.session_id: request context must be known when the call starts" in text
    assert "auto.thread: unknown key (did you mean 'threads'?)" in text


def test_the_sdk_starts_itself_from_gernas_yaml_and_flushes_at_exit(tmp_path):
    out = tmp_path / "telemetry.jsonl"
    config = tmp_path / "gernas-telemetry.yaml"
    config.write_text(
        textwrap.dedent(
            f"""
            schema_version: 1
            application:
              service_name: auto-svc
              application_id: app
              use_case_id: UC-AUTO
              business_domain: testing
              environment: dev
            export:
              exporter: jsonl
              jsonl_path: {out.as_posix()}
            tools:
              fetch: {{tool_type: api}}
            """
        ),
        encoding="utf-8",
    )
    code = "import gernas\n@gernas.trace\ndef fetch():\n    return 1\nfetch()\n"
    result = run_python(code, env={"GERNAS_CONFIG_PATH": str(config)})
    assert result.returncode == 0, result.stderr
    spans = [json.loads(line)["data"] for line in out.read_text(encoding="utf-8").splitlines()]
    names = [s.get("name") for s in spans if isinstance(s, dict)]
    assert "tool.call" in names


def test_gernas_enabled_false_keeps_the_sdk_off(tmp_path):
    config = tmp_path / "gernas-telemetry.yaml"
    config.write_text("schema_version: 1\ntools:\n  fetch: {tool_type: api}\n", encoding="utf-8")
    code = (
        "import gernas\nfrom gernas.tracer import get_handle\n"
        "@gernas.trace\ndef fetch():\n    return 1\nfetch()\nprint(get_handle() is None)\n"
    )
    result = run_python(code, env={"GERNAS_CONFIG_PATH": str(config), "GERNAS_ENABLED": "false"})
    assert result.stdout.strip() == "True", result.stderr
