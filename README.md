# Gernas SDK — GERNAS Agent Telemetry SDK (`gernas-telemetry`)

One telemetry model for Microsoft Agent Framework, LangChain, LangGraph and plain Python
agents, built on OpenTelemetry. A use case writes **one `gernas-telemetry.yaml`** and puts
**`@gernas.trace`** on the functions that matter — there is no other telemetry code.

One command to remember: **`gernas`**. It opens a three-item menu — Initialise, Check my
setup, Documentation — so you do not need this file to get started.

---

## Prerequisites

- **Python 3.11 or newer** (3.13 is what the SDK is tested on).
- **pip access to the FAB Nexus Python index** — already configured in the build images
  (`PIP_INDEX_URL`). On a laptop, set it through your approved secret manager.
- **Three registered ids**: `use_case_id`, `application_id`, `business_domain`. Ask the
  platform team; the SDK refuses to start without them and never invents them.
- **Optional**: a running Collector (`gernas-otel-agent`) or an APIM endpoint. A laptop
  needs neither — `jsonl` and `console` work offline.

---

## Installation

```powershell
pip install gernas-telemetry --index-url https://nexus.bankfab.com/repository/python-central/simple/
```

Expected: `Successfully installed gernas-telemetry-0.6.0 …` plus the OpenTelemetry packages.

Nexus needs a read token from the platform team. To point `pip` at it once, add:

```ini
# %APPDATA%\pip\pip.ini  (Windows)   ·   ~/.config/pip/pip.conf  (Linux/macOS)
[global]
index-url = https://nexus.bankfab.com/repository/python-central/simple/
trusted-host = nexus.bankfab.com
```

`pip` asks for the token the first time it reaches the repository; after that the wheel and
its dependencies resolve without any flag.

Working from this repository instead:

```powershell
pip install -e ".\gernas-sdk[dev]"
```

Verify the install:

```powershell
python -c "import gernas; print(gernas.__version__)"
# 0.6.0
```

---

## Step 1 — open the menu

From the root of your project:

```powershell
gernas
```

Expected:

```text
========== GERNAS CLI ==========

1. [ ] Initialise
2. [ ] Check my setup
3. [ ] Documentation
0.     Quit

Select an option:
```

- **1 Initialise** writes `gernas-telemetry.yaml` (step 2).
- **2 Check my setup** checks the code and `gernas-telemetry.yaml` together (step 6).
- **3 Documentation** asks for your framework — LangGraph, LangChain, Microsoft Agent
  Framework, FastAPI, Azure Service Bus worker or plain Python — and prints the imports,
  where each call goes, a small working example and the `gernas-telemetry.yaml` it needs.

A step is ticked `[x]` once it is done. Each choice is also a command, which is what scripts
and pipelines should use:

```powershell
gernas init .          # 1 — write gernas-telemetry.yaml
gernas check .         # 2 — exit 1 on errors (the CI gate)
gernas docs langgraph  # 3 — langgraph | langchain | agent_framework | fastapi | servicebus | python
```

If the output is redirected (CI, a pipe), `gernas` prints this list instead of the menu.

---

## Step 2 — create `gernas-telemetry.yaml`

Choose **1** in the menu (or run `gernas init .`). There are no questions:

```text
  created .\gernas-telemetry.yaml (and gernas.schema.json for editor completion)
  next: fill in application: (ask the platform team for the registered ids) and every TODO,
        then run Check my setup (gernas check .)
```

The file is the starter shipped with the package: the identity block, the laptop exporter
(`logs/telemetry.jsonl`), and **EXAMPLE entries** (`# <-- EXAMPLE`) for every section. Rename
each to one of your `@gernas.trace` functions (init lists them), delete the rest, and copy a
block per extra function. Every key is a span attribute, labelled with one of four blocks:

| block | meaning | `gernas check` |
|---|---|---|
| **MANDATORY · YOU DECLARE** | only your team knows it (registered ids, versions) — set it | error when missing |
| **MANDATORY · YOU MAP** | in your request or result, but the SDK would only guess it — `$args` / `$result` | error when missing |
| **MANDATORY · SDK OBSERVES** | read from the real call — commented on purpose, do not hardcode | — |
| optional | not in the Blueprint envelope | — |

`gernas check` also fails when the first word of an `$args` path is not a parameter of the
decorated function. An existing `gernas-telemetry.yaml` is never
overwritten without asking (`--force` on the command line); the old file is kept as
`gernas-telemetry.yaml.bak-<time>`. Every key is documented in `gernas.template.yaml` in the package.

## Step 3 — fill in `application:`

Open `gernas-telemetry.yaml` and set the five ids. They are stamped on every span and metric.

