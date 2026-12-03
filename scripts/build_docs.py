"""Build docs/gernas-sdk-guide.html — the one document for understanding and instrumenting gernas-sdk.

    python scripts/build_docs.py           # write the HTML
    python scripts/build_docs.py --check   # exit 1 if the HTML is stale

The prose is written here by hand. Every reference table (YAML keys per section, spans,
attributes, metrics, environment variables, CLI commands) is produced from the SDK's own
code and registry, so the document cannot disagree with what the SDK does. The output is
one self-contained file: no internet, no CDN, no external assets.
"""

from __future__ import annotations

import argparse
import html
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from gernas import settings  # noqa: E402
from gernas._version import __version__  # noqa: E402
from gernas.evaluation import EVALUATION_METRICS  # noqa: E402
from gernas.attributes import (  # noqa: E402
    OPTIONAL_ATTRIBUTES,
    REGISTRY,
    REGISTRY_VERSION,
    REQUIRED_ATTRIBUTES,
    SPAN_KINDS,
)

OUTPUT = ROOT / "docs" / "gernas-sdk-guide.html"

# ── small HTML helpers ───────────────────────────────────────────────────────


def e(text: object) -> str:
    return html.escape(str(text), quote=True)


def code(text: str, lang: str = "python", *, validate: bool = False) -> str:
    """A code block. ``validate=True`` YAML blocks are checked by the test suite."""
    body = e(text.strip("\n"))
    flag = ' data-validate="yes"' if validate else ""
    return f'<pre class="code {lang}"{flag}><button class="copy" type="button">copy</button><code>{body}</code></pre>'


def table(headers: list[str], rows: list[list[str]], cls: str = "") -> str:
    """Rows are trusted HTML (callers escape user text with ``e``)."""
    head = "".join(f"<th>{h}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
    return f'<div class="tw"><table class="{cls}"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def c(text: object) -> str:
    return f"<code>{e(text)}</code>"


def note(text: str, kind: str = "tip") -> str:
    label = {"tip": "Tip", "warn": "Important", "info": "Good to know"}[kind]
    return f'<div class="note {kind}"><b>{label}.</b> {text}</div>'


def details(summary: str, body: str) -> str:
    return f"<details><summary>{summary}</summary>{body}</details>"


def flow(*boxes: str, cls: str = "") -> str:
    parts = []
    for i, box in enumerate(boxes):
        if i:
            parts.append('<div class="arrow">&rarr;</div>')
        parts.append(f'<div class="box">{box}</div>')
    return f'<div class="flow {cls}">{"".join(parts)}</div>'


# ── registry data ────────────────────────────────────────────────────────────


def _registry_fields() -> dict[str, dict]:
    fields: dict[str, dict] = {}
    for path in sorted((ROOT / "registry" / "domains").glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for f in data.get("fields") or []:
            fields[f["key"]] = {**f, "domain": data.get("domain", path.stem)}
    return fields


def _metrics() -> list[dict]:
    data = yaml.safe_load((ROOT / "registry" / "metrics.yaml").read_text(encoding="utf-8")) or {}
    return list(data.get("metrics") or [])


FIELDS = _registry_fields()


def _short(key: str) -> str:
    return key.split(".", 1)[1] if key.startswith(settings._KEY_PREFIX) else key


def _brief(key: str) -> str:
    return e(FIELDS.get(key, {}).get("brief", ""))


# ── environment variables (every one read by config.py must be described here) ──

ENV_HELP: dict[str, tuple[str, str]] = {
    "GERNAS_SERVICE_NAME": ("yes*", "Service name (resource `service.name`)."),
    "GERNAS_USE_CASE_ID": ("yes*", "Use case id stamped on every span."),
    "GERNAS_APPLICATION_ID": ("yes*", "Application id stamped on every span."),
    "GERNAS_BUSINESS_DOMAIN": ("yes*", "Business domain stamped on every span."),
    "GERNAS_ENVIRONMENT": ("yes*", "dev / uat / prod / local …"),
    "GERNAS_SERVICE_VERSION": ("", "Service version (default 0.0.0)."),
    "GERNAS_AGENT_VERSION": ("", "Agent version (default: the service version)."),
    "GERNAS_CLUSTER": ("", "AKS cluster name."),
    "GERNAS_NAMESPACE": ("", "Kubernetes namespace."),
    "GERNAS_POD": ("", "Pod name (default: HOSTNAME inside Kubernetes)."),
    "GERNAS_REGION": ("", "Cloud region."),
    "GERNAS_EXPORTER": ("", "`otlp` (Collector, default) · `jsonl` (file) · `console` · `off`."),
    "GERNAS_OTLP_ENDPOINT": ("with otlp", "Collector / APIM endpoint, e.g. `http://otel-agent:4317`."),
    "GERNAS_OTLP_TRANSPORT": ("", "`grpc` (default) or `http`."),
    "GERNAS_OTLP_API_KEY": ("", "Secret. Sent as `authorization: Bearer <key>`."),
    "GERNAS_OTLP_HEADERS": ("", "Secret. Extra OTLP headers `name=value,name2=value2`, e.g. `Ocp-Apim-Subscription-Key=<key>`."),
    "GERNAS_OTLP_TIMEOUT_S": ("", "Export timeout in seconds (default 10)."),
    "GERNAS_SAMPLING_RATE": ("", "0.0 – 1.0 head sampling (default 1.0 = keep all)."),
    "GERNAS_METRIC_INTERVAL_MS": ("", "Metric export interval (default 30000)."),
    "GERNAS_LOG_NAMESPACES": ("", "Python logger names forwarded as OTel logs (default `gernas`)."),
    "GERNAS_LOOP_THRESHOLD": ("", "Same tool + same input this many times = loop (default 3)."),
    "GERNAS_MAX_STEPS": ("", "Steps per run before `max_step_violation` (default 50)."),
    "GERNAS_RATE_CARD_PATH": ("", "JSON rate card for `estimated_cost`."),
    "GERNAS_USER_TOKEN_KEY": ("", "Secret. HMAC key used to tokenize user ids. Without it no user identity is recorded."),
    "GERNAS_SUPPRESSED_SCOPES": ("", "Instrumentation scopes whose duplicate spans are not exported."),
    "GERNAS_EXTERNAL_HOSTS": ("", "Hosts that never receive Gernas baggage."),
    "GERNAS_JSONL_PATH": ("", "File for the jsonl exporter (default `logs/telemetry.jsonl`)."),
}
EXTRA_ENV: dict[str, tuple[str, str]] = {
    "GERNAS_CONFIG_PATH": ("", "Path to `gernas.yaml` (default: working directory, then next to the main script)."),
    "GERNAS_ENABLED": ("", "`false` keeps the SDK completely off."),
    "GERNAS_STRICT": ("", "`true` turns configuration warnings into errors (CI / tests only)."),
    "OPIK_ENABLED": ("", "`true` also sends spans straight to Opik (with `jsonl` / `console`)."),
    "OPIK_API_KEY": ("with Opik", "Secret. Opik API key."),
    "OPIK_SITE_URL": ("with Opik", "Opik base URL."),
    "OPIK_WORKSPACE_NAME": ("with Opik", "Opik workspace."),
    "OPIK_PROJECT_NAME": ("", "Opik project."),
}


def _env_vars_in_config() -> set[str]:
    source = (ROOT / "src" / "gernas" / "config.py").read_text(encoding="utf-8")
    return set(re.findall(r'"(GERNAS_[A-Z_]+)"', source))


# ── generated reference tables ───────────────────────────────────────────────


ENV_EXAMPLE: dict[str, str] = {
    "GERNAS_SERVICE_NAME": "lc-workability-sname",
    "GERNAS_USE_CASE_ID": "lc-workability-ucid",
    "GERNAS_APPLICATION_ID": "trade-document-processing",
    "GERNAS_BUSINESS_DOMAIN": "trade_finance",
    "GERNAS_ENVIRONMENT": "prod",
    "GERNAS_SERVICE_VERSION": "1.4.2",
    "GERNAS_AGENT_VERSION": "1.4.2",
    "GERNAS_CLUSTER": "aks-trade-uaen-01",
    "GERNAS_NAMESPACE": "lc-workability",
    "GERNAS_POD": "lc-workability-7d9f-abcde",
    "GERNAS_REGION": "uaenorth",
    "GERNAS_EXPORTER": "otlp",
    "GERNAS_OTLP_ENDPOINT": "http://gernas-otel-agent.<ns>.svc.cluster.local:4318",
    "GERNAS_OTLP_TRANSPORT": "http",
    "GERNAS_OTLP_API_KEY": "(from a Kubernetes secret)",
    "GERNAS_OTLP_HEADERS": "Ocp-Apim-Subscription-Key=<key>",
    "GERNAS_OTLP_TIMEOUT_S": "10",
    "GERNAS_SAMPLING_RATE": "1.0",
    "GERNAS_METRIC_INTERVAL_MS": "30000",
    "GERNAS_LOG_NAMESPACES": "gernas,inference",
    "GERNAS_LOOP_THRESHOLD": "3",
    "GERNAS_MAX_STEPS": "50",
    "GERNAS_RATE_CARD_PATH": "/app/rate_card.json",
    "GERNAS_USER_TOKEN_KEY": "(from Key Vault)",
    "GERNAS_SUPPRESSED_SCOPES": "opentelemetry.instrumentation.httpx",
    "GERNAS_EXTERNAL_HOSTS": "api.partner.com",
    "GERNAS_JSONL_PATH": "logs/telemetry.jsonl",
    "GERNAS_CONFIG_PATH": "/app/gernas.yaml",
    "GERNAS_ENABLED": "false",
    "GERNAS_STRICT": "true",
    "OPIK_ENABLED": "true",
    "OPIK_API_KEY": "(from a secret)",
    "OPIK_SITE_URL": "https://opik.example.internal",
    "OPIK_WORKSPACE_NAME": "trade",
    "OPIK_PROJECT_NAME": "lc-workability",
}


def env_table() -> str:
    missing = _env_vars_in_config() - set(ENV_HELP)
    if missing:
        raise SystemExit(f"build_docs: describe these variables in ENV_HELP: {sorted(missing)}")
    rows = []
    for name, (req, help_text) in {**ENV_HELP, **EXTRA_ENV}.items():
        example = ENV_EXAMPLE.get(name, "")
        rows.append([c(name), e(req), _md_code(help_text), c(example) if example and not example.startswith("(") else e(example)])
    return table(["Variable", "Required", "What it does", "Example"], rows)


def _md_code(text: str) -> str:
    return re.sub(r"`([^`]+)`", lambda m: c(m.group(1)), e(text).replace("&#x27;", "'"))


_KIND_HELP = {
    "use_case": "The root of one business request (one per message / HTTP request).",
    "agent": "One agent run.",
    "llm": "A model call you wrap yourself (OpenAI / Azure OpenAI SDK calls are traced with no decorator).",
    "embedding": "An embedding call you wrap yourself.",
    "tool": "A tool, API, database or MCP call.",
    "retrieval": "A search / RAG / vector query.",
    "memory": "An agent memory read or write.",
    "step": "One step of a run (workflow executor, graph node, plan step).",
    "planning": "Plan generation.",
    "delegation": "A hand-off from the current agent to another agent.",
    "guardrail": "A policy / guardrail check.",
    "content_safety": "A content-safety check.",
    "document": "Processing of one received document.",
    "hitl": "A human approval.",
    "context": "No span: only binds request context (session, channel, user) for the call.",
}
_BEHAVIOUR_HELP = {
    "llm": "name of an entry under `llms` (reference only)",
    "blocks_run": "a `deny` ends the run with `termination_reason=policy_block` (default true)",
    "timeout_s": "seconds before a pending approval closes as `timed_out`",
    "result_list": "path to the list of hits inside the result (default: the result itself)",
    "score_field": "field of each hit holding its relevance score",
    "id_field": "field of each hit holding its document / source id",
    "version_field": "field of each hit holding its document version",
    "status_field": "field of the result holding `parsed` / `rejected` / `failed`",
    "sticky_context": "`false` for a batch use case (one call handling many transactions): values learned inside do not carry over between items (default true)",
}
_RULE_HELP = {
    "failed_when": "the result is a soft failure (span error, run `termination_reason=error`)",
    "outcome": "use case: `success` when it matches, else `failure`; document: `parsed`, else `rejected`",
    "deny_when": "decision is `deny` when it matches, else `allow`",
    "blocked_when": "content is blocked when it matches",
    "stale_when": "memory read is stale when it matches",
}


def yaml_keys_tables() -> str:
    out = []
    for section, kind in settings.SECTIONS.items():
        op = settings.KIND_OPERATION.get(kind)
        title = f"{c(section + ':')} &rarr; " + (c(op) if op else "no span")
        rows = []
        required = set(settings._REQUIRED_BY_KIND.get(kind, ()))
        span_required = {_short(a) for a in REQUIRED_ATTRIBUTES.get(op, ())} if op else set()
        for key in sorted(settings.kind_attributes(kind)):
            spec = REGISTRY.get(settings._KEY_PREFIX + key)
            enum = ", ".join(c(v) for v in spec.enum) if spec is not None and spec.enum else ""
            need = "<b>yes</b>" if key in required else ("auto" if key in span_required else "")
            fixed = "fixed only" if key in settings._STATIC_ONLY else ""
            rows.append([c(key), need, enum, fixed, _brief(settings._KEY_PREFIX + key)])
        extra = sorted(settings._BEHAVIOUR_BY_KIND.get(kind, set()) | ({"status_field"} if kind == "document" else set()))
        rules = [] if kind == "context" else ["failed_when", *sorted(settings._RULES_BY_KIND.get(kind, set()))]
        for key in extra:
            rows.append([c(key), "", "", "behaviour", _md_code(_BEHAVIOUR_HELP.get(key, ""))])
        for key in rules:
            rows.append([c(key), "", "", "rule", _md_code(_RULE_HELP.get(key, ""))])
        if kind == "context":
            rows = [[c(k), "", "", "context", ""] for k in (*settings.CONTEXT_KEYS, "context_from")]
        body = table(["Key", "Required", "Allowed values", "Note", "Meaning"], rows, "small")
        out.append(details(f"{title} &mdash; {e(_KIND_HELP.get(kind, ''))}", body))
    return "".join(out)


def spans_table() -> str:
    rows = []
    for op, required in REQUIRED_ATTRIBUTES.items():
        opt = OPTIONAL_ATTRIBUTES.get(op, ())
        rows.append(
            [
                c(op),
                e(SPAN_KINDS.get(op, "")),
                ", ".join(c(_short(a)) for a in required),
                ", ".join(c(_short(a)) for a in opt) or "&mdash;",
            ]
        )
    return table(["Span (operation)", "OTel kind", "Always present", "When available"], rows, "small")


def attributes_table() -> str:
    rows = []
    for key, spec in sorted(REGISTRY.items()):
        info = FIELDS.get(key, {})
        rows.append(
            [
                c(key),
                e(info.get("domain", spec.domain)),
                e(spec.type),
                e(spec.sensitivity),
                e(spec.action),
                e(info.get("brief", "")),
                c(info["example"]) if info.get("example") not in (None, "") else "",
            ]
        )
    return table(["Attribute", "Domain", "Type", "Sensitivity", "Redaction", "Meaning", "Example"], rows, "small")


def metrics_table() -> str:
    rows = [
        [c(m["key"]), e(m["type"]), e(m["unit"]), ", ".join(c(_short(REGISTRY_KEY.get(d, d))) for d in m.get("dims") or []) or "&mdash;", e(m.get("brief", ""))]
        for m in _metrics()
    ]
    return table(["Metric", "Type", "Unit", "Dimensions", "Feeds"], rows, "small")


REGISTRY_KEY = {f["name"]: f["key"] for f in FIELDS.values()}


def config_commands_table() -> str:
    from gernas.cli import config as config_cli

    parser = config_cli._parser()
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))  # noqa: SLF001
    rows = [[c(f"gernas config {name}"), e(action.help or "")] for name, action in ((n, h) for n, h in zip(sub.choices, sub._choices_actions))]  # noqa: SLF001
    return table(["Command", "What it does"], rows)


# ── the sections ─────────────────────────────────────────────────────────────
#
# Writing rules for every section (keep them when you edit):
#   * simple English, short sentences; explain every hard word the first time;
#   * every idea: "In one line" -> "Why you care" -> example -> "What you see";
#   * ONE running example everywhere: lc-workability (Service Bus consumer, 9 agents,
#     Azure OpenAI, Azure AI Search, Cosmos, Blob, Appian). Kinds lc-workability does not
#     use are shown with lc-style names and marked "if lc-workability had this".
#   * every section in Parts A-C has at least one example block (a test checks it).


def glance(*items: str) -> str:
    lis = "".join(f"<li>{i}</li>" for i in items)
    return f'<div class="glance"><b>At a glance</b><ul>{lis}</ul></div>'


