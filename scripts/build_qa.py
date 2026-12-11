"""Build docs/gernas-sdk-qa.html — questions and answers about gernas-sdk for EA and leadership.

    python scripts/build_qa.py           # write the HTML
    python scripts/build_qa.py --check   # exit 1 if the HTML is stale

Every answer has: a short answer (leadership), detail (EA), an example, where to verify it in
the repository, and a status (done / partly done / gap / to confirm with another team).
Facts that can drift (redaction patterns, denylist, allow-list size, Collector pipelines,
sensitivity counts, overhead numbers, test count, versions) are read from the repository at
build time, so the document cannot disagree with the code. YAML examples are validated by
tests/packaging/test_generated_docs.py, like the guide.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_docs as g  # noqa: E402  (shared helpers, CSS and the lc-workability examples)
from build_docs import ROOT, c, code, details, e, flow, note, see, table  # noqa: E402

from gernas import settings  # noqa: E402
from gernas._version import __version__  # noqa: E402
from gernas.adapters.patching import PROVIDERS  # noqa: E402
from gernas.attributes import DENYLIST, REGISTRY, REGISTRY_VERSION  # noqa: E402
from gernas.evaluation import EVALUATION_METRICS  # noqa: E402

OUTPUT = ROOT / "docs" / "gernas-sdk-qa.html"
GATEWAY_CONFIG = ROOT / "collector" / "otel-collector-config.yaml"
AGENT_CONFIG = ROOT / "collector" / "helm" / "gernas-otel-agent" / "files" / "agent-config.yaml"

# ── facts read from the repository ───────────────────────────────────────────


def _yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


GATEWAY = _yaml(GATEWAY_CONFIG)
AGENT = _yaml(AGENT_CONFIG)
ALLOWED_KEYS = GATEWAY["processors"]["redaction/deny_by_default"]["allowed_keys"]
COLLECTOR_MASKS = GATEWAY["processors"]["redaction/deny_by_default"]["blocked_values"]
MATRIX_STATUS = _yaml(ROOT / "registry" / "redaction-matrix.yaml").get("status", "")


def test_count() -> int:
    pattern = re.compile(r"^\s*(?:async\s+)?def test_", re.M)
    return sum(len(pattern.findall(p.read_text(encoding="utf-8", errors="replace"))) for p in (ROOT / "tests").rglob("test_*.py"))


def pipelines_table() -> str:
    rows = []
    for tier, cfg in (("Node agent", AGENT), ("Gateway", GATEWAY)):
        for name, p in cfg["service"]["pipelines"].items():
            rows.append([e(tier), c(name), ", ".join(c(x) for x in p["processors"]), ", ".join(c(x) for x in p["exporters"])])
    return table(["Tier", "Pipeline", "Processors (in order)", "Sends to"], rows, "small")


def masks_table() -> str:
    names = ["Emirates ID", "UAE IBAN", "Card-like digit runs (13–19 digits)", "Bearer tokens", "Provider API keys"]
    rows = [[e(n), c(p)] for n, p in zip(names, COLLECTOR_MASKS)]
    return table(["Masked at the Collector", "Pattern (from the Collector config)"], rows, "small")


def sensitivity_table() -> str:
    counts = Counter((spec.sensitivity, spec.action) for spec in REGISTRY.values())
    rows = [[e(s), e(a), str(n)] for (s, a), n in sorted(counts.items())]
    return table(["Sensitivity", "Action", "Number of fields"], rows, "small")


def sensitive_fields() -> str:
    rows = [
        [c(k), e(spec.sensitivity), e(spec.action), e(g.FIELDS.get(k, {}).get("brief", ""))]
        for k, spec in sorted(REGISTRY.items())
        if spec.sensitivity in ("restricted", "confidential")
    ]
    return table(["Field", "Sensitivity", "Action", "Meaning"], rows, "small")


def denylist_list() -> str:
    return ", ".join(c(k) for k in sorted(DENYLIST))


def overhead_table() -> str:
    text = (ROOT / "reports" / "overhead_report.md").read_text(encoding="utf-8", errors="replace")
    rows = []
    for line in text.splitlines():
        m = re.match(r"^\| `([^`]+)` \| ([\d.]+) \| ([\d.]+) \| ([\d.]+) \|", line)
        if m:
            rows.append([c(m.group(1)), m.group(2), m.group(3), m.group(4)])
    if not rows:
        raise SystemExit("build_qa: no overhead rows found in reports/overhead_report.md")
    return table(["@gernas.trace kind", "p50 added (ms)", "p95 added (ms)", "p99 added (ms)"], rows, "small")


def kinds_table() -> str:
    rows = [[c(sec + ":"), c(settings.KIND_OPERATION.get(kind, "no span")), e(g._KIND_HELP.get(kind, ""))] for sec, kind in settings.SECTIONS.items()]
    return table(["Section in gernas-telemetry.yaml", "Span", "What it is"], rows, "small")


# ── the question model ───────────────────────────────────────────────────────

STATUS = {
    "done": ("Done", "st-done"),
    "partial": ("Partly done", "st-partial"),
    "gap": ("Gap", "st-gap"),
    "confirm": ("To confirm", "st-confirm"),
}


@dataclass
class Q:
    q: str
    short: str
    detail: str
    example: str
    where: str = ""
    status: str = "done"


@dataclass
class Aspect:
    sid: str
    group: str
    title: str
    intro: str
    questions: list[Q] = field(default_factory=list)


def render_q(aspect: Aspect, i: int, q: Q) -> str:
    label, cls = STATUS[q.status]
    qid = f"{aspect.sid}-{i}"
    where = f'<p class="where"><b>Where to verify:</b> {q.where}</p>' if q.where else ""
    return (
        f'<div class="qa" id="{qid}"><h4><span class="qn">{e(qid.upper())}</span> {q.q} <span class="st {cls}">{label}</span></h4>'
        f'<div class="short"><b>Short answer.</b> {q.short}</div>'
        f'<div class="detail">{q.detail}</div>'
        f'<div class="qx"><div class="lbl">Example</div>{q.example}</div>{where}</div>'
    )


# ── A. Why and what ──────────────────────────────────────────────────────────

A1 = Aspect("a1", "A. Why and what", "A1. The problem and the value", "Why the bank needs this at all.", [
    Q("What problem does gernas-sdk solve?",
      "Today every AI use case records (or does not record) its own logs in its own way. Nobody can answer simple questions across use cases, like <i>which agent fails most</i> or <i>what one transaction costs</i>.",
      "<p>gernas-sdk gives every Python AI use case one way to record what it does &mdash; requests, agent runs, LLM calls, tool calls, searches, decisions &mdash; in one shape, with privacy built in. The data goes to one place (ADX, Opik) where one set of dashboards works for every team.</p>",
      see(g.LC_TREE, "One lc-workability transaction, after instrumenting")),
    Q("What happens if we do not have it?",
      "Each team builds its own logging, privacy controls are inconsistent, and AI cost, quality and risk cannot be measured across the bank.",
      "<ul><li>No common KPIs: success rate, cost per task, model latency are measured differently or not at all.</li>"
      "<li>Privacy risk: ad-hoc logs often contain prompts, documents or customer ids.</li>"
      "<li>Slow incident handling: a failed transaction has to be reconstructed from several log files.</li>"
      "<li>No evidence for AI governance and audits.</li></ul>",
      table(["Question", "Without gernas-sdk", "With gernas-sdk"], [
          ["What happened to TXN-1001?", "search 3 log stores by hand", "one trace, filter <code>session_id = TXN-1001</code>"],
          ["Cost of one LC check?", "not known", "sum of <code>estimated_cost</code> in the trace"],
          ["Are prompts in our logs?", "depends on each team", "no &mdash; blocked in 2 places by design"],
      ])),
    Q("What do we get from it, in one sentence?",
      "One standard, privacy-safe record of every AI request, so we can measure cost, quality, reliability and risk for every use case in the same way.",
      "<p>It is built on OpenTelemetry (the industry standard), so the data is not locked to one vendor.</p>",
      flow("<b>Use case</b><br><small>gernas-telemetry.yaml +<br>@gernas.trace</small>", "<b>gernas-sdk</b><br><small>records, redacts</small>", "<b>Collector</b><br><small>cleans again</small>", "<b>ADX + Opik</b><br><small>KPIs, dashboards</small>")),
    Q("Which questions can leadership answer that they cannot answer today?",
      "Success rate, cost and speed per use case and per agent; where failures come from; how often humans step in; how often policies block.",
      "<p>All of these come from the same fields on every use case, so they can be compared side by side.</p>",
      table(["Question", "Comes from"], [
          ["How many LC checks succeeded this week?", "<code>use_case.request</code> by <code>execution_status</code> / <code>business_outcome</code>"],
          ["What does one successful LC check cost in tokens / money?", "<code>llm.call</code> <code>token_input</code>, <code>token_output</code>, <code>estimated_cost</code>"],
          ["Which agent fails most?", "<code>agent.run</code> by <code>agent_id</code>, <code>termination_reason</code>"],
          ["Is Appian or Azure AI Search slowing us down?", "<code>tool.call</code> / <code>retrieval.search</code> duration by <code>dependency</code>"],
          ["How often does a human have to approve?", "<code>hitl.approval</code> spans / agent runs"],
      ])),
    Q("How does it help with audits, regulators and incident reviews?",
      "Every request leaves a complete, privacy-safe trail: what ran, in which order, what was decided, how long it took &mdash; without storing customer content.",
      "<p>Guardrail decisions, human approvals and termination reasons are recorded as facts. Field names and privacy rules are written in one registry that can be shown to an auditor.</p>",
      see("guardrail.check  policy_id=PDPL-IN-001  policy_decision=deny\nagent.run        termination_reason=policy_block\nhitl.approval    hitl_approver_role=trade_officer  hitl_outcome=approved",
          "What an auditor sees (no content, only decisions)")),
    Q("Who uses the data?",
      "Product owners (KPIs), operations / SRE (incidents), risk and compliance (decisions, policy blocks), finance (AI cost), AI governance (quality scores), developers (debugging in Opik).",
      "<p>The same data serves all of them; access is controlled in ADX and Opik.</p>",
      table(["Who", "Typical view"], [
          ["Product owner", "task success rate, cost per successful task"],
          ["Operations", "error rate by dependency, latency, dropped telemetry"],
          ["Risk / compliance", "policy denials, human approvals, high-risk content"],
          ["Finance", "token and cost per use case / model"],
          ["Developer", "one trace in Opik, step by step"],
      ]), where="ADX / Opik access model: to confirm with the platform team", status="confirm"),
])

A2 = Aspect("a2", "A. Why and what", "A2. What it is", "The parts, the standard, the scope.", [
    Q("Is it a product, a library or a platform?",
      "A Python library (<code>gernas-telemetry</code>) plus a central pipeline (Collector, APIM, ADX, Opik) plus a naming registry and tools.",
      "",
      table(["Part", "What it is", "Where"], [
          ["SDK", "Python package used by each use case", c("src/gernas/")],
          ["Registry", "the list of allowed field names and their privacy class", c("registry/")],
          ["Collector", "node agent + gateway that clean and forward the data", c("collector/")],
          ["CLI", "<code>gernas</code> (the menu), <code>gernas init / check / docs</code>", c("src/gernas/cli/")],
          ["Docs", "the guide and this Q&amp;A, generated from the code", c("docs/")],
      ]), where=c("README.md")),
    Q("Is it built on a standard?",
      "Yes &mdash; OpenTelemetry, the open industry standard for traces, metrics and logs.",
      "<p>The SDK uses only the official OpenTelemetry SDK packages (no vendor agents). Any OpenTelemetry-compatible backend can receive the data.</p>",
      code('dependencies = [\n  "opentelemetry-api==1.45.1",\n  "opentelemetry-sdk==1.45.1",\n  "opentelemetry-exporter-otlp-proto-grpc==1.45.1",\n  "opentelemetry-exporter-otlp-proto-http==1.45.1",\n  "pyyaml>=6.0",\n]', "text"),
      where=c("pyproject.toml")),
    Q("Are we locked to one vendor? Can we change ADX or Opik later?",
      "No lock-in. The app sends standard OTLP to the Collector; changing the backend is a Collector configuration change, not an app change.",
      "<p>The fan-out to ADX and Opik happens only in the gateway. The node agent and every app only know one endpoint.</p>",
      code("exporters:\n  azuredataexplorer: ...     # data plane\n  otlphttp/opik: ...         # LLM view\n# adding / replacing a backend = one exporter here; no app changes", "text"),
      where=c("collector/otel-collector-config.yaml")),
    Q("Which languages and frameworks are supported?",
      "Python 3.11+. Plain Python, FastAPI, Azure Service Bus, Microsoft Agent Framework, LangChain, LangGraph, MCP, A2A, and the OpenAI / Azure OpenAI / Anthropic / Bedrock SDKs.",
      "<p>Other languages (Java, .NET, JavaScript) are not covered by this SDK; they could send OpenTelemetry with the same field names, but there is no ready-made library for them.</p>",
      table(["Area", "Supported"], [
          ["Language", "Python &ge; 3.11"],
          ["LLM SDKs traced with no code", ", ".join(c(p) for p in PROVIDERS)],
          ["Web / messaging", "FastAPI / Starlette, any ASGI app, httpx, requests, Azure Service Bus"],
          ["Agent frameworks", "Microsoft Agent Framework, LangChain, LangGraph, MCP, A2A"],
      ]), where=c("pyproject.toml") + ", " + c("src/gernas/adapters/"), status="partial"),
    Q("What is the current version?",
      f"SDK {e(__version__)}, registry {e(REGISTRY_VERSION)}.",
      "<p>The SDK version, the registry version (field names) and the YAML <code>schema_version</code> are versioned separately, so a new field does not force an SDK upgrade on every team.</p>",
      code(f"gernas.sdk_version   = {__version__}     (resource attribute on every span)\nregistry version     = {REGISTRY_VERSION}\ngernas-telemetry.yaml          = schema_version: 1", "text"),
      where=c("src/gernas/_version.py") + ", " + c("registry/")),
])

A3 = Aspect("a3", "A. Why and what", "A3. Build vs buy", "Why not just use an existing tool.", [
    Q("Why not Application Insights, Datadog or LangSmith?",
      "They record generic technical data, often with prompts included, in their own format. We need bank-specific fields (use case, agent run, policy decision), bank-specific privacy rules, and no lock-in.",
      "<p>gernas-sdk is not a replacement for a monitoring backend; it decides <b>what</b> is recorded and <b>how it is cleaned</b>. Its output is standard OpenTelemetry, so it can also feed such tools if the bank decides so.</p>",
      table(["Need", "Generic APM / LLM tool", "gernas-sdk"], [
          ["Bank field names (use_case_id, agent_run_id, policy_decision)", "custom work per team", "built in, same for all"],
          ["Never store prompts / customer data", "often captured by default", "blocked in SDK and Collector"],
          ["Agent KPIs (steps, loops, termination reason)", "partial", "built in"],
          ["Data stays in bank (ADX, self-hosted Opik)", "often SaaS", "yes"],
          ["Vendor neutral", "no", "OpenTelemetry"],
      ])),
    Q("Why not plain OpenTelemetry auto-instrumentation?",
      "It records HTTP and database calls, but knows nothing about agents, use cases or bank privacy rules, and some instrumentations capture prompts.",
      "<p>gernas-sdk adds on top of OpenTelemetry: the bank's field registry, agent and use-case semantics, KPIs, a privacy layer, and the YAML-only way of adopting it. It deliberately uses no <code>opentelemetry-instrumentation-*</code> packages, so the SDK owns every span it sends.</p>",
      code("# plain auto-instrumentation span\nPOST https://api.openai.azure.com/...   http.status_code=200\n\n# gernas span for the same call\nllm.call  provider=azure_openai  model_id=gpt-41  token_input=1830  token_output=212\n          agent_id=lc_compliance  session_id=TXN-1001  estimated_cost=0.021", "text")),
    Q("What does owning it cost?",
      "A small library and two Collector charts to maintain; most change is in the registry (field names), which generates code, Collector config and docs.",
      f"<p>Quality is kept by automation: {test_count()} automated test functions, a generator that keeps the Collector lists in step with the registry, and docs generated from the code.</p>",
      code("python registry/generate.py --check     # Collector allow/deny lists match the registry\npython scripts/build_docs.py --check     # the guide matches the code\npython -m pytest tests                   # SDK tests", "shell"),
      where=c("registry/generate.py") + ", " + c("tests/"), status="partial"),
])

# ── B. Coverage ──────────────────────────────────────────────────────────────

B1 = Aspect("b1", "B. Coverage", "B1. What the decorator covers", "What <code>@gernas.trace</code> does.", [
    Q("What does <code>@gernas.trace</code> actually do to a function?",
      "It records one span around the call: start, duration, status and the facts from <code>gernas-telemetry.yaml</code>. The function itself is not changed.",
      "<p>On each call it: looks the function up in <code>gernas-telemetry.yaml</code> by name, binds request values (transaction id, channel, user token), opens the span, runs your function, applies rules to the result (failed? denied?), and closes the span &mdash; also on exceptions. Return values and exceptions are passed through unchanged.</p>",
      code('class ComplianceAgent:\n    @gernas.trace("lc_compliance")\n    def run(self, conversation_id, event, res_trade_rule, key, field_id): ...')
      + see("agent.run  agent_id=lc_compliance  agent_type=worker  step_count=2  termination_reason=completed"),
      where=c("src/gernas/decorators/trace.py") + ", " + c("src/gernas/decorators/_core.py")),
    Q("Which kinds of work can it describe?",
      f"{len(settings.SECTIONS)} kinds &mdash; one per section of <code>gernas-telemetry.yaml</code>.",
      "<p>The section a function name is in decides what it is.</p>",
      kinds_table(), where=c("src/gernas/settings.py")),
    Q("Why one decorator instead of fifteen?",
      "Developers remember one thing. What a function <i>is</i> lives in YAML, so it can be reviewed and changed without touching code.",
      "<p><code>@gernas.trace</code> is the only decorator. The 15 per-kind decorators were removed in 0.6.0.</p>",
      code('@gernas.trace_tool("appian_callback_post", tool_type="api", failure_from=gernas.failed_on_http_status())   # removed\n@gernas.trace("appian_callback_post")                                                                      # new')
      + code("tools:\n  appian_callback_post:\n    tool_type: api\n    failed_when: {field: status_code, gte: 500}", "yaml", validate=True)),
    Q("Does it work with async code, generators, streaming and class methods?",
      "Yes.",
      "<p>One span engine handles normal functions, <code>async</code> functions, generators and async generators; the span ends when the generator finishes or is closed. Streaming LLM responses are traced too.</p>",
      code('@router.post("/lc/check")\n@gernas.trace\nasync def submit_lc_check(request): ...'),
      where=c("src/gernas/decorators/_core.py")),
    Q("What if a function is decorated but missing from gernas-telemetry.yaml?",
      "It runs normally, untraced, with one warning. <code>gernas check</code> catches it before deployment.",
      "", see("gernas: lc_complaince — not in the config file and no kind= was given — the function runs untraced\n\n$ gernas check .\n  ERROR   inference/x.py:72: 'lc_complaince' is not in gernas-telemetry.yaml (did you mean 'lc_compliance'?) — it would run untraced; add it under its section (use_cases:, agents:, tools: …)", "What you see")),
])

B2 = Aspect("b2", "B. Coverage", "B2. What is captured automatically", "Things recorded with no decorator and no code.", [
    Q("Which calls are traced with no decorator?",
      "LLM SDK calls, FastAPI requests, and trace continuation across threads, HTTP calls and Service Bus messages.",
      "",
      table(["<code>auto:</code> key", "What happens by itself"], [[c(k), e(v)] for k, v in [
          ("llm_clients", "OpenAI / Azure OpenAI / Anthropic / Bedrock calls become llm.call with tokens and cost"),
          ("asgi", "one HTTP span per FastAPI / Starlette request"),
          ("threads", "ThreadPoolExecutor and threading.Thread keep the trace"),
          ("http_clients", "httpx / requests calls carry the trace header"),
          ("servicebus", "sent Service Bus messages carry the trace"),
          ("init / flush_on_exit", "the SDK starts itself and flushes when the process exits"),
      ]]), where=c("src/gernas/auto.py") + ", " + c("src/gernas/adapters/patching.py")),
    Q("How does one trace continue across threads, services and queues?",
      "The trace id travels in a standard header (<code>traceparent</code>) and in Service Bus message properties; the receiving side continues it.",
      "<p>lc-workability's message from the sender continues the sender's trace (<code>context_from: {from_arg: application_properties}</code>). Work sent to a thread pool and calls to the data-extraction service stay in the same trace.</p>",
      see("sender service           use_case.request ... (trace 0b16b5…)\n└─ Service Bus message  application_properties: traceparent=00-0b16b5…\n   lc-workability       use_case.request handle_message   (same trace 0b16b5…)\n   └─ tool.call         lc_data_extraction_api            (worker thread, same trace)")),
    Q("What is sent to other services, and is anything sent outside the bank?",
      "Every outgoing call carries the trace id. Request values (session, task, user token, channel) are sent only to internal hosts &mdash; never to external ones.",
      "<p>Internal = <code>*.svc</code>, <code>*.local</code>, <code>*.internal</code>, single-word host names and localhost. Hosts listed in <code>GERNAS_EXTERNAL_HOSTS</code> never get them. The trace id itself contains no business data.</p>",
      code('httpx.post("http://data-extraction.ns.svc.cluster.local/api")   # traceparent + baggage (session, task, user token)\nhttpx.post("https://api.partner.com/check")                      # traceparent only', "text"),
      where=c("src/gernas/auto.py")),
])

B3 = Aspect("b3", "B. Coverage", "B3. What a use case must instrument", "The rules for teams.", [
    Q("Which functions should a team decorate?",
      "Functions that answer <i>who did what</i>: the request entry point, each agent, each API / database call, each search. Not helpers or loops.",
      "", code('@gernas.trace("lc_compliance")          # YES: an agent\ndef run(self, ...):\n    for rule in rules:                     # NO: loop body\n        text = clean_text(rule)           # NO: small helper\n        client.chat.completions.create()  # NOTHING: automatic')),
    Q("What is the minimum for a use case to count as instrumented?",
      "The five application ids, the entry point with a transaction id, every agent with its type, every external dependency as a tool, and a passing <code>gernas check</code> in CI.",
      "", table(["Must have", "lc-workability"], [
          ["<code>application:</code> with registered ids", c("use_case_id: lc-workability-ucid")],
          ["entry point under <code>use_cases:</code> with <code>transaction_id</code>", c("handle_message")],
          ["each agent under <code>agents:</code> with <code>agent_type</code>", "14 agents"],
          ["each API / DB / blob / search call", "6 tools, 1 retriever, 1 embedding"],
          ["<code>gernas check .</code> passes", "25 decorated functions, 0 errors"],
          ["<code>GERNAS_USER_TOKEN_KEY</code> set in Helm (if users are recorded)", "Key Vault secret"],
      ]), where=c("src/gernas/README.md")),
    Q("How detailed should it be?",
      "Tens of spans per request, not thousands. One span per meaningful unit of work.",
      "<p>Too many spans cost money and hide the story; too few miss where the time and failures are.</p>",
      see("lc-workability: one transaction ≈ 30–45 spans\n(1 use case, ~10 agent runs, ~14 LLM calls, ~8 tool calls, 1–2 searches)", "Typical size (lc-workability)")),
    Q("Who decides agent and tool names, and how do they stay consistent?",
      "The use case owner names them in <code>gernas-telemetry.yaml</code>; an optional approved-names file makes <code>gernas check</code> reject any other name.",
      "", code("names:\n  registry: ${GERNAS_NAMES_REGISTRY:-}", "yaml", validate=True),
      where=c("src/gernas/settings.py") + " (names section)", status="partial"),
    Q("How do we know a team has not missed anything important?",
      "<code>gernas check</code> shows decorated functions missing from the file, entries never used, and request roots or framework adapters that are missing.",
      "<p>What it cannot know is a function that should be decorated but is not &mdash; that needs a design review (the checklist in the README).</p>",
      code("gernas check .              # code ↔ file, plus framework warnings\ngernas docs langgraph       # what to add for one framework, and where", "shell"),
      status="partial"),
])

B4 = Aspect("b4", "B. Coverage", "B4. Traces, metrics and logs", "The three kinds of data.", [
    Q("What is the difference between traces, metrics and logs here?",
      "Traces = the story of one request. Metrics = counters and timings for dashboards. Logs = text messages.",
      "", table(["Signal", "Example", "Used for"], [
          ["Trace (spans)", "the tree for TXN-1001", "investigating one request"],
          ["Metric", c("gernas.agent.runs{agent_id=lc_compliance, termination_reason=error} = 7"), "KPIs and alerts"],
          ["Log", "SDK warnings, forwarded Python log lines", "diagnostics"],
      ])),
    Q("Which application logs are forwarded?",
      "By default only the SDK's own logger (<code>gernas</code>). Teams can add logger names; every forwarded line is PII-scrubbed first.",
      "", code("GERNAS_LOG_NAMESPACES=gernas,inference     # forward these Python loggers\n# body and exception messages pass through scrub_pii() before export", "shell"),
      where=c("src/gernas/logs.py")),
])

# ── C. Data ──────────────────────────────────────────────────────────────────

C1 = Aspect("c1", "C. Data", "C1. What data is collected", "Exactly what is stored.", [
    Q("Which fields are on every span?",
      "The envelope: business domain, use case, application, environment, operation, execution status &mdash; plus request values (session / task, channel, user token) when known.",
      "", code(g.LC_SPAN, "json")),
    Q("Show one real span and explain it.",
      "Below: the lc-workability Appian callback that got HTTP 503.",
      "<p>Ids and types tell <i>what</i>; sizes tell <i>how big</i> (never the content); status and category tell <i>whether it worked and why not</i>.</p>",
      table(["Field", "Value", "Means"], [
          [c("gernas.session_id"), "TXN-1001", "the transaction"],
          [c("gernas.tool_id"), "appian_callback_post", "which tool"],
          [c("gernas.request_size_bytes"), "57", "size of what was sent (not the content)"],
          [c("gernas.execution_status"), "error", "it failed"],
          [c("gernas.error_category"), "dependency", "because Appian returned 5xx"],
      ])),
    Q("Which fields does each kind of span have?",
      "Each span type has a fixed list of always-present and optional fields, generated from the registry.",
      "", details("All span types and their fields (generated)", g.spans_table()), where=c("registry/spans.yaml")),
    Q("Which metrics exist?",
      "Counters and histograms for use cases, agent runs, LLM calls, tools, retrieval, HITL, evaluation and the SDK's own health.",
      "", details("All metrics (generated)", g.metrics_table()), where=c("registry/metrics.yaml")),
    Q("Where does each value come from?",
      "From the code (function name, timing, errors), from <code>gernas-telemetry.yaml</code> (facts), from arguments / results (per-call values), from environment variables (ids per environment), or worked out by the SDK (run id, step count, tokens).",
      "", code("tools:\n  appian_callback_post:                          # tool_id: the entry name\n    tool_type: api                               # a fact, from the file\n    api_operation: {from_arg: url}               # per call, from an argument\n    failed_when: {field: status_code, gte: 500}  # per call, from the result", "yaml")),
])

C2 = Aspect("c2", "C. Data", "C2. What is collected about content", "Content is off by default; when on, it is scrubbed.", [
    Q("Are prompts, model answers, documents or payloads ever collected?",
      "Not by default. Only with <code>privacy.capture_content: true</code> — and then always PII-scrubbed first.",
      "<p>By default the decorators record facts <i>about</i> the call: payload size, not the payload. With "
      "<code>privacy.capture_content: true</code> (prod needs CISO / Data Governance sign-off) they also record the "
      "content under the OTel GenAI keys (<code>gen_ai.input.messages</code>, <code>gen_ai.output.messages</code>, "
      "<code>gen_ai.system_instructions</code>, <code>gen_ai.tool.call.arguments</code> / <code>.result</code>) and "
      "<code>gernas.input</code> / <code>gernas.output</code> — after masking sensitive field names and PII patterns, "
      "truncated to <code>max_content_chars</code>.</p>",
      table(["Default (capture off)", "Stored instead"], [
          ["the LC text sent to gpt-41", c("token_input=1830")],
          ["the JSON posted to Appian", c("request_size_bytes=57")],
          ["the trade-rule query and retrieved text", c("result_count=2, source_id=UCP600-14d")],
          ["bill_of_lading_TXN-1001.pdf", c("document_type=bill_of_lading")],
          ["user u123", c("tokenized_user_id=93bc…")],
      ]), where=c("src/gernas/decorators/")),
    Q("Could a developer or a framework accidentally send a prompt?",
      "With capture off, content keys are dropped by the SDK. With it on, they are scrubbed — whoever wrote them; legacy gen_ai.prompt / gen_ai.completion are always removed, by the SDK and again by the Collector.",
      f"<p>Denylisted keys (generated): {denylist_list()}.</p><p>The gateway keeps only {len(ALLOWED_KEYS)} allow-listed attribute names; anything else is deleted.</p>",
      code('span.set_attribute("gen_ai.prompt", "Check LC 123 for ...")   # e.g. a framework with content capture on\n# SDK:       key on denylist -> dropped, gernas.redaction_applied=true\n# Collector: attributes/pdpl deletes it again; not on the allow-list anyway', "text"),
      where=c("registry/denylist.yaml") + ", " + c("collector/otel-collector-config.yaml")),
    Q("Are error messages and stack traces safe?",
      "They are PII-scrubbed before export; the span status message is also cut to 256 characters.",
      "", code('raise ValueError("customer ali@example.com card 4111 1111 1111 1111 rejected")', "python")
      + see("exception.message = customer [EMAIL] card [CARD] rejected"),
      where=c("src/gernas/decorators/_core.py")),
])

C3 = Aspect("c3", "C. Data", "C3. Data classification", "How each field is classified.", [
    Q("How is each field classified?",
      "Every field in the registry has a sensitivity class and an action (keep / drop / tokenize …). The table below is generated from the registry.",
      f"<p>The classification file is marked <b>{e(MATRIX_STATUS)}</b>.</p>",
      sensitivity_table(), where=c("registry/redaction-matrix.yaml"), status="partial"),
    Q("Which fields are personal or confidential?",
      "Only a few, and the raw user id is dropped; the rest are tokens or business-confidential values like cost.",
      "", details("Restricted and confidential fields (generated)", sensitive_fields())),
    Q("Is there a size limit on values?",
      "Yes: every text value is cut at 1024 characters.",
      "<p>This bounds the size of every span and limits the damage of an unexpected long text.</p>",
      code("SpanLimits(max_attribute_length=1024)", "python"), where=c("src/gernas/tracer.py")),
])

C4 = Aspect("c4", "C. Data", "C4. Volume and cardinality", "How much data, and how it is kept under control.", [
    Q("How much data does one request produce?",
      "For lc-workability, roughly 30–45 spans of about 1.5 KB each &mdash; around 50–70 KB before ADX compression.",
      "<p>Measured: about 1,570 bytes per span in memory (overhead report). Real volume must be measured with production traffic.</p>",
      see("≈ 40 spans × 1.5 KB ≈ 60 KB per transaction (raw)\n10,000 transactions / day ≈ 0.6 GB / day raw, before ADX compression", "Rough estimate"),
      status="confirm"),
    Q("What stops metrics from exploding in size?",
      "Metric dimensions are fixed, bounded registry fields (agent id, model, status &mdash; never transaction or user ids).",
      "", code("gernas.agent.runs   dimensions: agent_id, agent_version, termination_reason   (bounded)\nNOT a dimension:    session_id, tokenized_user_id, agent_run_id              (unbounded)", "text"),
      where=c("registry/metrics.yaml")),
    Q("How is volume controlled?",
      "Two dials: head sampling in the SDK (<code>GERNAS_SAMPLING_RATE</code>) and tail sampling at the gateway, which always keeps errors, high-risk, policy denials and human approvals.",
      "", code("GERNAS_SAMPLING_RATE=1.0              # SDK: keep all (default)\nGERNAS_BASELINE_SAMPLE_PERCENT=100    # gateway: share of normal successful traces kept\n# always kept: status ERROR, risk_level=high, policy_decision=deny, hitl_outcome=*", "shell"),
      where=c("collector/otel-collector-config.yaml") + " (tail_sampling/dataplane)"),
])

# ── D. Privacy and security ──────────────────────────────────────────────────

D1 = Aspect("d1", "D. Privacy and security", "D1. PII / PCI redaction &mdash; what is removed", "The patterns and real before / after examples.", [
    Q("Which personal and payment data patterns are removed?",
      "Card numbers (Luhn-checked), IBAN, Emirates ID, e-mail, phone, UK NI number, long account-like numbers, bearer tokens, API keys and <code>password=…</code> style secrets.",
      "<p>The table is produced by running the SDK's real scrubber at build time.</p>",
      g.scrubber_table(), where=c("src/gernas/utils/sanitizer.py")),
    Q("Is card data (PAN) ever stored? What about CVV or expiry?",
      "No PAN is stored: the SDK never reads payloads, Luhn-valid card numbers in any text are replaced by <code>[CARD]</code>, and the Collector masks every 13–19 digit run again.",
      "<p>CVV and expiry have no reliable pattern on their own; they are protected by design (payloads and content are never read), not by pattern matching.</p>",
      see("card 4111 1111 1111 1111   ->  card [CARD]          (SDK, Luhn-valid)\n4111111111111112            ->  kept by SDK (not Luhn-valid) -> [ACCOUNT_NUMBER]\nany 13–19 digit run         ->  masked at the Collector", "What happens")),
    Q("What is <i>not</i> detected by patterns?",
      "Names, addresses and other free text without a fixed shape.",
      "<p>This risk is handled by design: by default the SDK records no free text from prompts, documents or payloads; only ids, enums, counts and sizes. With <code>privacy.capture_content</code> on, content is PII-scrubbed and field-name-masked by the SDK, truncated, and masked again by the Collector. Error messages and forwarded log lines are scrubbed and length-limited too.</p>",
      code('raise ValueError("Ahmed Al Mansouri from Dubai Marina rejected")\n# -> exception.message keeps the name: no pattern for names\n# mitigation: do not put customer data in exception messages; use set_redaction_hook for extra rules', "text"),
      status="partial"),
    Q("Can a use case add its own redaction rule?",
      "Yes, with one hook that runs before the built-in rules and can change or drop any value.",
      "", code('import gernas\n\ndef mask_lc_numbers(key, value):\n    if isinstance(value, str) and value.startswith("LC-"):\n        return "LC-[MASKED]"\n    return value\n\ngernas.set_redaction_hook(mask_lc_numbers)   # return gernas.DROP to remove the value'),
      where=c("src/gernas/redaction.py")),
    Q("How do we know redaction happened?",
      "The span gets <code>gernas.redaction_applied=true</code> and the SDK counts every change in its health metrics.",
      "", see("tool.call  appian_callback_post  gernas.redaction_applied=true\nmetric gernas.sdk.redactions += 1")),
])

D2 = Aspect("d2", "D. Privacy and security", "D2. Redaction &mdash; where it happens", "The five layers, and which signal gets what.", [
    Q("Where does redaction happen?",
      "In five layers: by design, at the user id, on every value written, on errors / logs, and again in the Collector (node agent and gateway).",
      "",
      flow("<b>1. Design</b><br><small>no payloads read</small>", "<b>2. User id</b><br><small>HMAC token</small>", "<b>3. Every value</b><br><small>hook, denylist,<br>PII scrub, 1024 cap</small>", "<b>4. Errors, logs</b><br><small>PII scrubbed</small>", "<b>5. Collector</b><br><small>denylist, allow-list,<br>masks</small>")
      + table(["#", "Where", "What"], [
          ["1", "SDK design", "decorators never read payloads; only ids, enums, counts, sizes"],
          ["2", "SDK identity", "user id &rarr; HMAC-SHA256 token; raw id never written"],
          ["3", "SDK, every attribute write", "app hook &rarr; denylist drop &rarr; PII scrub (free text) or secret scrub (ids) &rarr; 1024-char cap"],
          ["4", "SDK errors and logs", "exception messages, stack traces and log lines PII-scrubbed"],
          ["5", "Collector agent + gateway", "denylist delete &rarr; deny-by-default allow-list &rarr; value masks"],
      ]), where=c("src/gernas/tracer.py") + " (safe_set), " + c("src/gernas/redaction.py")),
    Q("What exactly happens in the SDK when a value is written?",
      "Every attribute write goes through one function that applies the hook, the denylist and the scrubber before the value reaches the span.",
      "<p>Registry ids (agent id, tool id…) are scrubbed for secrets only, so ids stay intact; any other text gets the full PII scrub.</p>",
      code("def redact(key, value):\n    if hook: value = hook(key, value)          # 1. your rule (may DROP)\n    if key in DENYLIST: return DROP            # 2. never stored\n    if isinstance(value, str):\n        value = scrub_secrets(value) if key in REGISTRY else scrub_pii(value)   # 3.\n    return value                               # 4. then cut at 1024 chars by SpanLimits", "python"),
      where=c("src/gernas/redaction.py")),
    Q("What happens in the Collector?",
      "Both the node agent and the gateway delete the denylist, keep only allow-listed fields, and mask known patterns in what remains.",
      f"<p>The gateway allow-list has {len(ALLOWED_KEYS)} attribute names, generated from the registry. The masks it applies:</p>",
      masks_table(), where=c("collector/otel-collector-config.yaml") + ", " + c("collector/helm/gernas-otel-agent/files/agent-config.yaml")),
    Q("Do traces, metrics and logs get the same protection?",
      "Almost. All three pass the SDK layers and the Collector denylist. Traces and logs also pass the allow-list; metrics pass the value masks but keep all dimensions (so dashboards do not break).",
      "<p>Collector masks cover Emirates ID, IBAN, card-like numbers, bearer tokens and API keys. E-mail and phone are masked in the SDK only. The table is generated from the real Collector configs:</p>",
      pipelines_table(), where=c("collector/otel-collector-config.yaml") + " (service.pipelines)", status="partial"),
    Q("Why redact in both the SDK and the Collector?",
      "Defence in depth: the SDK protects data before it leaves the pod; the Collector protects against any producer that is not using the SDK correctly (or another library).",
      "<p>The node agent also writes to the node's disk queue, so it cleans data before storing it there.</p>",
      see("app without gernas-sdk sends gen_ai.prompt=\"…\"  ->  node agent deletes it  ->  never on disk, never in ADX")),
])

D3 = Aspect("d3", "D. Privacy and security", "D3. User identity (HMAC token)", "How the user is recorded without recording the user.", [
    Q("How is the user id protected?",
      "It is replaced by an HMAC-SHA256 token made with a secret key. The raw id is never written.",
      "<p>Same user + same key = same token, so you can count and group by user without knowing who it is.</p>",
      g.token_example(), where=c("src/gernas/context.py") + " (tokenize_user_id)"),
    Q("Can the token be turned back into the user id?",
      "No. HMAC is one-way. Someone with the key can compute the token of a <i>known</i> id and search for it, but cannot reverse a token.",
      "", code('# possible (with the key): "which traces belong to user u123?"\ntoken = tokenize_user_id("u123", key)\n# ADX: where TraceAttributes["gernas.tokenized_user_id"] == token\n\n# impossible: token -> "u123"', "text")),
    Q("Where is the key kept and what happens when it changes?",
      "In Key Vault, given to the pod as <code>GERNAS_USER_TOKEN_KEY</code>. A new key produces new tokens, so old and new data cannot be linked by user.",
      "<p>Key ownership, access and rotation policy must be agreed with security.</p>",
      code("envFrom:\n  - secretRef:\n      name: lc-workability-secret     # contains GERNAS_USER_TOKEN_KEY", "yaml"),
      where="key management policy: to confirm with Security / Key Vault owners", status="confirm"),
    Q("What if the key is not set?",
      "No user identity is recorded at all &mdash; not even a token.",
      "", see("GERNAS_USER_TOKEN_KEY not set  ->  spans have no tokenized_user_id")),
    Q("Is the token still personal data?",
      "It is pseudonymised data: not directly identifying, but linkable by whoever holds the key. Treat it as confidential.",
      "<p>The registry classifies <code>gernas.tokenized_user_id</code> as confidential. The legal position under UAE PDPL should be confirmed by Data Protection.</p>",
      code("gernas.user_id            restricted    drop\ngernas.tokenized_user_id  confidential  keep", "text"),
      where="to confirm with Data Protection Office", status="confirm"),
])

D4 = Aspect("d4", "D. Privacy and security", "D4. Secrets", "Keys, passwords and tokens.", [
    Q("Can a secret end up in gernas-telemetry.yaml?",
      "No. The loader refuses any key that looks like a secret.",
      "", code("tools:\n  appian_callback_post:\n    api_key: abc", "text")
      + see("tools.appian_callback_post.api_key: secrets must not be in the config file — use an environment variable"),
      where=c("src/gernas/settings.py") + " (_SECRET_KEYS)"),
    Q("Where do secrets live?",
      "In environment variables fed from Kubernetes secrets / Key Vault: the OTLP / APIM key, the user-token key, the Opik key.",
      "", code("GERNAS_OTLP_HEADERS=Ocp-Apim-Subscription-Key=<key>\nGERNAS_USER_TOKEN_KEY=<key>\nOPIK_API_KEY=<key>", "shell")),
    Q("Are secrets removed from values, errors and logs?",
      "Yes: bearer tokens, provider API keys and <code>key=value</code> credentials are replaced everywhere, including in ids.",
      "", see("Authorization: Bearer eyJhbGci...  ->  Authorization: Bearer [REDACTED]\napi_key=abc123                     ->  api_key=[REDACTED]")),
])

D5 = Aspect("d5", "D. Privacy and security", "D5. Security of the SDK itself", "Can the SDK be a risk to our apps?", [
    Q("Can gernas-telemetry.yaml run code?",
      "No. It is read with a safe YAML loader, and values are only paths, fixed values and simple rules. No lambdas, no expressions.",
      "", code("use_cases:\n  handle_message:\n    transaction_id: {from_arg: message.transactionId}   # a path, not code\n    failed_when: {field: status_code, gte: 500}          # a fixed rule", "yaml", validate=True),
      where=c("src/gernas/settings.py") + " (yaml.safe_load), " + c("src/gernas/declarative.py")),
    Q("Can telemetry break or slow down the business function?",
      "No. Every telemetry step is guarded; if anything fails the function runs untraced. Export runs in the background.",
      "<p>Tested: with the Collector down, 18,000 calls produced 0 application errors.</p>",
      overhead_table(), where=c("reports/overhead_report.md")),
    Q("What does the SDK patch inside our process?",
      "Only well-defined entry points: LLM client methods, <code>ThreadPoolExecutor.submit</code> / <code>Thread</code>, httpx / requests sending, Service Bus sending, and Starlette app start-up. Each can be switched off.",
      "", code("auto:\n  llm_clients: []     # switch off LLM patching\n  threads: false\n  http_clients: []\n  servicebus: false\n  asgi: false", "yaml", validate=True),
      where=c("src/gernas/auto.py") + ", " + c("src/gernas/adapters/patching.py")),
    Q("What dependencies does it bring in?",
      "Only the official OpenTelemetry packages (pinned) and PyYAML. Framework adapters are optional extras.",
      "", code('opentelemetry-api==1.45.1\nopentelemetry-sdk==1.45.1\nopentelemetry-exporter-otlp-proto-grpc==1.45.1\nopentelemetry-exporter-otlp-proto-http==1.45.1\nopentelemetry-semantic-conventions==0.66b1\npyyaml>=6.0\ntruststore>=0.10 (Windows only)', "text"),
      where=c("pyproject.toml")),
    Q("Can a caller send fake trace context or request values?",
      "Yes, a caller can send any <code>traceparent</code> / baggage header; the SDK accepts it. The impact is mis-attribution of telemetry, not data exposure.",
      "<p>Incoming values still pass the redaction layers. A spoofed session id could make a request appear under another transaction in dashboards. Inbound headers come only from internal callers (APIM, Service Bus, cluster services); validating them further is a possible improvement.</p>",
      code("curl -H 'baggage: gernas.session_id=TXN-FAKE' http://lc-workability/...\n# -> spans of this request carry session_id=TXN-FAKE (still redacted, still internal)", "shell"),
      where=c("src/gernas/context.py"), status="gap"),
    Q("Can request values leak to external services?",
      "No. Baggage (session, task, user token, channel) is only sent to internal hosts; external hosts get the trace id only.",
      "", code("*.svc / *.local / *.internal / single-word host / localhost  -> traceparent + baggage\neverything else, and GERNAS_EXTERNAL_HOSTS                  -> traceparent only", "text"),
      where=c("src/gernas/auto.py")),
])

D6 = Aspect("d6", "D. Privacy and security", "D6. Network, transport and trust boundaries", "The path the data takes, and how each hop is protected.", [
    Q("What path does the data take?",
      "App pod &rarr; node agent (same node) &rarr; APIM &rarr; gateway (telemetry cluster) &rarr; ADX and self-hosted Opik.",
      "", flow("<b>App pod</b><br><small>OTLP/HTTP :4318</small>", "<b>otel-agent</b><br><small>per node</small>", "<b>APIM</b><br><small>HTTPS 443<br>subscription key</small>", "<b>otel-gateway</b><br><small>gernas-telemetry-ns</small>", "<b>ADX</b> (Workload Identity)<br><b>Opik</b> (FAB self-hosted)")),
    Q("How is each hop protected?",
      "Pod to agent stays inside the node and namespace network policy; agent to APIM is HTTPS with a subscription key; gateway to ADX uses Azure Workload Identity.",
      "",
      table(["Hop", "Transport", "Authentication", "Status"], [
          ["App &rarr; node agent", "OTLP/HTTP, in-cluster, plaintext", "NetworkPolicy: only labelled producer namespaces", "done"],
          ["Agent &rarr; APIM", "HTTPS 443, gzip", c("Ocp-Apim-Subscription-Key") + " (Entra ID token planned)", "done / planned"],
          ["APIM &rarr; gateway", "HTTP 4318; mTLS overlay available (<code>tls.enabled</code>, off by default)", "APIM", "to confirm"],
          ["Gateway &rarr; ADX", "HTTPS", "AKS Workload Identity", "done"],
          ["Gateway &rarr; Opik", "HTTPS, <b>certificate check skipped by default</b>; CA-bundle overlay available", c("OPIK_API_KEY"), "gap"],
      ]), where=c("collector/helm/*/values.yaml") + ", " + c("collector/helm/gernas-otel-gateway/files/*-overlay.yaml"), status="partial"),
    Q("Which ports and protocols are used?",
      "OTLP over HTTP on 4318 between app and agent (gRPC is not opened in the agent tier); HTTPS 443 to APIM.",
      "", code("app      -> agent    http://<agent>:4318   (GERNAS_OTLP_TRANSPORT=http)\nagent    -> APIM     https://<apim>/otlp   (443)\ngateway  :4317 gRPC / :4318 HTTP (in telemetry cluster)\nhealth   :13133   metrics :8888", "text")),
    Q("Does any telemetry go to the internet?",
      "Not by design: ADX is an Azure service reached with workload identity, and Opik is the bank's self-hosted instance.",
      "<p>The exact network routing (private endpoints, firewall rules) should be confirmed with the platform team.</p>",
      code("OPIK_OTLP_ENDPOINT default: https://llmobservabilitynpr.gernas.bankfab.com/api/v1/private/otel", "text"),
      where="network routing: to confirm with the platform team", status="confirm"),
])

# ── E. Storage, compliance, governance ───────────────────────────────────────

E1 = Aspect("e1", "E. Compliance and governance", "E1. Storage, retention, residency and access", "Where the data lives and for how long.", [
    Q("Where is the data stored?",
      "Azure Data Explorer tables <code>OTELTraces</code>, <code>OTELMetrics</code>, <code>OTELLogs</code>, and the self-hosted Opik (traces only).",
      "", code('OTELTraces\n| where TraceAttributes["gernas.session_id"] == "TXN-1001"\n| project StartTime, SpanName, Duration, TraceAttributes', "text"),
      where=c("collector/adx/create-tables.kql")),
    Q("How long is it kept?",
      "Not decided yet. The table script suggests 45 days hot cache and 730 days total, as a commented proposal.",
      "", code("//   .alter database gernas_telemetry_dev policy caching hot = 45d\n//   .alter database gernas_telemetry_dev policy retention softdelete = 730d", "text"),
      where=c("collector/adx/create-tables.kql") + "; to confirm with the ADX owners and Records Management", status="confirm"),
    Q("In which region is it stored, and who can query it?",
      "Set by the ADX cluster and Opik deployment, not by the SDK.",
      "", code("ADX_CLUSTER_URI=<from environment>   ADX_DATABASE=gernas_telemetry_dev\n# region and RBAC are properties of the ADX cluster", "text"),
      where="to confirm with the platform team", status="confirm"),
    Q("Can we delete the data of one user or one transaction?",
      "Possible in ADX by token or session id (ADX purge), because both are stored as fields. The process needs to be agreed.",
      "", code('.purge table OTELTraces records <| where TraceAttributes["gernas.tokenized_user_id"] == "<token>"', "text"),
      where="process: to confirm with Data Protection and the ADX owners", status="confirm"),
])

E2 = Aspect("e2", "E. Compliance and governance", "E2. Regulation and audit", "How it supports compliance.", [
    Q("How does it support UAE PDPL and bank data rules?",
      "Data minimisation by design (no content), pseudonymised identity, two-layer redaction, and a field-level classification.",
      f"<p>The classification is marked <b>{e(MATRIX_STATUS)}</b> &mdash; formal sign-off is still needed.</p>",
      code("principle                 how\nminimisation              ids, counts, sizes only\npseudonymisation          HMAC user token\nprotection in transit     HTTPS to APIM (see D6 for gaps)\nfield classification      registry/redaction-matrix.yaml", "text"),
      status="partial"),
    Q("How does it support PCI DSS?",
      "No cardholder data is collected by design; card numbers in any text are masked in the SDK and again in the Collector.",
      "<p>Whether the telemetry store is formally out of PCI scope is a decision for the PCI team.</p>",
      see("card 4111 1111 1111 1111  ->  card [CARD]"), where="PCI scope decision: to confirm with the PCI / QSA team", status="confirm"),
    Q("What evidence can we give an auditor?",
      "The field registry and classification, the generated Collector allow/deny lists, the redaction tests, the overhead report and the conformance tests.",
      "", table(["Evidence", "File"], [
          ["Field list with sensitivity and action", c("registry/redaction-matrix.yaml")],
          ["What the Collector deletes / keeps", c("collector/otel-collector-config.yaml")],
          ["Redaction examples (real outputs)", "this document, D1"],
          ["Automated tests", f"{test_count()} test functions in " + c("tests/")],
      ])),
    Q("Do we need a DPIA?",
      "Likely yes for the telemetry platform as a whole, because it processes pseudonymised user data across use cases.",
      "<p>This document, the registry and the redaction matrix are the main inputs.</p>",
      code("DPIA inputs: purpose (A1), data collected (C1–C3), never collected (C2),\nprotection (D1–D6), retention (E1), access (E1), risks (I2)", "text"),
      where="to confirm with the Data Protection Office", status="confirm"),
])

E3 = Aspect("e3", "E. Compliance and governance", "E3. Standards and governance", "How names and rules are controlled.", [
    Q("Who owns the field names, and how is a new field added?",
      "The registry (<code>registry/domains/*.yaml</code>) is the single source. A new field is added there once; a generator updates the SDK constants, the Collector allow/deny lists and the docs.",
      "", code("1. add the field to registry/domains/09_knowledge.yaml (name, type, sensitivity, action)\n2. python registry/generate.py           # attributes.py + Collector lists + matrix\n3. python registry/generate.py --check   # CI fails if anything is out of step", "shell"),
      where=c("registry/generate.py")),
    Q("How do we stop teams inventing their own field names?",
      "Teams do not write field names at all: they write YAML keys that the loader checks against the registry; code uses generated constants; and the Collector drops unknown fields.",
      "", see("tools.lc_dense_retrieval.top_k: unknown attribute for a tool entry (it belongs under retrievers)", "Unknown or misplaced key, refused at start-up")),
    Q("How are versions managed?",
      "Three independent versions: SDK package, registry, and the YAML schema.",
      "", code(f"SDK       {__version__}\nregistry  {REGISTRY_VERSION}\nschema    schema_version: 1", "text")),
    Q("How are changes reviewed and released?",
      "Through the normal code review of this repository, with generated artefacts checked in CI. A formal release process and owners are still to be agreed.",
      "", code("CI: pytest · registry/generate.py --check · scripts/build_docs.py --check · scripts/build_qa.py --check", "text"),
      status="confirm"),
])

# ── F. Operations ────────────────────────────────────────────────────────────

F1 = Aspect("f1", "F. Operations", "F1. Reliability", "What happens when something fails.", [
    Q("What happens to the app if the Collector, APIM or ADX is down?",
      "Nothing: the app keeps working. Telemetry waits in queues and is dropped only when they are full or too old.",
      "", see("Collector down, 18,000 calls  ->  0 application errors, spans dropped and counted", "Measured (overhead report)")),
    Q("When can telemetry be lost, and how much?",
      "Only in documented windows: process killed before flush, export failure at the pod, node replaced, gateway restart, long ADX outage.",
      "", table(["Situation", "Bounded by"], [
          ["pod killed before it sends", "≈ 5 s of spans (a normal stop sends everything)"],
          ["agent unreachable from the pod", "the pod's memory queue (2,048 spans); no disk buffer in the pod"],
          ["APIM unreachable", "node agent disk queue (20,000 batches), retried for 10 minutes"],
          ["node replaced", "what was still queued on that node"],
          ["ADX unreachable", "gateway disk queue (8 GiB per replica), retried for 10 minutes"],
      ]), where=c("collector/helm/gernas-otel-agent/files/agent-config.yaml") + ", " + c("collector/otel-collector-config.yaml"), status="partial"),
    Q("What if gernas-telemetry.yaml has a mistake in production?",
      "The SDK logs every problem and stays off; the app runs normally without telemetry. CI should catch it first.",
      "", see("gernas: telemetry is off — Invalid Gernas config …")),
    Q("How is the telemetry system itself monitored?",
      "The SDK reports its own health metrics; the Collectors expose Prometheus metrics on port 8888.",
      "", code("gernas.sdk.dropped_spans · gernas.sdk.redactions · dropped attributes / logs\notelcol_exporter_send_failed_spans · otelcol_processor_refused_spans · queue size", "text")),
])

F2 = Aspect("f2", "F. Operations", "F2. Performance and cost", "Overhead and money.", [
    Q("What is the overhead per call?",
      "Well under 1 ms per span at p95 (measured; the target is below 1 ms).",
      "", overhead_table(), where=c("reports/overhead_report.md")),
    Q("How much memory does it use?",
      "About 1.6 KB per queued span; the queue is capped (2,048 spans), so memory stays bounded even if the Collector is down.",
      "", see("Collector down: peak memory 31.3 MiB (bounded queue)", "Measured")),
    Q("What does it cost in ADX?",
      "Depends on traffic; roughly 60 KB raw per lc-workability transaction. Needs a measured estimate per use case.",
      "", code("cost ≈ transactions/day × spans/transaction × ~1.5 KB × retention days (before ADX compression)", "text"),
      status="confirm"),
    Q("How can cost be reduced?",
      "Fewer spans (decorate only what matters), gateway sampling of normal successful traces, shorter retention.",
      "", code("GERNAS_BASELINE_SAMPLE_PERCENT=20     # keep 20% of normal successful traces, 100% of errors/denials/HITL\nGERNAS_OPIK_SAMPLE_PERCENT=10", "shell")),
])

F3 = Aspect("f3", "F. Operations", "F3. Running it", "Deployment and day-to-day.", [
    Q("How is the Collector deployed?",
      "Two Helm charts: the node agent (DaemonSet, one per node) and the gateway (StatefulSet in <code>gernas-telemetry-ns</code>).",
      "", code("helm upgrade --install gernas-otel-agent   collector/helm/gernas-otel-agent   -n <agent-ns> -f values-uat.yaml\nhelm upgrade --install gernas-otel-gateway collector/helm/gernas-otel-gateway -n gernas-telemetry-ns -f values-uat.yaml", "shell")),
    Q("How is telemetry switched on, off or redirected per environment?",
      "Environment variables in Helm; no code or YAML change.",
      "", code("GERNAS_ENABLED=false           # off\nGERNAS_EXPORTER=jsonl          # local file\nGERNAS_EXPORTER=otlp           # Collector", "shell")),
    Q("How do we troubleshoot \"no data\"?",
      "Run the service with <code>GERNAS_EXPORTER=jsonl</code> and look in <code>logs/telemetry.jsonl</code>. If spans are there, the code and the file are fine and the problem is the Collector connection.",
      "", code("gernas check .                       # the file and the code first\n$env:GERNAS_EXPORTER=\"jsonl\"\npython bus.py\nGet-Content logs\\telemetry.jsonl -Tail 3", "shell")),
    Q("Who supports the teams?",
      "Not yet defined. Suggested: platform team owns the Collector; SDK owners own the library and registry; use case owners own their gernas-telemetry.yaml.",
      "", table(["Area", "Suggested owner"], [["SDK, registry, docs", "GERNAS SDK team"], ["Collector, APIM route", "Platform / APIM team"], ["ADX, Opik", "Data platform team"], ["gernas-telemetry.yaml per use case", "use case owner"]]),
      status="confirm"),
])

# ── G. Adoption ──────────────────────────────────────────────────────────────

G1 = Aspect("g1", "G. Adoption", "G1. Effort for a team", "What a team actually does.", [
    Q("What does a team actually do?",
      "Writes one <code>gernas-telemetry.yaml</code> and adds <code>@gernas.trace</code> to the functions that matter. No other telemetry code.",
      "", code(g.LC_YAML, "yaml", validate=True)),
    Q("How long does it take?",
      "Estimate: about half a day for a project like lc-workability (25 decorated functions), most of it deciding which functions matter.",
      "", see("lc-workability: 25 decorated functions, ~140-line gernas-telemetry.yaml, 0 lines of other telemetry code (except one record_retry)"),
      status="partial"),
    Q("What tools help a team?",
      "A command that writes a starter file, a checker and a guide per framework; plus the developer guide and a 7-step README.",
      "", code("gernas init                # write a starter gernas-telemetry.yaml\ngernas check .             # code + file together\ngernas docs servicebus     # what to add for one framework", "shell")),
    Q("How is it enforced in CI?",
      "<code>gernas check .</code> exits with 1 on any error; <code>GERNAS_STRICT=true</code> turns runtime warnings into test failures.",
      "", code("- run: gernas check .\n- run: pytest\n  env: {GERNAS_STRICT: \"true\"}", "yaml")),
    Q("Can a team accidentally leak data through its configuration?",
      "Very hard: values are paths to ids, secrets are refused, unknown keys are refused, and everything is redacted twice anyway.",
      "<p>The remaining risk is pointing a value at a field that holds personal free text (for example <code>{from_arg: message.customer_name}</code> into an id field). That passes the secret scrub but not a name check &mdash; reviews should look for it.</p>",
      code("use_cases:\n  handle_message:\n    transaction_id: {from_arg: message.customer_name}   # wrong: a name used as an id", "yaml", validate=True),
      status="partial"),
])

G2 = Aspect("g2", "G. Adoption", "G2. Adoption status", "Where we are today.", [
    Q("Which projects are instrumented?",
      "All 10 use-case projects in this repository use <code>@gernas.trace</code> + <code>gernas-telemetry.yaml</code>.",
      "", table(["Project", "Status"], [[e(p), "instrumented, <code>gernas check</code> passes"] for p in (
          "lc-workability", "collections_workability", "FSK", "IHS", "PurpleTrac", "imb", "tradeOrchestrator",
          "gernasserviceapis", "gernas_backend_apis", "compliance-checks")])),
    Q("What changed in lc-workability?",
      "About 25 hand-written telemetry calls (context managers, LLM decorators, thread wrappers, HTTP hooks, configure / flush) became YAML.",
      "", code('# before\n@gernas.trace_use_case(request_type=lambda *a, **k: request_data.get("requested_process"))\ndef trace_request():\n    with gernas.request_context(session_id=message.get("transactionId"), ...):\n        ...\n\n# after\n@gernas.trace\ndef handle_message(message, tokenizer, application_properties=None): ...')),
    Q("What about code that uses the older decorators?",
      "It no longer imports: the per-kind decorators were removed in 0.6.0. <code>gernas check .</code> names each one and its replacement; the guide has the full mapping table.",
      "", code('@gernas.trace_agent("lc_compliance", agent_type="worker")   # removed in 0.6.0\n@gernas.trace("lc_compliance")                              # use this + agents.lc_compliance in YAML')),
])

G3 = Aspect("g3", "G. Adoption", "G3. Quality of the SDK", "How we know it works.", [
    Q("How is the SDK tested?",
      f"{test_count()} automated test functions: unit, integration (Collector down / slow), conformance and packaging tests.",
      "", code("tests/unit/          decorators, YAML, context, redaction, patching\ntests/integration/   transports, Collector down, examples\ntests/conformance/   naming contract, registry\ntests/packaging/     dependencies, generated docs", "text"),
      where=c("tests/")),
    Q("How do we know the documentation is correct?",
      "Reference tables, redaction examples and this Q&amp;A's facts are generated from the code; every YAML example is validated by a test; CI fails if the docs are stale.",
      "", code("python scripts/build_docs.py --check\npython scripts/build_qa.py --check", "shell")),
    Q("How do teams test their own instrumentation?",
      "With an in-memory exporter in unit tests, using their real gernas-telemetry.yaml.",
      "", code('EXPORTER = InMemorySpanExporter()\ngernas.init_gernas(GernasConfig(...), span_exporter=EXPORTER)\nsettings.set_catalogue(settings.load("gernas-telemetry.yaml"))\nhandle_message({"transactionId": "TXN-1", ...}, None, {})\nassert any(s.name == "use_case.request" for s in EXPORTER.get_finished_spans())')),
])

# ── H. AI value ──────────────────────────────────────────────────────────────

H1 = Aspect("h1", "H. AI-specific value", "H1. LLM telemetry", "What we learn about model calls.", [
    Q("Which LLM facts are captured?",
      "Provider, model, deployment, tokens in / out / cached, estimated cost, latency, time to first token, tokens per second, stop reason, error category (including rate limits), fallback.",
      "", see("llm.call  provider=azure_openai  model_id=gpt-41  token_input=1830  token_output=212\n          estimated_cost=0.021  ttft_ms=640  stop_reason=stop  error_category=-")),
    Q("How is cost calculated?",
      "Tokens × prices from a rate card file configured per environment.",
      "", code('GERNAS_RATE_CARD_PATH=/app/rate_card.json\n{"version": "2026-04-01", "currency": "AED",\n "rates": [{"model": "gpt-41", "provider": "azure_openai", "input_per_1k": 0.0092, "output_per_1k": 0.0368}]}\n# no card or no matching model -> no cost recorded (never a guess)', "text"),
      where=c("src/gernas/cost.py"), status="partial"),
    Q("Is streaming supported?",
      "Yes; the span closes when the stream ends, with time to first token.",
      "", code("for chunk in client.chat.completions.create(..., stream=True): ...   # one llm.call, ttft_ms recorded")),
    Q("How do we compare models or deployments?",
      "Group LLM metrics by model id and provider.",
      "", code('OTELMetrics\n| where MetricName == "gernas.llm.duration"\n| summarize p95=percentile(MetricValue, 95) by tostring(MetricAttributes["gernas.model_id"])', "text")),
])

H2 = Aspect("h2", "H. AI-specific value", "H2. Agent telemetry", "What we learn about agents.", [
    Q("What is an agent run and what does it tell us?",
      "One execution of an agent, with its own id, step count, retries, loop detection, max-step violation and termination reason.",
      "", see("agent.run  lc_compliance  agent_run_id=run_bd75…  step_count=3  retry_count=0\n           loop_detected=false  termination_reason=completed")),
    Q("How are loops and runaway agents detected?",
      "The same tool with the same input 3 times = loop; more than 50 steps = max-step violation (both configurable).",
      "", code("runtime:\n  max_steps: 50\n  loop_threshold: 3", "yaml", validate=True)),
    Q("How are multi-agent hand-offs tracked?",
      "Each run knows its parent run and the delegation path.",
      "", see("agent.run lc_compliance  parent_run_id=run_dc80…  delegation_path=lc_report_generation>lc_compliance")),
    Q("How are guardrails, content safety and human approvals recorded?",
      "As decisions and outcomes, never content.",
      "", see("guardrail.check       policy_id=PDPL-IN-001  policy_decision=deny\ncontent_safety.check  safety_category=harmful_content  content_blocked=false\nhitl.approval         hitl_approver_role=trade_officer  hitl_outcome=approved")),
    Q("How is answer quality recorded?",
      "With <code>gernas.record_evaluation(metric, score)</code> for a fixed list of quality metrics.",
      "<p>Metrics: " + ", ".join(c(m) for m in EVALUATION_METRICS) + ".</p>",
      code('gernas.record_evaluation("groundedness", 0.9)') + see("evaluation.score  evaluation_metric=groundedness  evaluation_score=0.9"),
      where=c("src/gernas/evaluation.py")),
])

H3 = Aspect("h3", "H. AI-specific value", "H3. KPIs and dashboards", "What can be put on a dashboard.", [
    Q("Which KPIs can be built?",
      "Task success, cost per successful task, agent failure / timeout / policy-block rates, steps per run, loop and retry rates, model latency and errors, empty retrieval, human intervention rate.",
      "", table(["KPI", "From"], [
          ["Task success rate", c("gernas.use_case.requests") + " by business_outcome"],
          ["Cost per successful task", c("gernas.llm.estimated_cost") + " / successful requests"],
          ["Agent failure rate", c("gernas.agent.runs") + " by termination_reason"],
          ["Model latency / rate limits", c("gernas.llm.duration") + ", " + c("gernas.llm.calls") + " by error_category"],
          ["Human intervention rate", c("gernas.hitl.interventions") + " / agent runs"],
      ])),
    Q("Show an example query.",
      "Agent runs by outcome for lc-workability:",
      "", code('OTELTraces\n| where TraceAttributes["gernas.use_case_id"] == "lc-workability-ucid" and SpanName == "agent.run"\n| summarize runs=count() by agent=tostring(TraceAttributes["gernas.agent_id"]),\n            reason=tostring(TraceAttributes["gernas.termination_reason"])', "text")),
    Q("Can business outcomes be tracked, not only technical ones?",
      "Yes: a rule on the use case result sets <code>business_outcome</code>.",
      "", code("use_cases:\n  handle_message:\n    outcome: {field: success, equals: true}", "yaml", validate=True)),
    Q("Do the dashboards already exist?",
      "The data and queries exist; shared dashboards are still to be built.",
      "", code("next: one ADX dashboard per KPI above, filtered by use_case_id", "text"), status="gap"),
])

# ── I. Risks and gaps ────────────────────────────────────────────────────────

RISKS = [
    ["Field classification not yet signed off", "medium", "high", "get CISO / Data Governance sign-off of the redaction matrix", "Data Governance", "partial"],
    ["Opik export skips TLS certificate check by default", "medium", "medium", "enable the CA-bundle overlay (<code>opik.tls.useCaBundle</code>)", "Platform", "gap"],
    ["Gateway receiver TLS / mTLS off by default", "medium", "medium", "enable <code>tls.enabled</code> with the Key Vault certificate", "Platform", "gap"],
    ["Inbound trace context / baggage not authenticated", "low", "low", "accept only from internal callers; optionally validate", "SDK team", "gap"],
    ["Free-text PII without a pattern (names, addresses) in error messages", "low", "medium", "no customer data in exceptions; redaction hook; reviews", "Use case owners", "partial"],
    ["Retention, region and access not decided", "medium", "high", "agree ADX retention / RBAC; apply the KQL policies", "Data platform", "confirm"],
    ["HMAC key management and rotation not defined", "medium", "medium", "Key Vault ownership, rotation policy", "Security", "confirm"],
    ["Pod-side loss when the agent is unreachable (memory queue only)", "low", "low", "agent runs as DaemonSet with high priority; monitor dropped_spans", "Platform", "partial"],
    ["Python only", "medium", "medium", "OpenTelemetry in other languages with the same registry names", "SDK team", "gap"],
    ["No shared dashboards yet", "high", "medium", "build ADX dashboards for the KPIs", "Data platform", "gap"],
    ["Support model and ownership not agreed", "medium", "medium", "agree owners (see F3)", "Leadership", "confirm"],
]

I1 = Aspect("i1", "I. Risks and roadmap", "I1. Known limitations", "The honest list.", [
    Q("What are the known limitations today?",
      "Python only; some transport security settings are off by default; classification not signed off; retention and access not decided; no shared dashboards yet.",
      "", table(["Limitation", "Status"], [[r[0], STATUS[r[5]][0]] for r in RISKS]), status="partial"),
])

I2 = Aspect("i2", "I. Risks and roadmap", "I2. Risks and mitigations", "Risk table with owners.", [
    Q("What are the risks and how are they mitigated?",
      "None blocks adoption; most are configuration or governance decisions with a clear owner.",
      "", table(["Risk", "Likelihood", "Impact", "Mitigation", "Owner"], [r[:5] for r in RISKS], "small")),
])

I3 = Aspect("i3", "I. Risks and roadmap", "I3. Roadmap suggestions", "What to do next.", [
    Q("What should come next?",
      "Close the transport-security gaps, sign off the classification, decide retention and access, build the KPI dashboards, and add an onboarding gate in CI for every use case.",
      "", table(["#", "Step", "Why"], [
          ["1", "Enable Opik CA bundle and gateway TLS", "close D6 gaps"],
          ["2", "Sign off the redaction matrix", "governance evidence"],
          ["3", "Agree ADX retention, region, RBAC", "compliance"],
          ["4", "Build shared KPI dashboards", "make the data useful to leadership"],
          ["5", "Mandatory <code>gernas check</code> in every use-case pipeline", "keep quality as teams grow"],
          ["6", "Entra ID instead of subscription key to APIM", "stronger authentication"],
          ["7", "Libraries for other languages using the same registry", "cover non-Python use cases"],
      ])),
])

# ── more questions per aspect (kept apart so each aspect above stays readable) ──

A1.questions += [
    Q("How does it support Responsible AI and model-risk governance?",
      "It records which model, deployment and prompt template version produced each answer, what the guardrails decided, when humans stepped in, and quality scores.",
      "", see("llm.call  model_id=gpt-41  deployment_id=gpt-41-prod  prompt_template_id=lc-compliance  prompt_version=3\nguardrail.check  policy_decision=allow\nevaluation.score  evaluation_metric=groundedness  evaluation_score=0.92")),
    Q("What is the business case?",
      "Lower incident cost (minutes instead of hours to explain a failed transaction), visible AI cost per use case, and one shared platform instead of one telemetry effort per team.",
      "<p>Exact savings depend on incident and adoption numbers that are not measured yet.</p>",
      table(["Benefit", "lc-workability example"], [
          ["faster incident analysis", "one query for TXN-1001 instead of searching several logs"],
          ["cost transparency", "tokens and cost per LC check"],
          ["less duplicated work", "no telemetry code to write or maintain per team"],
      ]), status="confirm"),
]
A2.questions += [
    Q("How does it relate to the GERNAS Enterprise Telemetry Blueprint?",
      "It implements the Blueprint: the 13 context domains are the registry domains, with the exact Blueprint field names.",
      "", code("registry/domains/01_business.yaml   … 13_outcome.yaml   (Blueprint domains)\n                 20_component_signals.yaml, 30_sdk.yaml   (documented extensions)", "text"),
      where=c("registry/domains/")),
    Q("What is the registry, in one line?",
      "A set of YAML files listing every allowed field: name, type, meaning, example, sensitivity and what the Collector does with it.",
      "", code("\n".join(f"{k}: {g.FIELDS['gernas.session_id'][k]}" for k in ("key", "type", "sensitivity", "cardinality", "action", "brief", "example")), "text"),
      where=c("registry/")),
]
B1.questions += [
    Q("What is a \"soft failure\" and how is it detected?",
      "A call that returns normally but whose result says it failed. A YAML rule on the result detects it.",
      "", code("agents:\n  lc_compliance:\n    agent_type: worker\n    failed_when: {field: agent_run_status, equals: false}", "yaml", validate=True)
      + see('returned {"agent_run_status": false}  ->  span ERROR, termination_reason=error  (nothing raised to the caller)')),
    Q("How are exceptions recorded?",
      "The span is marked as an error with a category, and the (scrubbed) exception type, message and stack are attached. The exception is re-raised unchanged.",
      "", see("tool.call  azure_blob_document_read  status=ERROR  error_category=dependency\n  exception.type=ResourceNotFoundError  exception.message=[scrubbed text]")),
    Q("Can one service host several use cases?",
      "Yes: each entry point under <code>use_cases:</code> can set its own <code>use_case_id</code>.",
      "", code("use_cases:\n  handle_message:\n    use_case_id: lc-workability-ucid\n  generate_fsk_report:\n    use_case_id: fsk-report-ucid", "yaml", validate=True)),
]
B2.questions += [
    Q("Are FastAPI URLs or query strings recorded?",
      "The route <i>template</i> is recorded (<code>/lc/{txn_id}</code>), not the real URL, and never the query string. For a request that matches no route, the raw path is kept and only checked for secrets.",
      "", see("POST /lc/{txn_id}   http.route=/lc/{txn_id}   http.response.status_code=200\n(unmatched)  GET /lc/TXN-1001/extra   http.route=/lc/TXN-1001/extra"),
      where=c("src/gernas/adapters/asgi.py"), status="partial"),
    Q("Are LLM calls outside an agent also traced?",
      "Yes. Any LLM SDK call is traced; inside an agent run it also counts as one of the agent's steps.",
      "", see("llm.call  provider=azure_openai  (no agent: still recorded, no agent_id)")),
    Q("Are HTTP request or response bodies captured?",
      "No. Only method, route, status code and sizes.",
      "", see("tool.call  request_size_bytes=57  response_size_bytes=43   (no body)")),
]
B3.questions += [
    Q("Do teams need to change their business logic?",
      "No. Only decorator lines are added; return values, exceptions and behaviour stay the same.",
      "", code('@gernas.trace("lc_compliance")      # the only line added\ndef run(self, conversation_id, event, res_trade_rule, key, field_id): ...')),
    Q("What must never be put in gernas-telemetry.yaml?",
      "Secrets, and paths that point at personal free text (names, addresses, message bodies).",
      "", code("api_key: ...                                   # refused by the loader\nchannel: {from_arg: message.customer_name}     # allowed technically, but wrong: a name is not a channel", "text")),
    Q("How is a batch job instrumented (one call, many transactions)?",
      "Mark the batch entry with <code>sticky_context: false</code> so values of one item do not carry over to the next.",
      "", code("use_cases:\n  generate_fsk_report:\n    transaction_id: {from_arg: transaction_id}\n    sticky_context: false", "yaml", validate=True)),
]
B4.questions += [
    Q("Are metrics computed in the app or in ADX?",
      "In the app: counters and histograms are updated as spans end and sent every 30 seconds. ADX only stores and queries them.",
      "", code("GERNAS_METRIC_INTERVAL_MS=30000", "shell")),
    Q("Can teams link their own log lines to traces?",
      "Yes, <code>gernas.correlation()</code> returns the trace, span, agent and session ids for log lines.",
      "", code('logger.info("compliance done", extra=gernas.correlation())')
      + see("{'trace_id': '0b16b51d…', 'span_id': '9b0b48f5…', 'agent_id': 'lc_compliance', 'session_id': 'TXN-1001', …}")),
]
C1.questions += [
    Q("Are timestamps and durations recorded?",
      "Yes: start and end time of every span (UTC, nanoseconds), so durations and waiting times are exact.",
      "", see('"start_time": "2026-11-30T08:47:52.291033Z", "end_time": "2026-11-30T08:47:52.291676Z"')),
    Q("Which infrastructure details are recorded?",
      "Service name and version, environment, cluster, namespace, pod and region &mdash; as resource fields on every span.",
      "", code("service.name=lc-workability-sname  service.version=0.0.0  gernas.environment=prod\nk8s.namespace.name=lc-workability  k8s.pod.name=lc-workability-7d9f-abcde", "text")),
    Q("Is the trace id personal data?",
      "No. It is a random number with no business meaning; it only links spans of one request.",
      "", code("trace_id = 0b16b51d639c7dabfe8843366778b830   (random, 128 bit)", "text")),
]
C2.questions += [
    Q("Are document names or blob paths recorded?",
      "No. Documents are recorded by type and status only.",
      "", see("document.process  document_type=bill_of_lading  document_status=parsed  chunk_count=12")),
    Q("Are search queries recorded?",
      "No. Only the index, strategy, number of results, top score and top source id.",
      "", see("retrieval.search  index_id=assab_trade_std_docs_index_ver4  result_count=2  ranking_score=0.87  source_id=UCP600-14d")),
]
C3.questions += [
    Q("What do the sensitivity classes mean?",
      "internal = safe for internal dashboards; confidential = limited audience (tokens, cost); restricted = never stored (raw user id).",
      "", code("gernas.agent_id           internal      keep\ngernas.tokenized_user_id  confidential  keep\ngernas.user_id            restricted    drop", "text")),
]
C4.questions += [
    Q("Does sampling lose important traces?",
      "No: the gateway always keeps traces with errors, high risk, policy denials and human approvals; only normal successful traces are sampled.",
      "", code("always_errors · always_high_risk · always_policy_block · always_hitl · baseline_success (percentage)", "text")),
]
D1.questions += [
    Q("Can redaction damage ids we need?",
      "No. Registry ids are only checked for secrets, and the patterns skip trace, span and run ids.",
      "", see("agent_run_id=run_bd7509dc77484ca0a5a3ca9f9f157d67   ->  unchanged\ntrace_id=0b16b51d639c7dabfe8843366778b830          ->  unchanged")),
    Q("Is redaction tested?",
      "Yes: unit tests cover the denylist, free-text scrubbing, ids kept intact, the hook, the 1024 cap, \"prompts never captured\" and \"telemetry never breaks the function\". This document also runs the real scrubber when it is built.",
      "", code("\n".join(re.findall(r"^def (test_\w+)", (ROOT / "tests" / "unit" / "test_security.py").read_text(encoding="utf-8"), re.M)), "text"),
      where=c("tests/unit/test_security.py")),
]
D2.questions += [
    Q("What if the Collector configuration drifts from the registry?",
      "CI catches it: the allow and deny lists are generated, and a check fails if the files differ from the registry.",
      "", code("python registry/generate.py --check\npython collector/scripts/check-helm-chart.py", "shell")),
    Q("What does the node agent store on disk?",
      "Only data that already passed the denylist, allow-list and masks; it cleans before it queues.",
      "", code("pipelines.traces: [memory_limiter, attributes/pdpl, redaction/deny_by_default, batch] -> disk queue -> APIM", "text"),
      where=c("collector/helm/gernas-otel-agent/files/agent-config.yaml")),
]
D3.questions += [
    Q("Is recording a user id needed at all?",
      "No, it is optional. Without <code>user_id</code> in YAML or without the key, no identity is recorded.",
      "", code("use_cases:\n  handle_message:\n    session_id: $args.message.transactionId     # user_id simply left out", "yaml", validate=True)),
    Q("Can the same user be linked across use cases?",
      "Only if they share the same token key. One key per use case prevents linking; one shared key allows bank-wide user analytics. This is a policy choice.",
      "", code('same key:      lc-workability u123 -> 93bc…   collections u123 -> 93bc…   (linkable)\ndifferent key: lc-workability u123 -> 93bc…   collections u123 -> 5e01…   (not linkable)', "text"),
      status="confirm"),
]
D4.questions += [
    Q("What if a secret appears in an exception message?",
      "It is replaced before export, like any other value.",
      "", see("exception.message: connect failed password=hunter2  ->  connect failed password=[REDACTED]")),
]
D5.questions += [
    Q("Does the SDK make network calls other than sending telemetry?",
      "No. It only sends to the configured exporter (and directly to Opik if <code>OPIK_ENABLED=true</code>).",
      "", code("GERNAS_EXPORTER=otlp   ->  only GERNAS_OTLP_ENDPOINT\nOPIK_ENABLED=true      ->  also OPIK_SITE_URL", "text")),
    Q("Could telemetry be misused to exfiltrate data?",
      "It is a poor channel: values are capped at 1024 characters, unknown fields are deleted by the Collector allow-list, and known patterns are masked.",
      "", code('span.set_attribute("my.custom.field", "<customer data>")   # not on the allow-list -> deleted at the Collector', "text")),
    Q("Is it safe in multi-threaded and async servers?",
      "Yes. Request context uses Python context variables, so parallel requests never mix their values.",
      "", see("request A: session_id=TXN-1   request B: session_id=TXN-2   (same process, same time, no mixing)")),
]
D6.questions += [
    Q("Who is allowed to send data to the Collector?",
      "Only pods in namespaces labelled as telemetry producers (Kubernetes NetworkPolicy), and only through APIM with a valid key across clusters.",
      "", code("networkPolicy:\n  enabled: true      # producer namespaces labelled gernas.fab/telemetry-producer=true", "yaml"),
      where=c("collector/helm/gernas-otel-agent/values.yaml")),
]
E2.questions += [
    Q("Can we prove which model version answered a given transaction?",
      "Yes, if the use case records the deployment and prompt version; the LLM SDK patch records model and deployment automatically.",
      "", code('OTELTraces\n| where TraceAttributes["gernas.session_id"] == "TXN-1001" and SpanName == "llm.call"\n| project TraceAttributes["gernas.model_id"], TraceAttributes["gernas.deployment_id"]', "text")),
]
E3.questions += [
    Q("Does it follow the OpenTelemetry GenAI conventions?",
      "It uses GERNAS names (the Blueprint) in the SDK and maps the main ones to the OpenTelemetry GenAI names for Opik in the Collector.",
      "", code("gernas.model_id     -> gen_ai.request.model\ngernas.provider     -> gen_ai.provider.name\ngernas.token_input  -> gen_ai.usage.input_tokens\ngernas.session_id   -> thread_id", "text"),
      where=c("collector/otel-collector-config.yaml") + " (transform/opik_shape)"),
]
F1.questions += [
    Q("What happens during a deployment or pod restart?",
      "On a normal stop the SDK flushes its queue at exit; only a hard kill can lose the last few seconds.",
      "", code("auto:\n  flush_on_exit: true", "yaml", validate=True)),
    Q("Can the Collector be upgraded without losing data?",
      "Yes, mostly: both tiers keep a disk queue, and the gateway has a disruption budget; traces waiting for the sampling decision (≤ 10 s) can be lost.",
      "", code("gateway: StatefulSet + PodDisruptionBudget + 8 GiB disk queue\nagent:   DaemonSet + hostPath disk queue", "text")),
]
F2.questions += [
    Q("Does the SDK add CPU load to the Collector or app at peak?",
      "Export is batched (512 spans) in a background thread; the Collector memory limiter protects itself at 80 % of its memory limit.",
      "", code("SDK: BatchSpanProcessor (queue 2048, batch 512)\nCollector: memory_limiter limit_percentage=80, spike_limit_percentage=20", "text")),
]
F3.questions += [
    Q("How do we upgrade the SDK in all projects?",
      "Bump the pinned <code>gernas-telemetry</code> version in each project's requirements; YAML stays compatible within <code>schema_version: 1</code>.",
      "", code("gernas-telemetry==0.5.0  ->  gernas-telemetry==0.6.0", "text")),
    Q("Which alerts should operations set?",
      "Dropped spans growing, Collector export failures, queue filling up, and the use-case KPIs (error rate, latency).",
      "", code("gernas.sdk.dropped_spans > 0 for 10 min\notelcol_exporter_send_failed_spans > 0\notelcol_exporter_queue_size > 80% of capacity", "text"),
      status="confirm"),
]
G1.questions += [
    Q("What skills does a developer need?",
      "Python and YAML. No OpenTelemetry knowledge.",
      "", code("1. gernas init\n2. fill application:\n3. add @gernas.trace\n4. gernas check .", "shell")),
    Q("What should a code reviewer look for?",
      "Every entry point and agent decorated, sensible names, no personal free text in paths, <code>failed_when</code> on agents that can fail softly, and a passing check.",
      "", table(["Check", "Example"], [
          ["entry point has <code>transaction_id</code>", c("transaction_id: {from_arg: message.transactionId}")],
          ["agents have <code>agent_type</code>", c("agent_type: worker")],
          ["no secret-like keys, no names as ids", c("channel: {from_arg: channel}")],
          ["check passes", c("RESULT: PASS")],
      ])),
]
G2.questions += [
    Q("Is any telemetry code left in the projects?",
      "Only where the YAML cannot know something: retry counting in custom retry loops, one caught-error marker, and an MCP server adapter.",
      "", code("gernas.record_retry()                    # lc-workability and others, inside retry loops\ngernas.set_termination_reason(\"error\")    # FSK, when the error is caught\nGernasFastMCPMiddleware(...)             # tradeOrchestrator MCP server", "text")),
]
H1.questions += [
    Q("Are embeddings tracked?",
      "Yes: provider, model, batch size, tokens and cost.",
      "", see("embedding.create  provider=azure_openai  model_id=text-embedding-ada-002  batch_size=1")),
    Q("Can we see which prompt template version was used?",
      "Yes, if the entry sets <code>prompt_template_id</code> / <code>prompt_version</code>. The prompt text itself is stored only with <code>privacy.capture_content</code>, PII-scrubbed (<code>gen_ai.input.messages</code>).",
      "", code("llms:\n  lc_summary_model:\n    provider: azure_openai\n    prompt_template_id: lc-summary\n    prompt_version: \"3\"", "yaml", validate=True)),
]
H2.questions += [
    Q("Can we see where time goes inside an agent?",
      "Yes: each LLM call, tool call, search and named step is a child span with its own duration.",
      "", see("agent.run lc_compliance           4.2 s\n├─ llm.call azure_openai           3.1 s\n└─ retrieval.search lc_dense_…    0.6 s")),
    Q("How do we see approvals that were never answered?",
      "A HITL span with a timeout closes as <code>timed_out</code>.",
      "", code("hitl:\n  discrepancy_waiver:\n    hitl_approver_role: trade_officer\n    timeout_s: 86400", "yaml", validate=True) + see("hitl.approval  hitl_outcome=timed_out  (after 24 h)")),
]
H3.questions += [
    Q("Can KPIs be compared across use cases?",
      "Yes: every use case uses the same fields, so one query groups by <code>use_case_id</code>.",
      "", code('OTELMetrics\n| where MetricName == "gernas.use_case.requests"\n| summarize total=sum(MetricValue) by uc=tostring(MetricAttributes["gernas.use_case_id"]),\n                                       status=tostring(MetricAttributes["gernas.execution_status"])', "text")),
    Q("Can we alert on KPIs?",
      "Yes, with ADX / Azure Monitor alert rules on the same queries; the rules themselves still need to be set up.",
      "", code("alert when lc-workability error rate > 5% over 15 min", "text"), status="confirm"),
]

ASPECTS = [A1, A2, A3, B1, B2, B3, B4, C1, C2, C3, C4, D1, D2, D3, D4, D5, D6, E1, E2, E3, F1, F2, F3, G1, G2, G3, H1, H2, H3, I1, I2, I3]

# ── leadership top 10 and glossary ───────────────────────────────────────────

TOP10 = [
    ("What is it and why do we need it?", "One standard, privacy-safe record of every AI request, so cost, quality, reliability and risk can be measured the same way for every use case.", "a1-1"),
    ("What does a team have to do?", "Write one YAML file and add one decorator per important function. lc-workability: 25 functions, about half a day.", "g1-1"),
    ("Do we collect customer data or prompts?", "Not by default: only ids, counts, sizes and decisions. With privacy.capture_content on, prompts and payloads are recorded PII-scrubbed, and masked again in the Collector.", "c2-1"),
    ("How is PII / PCI protected?", "Five layers: by design, HMAC user token, scrubbing of every value, scrubbing of errors / logs, and the Collector's denylist, allow-list and masks.", "d2-1"),
    ("Can it break or slow our applications?", "No. Telemetry failures never reach the app; overhead is under 1 ms per span (measured).", "d5-2"),
    ("Is it standard and vendor neutral?", "Yes &mdash; OpenTelemetry. Backends can change without touching apps.", "a2-3"),
    ("What can we measure?", "Task success, cost per task, agent failures, model latency, rate limits, human interventions, policy blocks.", "h3-1"),
    ("Where are we today?", "All 10 use-case projects in this repository are instrumented; the Collector charts exist; dashboards are next.", "g2-1"),
    ("What does it cost?", "Negligible CPU; storage depends on traffic (≈ 60 KB raw per lc-workability transaction) and retention, both still to be agreed.", "f2-3"),
    ("What are the open risks?", "Transport security settings, classification sign-off, retention / access decisions, dashboards, support model.", "i2-1"),
]

GLOSSARY = [
    ("OpenTelemetry", "the open industry standard for traces, metrics and logs"),
    ("Trace / span", "the record of one request / one step inside it"),
    ("Attribute", "one named value on a span, e.g. gernas.agent_id"),
    ("Collector", "the service that receives, cleans and forwards telemetry (node agent + gateway)"),
    ("OTLP", "the OpenTelemetry network protocol"),
    ("ADX", "Azure Data Explorer, the store for dashboards and KPIs"),
    ("Opik", "a trace viewer for LLM applications (bank self-hosted)"),
    ("APIM", "Azure API Management, the secured door between clusters"),
    ("HMAC", "a keyed one-way function used to turn a user id into a token"),
    ("Baggage", "request values passed along to the next internal service"),
    ("traceparent", "the header that carries the trace id to the next service"),
    ("Tail sampling", "deciding to keep or drop a whole trace after it finished (errors are always kept)"),
    ("Denylist / allow-list", "fields that are always deleted / the only fields that are kept"),
    ("PDPL", "UAE Personal Data Protection Law"),
    ("HITL", "human in the loop: a person approves an AI step"),
]


# ── render ───────────────────────────────────────────────────────────────────

CSS = g.CSS + """
.qa{border:1px solid var(--line);border-radius:10px;padding:14px 18px;margin:14px 0;background:#fff}
.qa h4{margin:0 0 8px;font-size:16px}.qn{font:12px Consolas,monospace;color:var(--muted);margin-right:6px}
.short{background:#ddf4ff;border-radius:6px;padding:8px 12px;margin:6px 0}.detail p,.detail ul{margin:6px 0}
.where{font-size:13px;color:var(--muted);margin:8px 0 0}
.st{font-size:11px;font-weight:700;border-radius:10px;padding:1px 8px;margin-left:6px;vertical-align:middle}
.st-done{background:#dafbe1;color:#116329}.st-partial{background:#fff8c5;color:#7d4e00}.st-gap{background:#ffebe9;color:#a40e26}.st-confirm{background:#f3e8ff;color:#6e40c9}
.top10 td:first-child{width:34%}
"""


def render() -> str:
    nav, body, group = [], [], None
    nav.append('<a href="#top10">Leadership: top 10 questions</a><a href="#legend">How to read this document</a>')
    total = sum(len(a.questions) for a in ASPECTS)
    status_counts = Counter(q.status for a in ASPECTS for q in a.questions)
    body.append(
        '<section id="top10" data-part="Q"><h2>Leadership: the 10 questions you will be asked</h2>'
        + table(["Question", "Short answer", "Details"], [[f"<b>{q}</b>", a, f'<a href="#{ref}">{ref.upper()}</a>'] for q, a, ref in TOP10], "top10")
        + "</section>"
    )
    body.append(
        '<section id="legend" data-part="Q"><h2>How to read this document</h2>'
        f"<p>{total} questions in {len(ASPECTS)} aspects. Each answer has a <b>short answer</b> (for leadership), <b>detail</b> (for EA), "
        "an <b>example</b> from lc-workability or the real code, and <b>where to verify</b> it in the repository.</p>"
        + table(["Status", "Meaning", "Questions"], [
            [f'<span class="st {STATUS[k][1]}">{STATUS[k][0]}</span>', m, str(status_counts.get(k, 0))]
            for k, m in (("done", "implemented and in the repository"), ("partial", "implemented with known limits"), ("gap", "not done yet"), ("confirm", "depends on a decision or another team"))
        ])
        + note("Facts that can change (patterns, lists, pipelines, versions, overhead, test count) are read from the repository when this file is built.", "info")
        + "</section>"
    )
    for a in ASPECTS:
        if a.group != group:
            nav.append(f'<div class="part">{e(a.group)}</div>')
            body.append(f'<div class="partbanner">{e(a.group)}</div>')
            group = a.group
        nav.append(f'<a href="#{a.sid}">{a.title}</a>')
        qs = "".join(render_q(a, i, q) for i, q in enumerate(a.questions, 1))
        body.append(f'<section id="{a.sid}" data-part="Q"><h2>{a.title}</h2><p>{a.intro}</p>{qs}<div class="nextnav"><a href="#top">&uarr; back to top</a></div></section>')
    nav.append('<div class="part">End</div><a href="#risks">Risks and gaps summary</a><a href="#glossary">Glossary</a>')
    body.append(
        '<section id="risks" data-part="Q"><h2>Risks and gaps summary</h2>'
        + table(["Risk", "Likelihood", "Impact", "Mitigation", "Owner", "Status"], [r[:5] + [f'<span class="st {STATUS[r[5]][1]}">{STATUS[r[5]][0]}</span>'] for r in RISKS], "small")
        + "</section>"
    )
    body.append('<section id="glossary" data-part="Q"><h2>Glossary</h2>' + table(["Word", "Meaning"], [[f"<b>{w}</b>", m] for w, m in GLOSSARY]) + "</section>")
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>gernas-sdk — questions and answers</title><style>{CSS}</style></head><body>"
        "<!-- GENERATED by scripts/build_qa.py — edit the script, not this file. -->"
        f'<nav><h1>gernas-sdk Q&amp;A</h1><div class="ver">SDK {e(__version__)} · registry {e(REGISTRY_VERSION)}</div>'
        f'<input id="q" type="search" placeholder="Search…" aria-label="Search">{"".join(nav)}</nav>'
        '<main><div class="hero" id="top"><h1>gernas-sdk: questions and answers for EA and leadership</h1>'
        f"<p>{total} questions on value, coverage, data, privacy, security, compliance, operations, adoption, AI value and risks &mdash; "
        "each with a short answer, the detail, an example and where to verify it.</p>"
        '<p>Companion to the developer guide: <code>docs/gernas-sdk-guide.html</code>. Every example uses lc-workability.</p></div>'
        f"{''.join(body)}</main><script>{g.JS}</script></body></html>\n"
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="build docs/gernas-sdk-qa.html")
    ap.add_argument("--check", action="store_true", help="exit 1 if the HTML is stale")
    args = ap.parse_args()
    text = render()
    current = OUTPUT.read_text(encoding="utf-8") if OUTPUT.exists() else ""
    if args.check:
        if current != text:
            print(f"stale: {OUTPUT.relative_to(ROOT)} (run python scripts/build_qa.py)", file=sys.stderr)
            return 1
        return 0
    OUTPUT.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {OUTPUT.relative_to(ROOT)} ({len(text) // 1024} KB, {sum(len(a.questions) for a in ASPECTS)} questions)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