```yaml
application:
  service_name: ${GERNAS_SERVICE_NAME:-lc-workability}
  service_version: ${GERNAS_SERVICE_VERSION:-0.0.0}
  application_id: ${GERNAS_APPLICATION_ID:-trade-document-processing}
  use_case_id: ${GERNAS_USE_CASE_ID:-UC-LC-WORKABILITY}
  business_domain: ${GERNAS_BUSINESS_DOMAIN:-trade_finance}
  environment: ${GERNAS_ENVIRONMENT:-local}
```

`${VAR:-fallback}` means "the environment variable if set, else the fallback" — that is how
Helm sets per-environment values without editing the file. A real environment variable always
wins.

---

## Step 4 — decorate the functions that matter

```python
import gernas

@gernas.trace                                   # entry point -> use_cases:
def handle_message(message, tokenizer, application_properties=None):
    ...

class ComplianceAgent:
    @gernas.trace("lc_compliance")              # agent -> agents:
    def run(self, event):
        ...
```

Rules:

- The name in `gernas-telemetry.yaml` must match **either** the function name (`ComplianceAgent.run`)
  **or** the argument you passed to `@gernas.trace("…")`.
- Put the decorator **under** a FastAPI route decorator, never above it.
- Decorate entry points, agents and external calls — not small helpers or loop bodies.
- Using LangGraph, LangChain or Microsoft Agent Framework? Choose **3** in the menu (or run
  `gernas docs <framework>`): one adapter call where the graph / chain / agent is built
  records the run, its steps, its model calls and its tool calls.
- OpenAI / Azure OpenAI SDK calls, FastAPI requests, threads and Service Bus hops need
  **no decorator**; the SDK already handles them.

---

## Step 5 — describe each decorated function

The section decides the span. Add an entry under the matching section:

```yaml
use_cases:
  handle_message:
    department: trade-ops                          # MANDATORY · YOU DECLARE
    session_id: $args.message.transactionId        # MANDATORY · YOU MAP (first word = a parameter name)
    user_id: $args.message.user_oid                # MANDATORY · YOU MAP
    task_id: $args.message.taskId                  # MANDATORY · YOU MAP
    tenant: $args.message.tenant                   # MANDATORY · YOU MAP
    principal_type: $args.message.principalType    # MANDATORY · YOU MAP
    business_outcome: $result.outcome              # MANDATORY · YOU MAP

agents:
  lc_compliance:
    agent_type: worker                             # MANDATORY · YOU DECLARE — agent_run_status: false is an error
    agent_id: lc_compliance                        # MANDATORY · YOU DECLARE
    agent_name: LC Compliance Agent                # MANDATORY · YOU DECLARE
    agent_version: ${LC_AGENT_VERSION:-1.4.0}      # MANDATORY · YOU DECLARE — from CI

tools:
  appian_callback_post:
    tool_type: api                                 # MANDATORY · YOU DECLARE — status_code >= 500 is an error
    tool_id: appian_callback_post                  # MANDATORY · YOU DECLARE
    tool_version: v2                               # MANDATORY · YOU DECLARE
```

There are no rules to write: the SDK reads failures, outcomes and decisions from what the
function returns. When its value is wrong for your data, write that attribute —
`execution_status: {from: $result.state, map: {REJECTED: error}, default: ok}`. Values are
fixed, `${ENV:-default}`, `$args.<path>` (an argument) or `$result.<path>` (the return value).

`use_cases` → `use_case.request` · `agents` → `agent.run` · `tools` → `tool.call` ·
`retrievers` → `retrieval.search` · `llms` → `llm.call` · `guardrails` → `guardrail.check` ·
`documents` → `document.process` · `hitl` → `hitl.approval`.

---

## Step 6 — check the setup

Choose **2** in the menu, or:

```powershell
gernas check .
```

Expected when everything matches:

```text
RESULT: PASS (1 decorated function(s), 0 error(s), 0 warning(s); .\gernas-telemetry.yaml)
```

It checks, together: the file is valid; no file that uses `gernas` would fail to import;
every decorated name has an entry and every entry is used; no removed `@gernas.trace_*`
decorator is left; and, for your framework, that the adapter is in place and every request
root (route, queue handler, the function `__main__` calls) is traced. A name that is
decorated but missing from the file is an **error** and exits 1:

```text
  ERROR   inference/x.py:72: 'lc_complaince' is not in gernas-telemetry.yaml (did you mean 'lc_compliance'?) — it would run untraced; add it under its section (use_cases:, agents:, tools: …)
```

Put this command in CI. Set `GERNAS_STRICT=true` in test jobs to turn runtime warnings into
errors as well.

---