def see(text: str, label: str = "What you see") -> str:
    return f'<div class="see"><div class="lbl">{label}</div>{code(text, "out")}</div>'


def idea(title: str, one: str, why: str, *blocks: str, hid: str = "") -> str:
    ida = f' id="{hid}"' if hid else ""
    return (
        f'<div class="idea"{ida}><h4>{title}</h4>'
        f'<p><span class="tag one">In one line</span> {one}</p>'
        f'<p><span class="tag why">Why you care</span> {why}</p>{"".join(blocks)}</div>'
    )


def maybe() -> str:
    return '<span class="maybe">if lc-workability had this</span> '


def grid(*cells: str) -> str:
    return '<div class="grid">' + "".join(f'<div class="cell">{x}</div>' for x in cells) + "</div>"


LC_TREE = """
use_case.request   handle_message          session_id=TXN-1001  request_type=doc_check  channel=APPIAN
└─ agent.run       lc_report_generation    agent_type=orchestrator  termination_reason=completed
   ├─ agent.run    lc_compliance           agent_type=worker  termination_reason=error
   │  ├─ llm.call  azure_openai            model_id=gpt-41  token_input=1830  token_output=212
   │  └─ retrieval.search  lc_dense_retrieval   result_count=2  ranking_score=0.87  source_id=UCP600-14d
   └─ tool.call    lc_data_extraction_api  (ran in a worker thread: same trace, same agent)
└─ tool.call       appian_callback_post    HTTP 503 -> execution_status=error  error_category=dependency
"""

LC_CODE = '''
import gernas

# bus.py - the request entry point (Service Bus consumer)
@gernas.trace
def handle_message(message, tokenizer, application_properties=None):
    return _handle_message(message, tokenizer)

# main.py - learns the channel and the user of the request
@gernas.trace
def process(txn_id, generate_fsk, requested_process="doc_check", channel=None, user_id=None):
    ...

# inference/inference.py - the orchestrator agent
@gernas.trace("lc_report_generation")
def report_generation_agent(conversation_id, selected_doc, event, tokenizer):
    ...

# inference/compliance_agent/compliance_agent.py - a worker agent
class ComplianceAgent:
    @gernas.trace("lc_compliance")
    def run(self, conversation_id, event, res_trade_rule, key, field_id):
        ...

# inference/azure_ai_search_retrival.py - a search
@gernas.trace("lc_dense_retrieval")
def denseRetrieval(payload, top_k=5):
    ...

# utils/appian_callback_client.py - an API call
@gernas.trace("appian_callback_post")
def post_appian_callback(client, url, payload, headers):
    ...
'''

LC_YAML = """
schema_version: 1

application:                     # who you are - stamped on every span
  service_name: ${GERNAS_SERVICE_NAME:-lc-workability-sname}
  application_id: ${GERNAS_APPLICATION_ID:-trade-document-processing}
  use_case_id: ${GERNAS_USE_CASE_ID:-lc-workability-ucid}
  business_domain: ${GERNAS_BUSINESS_DOMAIN:-trade_finance}
  environment: ${GERNAS_ENVIRONMENT:-local}

export:
  exporter: ${GERNAS_EXPORTER:-jsonl}      # jsonl file on a laptop, otlp in AKS

auto:
  llm_clients: [azure_openai]              # every Azure OpenAI call is traced, no decorator

use_cases:                                 # the request entry point
  handle_message:
    transaction_id: {from_arg: message.transactionId}
    request_type: {from_arg: message.request_data.requested_process}
    context_from: {from_arg: application_properties}

context:                                   # values learned later in the request
  process:
    channel: {from_arg: channel}
    user_id: {from_arg: user_id}           # stored only as a one-way token

agents:
  lc_report_generation:
    agent_type: orchestrator
  lc_compliance:
    agent_type: worker
    failed_when: {field: agent_run_status, equals: false}

retrievers:
  lc_dense_retrieval:
    index_id: ${AZURE_SEARCH_INDEX_NAME_1:-assab_trade_std_docs_index_ver4}
    retrieval_strategy: vector
    top_k: 5
    score_field: similarity_score
    id_field: id

tools:
  appian_callback_post:
    tool_type: api
    failed_when: {field: status_code, gte: 500}
"""

# A real span: produced by running the lc-workability functions above against lc-workability/gernas.yaml
LC_SPAN = """{
  "name": "tool.call",
  "kind": "CLIENT",
  "status": "ERROR",
  "attributes": {
    "gernas.business_domain": "trade_finance",
    "gernas.use_case_id": "lc-workability-ucid",
    "gernas.application_id": "trade-document-processing",
    "gernas.environment": "local",
    "gernas.operation": "tool.call",
    "gernas.session_id": "TXN-1001",
    "gernas.task_id": "TXN-1001",
    "gernas.channel": "APPIAN",
    "gernas.tokenized_user_id": "93bc243ab9fbad0dbad5e785048e4bc7...",
    "gernas.tool_id": "appian_callback_post",
    "gernas.tool_type": "api",
    "gernas.authorization_decision": "not_evaluated",
    "gernas.request_size_bytes": 57,
    "gernas.response_size_bytes": 43,
    "gernas.execution_status": "error",
    "gernas.error_category": "dependency"
  }
}"""


# ── Part A - Understand ──────────────────────────────────────────────────────


def s_what() -> str:
    questions = [
        ["How many LC checks succeeded today, and how many failed?", "<code>use_case.request</code> spans by <code>execution_status</code>"],
        ["Which agent fails most often?", "<code>agent.run</code> spans by <code>agent_id</code> and <code>termination_reason</code>"],
        ["How many tokens and how much money does one transaction cost?", "<code>llm.call</code> spans: <code>token_input</code>, <code>token_output</code>, <code>estimated_cost</code>"],
        ["Is Appian or Azure AI Search slowing us down?", "<code>tool.call</code> / <code>retrieval.search</code> durations by <code>dependency</code>"],
        ["What happened to transaction TXN-1001?", "every span with <code>session_id = TXN-1001</code> &mdash; one trace"],
    ]
    return (
        glance(
            "gernas-sdk records <b>what your use case does</b>: requests, agent runs, LLM calls, tool calls, searches.",
            "You write <b>one file</b> (<code>gernas.yaml</code>) and add <b>one decorator</b> (<code>@gernas.trace</code>). Nothing else.",
            "It <b>never</b> records prompts, answers, documents or raw user ids.",
        )
        + "<p><b>gernas-sdk</b> is a Python package. You install it as <code>gernas-telemetry</code> and import it as <code>gernas</code>. "
        "It watches the functions you mark and writes down what happened: which agent ran, how long it took, which model it called, "
        "how many tokens it used and whether it failed. Every team's data has the same shape, so one dashboard works for all use cases.</p>"
        "<p>It is built on <b>OpenTelemetry</b> (the industry standard for this kind of data). You do not need to know OpenTelemetry to use it.</p>"
        "<h3>Where the data goes</h3>"
        + flow(
            "<b>Your app</b><br><small>@gernas.trace + gernas.yaml</small>",
            "<b>gernas-sdk</b><br><small>writes the data,<br>removes private values</small>",
            "<b>Collector</b><br><small>checks and cleans<br>again</small>",
            "<b>ADX</b> + <b>Opik</b><br><small>dashboards, KPIs,<br>LLM view</small>",
        )
        + "<p>In simple words: your app runs as normal &rarr; the SDK writes small records about each step &rarr; a central <b>Collector</b> "
        "checks them and removes anything private &rarr; they are stored in <b>ADX</b> (Azure Data Explorer: dashboards and KPIs) and "
        "<b>Opik</b> (a view made for LLM calls).</p>"
        "<h3>Example: one LC transaction</h3>"
        "<p>lc-workability receives a Service Bus message for transaction <code>TXN-1001</code>. After instrumenting, that one message "
        "becomes this <b>trace</b> &mdash; a tree of everything that happened:</p>"
        + see(LC_TREE, "What you see (simplified)")
        + "<p>Each line is one <b>span</b> (one recorded function call). You can read it like a story: the message arrived, the orchestrator "
        "ran, the compliance agent called the model and searched the rules index, and the Appian callback failed with HTTP 503.</p>"
        "<h3>Questions you can now answer</h3>"
        + table(["Question", "Answered by"], questions)
        + note("A use case writes <b>one file</b> and adds <b>one decorator</b>. If you find yourself writing other telemetry code, stop: there is a YAML key for it.")
    )


def s_cheat() -> str:
    return (
        glance(
            "One screen with everything you use day to day.",
            "Come back here when you forget a key or a command.",
        )
        + grid(
            "<h4>1. Mark a function</h4>"
            + code('import gernas\n\n@gernas.trace                       # name = handle_message\ndef handle_message(message, tokenizer, application_properties=None): ...\n\nclass ComplianceAgent:\n    @gernas.trace("lc_compliance")  # name = lc_compliance\n    def run(self, conversation_id, event, res_trade_rule, key, field_id): ...'),
            "<h4>2. Describe it in gernas.yaml</h4>"
            + code("use_cases:\n  handle_message:\n    transaction_id: {from_arg: message.transactionId}\nagents:\n  lc_compliance:\n    agent_type: worker\n    failed_when: {field: agent_run_status, equals: false}", "yaml", validate=True),
            "<h4>3. Ways to write a value</h4>"
            + code(
                "tool_type: api                                  # fixed\n"
                "index_id: ${SEARCH_INDEX:-trade-index}          # environment variable\n"
                "transaction_id: {from_arg: message.transactionId}   # from an argument\n"
                "chunk_count: {from_result: chunks}              # from the return value\n"
                "request_type: {from_arg: mode, default: doc_check}  # with a default\n"
                "request_type: {from_arg: mode, map: {fsk: fsk_report}}  # through a table\n"
                "transaction_id: [{from_arg: a.id}, {from_arg: b.id}]    # first one found\n"
                "task_id: {from_arg: txn_id, only_if_missing: true}  # keep caller's value",
                "text",
            ),
            "<h4>4. Rules on the result</h4>"
            + code(
                "failed_when:  {field: agent_run_status, equals: false}\n"
                "failed_when:  {field: status_code, gte: 500}\n"
                "outcome:      {field: success, equals: true}      # use_cases, documents\n"
                "deny_when:    {field: has_pii, equals: true}      # guardrails\n"
                "blocked_when: {field: blocked, equals: true}      # content_safety\n"
                "stale_when:   {field: age_days, gte: 30}          # memory\n"
                "# conditions: equals not_equals in present empty gte lte",
                "text",
            ),
            "<h4>5. Commands</h4>"
            + code(
                "gernas init . --template        # copy the commented template\n"
                "gernas init .                   # or: guess a file from your code\n"
                "gernas config check .           # code + file together (CI)\n"
                "gernas config explain <name>    # what one function records\n"
                "gernas doctor                   # can I reach the Collector?",
                "shell",
            ),
            "<h4>6. Where the data goes</h4>"
            + code(
                "laptop : nothing to set   -> logs/telemetry.jsonl\n"
                "AKS    : GERNAS_EXPORTER=otlp\n"
                "         GERNAS_OTLP_TRANSPORT=http\n"
                "         GERNAS_OTLP_ENDPOINT=http://gernas-otel-agent.<ns>.svc.cluster.local:4318\n"
                "user id: GERNAS_USER_TOKEN_KEY=<secret from Key Vault>\n"
                "off    : GERNAS_ENABLED=false",
                "text",
            ),
        )
    )


def s_words() -> str:
    rows = [
        ["Trace", "Everything that happened for <b>one request</b>, as a tree.", "All spans of transaction <code>TXN-1001</code> (see the tree in section 1)."],
        ["Span", "One recorded function call: name, start time, duration, status and some values.", "<code>tool.call</code> for <code>appian_callback_post</code>, 120 ms, status error."],
        ["Attribute", "One named value on a span.", "<code>gernas.agent_id = lc_compliance</code>"],
        ["Use case", "The business request. Its span is the <b>root</b> (top) of the trace.", "<code>handle_message</code> &rarr; span <code>use_case.request</code>"],
        ["Agent run", "One execution of an agent. Gets its own run id, step count and end reason.", "<code>lc_compliance</code> ran once &rarr; <code>agent_run_id=run_bd75…</code>, <code>termination_reason=completed</code>"],
        ["Step", "One unit of work inside an agent run. Each LLM call, tool call and named step counts as one.", "lc_compliance called the model twice &rarr; <code>step_count=2</code>"],
        ["Kind / section", "What a function <i>is</i>. Decided by the section of <code>gernas.yaml</code> its name is in.", "<code>lc_compliance</code> is under <code>agents:</code> &rarr; it is an agent"],
        ["Request context", "Values that belong to the whole request. Copied onto every span inside it.", "<code>session_id=TXN-1001</code> and <code>channel=APPIAN</code> on every span of that transaction"],
        ["Soft failure", "The function returned normally, but the result says it failed.", "lc_compliance returns <code>{\"agent_run_status\": false}</code> &rarr; recorded as an error"],
        ["Tokenized user id", "A one-way code made from the user id. The real id is never stored.", "<code>u123</code> &rarr; <code>93bc243a…</code> (same user, same code)"],
        ["Exporter", "Where the SDK sends the data.", "<code>jsonl</code> = a file on your laptop; <code>otlp</code> = the Collector in AKS"],
        ["Collector", "A central service that receives the data, cleans it again and forwards it to ADX and Opik.", "<code>gernas-otel-agent</code> on every AKS node"],
        ["traceparent", "A small header that carries the trace id to the next service, so its spans join the same trace.", "The Service Bus message to lc-workability carries it in <code>application_properties</code>"],
        ["Baggage", "Request context passed along to the next <b>internal</b> service.", "lc-workability calls the data-extraction API &rarr; it also knows <code>session_id=TXN-1001</code>"],
        ["Envelope", "The fields that are on <b>every</b> span, so every span can be filtered by use case.", "<code>business_domain</code>, <code>use_case_id</code>, <code>application_id</code>, <code>environment</code>"],
    ]
    labelled = (
        "trace 0b16b51d…                                  <- one trace = one request (TXN-1001)\n"
        "└─ span  agent.run  lc_compliance                 <- one span = one function call\n"
        "         gernas.agent_id      = lc_compliance     <- an attribute\n"
        "         gernas.session_id    = TXN-1001          <- request context (on every span)\n"
        "         gernas.use_case_id   = lc-workability-ucid   <- the envelope (on every span)\n"
        "         gernas.step_count    = 2                 <- steps in this agent run\n"
        "         gernas.termination_reason = error        <- a soft failure: agent_run_status was false"
    )
    return (
        glance("Fifteen words used in this guide, each with an lc-workability example.")
        + table(["Word", "Meaning", "Example from lc-workability"], rows)
        + "<p>The same words, pointed at one real span:</p>"
        + see(labelled, "What you see")
    )


def s_journey() -> str:
    steps = [
        (
            "The pod starts",
            "Python imports your code. <code>@gernas.trace</code> wraps each marked function. Nothing else happens yet &mdash; the file is not even read.",
            "(no spans yet)",
        ),
        (
            "The first Service Bus message arrives",
            "<code>handle_message</code> is called. This is the first traced call, so the SDK starts itself: it finds <code>gernas.yaml</code> "
            "(in the working directory, next to the main script, or at <code>GERNAS_CONFIG_PATH</code>), checks it, connects to the exporter, "
            "and switches on the automatic parts (Azure OpenAI calls, threads, HTTP). This happens once.",
            "(SDK started from ./gernas.yaml)",
        ),
        (
            "The use case span opens",
            "<code>handle_message</code> is under <code>use_cases:</code>, so it becomes the root. The SDK reads <code>message.transactionId</code> "
            "(<code>TXN-1001</code>) and the sender's trace from <code>application_properties</code>.",
            "use_case.request  handle_message  session_id=TXN-1001  task_id=TXN-1001  request_type=doc_check",
        ),
        (
            "process() learns the channel and the user",
            "<code>process</code> is under <code>context:</code>. It creates no span. It just remembers <code>channel=APPIAN</code> and the user "
            "(turned into a one-way token). These values now stay for the <b>rest of the transaction</b>.",
            "use_case.request  handle_message  session_id=TXN-1001  channel=APPIAN  tokenized_user_id=93bc…",
        ),
        (
            "The agents run",
            "The orchestrator and the compliance agent each get an <code>agent.run</code> span. The Azure OpenAI call inside is traced with "
            "<b>no decorator</b>. The search is traced too. Work sent to a thread pool stays in the same trace.",
            "use_case.request  handle_message\n└─ agent.run  lc_report_generation\n   ├─ agent.run  lc_compliance\n   │  ├─ llm.call  azure_openai  token_input=1830\n   │  └─ retrieval.search  lc_dense_retrieval  result_count=2\n   └─ tool.call  lc_data_extraction_api   (thread pool)",
        ),
        (
            "Results are checked",
            "When each function returns, the SDK checks its rules. <code>lc_compliance</code> returned <code>{\"agent_run_status\": false}</code>, "
            "so its span is marked as an error. The Appian callback got HTTP 503, so <code>error_category=dependency</code>.",
            "agent.run  lc_compliance         termination_reason=error\ntool.call  appian_callback_post  execution_status=error  error_category=dependency",
        ),
        (
            "The data is sent",
            "Finished spans wait in a small queue and are sent every few seconds. When the process stops, the queue is sent one last time. "
            "If the Collector is down, your app keeps working; the lost batch is only counted.",
            "logs/telemetry.jsonl  (laptop)   or   Collector -> ADX + Opik  (AKS)",
        ),
    ]
    out = [glance("Follow one LC transaction from start to end.", "See what the SDK does at each moment, and what the trace looks like.")]
    for i, (title, text, tree) in enumerate(steps, 1):
        out.append(f'<div class="step"><h4>Step {i} &mdash; {title}</h4><p>{text}</p>{see(tree, "Trace so far")}</div>')
    out.append(note("Your code did not change in any of these steps. Everything came from <code>@gernas.trace</code> and <code>gernas.yaml</code>.", "info"))
    return "".join(out)


