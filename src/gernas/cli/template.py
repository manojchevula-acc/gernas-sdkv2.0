"""Builds ``gernas.template.yaml`` — the reference shipped with the package — from :mod:`gernas.keys`.

The per-section key tables come from the same table the loader validates against, so
the reference can never list a key the SDK does not accept (or miss one it does).
``python -m gernas.cli.template`` rewrites the file; ``--check`` fails when it is stale
(tests/unit/test_template.py runs the same comparison).
"""

from __future__ import annotations

import sys
from pathlib import Path

from gernas import keys
from gernas.settings import KIND_OPERATION, SECTIONS

TEMPLATE_PATH = Path(__file__).resolve().parent.parent / ("gernas" + ".template.yaml")

#: the sections the template, the starter and the docs show, in request-flow order. ``context:``
#: is still loaded (a function that learns request values later) but no longer shown:
#: use_cases maps every request value, so it is redundant.
VISIBLE_SECTIONS = (
    "use_cases",
    "agents",
    "planning",
    "steps",
    "delegations",
    "llms",
    "embeddings",
    "tools",
    "retrievers",
    "memory",
    "documents",
    "guardrails",
    "content_safety",
    "hitl",
)

_RULE = "# " + "═" * 79
_THIN = "# " + "─" * 79

_INTRO = """\
# ═══════════════════════════════════════════════════════════════════════════════
#  gernas-telemetry.yaml — the reference. Every key the SDK accepts, and what it does without it.
# ═══════════════════════════════════════════════════════════════════════════════
#
#  You do not copy this file: run `gernas init` in your project — it writes a starter
#  gernas-telemetry.yaml with EXAMPLE entries to rename to your @gernas.trace functions.
#  Come here to look a key up. (Generated from gernas/keys.py — do not edit.)
#
#  WHERE gernas-telemetry.yaml GOES
#    The root of the project — the folder the process runs from (WORKDIR). The SDK looks
#    for GERNAS_CONFIG_PATH, then ./gernas-telemetry.yaml, then gernas-telemetry.yaml next
#    to the main script.
#
#  THE ONE RULE
#    Your code contains `@gernas.trace` on the functions that matter, and nothing else.
#    The section a function's name is listed under decides what it is (agent, tool, …).
#
#  EVERY KEY IS A SPAN ATTRIBUTE
#    A key under a section is the span attribute gernas.<key> of that kind — the same name
#    on the span, in the collector allowlist and in the dashboards. The SDK fills every one
#    of them by itself; writing the key sets or overrides it. The tiers:
#
#      MANDATORY · YOU DECLARE (SDK-enforced)
#                   the SDK cannot know it. Missing: `gernas check` fails and, at runtime,
#                   that one function runs untraced (one error in the log).
#      MANDATORY · YOU DECLARE
#                   only your team knows it (registered ids, versions). Missing: `gernas check`
#                   fails; at runtime the span carries the SDK's guess.
#      MANDATORY · YOU MAP
#                   in your request or result, but the SDK would only guess it. Map it with
#                   $args / $result. Missing: `gernas check` fails.
#      MANDATORY · SDK OBSERVES
#                   read from the real call (exception, HTTP request, provider response).
#                   Do not hardcode it: a literal goes wrong silently when the call changes.
#      optional     only some functions have it, or a missing value is harmless.
#
#    Attributes the SDK measures or generates (run ids, step / retry / loop counts, tokens,
#    cost, TTFT, payload sizes, result counts, delegation path) are never accepted here.
#
#  VALUE FORMS — the same for every key
#    fixed              tool_type: api
#    environment        index_id: ${SEARCH_INDEX:-trade-v4}
#    from an argument   session_id: $args.message.transactionId     (a dotted path)
#    from the result    document_status: $result.status
#    translated         execution_status: {from: $result.agent_run_status, map: {false: error}, default: ok}
#    first found        session_id: [$args.message.sessionId, $args.message.transactionId]
#
#  WHAT THE SDK WORKS OUT BY ITSELF — never write a rule for these
#    · failure: an exception, or a returned HTTP status >= 400, success / ok /
#      agent_run_status false, status failed / error, or a non-empty error field
#      → execution_status=error + error_category. (Not for guardrails, content safety,
#      memory, retrievers, HITL: a deny, block, miss or empty result is normal there.)
#    · business_outcome of a use case (success | failure | partial | abandoned)
#    · session / task / user / tenant / channel at the request root, from well-known argument
#      names, the Service Bus message or the HTTP request — and the caller's trace headers
#    · tool dependency + api_operation from the HTTP call (or Service Bus send) made inside
#    · decisions and counts from the result: policy decision, content blocked, memory hit,
#      document status, chunk count, top hit score / id / version, authorization decision
#    · model id from the response, tokens, cost, stop reason, time to first token
#
#  WHAT THE SDK TRACES WITH NO ENTRY AT ALL
#    FastAPI / Starlette requests (auto.asgi), OpenAI / Azure OpenAI / Anthropic / Bedrock
#    SDK calls (auto.llm_clients), threads (auto.threads), outgoing HTTP propagation
#    (auto.http_clients), Service Bus sends (auto.servicebus). LangGraph / LangChain /
#    Microsoft Agent Framework: one adapter call (`gernas docs <framework>`) covers the
#    agent, its steps, model and tool calls — add entries only for calls it cannot see.
"""