## Step 7 — first successful run (no Collector needed)

Print spans to the console:

```powershell
$env:GERNAS_EXPORTER = "console"
python .\app.py
```

Expected: your function's result, then one JSON block per span. The root span is:

```json
{
  "name": "use_case.request",
  "kind": "SpanKind.SERVER",
  "status": { "status_code": "OK" },
  "attributes": {
    "gernas.use_case_id": "demo3",
    "gernas.application_id": "demo3",
    "gernas.environment": "local",
    "gernas.operation": "use_case.request",
    "gernas.execution_status": "ok"
  }
}
```

Prefer a file? Leave `exporter: jsonl` (the default in a generated file) and look in
`logs/telemetry.jsonl` — one JSON line per span, metric and log record.

---

## Step 8 — send telemetry to the Collector

In AKS, set these on the deployment (Helm values or the secret):

```text
GERNAS_ENABLED=true
GERNAS_EXPORTER=otlp
GERNAS_OTLP_TRANSPORT=http
GERNAS_OTLP_ENDPOINT=http://gernas-otel-agent.<namespace>.svc.cluster.local:4318
```

Run the service once in the cluster and find its spans in ADX / Opik by `gernas.agent_run_id`.
Locally, `GERNAS_EXPORTER=jsonl` writes the same spans to `logs/telemetry.jsonl`.

At the APIM edge, the subscription key travels as a header, never in the file:

```text
GERNAS_OTLP_ENDPOINT=https://<apim>/otlp
GERNAS_OTLP_HEADERS=Ocp-Apim-Subscription-Key=<key>
```

---

## What you get

One trace per request, with every operation below it:

```text
use_case.request
├── agent.run            agent_id, run id, steps, retries, termination reason
│   ├── llm.call         model, tokens, cost, TTFT, stop reason
│   ├── tool.call        tool id, type, dependency, sizes (payloads only with capture_content)
│   └── retrieval.search result count, empty flag, score, source id
└── guardrail.check      decision (allow / deny / warn / escalate)
```

By default no prompts, completions, payloads or document content are recorded — only ids,
counts, sizes and decisions. With `privacy.capture_content: true` in `gernas-telemetry.yaml`
(off by default; prod needs CISO / Data Governance sign-off) the SDK also records them under the
OTel GenAI keys (`gen_ai.system_instructions`, `gen_ai.input.messages`, `gen_ai.output.messages`,
`gen_ai.tool.call.arguments` / `.result`) and `gernas.input` / `gernas.output` on every other span —
always PII-scrubbed first (secrets, Emirates ID, IBAN, cards, e-mail, phone, account numbers;
values under sensitive field names such as `password`, `iban`, `token` and your `mask_keys` become
`[REDACTED]`) and truncated to `max_content_chars`. Raw user ids and secrets are never recorded.
User ids are HMAC-tokenized; the Collector masks the same patterns again.

---

## Troubleshooting

| You see | Cause | Fix |
|---|---|---|
| `… is not in gernas-telemetry.yaml … it would run untraced` | decorated name and entry name differ | rename the entry, or add it under its section |
| every function warns, no spans | the SDK did not find the file | run from the folder holding `gernas-telemetry.yaml`, or set `GERNAS_CONFIG_PATH` |
| `telemetry is off — Invalid Gernas config` | the file is invalid | `gernas check .` lists every problem |
| `declared but never used` | an entry has no matching `@gernas.trace` | delete the entry or decorate the function |
| a span is missing a value | that key is not in the entry | add it (every key is listed in `gernas.template.yaml`) |
| two spans for one call | you decorated something an adapter already traces | remove the decorator, or pass `trace_tools=False` |

---

## Where to read more

- **`docs/gernas-sdk-guide.html`** — the full guide (concepts, YAML reference, recipes,
  privacy, pipeline, troubleshooting). Open it in a browser; it works offline.
- **`src/gernas/README.md`** — the seven-step onboarding for a use-case owner.
- **`src/gernas/gernas.template.yaml`** — every section and key, with comments.
- **`gernas docs <framework>`** — the integration guide for one framework, at the terminal.

---

## What is in this repository

| Path | What |
|---|---|
| `src/gernas/` | the package: config, decorators, adapters, CLI, registry-generated names |
| `registry/` | the single source of every span, metric and attribute name |
| `collector/` | the OTel Collector configuration, ADX schema and Helm charts |
| `examples/` | runnable examples (start with `examples/yaml_quickstart/`) |
| `tests/` | unit, integration, packaging and conformance suites |

## Development

```powershell
pip install -e ".[dev]"
python -m pytest tests -q
python registry\generate.py --check
python scripts\build_docs.py --check
```