# ── Part B - Instrument your use case ────────────────────────────────────────


def s_quick() -> str:
    return (
        glance(
            "7 steps, about 30 minutes for a project like lc-workability.",
            "Each step ends with what you should see, so you know it worked.",
            "Short version for later: <code>src/gernas/README.md</code> (with a checklist).",
        )
        + "<h3>Step 1 &mdash; install the SDK</h3>"
        + code("pip install gernas-telemetry          # or, in this repo: pip install -e ..\\gernas-sdk", "shell")
        + "<p>Also add <code>gernas-telemetry</code> to <code>requirements.txt</code>.</p>"
        + see("$ gernas --help\nusage: gernas {init,config,doctor,conformance} ...", "You should see")
        + "<h3>Step 2 &mdash; copy the template into your project</h3>"
        + code("cd lc-workability\ngernas init . --template", "shell")
        + see(
            "created .\\gernas.yaml from the commented template\n"
            "next: fill in application:, keep only the sections you use, rename entries to your function names,\n"
            "      then run `gernas config check .`",
            "You should see",
        )
        + "<p>The template has every section and every key, each with a comment; uncomment only what you need. "
        "The menu writes just the subset you answered for. Put the file in the folder your app runs from "
        "(the <code>WORKDIR</code> in the Dockerfile).</p>"
        + "<h3>Step 3 &mdash; fill in who you are</h3>"
        + "<p>These five values are stamped on every span. Ask the platform team for the registered ids.</p>"
        + code(
            "application:\n  service_name: ${GERNAS_SERVICE_NAME:-lc-workability-sname}\n  application_id: ${GERNAS_APPLICATION_ID:-trade-document-processing}\n"
            "  use_case_id: ${GERNAS_USE_CASE_ID:-lc-workability-ucid}\n  business_domain: ${GERNAS_BUSINESS_DOMAIN:-trade_finance}\n  environment: ${GERNAS_ENVIRONMENT:-local}",
            "yaml",
            validate=True,
        )
        + "<p><code>${GERNAS_ENVIRONMENT:-local}</code> means: use the environment variable if it is set, otherwise <code>local</code>. "
        "Helm can then set <code>prod</code> without changing the file.</p>"
        + "<h3>Step 4 &mdash; put <code>@gernas.trace</code> on the functions that matter</h3>"
        + "<p>The entry point, each agent, each API call, each search. Nothing else in your code changes.</p>"
        + code(LC_CODE)
        + "<h3>Step 5 &mdash; describe each function in gernas.yaml</h3>"
        + "<p>One entry per decorated name, in the section that says what it is. This is a shortened lc-workability file:</p>"
        + code(LC_YAML, "yaml", validate=True)
        + "<h3>Step 6 &mdash; check</h3>"
        + code("gernas config check .\ngernas config explain lc_compliance", "shell")
        + see(
            "RESULT: PASS (25 decorated function(s), 0 error(s), 0 warning(s); .\\gernas.yaml)\n\n"
            "lc_compliance -> agent.run  [agent]  (gernas.yaml)\n"
            "  values:\n    agent_type: 'worker'   <- agents.lc_compliance\n"
            "  rules:\n    failed_when: {'field': 'agent_run_status', 'equals': False}   <- agents.lc_compliance",
            "You should see",
        )
        + "<h3>Step 7 &mdash; run and look</h3>"
        + "<p>Run the app as usual (<code>python bus.py</code>). With <code>exporter: jsonl</code> every span is one line in <code>logs/telemetry.jsonl</code>:</p>"
        + see(
            '{"signal": "span", "data": {"name": "tool.call", "status": {"status_code": "OK"}, "attributes": {\n'
            '  "gernas.session_id": "TXN-1001", "gernas.channel": "APPIAN", "gernas.agent_id": "lc_report_generation",\n'
            '  "gernas.tool_id": "lc_data_extraction_api", "gernas.tool_type": "api", "gernas.execution_status": "ok", ...}}}',
            "You should see (one line, shortened)",
        )
        + note("No <code>init()</code>, no <code>flush()</code>, no <code>request_context</code>, no thread wrapping, no middleware. "
               "If you think you need code, look in <a href=\"#recipes\">Recipes</a> first.")
    )


def s_instrument() -> str:
    kinds = [
        ["Receives the request (Service Bus handler, HTTP endpoint, job)", c("handle_message"), c("use_cases:")],
        ["Only <b>knows</b> request values (channel, user) &mdash; no span needed", c("process"), c("context:")],
        ["Runs an agent / LLM worker / orchestrator", c("lc_compliance") + ", " + c("lc_report_generation"), c("agents:")],
        ["Calls an API, database, blob store, queue, MCP tool", c("appian_callback_post") + ", " + c("cosmos_trade_checklist_read"), c("tools:")],
        ["Searches an index (Azure AI Search, vector DB)", c("lc_dense_retrieval"), c("retrievers:")],
        ["Creates embeddings with your own HTTP code", c("lc_text_embedding"), c("embeddings:")],
        ["Calls an LLM with the OpenAI / Azure OpenAI SDK", "every <code>chat.completions.create</code>", "nothing &mdash; automatic"],
        ["Calls an LLM with <b>your own</b> HTTP code", maybe(), c("llms:")],
        ["Checks a policy, moderates content, parses a document, asks a human", maybe(), c("guardrails:") + " " + c("content_safety:") + " " + c("documents:") + " " + c("hitl:")],
        ["Reads / writes memory, is a named step, makes a plan, hands work to another agent", maybe(), c("memory:") + " " + c("steps:") + " " + c("planning:") + " " + c("delegations:")],
    ]
    before_bus = '''
def handle_message(message, tokenizer, application_properties=None):
    request_data = message.get("request_data") or {}

    @gernas.trace_use_case(request_type=lambda *a, **k: request_data.get("requested_process"))
    def trace_request():
        with gernas.request_context(session_id=message.get("transactionId"),
                                    task_id=message.get("transactionId")):
            return _handle_message(message, tokenizer)

    with attach_servicebus_context(application_properties):
        return trace_request()

# ...and in main(): os.environ.setdefault(...), gernas.configure(path), try/finally flush() + shutdown()
# ...and 4 more `with gernas.request_context(channel=..., user_id=...)` blocks around callbacks
'''
    after_bus = '''
@gernas.trace
def handle_message(message, tokenizer, application_properties=None):
    return _handle_message(message, tokenizer)
'''
    rows = [
        ["14 &times; <code>@gernas.trace_llm(...)</code>", "removed &mdash; <code>auto.llm_clients: [azure_openai]</code>"],
        ["<code>@gernas.trace_use_case</code> + <code>request_context</code> + <code>attach_servicebus_context</code> in <code>bus.py</code>", "<code>@gernas.trace</code> + <code>use_cases.handle_message</code>"],
        ["4 &times; <code>request_context(channel=..., user_id=...)</code> around Appian callbacks", "removed &mdash; <code>context.process</code> values stay for the whole request"],
        ["<code>gernas.configure()</code>, <code>flush()</code>, <code>shutdown()</code>", "removed &mdash; the SDK starts and flushes itself"],
        ["2 &times; <code>gernas.wrap_in_context(fn)</code> for the thread pool", "removed &mdash; <code>auto.threads</code>"],
        ["<code>event_hooks=sync_event_hooks()</code> on httpx", "removed &mdash; <code>auto.http_clients</code>"],
        ["<code>failure_from=gernas.failed_on_http_status()</code>", "<code>failed_when: {field: status_code, gte: 500}</code>"],
        ["<code>results_from=lambda r: [...similarity_score...]</code>", "<code>score_field: similarity_score</code>, <code>id_field: id</code>"],
    ]
    return (
        glance(
            "How to instrument a <b>real</b> project, using lc-workability as the example.",
            "Choose functions &rarr; name them &rarr; describe them &rarr; check.",
            "At the end: what lc-workability looked like before and after.",
        )
        + "<h3>1. Choose the functions worth tracing</h3>"
        "<p>Follow one request through your code. Mark each function that answers <i>who did what</i>. The table tells you which section of "
        "<code>gernas.yaml</code> it goes in:</p>"
        + table(["The function…", "In lc-workability", "Section"], kinds)
        + "<p><b>Decorate / do not decorate &mdash; example:</b></p>"
        + code(
            "@gernas.trace(\"lc_compliance\")          # YES: an agent - you want its runs, failures, steps\n"
            "def run(self, conversation_id, event, res_trade_rule, key, field_id):\n"
            "    for rule in rules:                     # NO: a loop body - thousands of spans, no value\n"
            "        text = clean_text(rule)           # NO: a small helper - not 'who did what'\n"
            "        answer = client.chat.completions.create(...)   # NOTHING: traced automatically\n"
        )
        + note("A good trace has tens of spans per request, not thousands.", "info")
        + "<h3>2. Name them</h3>"
        "<p><code>@gernas.trace</code> looks the function up in <code>gernas.yaml</code> by name. Give a name when the function name is "
        "generic (<code>run</code>) or when dashboards already use another name:</p>"
        + table(
            ["You write", "Name looked up in gernas.yaml"],
            [
                ["<code>@gernas.trace</code> on <code>def handle_message</code>", c("handle_message")],
                ["<code>@gernas.trace</code> on method <code>ComplianceAgent.run</code>", "<code>ComplianceAgent.run</code>, then <code>run</code>"],
                ["<code>@gernas.trace(\"lc_compliance\")</code>", c("lc_compliance") + " &mdash; best for agents"],
            ],
        )
        + "<h3>3. Describe them</h3>"
        "<p>Add one entry per name. Write fixed facts as plain values. Read values that change per call from the arguments or the result "
        "(<a href=\"#yaml\">section 7</a>). Look up each section's keys in <a href=\"#cards\">section 8</a>. Then ask the SDK what it will record:</p>"
        + code("gernas config explain handle_message", "shell")
        + see(
            "handle_message -> use_case.request  [use_case]  (gernas.yaml)\n"
            "  values:\n    request_type: from arg 'message.request_data.requested_process'   <- use_cases.handle_message\n"
            "  request context:\n    transaction_id: from arg 'message.transactionId'   <- use_cases.handle_message\n"
            "    context_from: from arg 'application_properties'   <- use_cases.handle_message\n"
            "  required attributes:\n    gernas.use_case_id: worked out by the SDK\n    gernas.application_id: worked out by the SDK\n"
            "    gernas.business_domain: worked out by the SDK"
        )
        + "<h3>4. Check and run</h3>"
        + code("gernas config check .     # every decorated name is in the file, every entry is used\npython bus.py              # spans go to logs/telemetry.jsonl", "shell")
        + "<h3>lc-workability: before and after</h3>"
        "<p>lc-workability (a Service Bus consumer with 9 agents, Azure OpenAI, Azure AI Search, Cosmos and Appian) was first instrumented "
        "with telemetry code. This is what changed:</p>"
        + table(["Before (telemetry code in the use case)", "After"], rows)
        + "<p><b>The entry point, before:</b></p>"
        + code(before_bus)
        + "<p><b>After &mdash; the code:</b></p>"
        + code(after_bus)
        + "<p><b>After &mdash; gernas.yaml:</b></p>"
        + code(
            "use_cases:\n  handle_message:\n    transaction_id: {from_arg: message.transactionId}      # = session_id = task_id\n"
            "    request_type: {from_arg: message.request_data.requested_process}\n    context_from: {from_arg: application_properties}       # continue the sender's trace\n\n"
            "context:\n  process:                                                 # main.process learns channel + user\n"
            "    channel: {from_arg: channel}\n    user_id: {from_arg: user_id}                           # tokenized, never raw",
            "yaml",
            validate=True,
        )
        + "<p><b>An Azure OpenAI call, before and after:</b></p>"
        + code('@gernas.trace_llm(model_id=AZURE_OPENAI_MODEL, provider="azure_openai")\ndef invoke_gpt_4(self, prompt, event, temp=0.6, model="gpt-4.1"):\n    client = AzureOpenAI(...)\n    return client.chat.completions.create(model=AZURE_OPENAI_MODEL, messages=...)')
        + code('def invoke_gpt_4(self, prompt, event, temp=0.6, model="gpt-4.1"):    # no decorator at all\n    client = AzureOpenAI(...)\n    return client.chat.completions.create(model=AZURE_OPENAI_MODEL, messages=...)')
    )