_GLOBAL = """\
schema_version: 1                       # REQUIRED. Always 1.

# ───────────────────────────────────────────────────────────────────────────────
#  APPLICATION — who you are. Stamped on every span, metric and log record.
# ───────────────────────────────────────────────────────────────────────────────
#  service_name      REQUIRED     deployable name (OTel service.name)
#  application_id    REQUIRED     registered application id — ask the platform team
#  use_case_id       REQUIRED     registered use-case id — the key of every KPI
#  business_domain   REQUIRED     line of business, e.g. trade_finance
#  environment       REQUIRED     local | dev | sit | uat | preprod | prod
#  service_version   optional     SDK: 0.0.0 — set it from CI so releases can be compared
#  A real GERNAS_* environment variable always wins over the value written here.
application:
  service_name: ${GERNAS_SERVICE_NAME:-my-service}
  service_version: ${GERNAS_SERVICE_VERSION:-0.0.0}
  application_id: ${GERNAS_APPLICATION_ID:-my-application}
  use_case_id: ${GERNAS_USE_CASE_ID:-UC-MY-USE-CASE}
  business_domain: ${GERNAS_BUSINESS_DOMAIN:-trade_finance}
  environment: ${GERNAS_ENVIRONMENT:-local}

# ───────────────────────────────────────────────────────────────────────────────
#  INFRASTRUCTURE — where you run. Optional; the pod name is read from HOSTNAME.
# ───────────────────────────────────────────────────────────────────────────────
infrastructure:
  cluster: ${GERNAS_CLUSTER:-}
  namespace: ${GERNAS_NAMESPACE:-}
  region: ${GERNAS_REGION:-}

# ───────────────────────────────────────────────────────────────────────────────
#  EXPORT — where telemetry goes. Secrets travel as environment variables only:
#  GERNAS_OTLP_API_KEY, GERNAS_OTLP_HEADERS ("Ocp-Apim-Subscription-Key=<key>").
# ───────────────────────────────────────────────────────────────────────────────
#  exporter            otlp | console | jsonl | off          (default otlp)
#  otlp_endpoint       Collector / node agent / APIM URL     (required for otlp)
#  otlp_transport      grpc (4317) | http (4318, APIM)       (default grpc)
#  sampling_rate       0.0 – 1.0                             (default 1.0)
#  otlp_timeout_s      seconds per export attempt            (default 10)
#  metric_interval_ms  how often metrics are sent            (default 30000)
#  jsonl_path          file for exporter: jsonl              (default logs/telemetry.jsonl)
export:
  exporter: ${GERNAS_EXPORTER:-jsonl}
  otlp_endpoint: ${GERNAS_OTLP_ENDPOINT:-http://127.0.0.1:4317}
  otlp_transport: ${GERNAS_OTLP_TRANSPORT:-grpc}
  sampling_rate: ${GERNAS_SAMPLING_RATE:-1.0}
  otlp_timeout_s: ${GERNAS_OTLP_TIMEOUT_S:-10}
  metric_interval_ms: ${GERNAS_METRIC_INTERVAL_MS:-30000}
  jsonl_path: ${GERNAS_JSONL_PATH:-logs/telemetry.jsonl}

# ───────────────────────────────────────────────────────────────────────────────
#  RUNTIME — the limits behind the agent KPIs.
# ───────────────────────────────────────────────────────────────────────────────
#  max_steps        steps per run before max_step_violation=true   (default 50)
#  loop_threshold   same tool + same input this many times = loop  (default 3)
#  rate_card_path   JSON rate card → estimated_cost on model calls (default: no cost)
runtime:
  max_steps: ${GERNAS_MAX_STEPS:-50}
  loop_threshold: ${GERNAS_LOOP_THRESHOLD:-3}
  rate_card_path: ${GERNAS_RATE_CARD_PATH:-}

# ───────────────────────────────────────────────────────────────────────────────
#  PRIVACY — content capture. OFF by default: spans carry ids, counts and sizes only.
# ───────────────────────────────────────────────────────────────────────────────
#  capture_content    true: prompts, inputs and outputs are written to spans — always
#                     PII-scrubbed first (secrets, Emirates ID, IBAN, cards, email, phone,
#                     account numbers) and values under sensitive field names masked.
#                     LLM / agent: gen_ai.system_instructions, gen_ai.input.messages,
#                     gen_ai.output.messages. Tool: gen_ai.tool.call.arguments / .result.
#                     Every other span: gernas.input / gernas.output.
#                     Needs CISO / Data Governance sign-off before it is switched on in prod.
#  max_content_chars  per attribute, after scrubbing (default 8192)
#  mask_keys          extra field names whose values are always [REDACTED], e.g. [customer_name]
#  One function out:  @gernas.trace(capture_content=False)
#  One field only:    input: $args.request.question / output: $result.answer on an entry
privacy:
  capture_content: ${GERNAS_CAPTURE_CONTENT:-false}
  max_content_chars: ${GERNAS_MAX_CONTENT_CHARS:-8192}
  mask_keys: []

# ───────────────────────────────────────────────────────────────────────────────
#  AUTO — what the SDK does with no entry. All on by default; this block switches it off.
# ───────────────────────────────────────────────────────────────────────────────
#  init           start the SDK from this file on the first traced call
#  flush_on_exit  flush at process exit
#  llm_clients    model SDKs traced with no entry: azure_openai, openai, anthropic, bedrock
#  threads        ThreadPoolExecutor / threading.Thread keep the trace
#  http_clients   outgoing HTTP carries traceparent (httpx, requests)
#  servicebus     Service Bus messages you send carry the trace
#  asgi           FastAPI / Starlette: one SERVER span per request
auto:
  init: true
  flush_on_exit: true
  llm_clients: [azure_openai]
  threads: true
  http_clients: [httpx, requests]
  servicebus: true
  asgi: true

# ───────────────────────────────────────────────────────────────────────────────
#  REQUEST — fixed request context shared by every use case of this service.
#  channel · request_type · principal_type · tenant · department (fixed values only)
# ───────────────────────────────────────────────────────────────────────────────
request: {}

# ───────────────────────────────────────────────────────────────────────────────
#  DEFAULTS — a value every entry of one kind shares (the entry wins). Any key of that
#  section is allowed, e.g.  defaults: {tool: {dependency: core-banking}}
# ───────────────────────────────────────────────────────────────────────────────
defaults: {}

# ───────────────────────────────────────────────────────────────────────────────
#  EVALUATION / NAMES — the evaluator name of gernas.record_evaluation(...) scores, and
#  an approved-names file that `gernas check` enforces. Both optional.
# ───────────────────────────────────────────────────────────────────────────────
evaluation: {}
names:
  registry: ${GERNAS_NAMES_REGISTRY:-}
"""