def s_yaml() -> str:
    call = 'handle_message({"transactionId": "TXN-1001", "request_data": {"requested_process": "doc_check"}}, tok, props)'
    forms = [
        (
            "A fixed value",
            "write the value itself.",
            "the value is the same on every call, e.g. what kind of tool this is.",
            "tools:\n  appian_callback_post:\n    tool_type: api",
            "every appian_callback_post span:  tool_type = api",
        ),
        (
            "An environment variable",
            "<code>${NAME:-default}</code> &mdash; the variable if set, otherwise the default.",
            "the value differs per environment (dev / uat / prod), and Helm can set it without changing the file.",
            "retrievers:\n  lc_dense_retrieval:\n    index_id: ${AZURE_SEARCH_INDEX_NAME_1:-assab_trade_std_docs_index_ver4}",
            "AZURE_SEARCH_INDEX_NAME_1 not set  ->  index_id = assab_trade_std_docs_index_ver4\nAZURE_SEARCH_INDEX_NAME_1=lc-v5    ->  index_id = lc-v5",
        ),
        (
            "From an argument &mdash; <code>from_arg</code>",
            "read the value from the call's arguments. The first word is the parameter name; then a path with dots.",
            "the value changes on every call, e.g. the transaction id inside the message.",
            "use_cases:\n  handle_message:\n    transaction_id: {from_arg: message.transactionId}\n    request_type: {from_arg: message.request_data.requested_process}",
            f"{call}\n  -> session_id = TXN-1001, task_id = TXN-1001, request_type = doc_check",
        ),
        (
            "From the return value &mdash; <code>from_result</code>",
            "read the value from what the function returned.",
            "some values are only known at the end, e.g. how many chunks were produced.",
            "documents:\n  parse_lc_document:\n    document_type: lc\n    chunk_count: {from_result: chunks}",
            "parse_lc_document(...) returned {\"status\": \"parsed\", \"chunks\": 12}\n  -> chunk_count = 12",
        ),
        (
            "With a default &mdash; <code>default</code>",
            "a value to use when the argument or result is missing or empty.",
            "older messages may not carry the field; you still get a useful value.",
            "use_cases:\n  handle_message:\n    request_type: {from_arg: message.request_data.requested_process, default: doc_check}",
            "message has no requested_process  ->  request_type = doc_check",
        ),
        (
            "Through a table &mdash; <code>map</code>",
            "replace the value using a small lookup table (not case-sensitive).",
            "the code uses short codes, the dashboards want clear names.",
            "use_cases:\n  handle_message:\n    request_type:\n      from_arg: message.request_data.requested_process\n      map: {doc_check: document_check, fsk: fsk_report}\n      default: other",
            "requested_process = \"fsk\"       ->  request_type = fsk_report\nrequested_process = \"unknown\"   ->  request_type = other",
        ),
        (
            "The first one found &mdash; a list",
            "a list of places to look, tried in order. The first value found wins.",
            "the same id arrives in different shapes from different callers.",
            "use_cases:\n  handle_message:\n    transaction_id:\n      - {from_arg: message.transactionId}\n      - {from_arg: message.request_data.transaction_id}",
            "message = {\"request_data\": {\"transaction_id\": \"TXN-7\"}}   ->  session_id = TXN-7",
        ),
        (
            "Keep the caller's value &mdash; <code>only_if_missing</code>",
            "only set this request value when the request does not already carry one.",
            "an upstream service already sent a task id; you do not want to overwrite it.",
            "context:\n  process:\n    task_id: {from_arg: txn_id, only_if_missing: true}",
            "upstream sent task_id=T-55  ->  task_id stays T-55\nnothing sent               ->  task_id = TXN-1001",
        ),
    ]
    rules = [
        ("equals", "{field: agent_run_status, equals: false}", '{"agent_run_status": false}', "matches"),
        ("not_equals", "{field: status, not_equals: completed}", '{"status": "partial"}', "matches"),
        ("in", "{field: status, in: [failed, error]}", '{"status": "error"}', "matches"),
        ("present", "{field: error, present: true}", '{"error": "timeout"}', "matches"),
        ("empty", "{field: rules, empty: true}", '{"rules": []}', "matches"),
        ("gte", "{field: status_code, gte: 500}", "a response with status_code 503", "matches"),
        ("lte", "{field: confidence, lte: 0.5}", '{"confidence": 0.9}', "does not match"),
    ]
    out = [
        glance(
            "<code>gernas.yaml</code> says <b>what</b> each traced function is. Nothing in it is ever run as code.",
            "A value can be fixed, from the environment, from an argument or from the result.",
            "A <b>rule</b> looks at the result and decides: failed? denied? blocked?",
        ),
        "<p>The SDK reads the file once at start-up. If something is wrong, it lists <b>every</b> problem together.</p>",
        "<h3>The ways to write a value</h3>",
    ]
    for title, one, why, yml, result in forms:
        out.append(idea(title, one, why, code(yml, "yaml", validate=True), see(result, "What gets recorded")))
    out.append(
        note(
            "Inside <code>{ … }</code> or <code>[ … ]</code>, put environment references in quotes. "
            "<code>default: ${FSK_TYPE:-fsk_report}</code> inside braces gives <code>not valid YAML: while parsing a flow mapping</code>. "
            "Write <code>default: \"${FSK_TYPE:-fsk_report}\"</code>.",
            "warn",
        )
    )
    out.append("<h3>Rules: deciding from the result</h3>")
    out.append(
        idea(
            "A rule",
            "<code>{field: &lt;path in the result&gt;, &lt;condition&gt;: &lt;value&gt;}</code> &mdash; exactly one condition.",
            "a function can fail without raising an exception. A rule lets the SDK see that and record it correctly.",
            code("agents:\n  lc_compliance:\n    agent_type: worker\n    failed_when: {field: agent_run_status, equals: false}", "yaml", validate=True),
            see('lc_compliance returned {"agent_run_status": false}\n  -> span status = ERROR, execution_status = error, termination_reason = error\n  (your code still gets the normal return value - nothing is raised)', "What gets recorded"),
        )
    )
    out.append("<p>The seven conditions, each with an example result:</p>")
    out.append(table(["Condition", "Rule", "Example result", "Result"], [[c(a), c(b), c(r), m] for a, b, r, m in rules]))
    out.append(
        table(
            ["Rule key", "Allowed in", "When it matches"],
            [
                [c("failed_when"), "every section", "the call is recorded as an error (soft failure)"],
                [c("outcome"), c("use_cases") + ", " + c("documents"), "use case: <code>business_outcome=success</code>, else <code>failure</code>; document: <code>parsed</code>, else <code>rejected</code>"],
                [c("deny_when"), c("guardrails"), "<code>policy_decision=deny</code>, else <code>allow</code>"],
                [c("blocked_when"), c("content_safety"), "<code>content_blocked=true</code>"],
                [c("stale_when"), c("memory"), "<code>memory_stale=true</code>"],
            ],
        )
    )
    out.append(
        "<p><b>HTTP status codes.</b> When the field is <code>status_code</code>, the SDK also fills <code>error_category</code>: "
        "429 &rarr; <code>rate_limit</code>, 401/403 &rarr; <code>auth</code>, 5xx &rarr; <code>dependency</code>, other 4xx &rarr; <code>validation</code>. "
        "You can set it yourself too: <code>failed_when: {field: ok, equals: false, error_category: dependency}</code>.</p>"
    )
    out.append("<h3>Which value wins</h3>")
    out.append(
        "<p>If the same key is set in several places, the first one in this list wins:</p><ol>"
        "<li>a keyword in code: <code>@gernas.trace(\"x\", tool_type=\"mcp\")</code> (rarely needed)</li>"
        "<li>the entry itself (<code>tools.appian_callback_post</code>)</li><li><code>defaults.tool</code></li><li><code>request:</code> (use cases only)</li>"
        "<li><code>GERNAS_*</code> environment variables (for application / infrastructure / export / runtime)</li>"
        "<li>the file's application / export / … sections</li><li>the SDK's own default</li></ol>"
    )
    out.append(
        code("defaults:\n  tool: {dependency: azure}\ntools:\n  appian_callback_post:\n    tool_type: api\n    dependency: appian\n  azure_blob_document_read:\n    tool_type: api", "yaml", validate=True)
        + see("appian_callback_post      ->  dependency = appian   (its own entry wins)\nazure_blob_document_read  ->  dependency = azure    (from defaults.tool)", "What gets recorded")
    )
    out.append("<h3>Mistakes the loader stops for you</h3>")
    out.append(
        table(
            ["You wrote", "The loader says"],
            [
                [c("api_key: abc") + " under a tool", c("tools.appian_callback_post.api_key: secrets must not be in the config file — use an environment variable")],
                [c("top_k: 5") + " under " + c("tools:"), c("tools.lc_dense_retrieval.top_k: unknown attribute for a tool entry (it belongs under retrievers)")],
                ["an agent without " + c("agent_type"), c("agents.lc_compliance.agent_type: required for a agent entry")],
                [c("transaction_id: {from_result: id}"), c("use_cases.handle_message.transaction_id: request context must be known when the call starts — use from_arg")],
            ],
        )
    )
    out.append(note("Secrets never go in the file. Any key that looks like <code>api_key</code>, <code>secret</code>, <code>password</code>, <code>token</code>, <code>connection_string</code> or <code>private_key</code> is refused.", "warn"))
    out.append("<p>Every key of every section: <a href=\"#cards\">section 8</a> (the common ones) and <a href=\"#yaml-keys\">appendix A1</a> (all of them).</p>")
    return "".join(out)


# (section, one line, why, uses lc, python, yaml, span shown, the keys people use most)
CARDS: list[tuple[str, str, str, bool, str, str, str, str]] = [
    (
        "use_cases",
        "the function where one business request <b>starts</b> (Service Bus handler, HTTP endpoint, job).",
        "it is the root of the trace. Its <code>transaction_id</code> is copied onto every span inside, so one id finds the whole request.",
        True,
        "@gernas.trace\ndef handle_message(message, tokenizer, application_properties=None): ...",
        "use_cases:\n  handle_message:\n    transaction_id: {from_arg: message.transactionId}\n    request_type: {from_arg: message.request_data.requested_process}\n    context_from: {from_arg: application_properties}",
        "use_case.request  session_id=TXN-1001  task_id=TXN-1001  request_type=doc_check  execution_status=ok",
        "transaction_id, request_type, context_from, channel, user_id, outcome, sticky_context",
    ),
    (
        "context",
        "a function that only <b>knows</b> request values (channel, user). It creates <b>no span</b>.",
        "values learned in the middle of a request still reach every later span, e.g. the Appian callbacks.",
        True,
        "@gernas.trace\ndef process(txn_id, generate_fsk, requested_process=\"doc_check\", channel=None, user_id=None): ...",
        "context:\n  process:\n    channel: {from_arg: channel}\n    user_id: {from_arg: user_id}",
        "(no span of its own)\nevery later span:  channel=APPIAN  tokenized_user_id=93bc243a…",
        "channel, user_id, transaction_id, session_id, task_id, tenant, department, principal_type",
    ),
    (
        "agents",
        "one run of an agent, LLM worker or orchestrator.",
        "you get success / failure per agent, steps per run, retries, loops and cost per run.",
        True,
        'class ComplianceAgent:\n    @gernas.trace("lc_compliance")\n    def run(self, conversation_id, event, res_trade_rule, key, field_id): ...',
        "agents:\n  lc_compliance:\n    agent_type: worker\n    failed_when: {field: agent_run_status, equals: false}",
        "agent.run  agent_id=lc_compliance  agent_type=worker  agent_run_id=run_bd75…\n           step_count=2  retry_count=0  termination_reason=completed",
        "agent_type (required), agent_id, agent_version, framework, failed_when",
    ),
    (
        "llms",
        "a model call made with <b>your own</b> HTTP code. OpenAI / Azure OpenAI SDK calls need <b>nothing</b> &mdash; they are automatic.",
        "token counts, cost and latency per model.",
        False,
        '@gernas.trace("lc_summary_model")\ndef call_summary_model(prompt):          # requests.post(...) to the model\n    ...                                  # returns {"usage": {"prompt_tokens": .., "completion_tokens": ..}}',
        "llms:\n  lc_summary_model:\n    provider: azure_openai\n    model_id: gpt-41",
        "llm.call  provider=azure_openai  model_id=gpt-41  token_input=950  token_output=120",
        "provider (required), model_id, deployment_id, prompt_template_id, prompt_version",
    ),
    (
        "embeddings",
        "an embedding call made with your own HTTP code.",
        "embedding volume and cost per model.",
        True,
        'class DenseRetriever:\n    @gernas.trace("lc_text_embedding")\n    def get_text_embedding(self, text): ...',
        "embeddings:\n  lc_text_embedding:\n    provider: azure_openai\n    model_id: ${EMBEDDING_MODEL:-text-embedding-ada-002}",
        "embedding.create  provider=azure_openai  model_id=text-embedding-ada-002  batch_size=1",
        "provider (required), model_id, deployment_id",
    ),
    (
        "tools",
        "a call to an API, database, blob store, queue or MCP tool.",
        "you see which dependency is slow or failing. Only payload <b>sizes</b> are recorded, never the payload.",
        True,
        '@gernas.trace("appian_callback_post")\ndef post_appian_callback(client, url, payload, headers): ...',
        "tools:\n  appian_callback_post:\n    tool_type: api\n    dependency: appian\n    failed_when: {field: status_code, gte: 500}",
        "tool.call  tool_id=appian_callback_post  tool_type=api  dependency=appian\n           request_size_bytes=57  execution_status=error  error_category=dependency",
        "tool_type, dependency, api_operation, tool_version, failed_when",
    ),
    (
        "retrievers",
        "a search: Azure AI Search, a vector DB, any RAG lookup.",
        "you see empty results, top scores and which document came first. Query text and documents are never recorded.",
        True,
        '@gernas.trace("lc_dense_retrieval")\ndef denseRetrieval(payload, top_k=5): ...    # returns [{"id": .., "similarity_score": ..}, ...]',
        "retrievers:\n  lc_dense_retrieval:\n    index_id: ${AZURE_SEARCH_INDEX_NAME_1:-assab_trade_std_docs_index_ver4}\n    retrieval_strategy: vector\n    score_field: similarity_score\n    id_field: id",
        "retrieval.search  index_id=assab_trade_std_docs_index_ver4  result_count=2  empty_result=false\n                  top_k=5  ranking_score=0.87  source_id=UCP600-14d",
        "index_id, retrieval_strategy, top_k, result_list, score_field, id_field, version_field",
    ),
    (
        "memory",
        "an agent reads or writes its memory.",
        "you see memory hits, misses and stale reads.",
        False,
        '@gernas.trace\ndef load_txn_history(txn_id): ...        # returns {"found": True, "age_days": 40}',
        "memory:\n  load_txn_history:\n    memory_operation: read\n    memory_hit: {from_result: found}\n    stale_when: {field: age_days, gte: 30}",
        "memory.access  memory_operation=read  memory_hit=true  memory_stale=true",
        "memory_operation (required), memory_hit, stale_when",
    ),
    (
        "steps",
        "one named step inside an agent run (a workflow stage, a graph node).",
        "you see which step of the run is slow or retried.",
        False,
        "@gernas.trace\ndef validate_lc_fields(lc, attempt=1): ...",
        "steps:\n  validate_lc_fields:\n    step_type: validation\n    attempt_number: {from_arg: attempt, default: 1}",
        "agent.step  step_id=validate_lc_fields  step_type=validation  attempt_number=1",
        "step_type (required), step_id, attempt_number, plan_id",
    ),
    (
        "planning",
        "the agent makes a plan.",
        "you see how big plans are and how often planning is retried.",
        False,
        "@gernas.trace\ndef plan_lc_checks(txn_id): ...          # returns {\"step_count\": 4}",
        "planning:\n  plan_lc_checks:\n    plan_id: {from_arg: txn_id}\n    plan_step_count: {from_result: step_count}",
        "agent.plan  plan_id=TXN-1001  plan_step_count=4  attempt_number=1",
        "plan_id, plan_step_count, attempt_number",
    ),
    (
        "delegations",
        "the current agent hands work to another agent.",
        "you see the chain of agents (<code>delegation_path</code>) for each request.",
        False,
        "@gernas.trace\ndef hand_off_to_compliance(event): ...",
        "delegations:\n  hand_off_to_compliance:\n    child_agent_id: lc_compliance",
        "agent.delegate  parent_agent_id=lc_report_generation  child_agent_id=lc_compliance\n                delegation_path=lc_report_generation>lc_compliance",
        "child_agent_id",
    ),
    (
        "guardrails",
        "a policy check, e.g. a PII screen before text goes to the model.",
        "you see how often each policy denies. A deny is normal behaviour, not an error.",
        False,
        "@gernas.trace\ndef pii_screen_lc_text(text): ...        # returns {\"has_pii\": True}",
        "guardrails:\n  pii_screen_lc_text:\n    policy_id: PDPL-IN-001\n    deny_when: {field: has_pii, equals: true}",
        "guardrail.check  policy_id=PDPL-IN-001  policy_decision=deny   (status OK)\nthe agent run ends with termination_reason=policy_block",
        "policy_id (required), deny_when, blocks_run, risk_level",
    ),
    (
        "content_safety",
        "content moderation of input or output.",
        "you see how often content is blocked, by category.",
        False,
        "@gernas.trace\ndef moderate_lc_report(text): ...        # returns {\"blocked\": False}",
        "content_safety:\n  moderate_lc_report:\n    safety_category: harmful_content\n    blocked_when: {field: blocked, equals: true}",
        "content_safety.check  safety_category=harmful_content  content_blocked=false",
        "safety_category (required), blocked_when, risk_level",
    ),
    (
        "documents",
        "processing one received document (parse, OCR, chunk).",
        "you see parsed / rejected / failed counts per document type. Content, file names and paths are never recorded.",
        False,
        "@gernas.trace\ndef parse_lc_document(blob_name, kind): ...   # returns {\"status\": \"parsed\", \"chunks\": 12}",
        "documents:\n  parse_lc_document:\n    document_type: {from_arg: kind}\n    status_field: status\n    chunk_count: {from_result: chunks}",
        "document.process  document_type=bill_of_lading  document_status=parsed  chunk_count=12",
        "document_type, status_field, outcome, chunk_count",
    ),
    (
        "hitl",
        "a human approval (HITL = human in the loop).",
        "you see how often people step in, how long they take and what they decide.",
        False,
        "@gernas.trace\ndef discrepancy_waiver(request): ...     # returns {\"ticket_id\": \"W-17\"}\n\n# later, when the officer decides:\ngernas.complete_hitl(\"W-17\", \"approved\")",
        "hitl:\n  discrepancy_waiver:\n    hitl_approver_role: trade_officer\n    timeout_s: 86400",
        "hitl.approval  hitl_ticket_id=W-17  hitl_action=discrepancy_waiver  hitl_approver_role=trade_officer\n               hitl_outcome=approved   (duration = the time the officer took)",
        "hitl_approver_role, timeout_s, hitl_ticket_id",
    ),
]


def s_cards() -> str:
    out = [
        glance(
            "One card for each of the 15 sections of <code>gernas.yaml</code>.",
            "Each card: when to use it, the code, the YAML, the span you get, and the keys people use most.",
            "Cards marked <span class=\"maybe\">if lc-workability had this</span> use lc-style names for kinds lc-workability does not need.",
        ),
        "<p>Allowed in <b>every</b> section: the request values "
        + ", ".join(c(k) for k in settings.CONTEXT_KEYS)
        + ", <code>context_from</code>, and the rule <code>failed_when</code>.</p>",
    ]
    known = set(settings.SECTIONS)
    for section, one, why, real, py, yml, span, keys in CARDS:
        if section not in known:
            raise SystemExit(f"build_docs: unknown section in CARDS: {section}")
        kind = settings.SECTIONS[section]
        op = settings.KIND_OPERATION.get(kind)
        head = f'{c(section + ":")} <small>&rarr; {c(op) if op else "no span"}</small>'
        out.append(
            idea(
                head,
                ("" if real else maybe()) + one,
                why,
                code(py),
                code(yml, "yaml", validate=True),
                see(span, "What you see"),
                f'<p class="keys"><b>Keys people use most:</b> {", ".join(c(k.strip()) for k in keys.split(","))}. '
                f'All keys: <a href="#yaml-keys">appendix A1</a>.</p>',
                hid=f"card-{section}",
            )
        )
    missing = known - {s for s, *_ in CARDS}
    if missing:
        raise SystemExit(f"build_docs: add a card for {sorted(missing)}")
    return "".join(out)


def s_top() -> str:
    tops = [
        ("schema_version", "the version of the file format. Always <code>1</code>.", "lets the SDK change the format later without breaking your file.", "schema_version: 1"),
        ("application", "who you are. The five ids are required.", "they are stamped on every span, so dashboards can filter by use case.",
         "application:\n  service_name: ${GERNAS_SERVICE_NAME:-lc-workability-sname}\n  application_id: trade-document-processing\n  use_case_id: lc-workability-ucid\n  business_domain: trade_finance\n  environment: ${GERNAS_ENVIRONMENT:-local}"),
        ("infrastructure", "where you run (cluster, namespace, region). Optional.", "lets the platform team see which cluster the data came from.",
         "infrastructure:\n  cluster: ${GERNAS_CLUSTER:-}\n  namespace: ${GERNAS_NAMESPACE:-}\n  region: ${GERNAS_REGION:-uaenorth}"),
        ("export", "where the data goes. <b>Never secrets</b> &mdash; those stay in environment variables.", "the same file works on your laptop (jsonl) and in AKS (otlp).",
         "export:\n  exporter: ${GERNAS_EXPORTER:-jsonl}\n  otlp_endpoint: ${GERNAS_OTLP_ENDPOINT:-http://127.0.0.1:4317}\n  otlp_transport: ${GERNAS_OTLP_TRANSPORT:-grpc}\n  sampling_rate: ${GERNAS_SAMPLING_RATE:-1.0}"),
        ("runtime", "limits for agent runs.", "they decide when a run counts as looping or as too long.",
         "runtime:\n  max_steps: ${GERNAS_MAX_STEPS:-50}         # more steps -> max_step_violation\n  loop_threshold: ${GERNAS_LOOP_THRESHOLD:-3}  # same tool + same input 3 times -> loop_detected"),
        ("request", "default request values for every entry under <code>use_cases:</code>.", "you write a shared value once instead of on every entry.",
         "request:\n  channel: servicebus\n  principal_type: service"),
        ("defaults", "values every entry of one kind gets.", "shared facts in one place; an entry's own value still wins.",
         "defaults:\n  tool: {authorization_decision: not_evaluated}"),
        ("evaluation", "the default evaluator name for <code>gernas.record_evaluation()</code>.", "only needed if you record quality scores.",
         "evaluation:\n  evaluator: lc-groundedness-judge"),
        ("names", "a file of approved names (optional).", "<code>gernas config check</code> then fails on any agent / tool name that is not approved, so names stay the same across teams.",
         "names:\n  registry: ${GERNAS_NAMES_REGISTRY:-}"),
    ]
    out = [
        glance(
            "The sections of <code>gernas.yaml</code> that are not about one function.",
            "Most projects only fill <code>application</code> and maybe <code>export</code>. The rest has good defaults.",
        )
    ]
    for name, one, why, yml in tops:
        out.append(idea(c(name + ":"), one, why, code(yml, "yaml", validate=True)))
    auto_rows = [
        ["init", "true", "<code>gernas.configure(\"gernas.yaml\")</code> in <code>main()</code>", "nothing &mdash; the first traced call starts the SDK"],
        ["flush_on_exit", "true", "<code>try: … finally: gernas.flush(); gernas.shutdown()</code>", "nothing &mdash; flushed when the process exits"],
        ["llm_clients", "all", "<code>@gernas.trace_llm(...)</code> on 14 functions", "nothing &mdash; every <code>chat.completions.create</code> becomes <code>llm.call</code>"],
        ["threads", "true", "<code>pool.submit(gernas.wrap_in_context(fn), …)</code>", "<code>pool.submit(fn, …)</code> &mdash; same trace"],
        ["http_clients", "[httpx, requests]", "<code>httpx.Client(event_hooks=sync_event_hooks())</code>", "<code>httpx.Client()</code> &mdash; carries <code>traceparent</code>"],
        ["servicebus", "true", "copying the trace into <code>application_properties</code> by hand", "<code>sender.send_messages(msg)</code> &mdash; the trace travels with the message"],
        ["asgi", "true", "<code>gernas.configure_asgi_app(app)</code> in FastAPI <code>main.py</code>", "nothing &mdash; one HTTP span per request"],
    ]
    out.append(
        idea(
            c("auto:"),
            "the things the SDK does by itself. All on by default.",
            "this is why your project needs no telemetry code. Keep the block as it is unless you have a reason to switch something off.",
            code("auto:\n  llm_clients: [azure_openai]\n  threads: true\n  http_clients: [httpx, requests]\n  servicebus: true\n  asgi: true", "yaml", validate=True),
            '<div id="inside-auto"></div>'
            + table(["Key", "Default", "Code you no longer write", "Now"], [[c(a), e(b), x, y] for a, b, x, y in auto_rows]),
            "<p>Outgoing HTTP always carries <code>traceparent</code>. Request values (baggage) are only sent to <b>internal</b> hosts "
            "(<code>*.svc</code>, <code>*.local</code>, <code>*.internal</code>, single-word hosts, localhost), never to the internet or to "
            "<code>GERNAS_EXTERNAL_HOSTS</code>.</p>",
        )
    )
    return "".join(out)


# (group, title, python, yaml, what you see, explanation)
RECIPES: list[tuple[str, str, str, str, str, str]] = [
    (
        "Requests",
        "The Service Bus entry point",
        "@gernas.trace\ndef handle_message(message, tokenizer, application_properties=None): ...",
        "use_cases:\n  handle_message:\n    transaction_id: {from_arg: message.transactionId}   # also fills session_id + task_id\n    context_from: {from_arg: application_properties}    # continue the sender's trace",
        "use_case.request  session_id=TXN-1001  task_id=TXN-1001   (same trace id as the sender)",
        "Every span of the request carries the same <code>session_id</code> / <code>task_id</code>.",
    ),
    (
        "Requests",
        "A FastAPI endpoint",
        '@router.post("/lc/check")\n@gernas.trace\nasync def submit_lc_check(request: LcCheckRequest): ...',
        "use_cases:\n  submit_lc_check:\n    transaction_id: {from_arg: request.transactionId}\n    channel: api",
        "POST /lc/check  (HTTP span, automatic)\n└─ use_case.request  session_id=TXN-1001  channel=api",
        "Put <code>@gernas.trace</code> <b>under</b> the route decorator. The HTTP span is automatic (<code>auto.asgi</code>).",
    ),
    (
        "Requests",
        "Values you only learn later (channel, user)",
        "@gernas.trace\ndef process(txn_id, generate_fsk, requested_process=\"doc_check\", channel=None, user_id=None): ...",
        "context:\n  process:\n    channel: {from_arg: channel}\n    user_id: {from_arg: user_id}",
        "tool.call  appian_callback_post  channel=APPIAN  tokenized_user_id=93bc…   (runs after process() returned)",
        "The values stay for the <b>rest of the request</b>. The first value learned wins, so a parallel worker cannot overwrite it.",
    ),
    (
        "Requests",
        "A batch job (one call, many transactions)",
        "@gernas.trace\ndef generate_fsk_report(transaction_id, generate_fsk, tokenizer): ...   # called once per transaction in a loop",
        "use_cases:\n  generate_fsk_report:\n    transaction_id: {from_arg: transaction_id}\n    sticky_context: false",
        "use_case.request  session_id=TXN-1\nuse_case.request  session_id=TXN-2      (values of TXN-1 do not leak into TXN-2)",
        "<code>sticky_context: false</code> stops values learned for one item from staying for the next.",
    ),
    (
        "Requests",
        "A business outcome for the request",
        "@gernas.trace\ndef handle_message(message, tokenizer, application_properties=None): ...   # returns {\"success\": True}",
        "use_cases:\n  handle_message:\n    transaction_id: {from_arg: message.transactionId}\n    outcome: {field: success, equals: true}",
        "use_case.request  business_outcome=success",
        "Feeds the task-success and cost-per-successful-task KPIs.",
    ),
    (
        "Agents and LLMs",
        "An agent that can fail without raising",
        'class ComplianceAgent:\n    @gernas.trace("lc_compliance")\n    def run(self, conversation_id, event, res_trade_rule, key, field_id): ...',
        "agents:\n  lc_compliance:\n    agent_type: worker\n    failed_when: {field: agent_run_status, equals: false}",
        "agent.run  lc_compliance  status=ERROR  termination_reason=error",
        "Your code still receives the normal return value; nothing is raised.",
    ),
    (
        "Agents and LLMs",
        "Azure OpenAI through the SDK client",
        "client.chat.completions.create(model=AZURE_OPENAI_MODEL, messages=messages)   # no decorator",
        "auto:\n  llm_clients: [azure_openai]",
        "llm.call  provider=azure_openai  model_id=gpt-41  token_input=1830  token_output=212  (inside the agent run: step_count +1)",
        "Works for streaming too. Each call counts as one step of the agent run it is in.",
    ),
    (
        "Tools and data",
        "An API call where 5xx means failure",
        '@gernas.trace("appian_callback_post")\ndef post_appian_callback(client, url, payload, headers): ...',
        "tools:\n  appian_callback_post:\n    tool_type: api\n    dependency: appian\n    failed_when: {field: status_code, gte: 500}",
        "HTTP 503 -> tool.call  execution_status=error  error_category=dependency\nHTTP 200 -> tool.call  execution_status=ok",
        "Only payload <b>sizes</b> are recorded, never the payload.",
    ),
    (
        "Tools and data",
        "A database read",
        '@gernas.trace("cosmos_trade_checklist_read")\ndef get_trade_checklist(container_name, doc_type, required_docs, requested_region): ...',
        "tools:\n  cosmos_trade_checklist_read:\n    tool_type: database\n    dependency: azure_cosmos",
        "tool.call  tool_id=cosmos_trade_checklist_read  tool_type=database  dependency=azure_cosmos",
        "Use <code>dependency</code> so dashboards can draw the dependency map.",
    ),
    (
        "Tools and data",
        "Choosing the index from an argument",
        '@gernas.trace("lc_dense_retrieval")\ndef denseRetrieval(payload, top_k=5, product=None): ...',
        "retrievers:\n  lc_dense_retrieval:\n    index_id:\n      from_arg: product\n      map: {collections: \"${COLLECTIONS_INDEX:-coll-index}\"}\n      default: \"${AZURE_SEARCH_INDEX_NAME_1:-assab_trade_std_docs_index_ver4}\"",
        "product=\"collections\" -> index_id=coll-index\nproduct=None          -> index_id=assab_trade_std_docs_index_ver4",
        "No lambdas needed. Inside <code>{ … }</code>, put <code>${VAR}</code> in quotes.",
    ),
    (
        "Threads, HTTP and messages",
        "A thread pool",
        "with ThreadPoolExecutor() as pool:\n    pool.submit(call_data_extraction_api, txn_id, files)",
        "auto:\n  threads: true      # the default",
        "tool.call  lc_data_extraction_api  session_id=TXN-1001  agent_id=lc_report_generation   (same trace)",
        "No <code>wrap_in_context</code> needed.",
    ),
    (
        "Threads, HTTP and messages",
        "Calling another internal service",
        'httpx.post("http://data-extraction.ns.svc.cluster.local/api", json=body)',
        "auto:\n  http_clients: [httpx, requests]    # the default",
        "the data-extraction service's spans join trace TXN-1001 and know session_id=TXN-1001",
        "External hosts get <code>traceparent</code> only, never request values.",
    ),
    (
        "Threads, HTTP and messages",
        "Sending a Service Bus message to another service",
        "sender.send_messages(ServiceBusMessage(json.dumps(body)))",
        "auto:\n  servicebus: true    # the default",
        "the consumer's use_case.request continues the same trace (it uses context_from: {from_arg: application_properties})",
        "The trace travels inside <code>application_properties</code>.",
    ),
    (
        "Shared settings",
        "The same setting for every tool",
        "",
        "defaults:\n  tool: {authorization_decision: not_evaluated}",
        "every tool.call  authorization_decision=not_evaluated   (unless the entry sets its own)",
        "An entry's own value still wins.",
    ),
]


def s_recipes() -> str:
    out = [
        glance(
            "Ready-made answers for the common situations in lc-workability.",
            "Each recipe: the code, the YAML, what you see. Check any of them with <code>gernas config explain &lt;name&gt;</code>.",
        )
    ]
    group = None
    for i, (grp, title, py, yml, shown, text) in enumerate(RECIPES, 1):
        if grp != group:
            out.append(f"<h3>{e(grp)}</h3>")
            group = grp
        out.append(f'<div class="recipe"><h4>{i}. {e(title)}</h4>')
        if py:
            out.append(code(py))
        out.append(code(yml, "yaml", validate=True))
        out.append(see(shown))
        out.append(f"<p>{text}</p></div>")
    return "".join(out)


def s_helpers() -> str:
    helpers = [
        (
            "gernas.record_retry()",
            "count a retry inside <b>your own</b> retry loop.",
            "retry rate is a KPI; the SDK cannot see your loop.",
            "for attempt in range(1, max_retries + 1):       # utils/data_extraction_client.py\n    if attempt > 1:\n        gernas.record_retry()\n    response = client.post(url, json=body)",
            "agent.run  lc_report_generation  retry_count=2",
        ),
        (
            'gernas.set_termination_reason("error")',
            "mark the current agent run as failed when your code <b>catches</b> the error itself.",
            "a caught exception is invisible to the SDK; without this the run looks successful.",
            "try:\n    extract_report(data)\nexcept ExtractionError:\n    gernas.set_termination_reason(\"error\")\n    return fallback_report()",
            "agent.run  fsk_report_extraction  termination_reason=error",
        ),
        (
            'gernas.record_evaluation("groundedness", 0.9)',
            "record a quality score between 0 and 1 for the current agent run.",
            "feeds quality dashboards. Metrics: " + ", ".join(c(m) for m in EVALUATION_METRICS) + ".",
            'score = judge(report)\ngernas.record_evaluation("groundedness", score)',
            "evaluation.score  evaluation_metric=groundedness  evaluation_score=0.9",
        ),
        (
            "gernas.mark_fallback()",
            "mark the current call as answered by a backup (fallback) model or tool.",
            "fallback rate is a KPI.",
            '@gernas.trace("lc_summary_model")\ndef call_summary_model(prompt):\n    try:\n        return call_primary(prompt)\n    except RateLimitError:\n        gernas.mark_fallback()            # marks this call\n        return call_backup(prompt)',
            "llm.call  lc_summary_model  fallback_used=true   (and the fallback counter goes up)",
        ),
        (
            "gernas.correlation()",
            "get the trace id and request ids for your own log lines.",
            "lets you jump from a log line to the trace.",
            'logger.info("compliance done", extra=gernas.correlation())',
            "{'trace_id': '0b16b51d…', 'span_id': '9b0b48f5…', 'agent_id': 'lc_compliance',\n 'agent_run_id': 'run_bd75…', 'session_id': 'TXN-1001', 'task_id': 'TXN-1001'}",
        ),
        (
            "gernas.complete_hitl(ticket_id, outcome)",
            "close a human approval later, when the person decides.",
            "the approval span measures how long the person took.",
            'gernas.complete_hitl("W-17", "approved")     # approved | rejected | changed | timed_out',
            "hitl.approval  hitl_ticket_id=W-17  hitl_outcome=approved",
        ),
        (
            "gernas.annotate({...})",
            "set one extra registered value on the current span.",
            "for the rare value no YAML key covers.",
            "gernas.annotate({gernas.Ctx.COMPUTE_UNITS: 3})",
            "the current span: gernas.compute_units=3",
        ),
    ]
    out = [
        glance(
            "In lc-workability, the only telemetry code left is <code>record_retry()</code>.",
            "Use these only when the YAML cannot know something: your own loop, an error you caught, a score you computed.",
        )
    ]
    for name, one, why, py, shown in helpers:
        out.append(idea(c(name), one, why, code(py), see(shown)))
    return "".join(out)


# ── Part C - Run, check and operate ──────────────────────────────────────────