#: one sentence per section: when to add an entry
_WHEN = {
    "use_cases": "the function where ONE business request starts — a queue handler, an endpoint, a job.",
    "agents": "an agent / orchestrator / worker function you drive yourself (not a graph an adapter wraps).",
    "llms": "a model call made with YOUR OWN HTTP code (SDK clients are traced with no entry).",
    "embeddings": "an embedding call made with your own code.",
    "tools": "a call to something outside the process — API, database, blob, queue, MCP tool.",
    "retrievers": "your own search / vector-query function.",
    "memory": "a read or write of agent memory.",
    "steps": "a workflow step you run yourself (not a LangGraph node).",
    "planning": "the function that produces a plan.",
    "delegations": "a hand-off of work to another agent by hand (A2A, sub-agent call).",
    "guardrails": "a policy / authorisation check — a deny is a decision, not an error.",
    "content_safety": "a moderation / safety filter — a block is a decision, not an error.",
    "documents": "the function that processes ONE received document.",
    "hitl": "a request that waits for a human decision (gernas.complete_hitl closes it).",
}

_EXAMPLES = {
    "use_cases": [
        "handle_message:",
        "  department: trade-ops",
        "  session_id: $args.message.transactionId",
        "  user_id: $args.message.user_oid",
        "  task_id: $args.message.taskId",
        "  tenant: $args.message.tenant",
        "  principal_type: $args.message.principalType",
        "  business_outcome: $result.outcome",
    ],
    "agents": [
        "lc_compliance:",
        "  agent_type: worker",
        "  agent_id: lc_compliance",
        "  agent_name: LC Compliance Agent",
        "  agent_version: ${LC_AGENT_VERSION:-1.4.0}",
    ],
    "llms": [
        "reasoning:",
        "  provider: azure_openai",
        "  prompt_template_id: compliance-check",
        '  prompt_version: "3"',
    ],
    "embeddings": ["lc_text_embedding:", "  provider: azure_openai"],
    "tools": ["appian_callback_post:", "  tool_type: api", "  tool_id: appian_callback_post", "  tool_version: v2"],
    "retrievers": ["lc_dense_retrieval:", "  knowledge_domain: trade-rules"],
    "memory": ["load_session:", "  memory_operation: read", "  memory_hit: $result.found"],
    "steps": [
        "validate_application:",
        "  step_type: validation",
        "  step_id: validate_application",
        "  attempt_number: $args.attempt",
        "  plan_id: $args.plan_id",
    ],
    "planning": ["make_plan:      # nothing to write: plan_id, attempt_number and plan_step_count are observed"],
    "delegations": ["hand_off_to_kyc:", "  child_agent_id: kyc_worker"],
    "guardrails": [
        "pii_screen:",
        "  policy_id: PDPL-IN-001",
        "  policy_decision: $result.decision",
        "  risk_classification: $result.category",
    ],
    "content_safety": [
        "output_moderation:",
        "  safety_category: harmful_content",
        "  content_blocked: $result.flagged",
    ],
    "documents": ["parse_document:", "  document_type: $args.kind", "  document_status: $result.status"],
    "hitl": [
        "credit_limit_override:",
        "  hitl_action: credit_limit_override",
        "  hitl_approver_role: credit_officer",
        "  hitl_ticket_id: $result.ticket_id",
    ],
}