def s_config() -> str:
    envs = [
        (
            "Your laptop",
            "nothing to set. The data goes to a file.",
            "you can see every span without any infrastructure.",
            "python bus.py                         # exporter: ${GERNAS_EXPORTER:-jsonl}\n$env:GERNAS_EXPORTER=\"console\"        # or: print every span to the screen",
            "logs/telemetry.jsonl  - one JSON line per span",
        ),
        (
            "AKS, through the node agent",
            "send to the Collector agent running on your node.",
            "this is the normal production path.",
            "GERNAS_ENVIRONMENT=prod\nGERNAS_EXPORTER=otlp\nGERNAS_OTLP_TRANSPORT=http\nGERNAS_OTLP_ENDPOINT=http://gernas-otel-agent.<agent-namespace>.svc.cluster.local:4318",
            "$ gernas doctor\n[PASS] collector      gernas-otel-agent:4318 reachable\n[PASS] export         test span accepted",
        ),
        (
            "Directly through the APIM edge",
            "send over HTTPS to APIM with a subscription key.",
            "for apps outside the clusters that have a node agent.",
            "GERNAS_EXPORTER=otlp\nGERNAS_OTLP_TRANSPORT=http\nGERNAS_OTLP_ENDPOINT=https://<apim>/otlp\nGERNAS_OTLP_HEADERS=Ocp-Apim-Subscription-Key=<key>     # secret",
            "HTTP 200 from APIM  (401 = wrong key, 500 + activityId = APIM side)",
        ),
        (
            "Opik directly (no Collector)",
            "write a file and also send LLM traces straight to Opik.",
            "quick LLM debugging on a laptop.",
            "GERNAS_EXPORTER=jsonl\nOPIK_ENABLED=true\nOPIK_API_KEY=<key>\nOPIK_SITE_URL=<url>\nOPIK_WORKSPACE_NAME=<workspace>",
            "the trace for TXN-1001 appears in your Opik project",
        ),
        (
            "Recording the user",
            "set the key used to make the one-way user token.",
            "without it <b>no</b> user identity is recorded at all.",
            "GERNAS_USER_TOKEN_KEY=<secret from Key Vault>",
            "tokenized_user_id=93bc243ab9fbad0d…   on every span after the user is known",
        ),
        (
            "Switch telemetry off",
            "the SDK does nothing at all.",
            "an emergency switch that needs no code change.",
            "GERNAS_ENABLED=false",
            "no spans, no connections; your functions run exactly as without the SDK",
        ),
    ]
    out = [
        glance(
            "<code>gernas.yaml</code> holds the facts. Environment variables hold per-environment values and <b>every secret</b>.",
            "Six typical set-ups below. The full list of variables is in <a href=\"#env\">appendix A2</a>.",
        )
    ]
    for title, one, why, env, shown in envs:
        out.append(idea(title, one, why, code(env, "shell"), see(shown)))
    out.append("<h3>A Helm values.yaml for lc-workability</h3>")
    out.append(
        code(
            "env:\n  - name: GERNAS_ENVIRONMENT\n    value: \"prod\"\n  - name: GERNAS_EXPORTER\n    value: \"otlp\"\n  - name: GERNAS_OTLP_TRANSPORT\n    value: \"http\"                 # the node agent receives OTLP/HTTP on 4318\n  - name: GERNAS_OTLP_ENDPOINT\n    value: \"http://gernas-otel-agent.<agent-namespace>.svc.cluster.local:4318\"\nenvFrom:\n  - secretRef:\n      name: lc-workability-secret   # GERNAS_USER_TOKEN_KEY, GERNAS_OTLP_HEADERS, …",
            "yaml",
        )
    )
    return "".join(out)


def s_cli() -> str:
    cmds = [
        (
            "gernas",
            "open the guided menu. This is the entry point for someone who installed the package and has no "
            "README: it shows whether <code>gernas.yaml</code> exists and is valid, and offers the next "
            "action. Option 1 asks four questions — framework, destination, identity, model SDKs — and writes "
            "a file that only contains what applies; an adapter profile writes no component sections "
            "unless you decorated a function yourself.",
            "  gernas 0.5.0 · C:\\work\\lc-workability\n"
            "  gernas.yaml: found (.\\gernas.yaml) · valid · exporter otlp · telemetry ON\n\n"
            "  What do you want to do?\n\n"
            "   1  Set up telemetry for this project      a few questions, then gernas.yaml\n"
            "   2  Check my setup                         code + gernas.yaml together\n"
            "   …\n"
            "   0  Quit",
        ),
        (
            "gernas init . --template",
            "start a new <code>gernas.yaml</code> from the commented template.",
            "created .\\gernas.yaml from the commented template\nnext: fill in application:, keep only the sections you use, rename entries to your function names,\n      then run `gernas config check .`",
        ),
        (
            "gernas init .",
            "start a new <code>gernas.yaml</code> by scanning your <code>@gernas.trace</code> functions. Every guess is marked <code># TODO: check</code>.",
            "created .\\gernas.yaml (2 use_cases, 1 embeddings, 3 retrievers, 5 steps, 10 documents, 2 tools, 1 agents)\n"
            "next: review every 'TODO: check', then run `gernas config check .`\n\n"
            "(real output for lc-workability: names like lc_document_extraction are guessed as documents,\n"
            " but they are agents - this is why every guess says TODO: check. The template is often faster.)",
        ),
        (
            "gernas config validate gernas.yaml",
            "check the file on its own.",
            "  tools.lc_dense_retrieval.top_k: unknown attribute for a tool entry (it belongs under retrievers)\nRESULT: FAIL (1 problem(s))",
        ),
        (
            "gernas config check .",
            "check the code <b>and</b> the file together. Put it in CI.",
            "  ERROR   inference/x.py:72: 'lc_complaince' is not in gernas.yaml (did you mean 'lc_compliance'?) - it would run untraced\n"
            "  WARNING gernas.yaml: 'old_tool' is declared but no @gernas.trace uses it\n"
            "RESULT: FAIL (25 decorated function(s), 1 error(s), 1 warning(s); ./gernas.yaml)",
        ),
        (
            "gernas config coverage",
            "see which dashboard panels your configuration fills, and what to add for the rest. "
            "Writes <code>coverage-report.md</code> next to the config.",
            "dashboard coverage  ./gernas.yaml\n"
            "  [OK     ] Identity                    all five values set\n"
            "  [PARTIAL] Cost                        model calls are traced but cost is null\n"
            "  [MISSING] Retrieval quality           no retrievers: entry\n"
            "  …\n"
            "  9 of 11 areas covered — 1 missing, 1 partial\n\n"
            "  wrote ./coverage-report.md",
        ),
        (
            "gernas config schema",
            "write <code>gernas.schema.json</code> and point <code>gernas.yaml</code> at it, so the editor "
            "autocompletes every key and flags a typo before the SDK sees it.",
            "  wrote ./gernas.schema.json\n  added the $schema line to ./gernas.yaml",
        ),
        (
            "gernas instrument .",
            "propose <code>@gernas.trace</code> for the entry points, show the diff, and write only after you "
            "say yes. The decorator goes below an existing route decorator, which is what FastAPI needs.",
            "--- app.py\n+++ app.py\n@@ -1,3 +1,6 @@\n+import gernas\n+\n+@gernas.trace\n"
            " def handle_message(message):\n     return {}\n\n"
            "  apply to app.py (handle_message)? [y/N]:",
        ),
        (
            "gernas config explain appian_callback_post",
            "see what one function will record and where each value comes from.",
            "appian_callback_post -> tool.call  [tool]  (gernas.yaml)\n  values:\n    tool_type: 'api'   <- tools.appian_callback_post\n"
            "    authorization_decision: 'not_evaluated'   <- tools.appian_callback_post\n  rules:\n"
            "    failed_when: {'field': 'status_code', 'gte': 500}   <- tools.appian_callback_post\n  required attributes:\n"
            "    gernas.tool_id: worked out by the SDK\n    gernas.tool_type: from the file\n    gernas.authorization_decision: from the file",
        ),
        (
            "gernas config show gernas.yaml",
            "print the values the SDK will use, after environment variables, and the kind of every entry.",
            "source: gernas.yaml\napplication:\n  service_name: lc-workability-sname\n  service_version: 0.0.0\n  application_id: trade-document-processing\n  …\ncomponents:\n"
            "  appian_callback_post [tool] tool_type=api, authorization_decision=not_evaluated, failed_when={'field': 'status_code', 'gte': 500}\n  …",
        ),
        (
            "gernas doctor",
            "check the set-up end to end: file, Collector, a test span.",
            "[PASS] configuration  valid from ./gernas.yaml (service 'lc-workability-sname', exporter otlp)\n[PASS] collector      otel-agent:4318 reachable in 2.1 ms\n"
            "[PASS] export         test span accepted\n[PASS] context        12/12 context fields present\nRESULT: PASS",
        ),
        (
            "gernas conformance --file spans.json",
            "check exported spans against the naming rules (CI on Collector output).",
            "spans checked: 40  gernas spans: 40\noperations: agent.run=10, llm.call=14, retrieval.search=2, tool.call=8, use_case.request=1, …\nRESULT: PASS",
        ),
    ]
    out = [glance("One command to remember: <code>gernas</code> opens the menu and shows the next step. The others are for scripts and CI — <code>init</code> once, <code>check</code> and <code>explain</code> every day, <code>doctor</code> when data does not arrive.")]
    for cmd, when, output in cmds:
        out.append(f'<div class="idea"><h4>{c(cmd)}</h4><p><span class="tag one">Use it to</span> {when}</p>{code(cmd, "shell")}{see(output)}</div>')
    out.append("<p>All <code>gernas config</code> sub-commands (generated from the code):</p>" + config_commands_table())
    out.append(note("Every command exits with code 1 when something is wrong, so it can fail a pipeline.", "info"))
    return "".join(out)


def s_testing() -> str:
    test = '''
# lc-workability/tests/test_telemetry.py
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
import gernas
from gernas import Ctx, settings
from gernas.config import GernasConfig

EXPORTER = InMemorySpanExporter()                                    # 1
gernas.init_gernas(GernasConfig("lc-workability", "lc-workability-ucid", "trade-document-processing",
                                "trade_finance", "dev", exporter="off"), span_exporter=EXPORTER)
settings.set_catalogue(settings.load("gernas.yaml"))                 # 2

from bus import handle_message                                       # 3

def test_one_message_is_one_trace():
    handle_message({"transactionId": "TXN-1", "request_data": {"requested_process": "doc_check"}}, None, {})
    spans = EXPORTER.get_finished_spans()                            # 4
    root = next(s for s in spans if s.name == "use_case.request")
    assert root.attributes[Ctx.SESSION_ID] == "TXN-1"                # 5
    assert len({s.context.trace_id for s in spans}) == 1             # 6
'''
    return (
        glance(
            "Look at spans locally with the jsonl file.",
            "Assert spans in unit tests with an in-memory exporter.",
            "Fail CI on configuration mistakes with <code>gernas config check .</code> and <code>GERNAS_STRICT=true</code>.",
        )
        + "<h3>Look at spans on your laptop</h3>"
        + code("python bus.py\nGet-Content logs\\telemetry.jsonl -Tail 3", "shell")
        + see('{"signal": "span", "data": {"name": "use_case.request", "attributes": {"gernas.session_id": "TXN-1001", "gernas.request_type": "doc_check", ...}}}')
        + "<h3>A unit test</h3>"
        + code(test)
        + "<p>What each numbered line does:</p><ol>"
        "<li>Keep spans in memory instead of sending them.</li>"
        "<li>Load your <b>real</b> <code>gernas.yaml</code>, so the test checks the same file production uses.</li>"
        "<li>Import your code after the SDK is set up.</li>"
        "<li>Get every span the call produced.</li>"
        "<li>The transaction id reached the root span.</li>"
        "<li>All spans belong to one trace.</li></ol>"
        + see("$ pytest tests/test_telemetry.py -q\n1 passed", "You should see")
        + "<h3>In CI</h3>"
        + code("gernas config check .          # fails on unknown names, unused entries, bad keys\n$env:GERNAS_STRICT=\"true\"      # runtime warnings become errors in the test job\npytest", "shell")
    )


def s_recorded() -> str:
    explain = [
        ["business_domain, use_case_id, application_id, environment", "<b>who</b> &mdash; the envelope, on every span", "filter all spans of lc-workability in prod"],
        ["operation", "<b>what kind</b> of span", "<code>tool.call</code>"],
        ["session_id, task_id, channel, tokenized_user_id", "<b>which request</b> and who asked (as a token)", "find everything for TXN-1001"],
        ["tool_id, tool_type", "<b>which</b> tool", "<code>appian_callback_post</code>, an API"],
        ["authorization_decision", "was access checked? (<code>not_evaluated</code> = this tool does not check)", "security reviews"],
        ["request_size_bytes, response_size_bytes", "<b>how big</b> the payloads were &mdash; never the payload itself", "spot unusually large calls"],
        ["execution_status, error_category", "<b>did it work</b>, and if not, why (here: the dependency returned 5xx)", "error rate per dependency"],
    ]
    kpis = [
        ["How many requests succeed?", "Task success rate", "<code>gernas.use_case.requests</code> by <code>business_outcome</code>"],
        ["How much does one successful LC check cost?", "Cost per successful task", "<code>gernas.llm.estimated_cost</code> / successful use cases"],
        ["Which agent fails, times out or is blocked by policy?", "Agent success / timeout / policy-block rate", "<code>gernas.agent.runs</code> by <code>termination_reason</code>"],
        ["Do agents loop or take too many steps?", "Steps per run, loop rate, retry rate", "<code>gernas.agent.steps</code>, <code>gernas.agent.loops</code>, <code>gernas.agent.retries</code>"],
        ["Is the model slow, failing or rate-limited?", "Model latency, errors, rate limits, time to first token", "<code>gernas.llm.duration</code>, <code>gernas.llm.calls</code> by <code>error_category</code>, <code>gernas.llm.ttft</code>"],
        ["How often does a search find nothing?", "Empty retrieval rate", "<code>gernas.retrieval.calls</code> by <code>empty_result</code>"],
        ["How often do people have to step in?", "Human intervention rate", "<code>gernas.hitl.interventions</code> / agent runs"],
    ]
    return (
        glance(
            "Each span carries ids, types, durations, status, counts and sizes.",
            "Never prompts, answers, payloads, documents or raw user ids.",
            "Metrics are counted at the same time, for dashboards and KPIs.",
        )
        + "<h3>One real span, explained</h3>"
        "<p>This span came from the lc-workability Appian callback that got HTTP 503 (produced by the SDK from the real <code>gernas.yaml</code>):</p>"
        + code(LC_SPAN, "json")
        + table(["Fields", "Tell you", "Use it to"], [[", ".join(c(x.strip()) for x in a.split(",")), b, d] for a, b, d in explain])
        + "<h3>KPIs you can build</h3>"
        + table(["Question it answers", "KPI", "From"], kpis)
        + "<p>Every span type, metric and attribute is listed in <a href=\"#ref-spans\">appendix A3</a>, <a href=\"#ref-metrics\">A4</a> and <a href=\"#ref-attributes\">A5</a>.</p>"
    )


_SCRUB_EXAMPLES = [
    ("Bearer token", "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abc"),
    ("key=value secret", "api_key=abc123 password: hunter2"),
    ("Provider API key", "sk-proj-AbCdEfGhIjKlMnOpQrSt"),
    ("Emirates ID", "784-1990-1234567-1"),
    ("IBAN (UAE)", "AE07 0331 2345 6789 0123 456"),
    ("Card number (PCI, Luhn-checked)", "card 4111 1111 1111 1111"),
    ("E-mail", "ali@example.com"),
    ("Phone", "call +971 50 123 4567"),
    ("UK NI number", "AB 12 34 56 C"),
    ("Long digit run, e.g. an account number (masked by the first matching pattern)", "acct 12345678901234"),
]


def scrubber_table() -> str:
    from gernas.utils.sanitizer import scrub_pii

    rows = [[e(label), c(text), c(scrub_pii(text))] for label, text in _SCRUB_EXAMPLES]
    return table(["Pattern", "Example in", "Example out"], rows)


def token_example() -> str:
    from gernas.context import tokenize_user_id

    key = "example-key"
    a, b, other = tokenize_user_id("u123", key), tokenize_user_id("u123", key), tokenize_user_id("u456", key)
    return see(
        f'tokenize("u123")  ->  {a[:24]}…\ntokenize("u123")  ->  {b[:24]}…   (same user, same token: you can count and group)\n'
        f'tokenize("u456")  ->  {other[:24]}…   (another user, another token)\nthere is no function that turns {a[:12]}… back into u123',
        "Produced by the real tokenizer (key \"example-key\")",
    )


def s_privacy() -> str:
    never = [
        ["Prompts, model answers, system instructions", "the LC text sent to gpt-41", "<code>token_input=1830</code>"],
        ["Payloads of API calls", "the JSON posted to Appian", "<code>request_size_bytes=57</code>"],
        ["Search queries and retrieved documents", "the trade-rule query and the UCP600 text", "<code>result_count=2</code>, <code>source_id=UCP600-14d</code>"],
        ["Document content, file names, paths", "<code>bill_of_lading_TXN-1001.pdf</code>", "<code>document_type=bill_of_lading</code>"],
        ["Raw user ids", "<code>u123</code>", "<code>tokenized_user_id=93bc…</code>"],
        ["Approver identities", "the trade officer's name", "<code>hitl_approver_role=trade_officer</code>"],
        ["Secrets", "API keys, connection strings", "nothing &mdash; refused in the file, scrubbed in values"],
    ]
    return (
        glance(
            "The SDK records <b>facts about</b> the work, never the work itself.",
            "Private values are removed in the SDK <b>and again</b> in the Collector.",
            "A user id becomes a one-way token that cannot be turned back.",
        )
        + "<h3>Never collected &mdash; and what is stored instead</h3>"
        + table(["Never collected", "Example (lc-workability)", "Stored instead"], never)
        + "<h3>Five layers of protection</h3>"
        + flow(
            "<b>1. Design</b><br><small>decorators never<br>read payloads</small>",
            "<b>2. User id</b><br><small>one-way token</small>",
            "<b>3. Every value</b><br><small>denylist, PII scrub,<br>1024-char cap</small>",
            "<b>4. Errors, logs</b><br><small>PII scrubbed</small>",
            "<b>5. Collector</b><br><small>denylist, allow-list,<br>masking again</small>",
        )
        + table(
            ["#", "Where", "What it does"],
            [
                ["1", "SDK design", "Decorators never read payloads. Only counts, ids, fixed lists of values and sizes are written."],
                ["2", "SDK &mdash; identity", "<code>user_id</code> &rarr; <code>tokenized_user_id</code> (HMAC-SHA256 with <code>GERNAS_USER_TOKEN_KEY</code>). Without the key, no identity is recorded."],
                ["3", "SDK &mdash; every value written", "Your optional hook (<code>gernas.set_redaction_hook</code>) &rarr; forbidden keys dropped (<code>gen_ai.prompt</code>, <code>gen_ai.completion</code>, <code>enduser.id</code>, …) &rarr; free text PII-scrubbed &rarr; values cut at 1024 characters. Each change sets <code>gernas.redaction_applied</code>."],
                ["4", "SDK &mdash; errors and logs", "Exception messages, stack traces and forwarded log lines are PII-scrubbed."],
                ["5", "Collector", "Deletes the forbidden keys again, keeps only allowed attributes (everything else is dropped), and masks Emirates IDs, IBANs, card numbers, tokens and keys before ADX / Opik."],
            ],
        )
        + note(
            "At the Collector, all three signals lose the denylisted keys. <b>Traces</b> and <b>logs</b> also go through the allow-list "
            "(everything not listed is deleted) and the value masks; <b>metrics</b> get the value masks but keep all their dimensions, so "
            "dashboards do not break. The Collector masks Emirates IDs, IBANs, card-like numbers, bearer tokens and API keys; e-mail and "
            "phone numbers are masked by the SDK (layer 3).",
            "info",
        )
        + "<h3>What the scrubber replaces</h3><p>Real outputs of the SDK's scrubber:</p>"
        + scrubber_table()
        + note("Trace ids, span ids and <code>agent_run_id</code> values are left intact &mdash; the patterns skip identifiers.", "info")
        + "<h3>Can a tokenized user id be turned back into the user id?</h3>"
        "<p><b>No.</b> HMAC-SHA256 only works one way. Whoever holds <code>GERNAS_USER_TOKEN_KEY</code> can compute the token of a <b>known</b> "
        "user id and search for it. Nobody can turn a token back into an id. Keep the key in Key Vault. Changing the key changes every token.</p>"
        + token_example()
        + "<p>If the business really needs to go from token to user, keep a separate, access-controlled mapping table outside telemetry.</p>"
    )


def s_pipeline() -> str:
    return (
        glance(
            "Your pod &rarr; node agent &rarr; APIM &rarr; gateway &rarr; ADX and Opik.",
            "Each hop cleans or protects the data. Your app never waits for any of them.",
        )
        + flow(
            "<b>App pod</b><br><small>gernas-sdk<br>memory queue</small>",
            "<b>otel-agent</b><br><small>one per node<br>privacy filter<br>disk queue</small>",
            "<b>APIM</b><br><small>subscription key<br>rate limit</small>",
            "<b>otel-gateway</b><br><small>allow-list, masking<br>sampling</small>",
            "<b>ADX</b><br><small>tables</small><br><b>Opik</b><br><small>LLM traces</small>",
        )
        + table(
            ["Component", "What it does, in short", "Where it lives"],
            [
                ["Node agent (<code>gernas-otel-agent</code>)", "Receives data from the pods on its node. Cleans it. Keeps a queue on disk. Sends it over HTTPS to APIM.", c("collector/helm/gernas-otel-agent")],
                ["APIM edge", "The only door between application clusters and the telemetry cluster. Checks the subscription key, limits the rate (1200 requests/min).", "owned by the APIM team"],
                ["Gateway (<code>gernas-otel-gateway</code>)", "Cleans again, keeps only allowed fields, masks values, keeps all errors and a sample of the rest, then sends to ADX and Opik.", c("collector/helm/gernas-otel-gateway")],
                ["ADX", "Stores traces, metrics and logs for dashboards and KPIs.", "Azure Data Explorer"],
                ["Opik", "A view made for LLM calls. The gateway renames a few fields for it.", "Opik"],
            ],
        )
        + "<h3>Example: find lc-workability's agent runs in ADX</h3>"
        + code('OTELTraces\n| where TraceAttributes["gernas.use_case_id"] == "lc-workability-ucid"\n| where SpanName == "agent.run"\n| summarize runs = count() by tostring(TraceAttributes["gernas.agent_id"])', "text")
        + see("lc_compliance           412\nlc_trade_rule           398\nlc_report_generation    120\n…", "You see (example numbers)")
        + "<p>Field names Opik expects (renamed by the gateway, traces only):</p>"
        + table(
            ["Gernas attribute", "Opik attribute"],
            [
                [c("gernas.model_id"), c("gen_ai.request.model")],
                [c("gernas.provider"), c("gen_ai.provider.name")],
                [c("gernas.token_input"), c("gen_ai.usage.input_tokens")],
                [c("gernas.token_output"), c("gen_ai.usage.output_tokens")],
                [c("gernas.session_id"), c("thread_id")],
            ],
        )
        + "<h3>When can data be lost?</h3>"
        + table(
            ["What happens", "Example", "How much is lost", "Watch"],
            [
                ["The pod is killed before it sends", "AKS kills lc-workability during a deploy", "up to ~5 s of spans (a normal stop sends everything)", c("gernas.sdk.dropped_spans")],
                ["The Collector is down", "the node agent restarts", "that batch (&le; 512 spans); your app keeps working", c("gernas.sdk.dropped_spans")],
                ["The node is replaced", "AKS upgrades the node pool", "what was still queued on that node's disk", "agent queue size"],
                ["The gateway restarts", "a gateway rollout", "&le; 10 s of traces waiting for the sampling decision", c("otelcol_processor_refused_spans")],
                ["ADX is unreachable for long", "ADX outage &gt; 10 minutes", "data older than 10 minutes / above 5000 batches", c("otelcol_exporter_send_failed_spans")],
            ],
        )
        + details(
            "Deploying the Collector (for the platform team)",
            code(
                "helm upgrade --install gernas-otel-gateway collector/helm/gernas-otel-gateway -n gernas-telemetry-ns -f collector/helm/gernas-otel-gateway/values-dev.yaml\n"
                "helm upgrade --install gernas-otel-agent   collector/helm/gernas-otel-agent   -n <agent-namespace>    -f collector/helm/gernas-otel-agent/values-dev.yaml\n"
                "python collector/scripts/check-helm-chart.py      # the chart config matches collector/otel-collector-config.yaml\n"
                "python registry/generate.py --check               # the allow-/denylist blocks match the registry",
                "shell",
            )
            + "<p>Local pipeline for development: <code>python scripts/run_collector.py</code> runs a Collector that writes to files.</p>",
        )
    )


def s_frameworks() -> str:
    rows = [
        ["Azure OpenAI / OpenAI / Anthropic / Bedrock SDK", "nothing (<code>auto.llm_clients</code>)", "<code>llm.call</code> per call, with tokens"],
        ["FastAPI / Starlette", "nothing (<code>auto.asgi</code>)", "one HTTP span per request; your use case span under it"],
        ["Azure Service Bus", "nothing for senders (<code>auto.servicebus</code>); consumers: <code>context_from: {from_arg: application_properties}</code>", "the consumer continues the sender's trace"],
        ["Microsoft Agent Framework", c('Agent(client, middleware=gernas.track_agent_framework("lc_compliance", agent_type="worker", provider="azure_openai"))'), "<code>agent.run</code>, <code>llm.call</code>, <code>tool.call</code>"],
        ["LangChain", c('chain = gernas.track_langchain(chain, agent_id="lc_trade_rule", agent_type="worker")'), "<code>agent.run</code> with its LLM and tool calls"],
        ["LangGraph", c('graph = gernas.track_langgraph(builder.compile(), agent_id="lc_report_generation", agent_type="orchestrator")'), "<code>agent.run</code> + one <code>agent.step</code> per node"],
        ["MCP server (fastmcp)", c('mcp.add_middleware(GernasFastMCPMiddleware("lc_mcp"))') + " from <code>gernas.adapters.mcp</code>", "<code>tool.call</code> per MCP tool"],
        ["A2A client", c("A2AAgent(..., auth_interceptor=GernasA2AInterceptor())") + " from <code>gernas.adapters.a2a</code>", "the remote agent joins the trace"],
        ["Any other ASGI app", c("app = GernasASGIMiddleware(app)"), "one HTTP span per request"],
    ]
    return (
        glance("Most frameworks need nothing. A few need one line, and that line is part of building the framework object, not telemetry code around your logic.")
        + table(["Framework", "What you write", "What you get"], rows)
        + "<p><b>Example &mdash; a LangGraph version of the report orchestrator:</b></p>"
        + code('graph = gernas.track_langgraph(builder.compile(), agent_id="lc_report_generation", agent_type="orchestrator")\nresult = graph.invoke({"transaction_id": "TXN-1001"})')
        + see("agent.run  lc_report_generation  agent_type=orchestrator  framework=langgraph\n├─ agent.step  extract_documents\n├─ agent.step  check_compliance\n│  └─ llm.call  azure_openai\n└─ agent.step  build_report")
        + note("Put <code>@gernas.trace</code> on your own functions around these as usual.", "info")
    )


def s_trouble() -> str:
    problems = [
        (
            "gernas: lc_complaince — not in the config file and no kind= was given — the function runs untraced",
            "the name is not in <code>gernas.yaml</code> &mdash; usually a typo.",
            "gernas config check .     # lists every missing name with 'did you mean'",
        ),
        (
            "every function warns \"not in the config file\"",
            "the SDK did not find <code>gernas.yaml</code> at all.",
            "run from the folder that has gernas.yaml, or:\nGERNAS_CONFIG_PATH=/app/gernas.yaml",
        ),
        (
            "gernas: telemetry is off — Invalid Gernas config …",
            "the file has a mistake. Your app still runs, but untraced.",
            "gernas config validate gernas.yaml",
        ),
        (
            "tools.lc_dense_retrieval.top_k: unknown attribute for a tool entry (it belongs under retrievers)",
            "each section accepts only its own keys.",
            "move the entry under retrievers:",
        ),
        (
            "use_cases.handle_message.transaction_id: request context must be known when the call starts — use from_arg",
            "request values cannot come from the result: the call has already started.",
            "transaction_id: {from_arg: message.transactionId}",
        ),
        (
            "not valid YAML: while parsing a flow mapping",
            "an unquoted <code>${VAR}</code> inside <code>{ … }</code>.",
            "default: \"${TRADE_INDEX:-trade-index}\"",
        ),
        (
            "a value is missing on the span",
            "the <code>from_arg</code> path does not match the argument.",
            "gernas config explain handle_message     # shows the path it reads",
        ),
        (
            "no tokenized_user_id on any span",
            "<code>GERNAS_USER_TOKEN_KEY</code> is not set.",
            "set it from Key Vault in the Helm secret",
        ),
        (
            "APIM returns 401",
            "missing or wrong subscription key.",
            "GERNAS_OTLP_HEADERS=Ocp-Apim-Subscription-Key=<key>",
        ),
        (
            "APIM returns 500 with an activityId",
            "a problem inside APIM or behind it, not in the SDK.",
            "give the activityId to the APIM team; they look it up in the gateway logs",
        ),
        (
            "gernas.sdk.dropped_spans keeps growing",
            "the Collector cannot be reached or its queue is full.",
            "gernas doctor     # then check the endpoint and the agent pods",
        ),
    ]
    out = [glance("Find the message you see. Each one has the reason and the exact fix.")]
    for seen, why, fix in problems:
        out.append(
            f'<div class="idea">{see(seen, "You see")}<p><span class="tag why">Why</span> {why}</p>'
            f'<div class="lbl">Fix</div>{code(fix, "shell")}</div>'
        )
    return "".join(out)


def s_older() -> str:
    pairs = [
        ["@gernas.trace_use_case(request_type=...)", "use_cases: {x: {request_type: ...}}"],
        ['@gernas.trace_agent("x", agent_type="worker")', "agents: {x: {agent_type: worker}}"],
        ['@gernas.trace_step("x", step_type="validation")', "steps: {x: {step_type: validation}}"],
        ["@gernas.trace_planning(...)", "planning: {x: {}}"],
        ['@gernas.trace_delegation("child")', "delegations: {x: {child_agent_id: child}}"],
        ['@gernas.trace_llm(model_id=..., provider="azure_openai")', "nothing for SDK clients; llms: {x: {provider: azure_openai, model_id: ...}}"],
        ["@gernas.trace_embedding(...)", "embeddings: {x: {provider: ..., model_id: ...}}"],
        ['@gernas.trace_tool("x", tool_type="api")', "tools: {x: {tool_type: api}}"],
        ["@gernas.trace_retrieval(index_id=..., results_from=lambda ...)", "retrievers: {x: {index_id: ..., score_field: ...}}"],
        ['@gernas.trace_memory("read")', "memory: {x: {memory_operation: read}}"],
        ['@gernas.trace_guardrail("P-1", decision_from=lambda ...)', "guardrails: {x: {policy_id: P-1, deny_when: {...}}}"],
        ["@gernas.trace_content_safety(...)", "content_safety: {x: {safety_category: ..., blocked_when: {...}}}"],
        ['@gernas.trace_document("invoice", outcome_from=...)', "documents: {x: {document_type: invoice, status_field: status}}"],
        ['@gernas.trace_hitl("approve")', "hitl: {x: {}}"],
        ["with gernas.request_context(session_id=...)", "transaction_id / channel / user_id: {from_arg: ...} on an entry"],
        ["gernas.wrap_in_context(fn) / gernas_task(coro)", "auto.threads (asyncio tasks already inherit context)"],
        ["failure_from=gernas.failed_when(...) / failed_on_http_status()", "failed_when: {field: ..., equals / gte: ...}"],
        ["gernas.init_gernas() / gernas.configure(path)", "nothing (auto-start); still available for explicit control"],
        ["gernas.configure_asgi_app(app) / middleware", "nothing for FastAPI / Starlette (auto.asgi: true)"],
        ["httpx / requests event hooks injecting traceparent", "nothing (auto.http_clients)"],
        ["inject trace context into Service Bus messages by hand", "nothing (auto.servicebus: true)"],
    ]
    return (
        glance(
            "The 15 older per-kind decorators (<code>@gernas.trace_agent</code>, <code>@gernas.trace_tool</code>, …) still work and give the same spans.",
            "All 10 use-case projects in this repository now use <code>@gernas.trace</code> + <code>gernas.yaml</code>. Use that for new code.",
        )
        + "<h3>Example: the Appian callback, old style and new style</h3>"
        + code('@gernas.trace_tool("appian_callback_post", tool_type="api", failure_from=gernas.failed_on_http_status())\ndef post_appian_callback(client, url, payload, headers): ...')
        + code('@gernas.trace("appian_callback_post")\ndef post_appian_callback(client, url, payload, headers): ...')
        + code("tools:\n  appian_callback_post:\n    tool_type: api\n    failed_when: {field: status_code, gte: 500}", "yaml", validate=True)
        + see("both give the same span:  tool.call  tool_id=appian_callback_post  tool_type=api  (5xx -> error)")
        + "<h3>Every older form and its new form</h3>"
        + table(["Older style (code)", "New style (gernas.yaml)"], [[c(a), c(b)] for a, b in pairs], "small")
    )