_DEPRECATED = """\
# ═══════════════════════════════════════════════════════════════════════════════
#  DEPRECATED KEYS — not span attributes. Still honoured for this release with a warning
#  (an error under GERNAS_STRICT=true). Delete them; what to write instead:
# ═══════════════════════════════════════════════════════════════════════════════
{rows}
#
# ═══════════════════════════════════════════════════════════════════════════════
#  WHEN IT IS WRONG
# ═══════════════════════════════════════════════════════════════════════════════
#  "… is not in gernas-telemetry.yaml … it would run untraced"
#      The decorated name and the entry name differ. Use the function name (or Class.method)
#      or the argument of @gernas.trace("...").
#  "… runs untraced — its entry in gernas-telemetry.yaml is invalid"
#      A REQUIRED key is missing (agent_type, provider, tool_type, step_type, memory_operation,
#      policy_id, safety_category, document_type). Only that function is affected.
#  "set by the SDK — it cannot be written in the config file"
#      A measured or generated attribute (tokens, counts, run ids …). Delete the line.
#  every function warns, no spans at all
#      The file was not found: run from the folder that holds it, or set GERNAS_CONFIG_PATH.
#  a value in the span is wrong
#      Write that attribute in the entry: fixed, $args.<path> or $result.<path>.
#  two spans for one call
#      Something an adapter already traces is decorated too. Remove the decorator, or pass
#      trace_tools=False to the adapter.
#
#  gernas check .     this file and the code together — errors (MANDATORY keys, $args), warnings, notes
#  gernas schema .    gernas.schema.json: completion and live checks in the editor
#  gernas docs        how to instrument each framework
"""


def _section(section: str) -> list[str]:
    kind = SECTIONS[section]
    op = KIND_OPERATION.get(kind)
    title = f"{section.upper()}  →  " + (f"span {op}" if op else "no span — binds request context")
    out = ["", _THIN, f"#  {title}", _THIN, f"#  ADD AN ENTRY FOR: {_WHEN[section]}", "#"]
    table = keys.KEYS[kind]
    width = max(len(k) for k in table) + 2
    tiers = [tier for tier in keys.TIERS if any(t == tier for t, _e, _s in table.values())]
    column = max(len(keys.LABELS[tier]) for tier in tiers) if tiers else 4
    out.append(f"#  {'key':<{width}} {'tier':<{column}} when omitted, the SDK records")
    for tier in tiers:
        for key, (key_tier, _example, sdk) in table.items():
            if key_tier == tier:
                out.append(f"#  {key:<{width}} {keys.LABELS[tier]:<{column}} {sdk}")
    out.append("#  input / output     only with privacy.capture_content: what to capture instead of the whole call")
    out += ["#", "#  EXAMPLE:"] + [f"#    {line}" for line in _EXAMPLES[section]]
    out.append(f"{section}: {{}}")
    return out


def build() -> str:
    lines = [
        _INTRO.rstrip("\n"),
        "",
        _GLOBAL.rstrip("\n"),
        "",
        _RULE,
        "#  COMPONENT SECTIONS — the section a name is listed under decides what the function IS",
        _RULE,
    ]
    order = VISIBLE_SECTIONS
    for section in order:
        lines += _section(section)
    rows = "\n".join(f"#  {key:<15} {text}" for key, text in keys.REMOVED.items())
    lines += ["", _DEPRECATED.format(rows=rows).rstrip("\n")]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    text = build()
    if "--check" in argv:
        current = TEMPLATE_PATH.read_text(encoding="utf-8") if TEMPLATE_PATH.exists() else ""
        if current != text:
            print(f"{TEMPLATE_PATH} is stale — run: python -m gernas.cli.template", file=sys.stderr)
            return 1
        return 0
    TEMPLATE_PATH.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {TEMPLATE_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