def s_faq() -> str:
    items = [
        ("Do I need to change my business code?", "No. You add <code>@gernas.trace</code> lines and a <code>gernas.yaml</code>. Return values, exceptions and behaviour stay the same.",
         "@gernas.trace(\"lc_compliance\")     # the only line added to ComplianceAgent\ndef run(self, conversation_id, event, res_trade_rule, key, field_id): ..."),
        ("Does telemetry slow my app?", "Very little: under 0.5 ms per span at p95 (95% of spans). Sending runs in the background.", "a transaction with 40 spans: about 20 ms in total, out of several seconds of LLM time"),
        ("What if the Collector is down?", "Your app keeps working. Batches that cannot be sent are dropped and counted.", "gernas.sdk.dropped_spans = 512   (and the LC check still completes)"),
        ("What if gernas.yaml is wrong?", "At start-up the problems are logged and the app runs untraced. Catch it earlier with <code>gernas config check .</code> in CI.", "gernas: telemetry is off — Invalid Gernas config …"),
        ("Can the tokenized user id be reversed?", "No. See <a href=\"#privacy\">Privacy</a>.", "93bc243a… -> ?   (no way back)"),
        ("Are prompts or answers ever stored?", "No. Not by the SDK, and the Collector deletes those keys again if any other library sends them.", "llm.call  token_input=1830  token_output=212   (counts only)"),
        ("Do async functions, generators and streaming work?", "Yes &mdash; sync, async, generators, async generators and streaming LLM responses.", "@gernas.trace\nasync def submit_lc_check(request): ..."),
        ("Can I still use the older decorators?", "Yes. See <a href=\"#older\">Older decorators</a>.", "@gernas.trace_tool(\"appian_callback_post\", tool_type=\"api\")   # still works"),
        ("How do I switch telemetry off?", "Set one environment variable.", "GERNAS_ENABLED=false"),
        ("Where do the attribute names come from?", "From <code>registry/</code>. Regenerate with <code>python registry/generate.py</code>.", "registry/domains/*.yaml  ->  gernas.Ctx.SESSION_ID == \"gernas.session_id\""),
    ]
    return glance("Short answers, each with an example.") + "".join(details(f"<b>{q}</b>", f"<p>{a}</p>" + see(x, "Example")) for q, a, x in items)


def s_decisions() -> str:
    rows = [
        ["1", "Use plain OpenTelemetry", "No vendor lock-in. We own every span we send."],
        ["2", "Decorators are the interface", "Telemetry sits on the edge of a function, never inside your business logic."],
        ["3", "Send once, fan out in the Collector", "The app sends one stream. The gateway sends it on to ADX and Opik."],
        ["4", "Spans always end", "Even on errors, cancellation or a generator that stops early, the span is closed."],
        ["5", "One registry of names, generated into code", "One YAML list of names produces the Python constants, the Collector's allow-list and the tables in this guide. They cannot disagree."],
        ["6", "Improve the existing SDK", "One SDK for everyone, not a rewrite."],
        ["7", "One shape for every framework", "MAF, LangChain, LangGraph and plain Python give identical spans."],
        ["8", "Node agent &rarr; APIM &rarr; gateway", "Each cluster sends through one secured door to one telemetry cluster."],
        ["9", "A queue on disk, not a database", "Survives restarts and short outages. Where data can be lost is written down (section 17), not hidden."],
        ["10", "YAML + one decorator", "A use case describes facts. The SDK owns every mechanism."],
    ]
    modules = table(
        ["Module", "Job"],
        [
            [c("decorators/trace.py"), "<code>@gernas.trace</code>: name &rarr; kind &rarr; values, request context, sticky context, auto-start."],
            [c("decorators/_core.py"), "One span engine for sync, async, generators and async generators; never lets telemetry break your function."],
            [c("decorators/agent.py, tool.py, llm.py, …"), "What each kind records. Also usable directly as the older <code>@gernas.trace_*</code> decorators."],
            [c("settings.py"), "Loads and validates <code>gernas.yaml</code>; <code>configure()</code>; <code>auto_configure()</code>."],
            [c("declarative.py"), "<code>from_arg</code> / <code>from_result</code> paths and rules (no code from the file is ever run)."],
            [c("context.py"), "Request context, the user token, <code>traceparent</code> and baggage in and out of the process."],
            [c("run_state.py"), "Per-run counters: steps, retries, loops, max steps, termination reason."],
            [c("auto.py"), "Thread, HTTP, Service Bus and FastAPI patches."],
            [c("adapters/patching.py"), "Automatic <code>llm.call</code> / <code>embedding.create</code> for OpenAI, Azure OpenAI, Anthropic, Bedrock (incl. streaming)."],
            [c("adapters/*"), "Agent Framework, LangChain, LangGraph, MCP, A2A, ASGI, httpx, requests, Service Bus."],
            [c("redaction.py, utils/sanitizer.py"), "Denylist, PII and secret scrubbing on every value written."],
            [c("tracer.py, exporters.py, logs.py"), "OpenTelemetry set-up, OTLP / JSONL / console / Opik exporters, Python logging bridge, SDK health metrics."],
            [c("attributes.py"), "Generated from <code>registry/</code>: every attribute, span and metric name (<code>gernas.Ctx</code>, <code>SpanName</code>, <code>Metric</code>)."],
            [c("cli/"), "<code>gernas init | config | doctor | conformance</code>."],
        ],
    )
    return (
        glance("Why the SDK is built the way it is, in plain words.")
        + table(["#", "Decision", "Why"], rows)
        + "<p><b>Example of decision 5:</b> the name <code>gernas.session_id</code> is written once in <code>registry/</code>, and becomes:</p>"
        + see('Python      gernas.Ctx.SESSION_ID == "gernas.session_id"\nCollector   allow-list entry  gernas.session_id\nThis guide  appendix A5 row   gernas.session_id')
        + details("For SDK maintainers: the pieces of the SDK", modules)
    )


# ── Appendix - Reference (generated from the code) ───────────────────────────


def a_keys() -> str:
    return (
        "<p>Every key of every section, generated from the validator. <b>yes</b> = you must set it. <b>auto</b> = the span always has it; "
        "the SDK fills it from the name, the call or the result when you don't. <b>fixed only</b> = cannot be <code>from_arg</code> / "
        "<code>from_result</code>. Request-context keys ("
        + ", ".join(c(k) for k in settings.CONTEXT_KEYS)
        + ", <code>context_from</code>) are allowed in <b>every</b> section.</p>"
        + yaml_keys_tables()
    )


def a_env() -> str:
    return "<p>Every environment variable the SDK reads. <code>*</code> = required, from the file or the environment.</p>" + env_table()


def a_spans() -> str:
    return "<p>Every span the SDK creates and the attributes it always or sometimes has.</p>" + spans_table()


def a_metrics() -> str:
    return "<p>Every metric, its unit and the attributes you can group it by.</p>" + metrics_table()


def a_attributes() -> str:
    return "<p>Every attribute, with its privacy class and how the Collector treats it.</p>" + attributes_table()


def a_template() -> str:
    return (
        "<p>This is <code>src/gernas/gernas.template.yaml</code>, the complete template shipped inside the package. "
        "<code>gernas init . --template</code> copies it whole; <code>gernas</code> and <code>gernas init --preset</code> "
        "write the subset you need from it. Every section, every key and every adapter is here: what it is, whether it "
        "is required, its default and why it matters, plus the table that maps each dashboard panel to the key that "
        "fills it. Commented lines (<code># key: …</code>) are alternatives. A test checks that it mentions every key "
        "the validator accepts.</p>"
        + code((ROOT / "src" / "gernas" / "gernas.template.yaml").read_text(encoding="utf-8"), "yaml", validate=True)
    )


PARTS = {
    "A": "Part A — Understand",
    "B": "Part B — Instrument your use case",
    "C": "Part C — Run, check and operate",
    "R": "Appendix — Reference",
}

SECTIONS: list[tuple[str, str, object, str]] = [
    ("what", "1. What is gernas-sdk", s_what, "A"),
    ("cheat", "2. Cheat sheet", s_cheat, "A"),
    ("words", "3. Words you need", s_words, "A"),
    ("journey", "4. One request, from start to end", s_journey, "A"),
    ("quick", "5. Quick start (7 steps)", s_quick, "B"),
    ("instrument", "6. Instrument a real project", s_instrument, "B"),
    ("yaml", "7. Writing values and rules", s_yaml, "B"),
    ("cards", "8. Every section of gernas.yaml, one card each", s_cards, "B"),
    ("top", "9. The other top-level sections (application, export, auto, …)", s_top, "B"),
    ("recipes", "10. Recipes", s_recipes, "B"),
    ("helpers", "11. The few helpers you may still need", s_helpers, "B"),
    ("config", "12. Running in each environment", s_config, "C"),
    ("cli", "13. Command-line tools", s_cli, "C"),
    ("testing", "14. Testing your instrumentation", s_testing, "C"),
    ("recorded", "15. What gets recorded", s_recorded, "C"),
    ("privacy", "16. Privacy and security", s_privacy, "C"),
    ("pipeline", "17. The pipeline: Collector, APIM, ADX, Opik", s_pipeline, "C"),
    ("frameworks", "18. Frameworks", s_frameworks, "C"),
    ("trouble", "19. Troubleshooting", s_trouble, "C"),
    ("older", "20. Older decorators (still supported)", s_older, "C"),
    ("faq", "21. FAQ", s_faq, "C"),
    ("decisions", "22. Design decisions", s_decisions, "C"),
    ("yaml-keys", "A1. All keys per section", a_keys, "R"),
    ("env", "A2. All environment variables", a_env, "R"),
    ("ref-spans", "A3. All spans", a_spans, "R"),
    ("ref-metrics", "A4. All metrics", a_metrics, "R"),
    ("ref-attributes", "A5. All attributes", a_attributes, "R"),
    ("yaml-template", "A6. The full commented template", a_template, "R"),
]

CSS = """
:root{--bg:#fff;--fg:#1b1f24;--muted:#5b6470;--line:#d9dee5;--accent:#0b5cad;--soft:#f4f7fb;--code:#0f1720;--codefg:#e6edf3}
*{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0;font:15px/1.65 -apple-system,Segoe UI,Roboto,Arial,sans-serif;color:var(--fg);background:var(--bg)}
nav{position:fixed;top:0;left:0;bottom:0;width:300px;overflow:auto;background:var(--soft);border-right:1px solid var(--line);padding:18px 14px}
nav h1{font-size:17px;margin:0 0 4px}nav .ver{color:var(--muted);font-size:12px;margin-bottom:12px}
nav input{width:100%;padding:7px 9px;border:1px solid var(--line);border-radius:6px;margin-bottom:10px}
nav .part{font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);margin:14px 8px 4px;font-weight:600}
nav a{display:block;padding:4px 8px;border-radius:5px;color:var(--fg);text-decoration:none;font-size:14px}
nav a:hover{background:#e3ebf5}nav a.hide{display:none}
main{margin-left:300px;padding:28px 44px 80px;max-width:1180px}
section{border-bottom:1px solid var(--line);padding:8px 0 26px}section.hide{display:none}
.partbanner{margin:34px 0 0;padding:10px 16px;background:#0b5cad10;border-left:5px solid var(--accent);border-radius:6px;font-weight:600;color:var(--accent)}
h2{font-size:24px;margin:26px 0 10px;color:var(--accent)}h3{font-size:18px;margin:24px 0 8px}h4{margin:4px 0 8px;font-size:16px}
a{color:var(--accent)}code{background:#eef2f7;padding:1px 5px;border-radius:4px;font:13px Consolas,Menlo,monospace}
pre.code{position:relative;background:var(--code);color:var(--codefg);padding:14px 16px;border-radius:8px;overflow:auto;font:13px/1.5 Consolas,Menlo,monospace;margin:8px 0}
pre.code code{background:none;padding:0;color:inherit;font:inherit;white-space:pre}
pre.yaml{border-left:4px solid #3fb950}pre.python{border-left:4px solid #58a6ff}pre.shell{border-left:4px solid #d29922}
pre.out{background:#f6f8fa;color:#24292f;border:1px solid var(--line)}pre.out button.copy{background:#d0d7de;color:#24292f}
button.copy{position:absolute;top:6px;right:6px;font-size:11px;padding:2px 8px;border:0;border-radius:4px;background:#30363d;color:#e6edf3;cursor:pointer}
.tw{overflow-x:auto;margin:10px 0}table{border-collapse:collapse;width:100%}th,td{border:1px solid var(--line);padding:6px 9px;text-align:left;vertical-align:top}
th{background:var(--soft)}table.small{font-size:13px}
.note{border-left:4px solid var(--accent);background:var(--soft);padding:10px 14px;border-radius:6px;margin:12px 0}
.note.warn{border-color:#d1242f;background:#fff4f4}.note.info{border-color:#6e7781}
.glance{background:#fffbea;border:1px solid #f0d97a;border-radius:8px;padding:10px 16px;margin:6px 0 16px}.glance ul{margin:4px 0 0;padding-left:20px}
.idea,.step{border:1px solid var(--line);border-radius:10px;padding:14px 18px;margin:14px 0;background:#fff}
.idea p{margin:6px 0}.tag{display:inline-block;font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.04em;padding:1px 8px;border-radius:10px;margin-right:6px}
.tag.one{background:#ddf4ff;color:#0550ae}.tag.why{background:#fff1e5;color:#953800}
.see{margin:8px 0}.lbl{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.04em;color:#57606a;margin:8px 0 2px}
.maybe{display:inline-block;font-size:11px;background:#f3e8ff;color:#6e40c9;border-radius:10px;padding:0 8px;margin-right:4px}
.keys{font-size:13px;color:var(--muted)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:14px}.grid .cell{border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.flow{display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin:16px 0}
.flow .box{border:1px solid var(--accent);background:#eef5fd;border-radius:8px;padding:10px 12px;text-align:center;min-width:120px}
.flow .arrow{font-size:22px;color:var(--accent)}
details{border:1px solid var(--line);border-radius:6px;padding:6px 12px;margin:8px 0}summary{cursor:pointer}
.recipe{border-top:1px dashed var(--line);margin-top:10px}
.nextnav{display:flex;justify-content:space-between;margin-top:18px;font-size:14px}
.hero{background:linear-gradient(90deg,#0b5cad,#2f81f7);color:#fff;padding:22px 26px;border-radius:10px;margin-bottom:10px}
.hero h1{margin:0 0 6px;font-size:28px}.hero p{margin:4px 0}.hero a{color:#fff;text-decoration:underline}
@media print{nav{display:none}main{margin:0}details{display:block}details>*{display:block}button.copy{display:none}.nextnav{display:none}}
@media(max-width:900px){nav{position:static;width:auto;height:auto}main{margin:0;padding:16px}.grid{grid-template-columns:1fr}}
"""

JS = """
document.querySelectorAll('button.copy').forEach(function(b){b.addEventListener('click',function(){
var t=b.parentElement.querySelector('code').innerText;navigator.clipboard.writeText(t).then(function(){b.innerText='copied';setTimeout(function(){b.innerText='copy'},1200)})})});
var q=document.getElementById('q');q.addEventListener('input',function(){var v=q.value.toLowerCase().trim();
document.querySelectorAll('main section').forEach(function(s){var hit=!v||s.innerText.toLowerCase().indexOf(v)>=0;
s.classList.toggle('hide',!hit);var a=document.querySelector('nav a[href="#'+s.id+'"]');if(a)a.classList.toggle('hide',!hit)})});
"""


def render() -> str:
    nav, body, part = [], [], None
    for i, (sid, title, fn, p) in enumerate(SECTIONS):
        if p != part:
            nav.append(f'<div class="part">{e(PARTS[p])}</div>')
            body.append(f'<div class="partbanner">{e(PARTS[p])}</div>')
            part = p
        nav.append(f'<a href="#{sid}">{e(title)}</a>')
        nxt = SECTIONS[i + 1] if i + 1 < len(SECTIONS) else None
        foot = '<div class="nextnav"><a href="#top">&uarr; back to top</a>' + (f'<a href="#{nxt[0]}">Next: {e(nxt[1])} &rarr;</a>' if nxt else "") + "</div>"
        body.append(f'<section id="{sid}" data-part="{p}"><h2>{e(title)}</h2>{fn()}{foot}</section>')
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>gernas-sdk guide</title><style>{CSS}</style></head><body>"
        "<!-- GENERATED by scripts/build_docs.py — edit the script, not this file. -->"
        f'<nav><h1>gernas-sdk guide</h1><div class="ver">SDK {e(__version__)} · registry {e(REGISTRY_VERSION)}</div>'
        f'<input id="q" type="search" placeholder="Search…" aria-label="Search">{"".join(nav)}</nav>'
        '<main><div class="hero" id="top"><h1>gernas-sdk: understand it, then instrument your use case</h1>'
        "<p>One file (<code style=\"background:#ffffff33;color:#fff\">gernas.yaml</code>) and one decorator "
        "(<code style=\"background:#ffffff33;color:#fff\">@gernas.trace</code>). Everything else is done by the SDK.</p>"
        '<p>New here? Read <a href="#what">Part A</a> (10 minutes), then follow the <a href="#quick">Quick start</a>. '
        'Every example uses <b>lc-workability</b>.</p></div>'
        f"{''.join(body)}</main><script>{JS}</script></body></html>\n"
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="build docs/gernas-sdk-guide.html")
    ap.add_argument("--check", action="store_true", help="exit 1 if the HTML is stale")
    args = ap.parse_args()
    text = render()
    current = OUTPUT.read_text(encoding="utf-8") if OUTPUT.exists() else ""
    if args.check:
        if current != text:
            print(f"stale: {OUTPUT.relative_to(ROOT)} (run python scripts/build_docs.py)", file=sys.stderr)
            return 1
        return 0
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {OUTPUT.relative_to(ROOT)} ({len(text) // 1024} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
