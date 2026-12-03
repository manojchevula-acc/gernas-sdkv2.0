# Gernas SDK — GERNAS Agent Telemetry SDK (`gernas-telemetry`)

One telemetry model for Microsoft Agent Framework, LangChain, LangGraph and plain Python
agents, built on OpenTelemetry. A use case writes **one `gernas.yaml`** and puts
**`@gernas.trace`** on the functions that matter — there is no other telemetry code.

One command to remember: **`gernas`**. It opens a menu that shows the state of your project
and offers the next step, so you do not need this file to get started.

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

Expected: `Successfully installed gernas-telemetry-0.5.0 …` plus the OpenTelemetry packages.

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
# 0.5.0
```

---

## Step 1 — open the menu

From the root of your project:

```powershell
gernas
```

Expected (the first lines reflect your project — the framework and model SDK are read
from the code):

```text
  gernas 0.5.0 · lc-workability · LangGraph, FastAPI · model SDK azure_openai
  gernas.yaml: not found — step 1 creates it

  New here? Choose g to read how GERNAS works, or press Enter to start with step 1.

  Your steps — what do you want to do?

 -> 1  [ ] Create gernas.yaml                 a few questions — framework and model SDK are read from your code
    2  [ ] Instrument your code               wrap the graph at app/graph.py:22; trace handle_check (POST /check, …)
    3  [ ] Sync gernas.yaml with your code    after step 2: list the decorated functions in gernas.yaml
    4  [ ] Check my setup                     code + gernas.yaml together
    5  [ ] Run a test and see the spans       one test span, and where it landed
    6  [ ] What is missing for dashboards?    gap report, written to coverage-report.md
    7  [ ] Go live: send telemetry to AKS     switch the exporter from jsonl to the AKS Collector or APIM

    g      How does instrumentation work?     the guide for your framework — read this first
    e      Explain what one function records  span, values and where each comes from
    a      Editor autocomplete for gernas.yaml schema + $schema line
    0      Quit
```

Each step is ticked from the real state of the code and the file, the arrow marks the next
one, and **Enter runs it** — pressing Enter repeatedly walks you through the whole set-up.
`gernas guide` prints the same instrumentation guide outside the menu.

If the output is redirected (CI, a pipe), `gernas` prints the command list as help instead
of prompting. Use `gernas --menu` to force the menu.

Every command also works directly, which is what scripts and pipelines should use.

---

## Step 2 — create `gernas.yaml`

Choose **1** in the menu. It asks four things and writes a file that contains only what
applies to your answers:

1. **What does your service run?** — LangGraph, LangChain, Microsoft Agent Framework,
   FastAPI, a Service Bus worker, a batch job, or plain Python.
2. **Where should telemetry go first?** — `logs/telemetry.jsonl`, the console, the Collector
   in AKS, or the APIM edge.
3. **Identity** — service name, application id, use case id, business domain, environment.
   These are mandatory; Enter keeps the suggested value.
4. **Which model SDKs do you call?** — Azure OpenAI, OpenAI, Anthropic, Bedrock, or none.

```text
  What does your service run?

   1  LangGraph graph
   2  LangChain chain
   …
   7  Plain Python (no framework)

  Choose [7]: 1
  …
  created ./gernas.yaml   (LangGraph graph · exporter otlp · 1 model client(s))
  add one line where the graph/agent is built:
      graph = gernas.track_langgraph(graph, agent_id="<id>", agent_type="orchestrator", provider="azure_openai")
  no agents:/tools: entries are needed — add a section only for a call it cannot see
```

For LangGraph, LangChain and MAF the file has **no** `agents:`, `tools:` or `retrievers:`
entries: the adapter covers the run, its steps, its model calls and its tool calls. If you
have already put `@gernas.trace` on a function yourself, that function gets one entry —
otherwise it would run untraced. Add more only for a call the adapter cannot see.

Without the menu, for scripts and CI, `gernas init .` scans your `@gernas.trace` functions
and writes one entry per function, each marked `# TODO: check`. Prefer a fully commented
file? `gernas init . --template`.

Want autocomplete and inline validation in your editor? Choose **a** (or run
`gernas config schema`): it writes `gernas.schema.json` next to the file and adds one
`# yaml-language-server: $schema=…` line, once.

## Step 3 — fill in `application:`

Open `gernas.yaml` and set the five ids. They are stamped on every span and metric.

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

- The name in `gernas.yaml` must match **either** the function name (`ComplianceAgent.run`)
  **or** the argument you passed to `@gernas.trace("…")`.
- Put the decorator **under** a FastAPI route decorator, never above it.
- Decorate entry points, agents and external calls — not small helpers or loop bodies.
- In a hurry? Choose **2** in the menu (or run `gernas instrument .`): it adds the framework
  adapter where the graph / chain / agent is built and the decorator on every request root
  (routes, queue handlers, the function `__main__` calls), then offers the calls inside the
  request. It shows the diff, writes only after you say yes, and then offers **3**
  (`gernas sync .`) to add the new names to `gernas.yaml`.
- OpenAI / Azure OpenAI SDK calls, FastAPI requests, threads and Service Bus hops need
  **no decorator**; the SDK already handles them.

---

## Step 5 — describe each decorated function

The section decides the span. Add an entry under the matching section:

```yaml
use_cases:
  handle_message:
    transaction_id: {from_arg: message.transactionId}
    context_from: {from_arg: application_properties}

agents:
  lc_compliance:
    agent_type: worker
    failed_when: {field: agent_run_status, equals: false}
```

`use_cases` → `use_case.request` · `agents` → `agent.run` · `tools` → `tool.call` ·
`retrievers` → `retrieval.search` · `llms` → `llm.call` · `guardrails` → `guardrail.check` ·
`documents` → `document.process` · `hitl` → `hitl.approval`.

---

## Step 6 — check the setup

```powershell
gernas config check .
```

Expected when everything matches:

```text
RESULT: PASS (1 decorated function(s), 0 error(s), 0 warning(s); ./gernas.yaml)
```

A name that is decorated but missing from the file is an **error** and exits 1:

```text
ERROR inference/x.py:72: 'lc_complaince' is not in gernas.yaml (did you mean 'lc_compliance'?) — it would run untraced
```

Put this command in CI. Set `GERNAS_STRICT=true` in test jobs to turn runtime warnings into
errors as well.

---

## Step 7 — see what one function will record

```powershell
gernas config explain handle_message
```

Expected:

```text
handle_message -> use_case.request  [use_case]  (gernas.yaml)
  required attributes:
    gernas.use_case_id: worked out by the SDK
    gernas.application_id: worked out by the SDK
    gernas.business_domain: worked out by the SDK
```

Use it whenever a span is missing a value: it shows every value and whether it comes from the
file, the request, or the SDK.

---

## Step 8 — first successful run (no Collector needed)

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

## Step 9 — send telemetry to the Collector

In AKS, set these on the deployment (Helm values or the secret):

```text
GERNAS_ENABLED=true
GERNAS_EXPORTER=otlp
GERNAS_OTLP_TRANSPORT=http
GERNAS_OTLP_ENDPOINT=http://gernas-otel-agent.<namespace>.svc.cluster.local:4318
```

Then check the whole path end to end:

```powershell
gernas doctor
```

Expected with a reachable Collector:

```text
[PASS] configuration  valid from ./gernas.yaml (service 'lc-workability', exporter otlp)
[PASS] collector      otel-agent:4318 reachable in 2.1 ms
[PASS] export         test span accepted
[PASS] context        12/12 context fields present
RESULT: PASS
```

With `exporter: jsonl` the Collector probe is skipped and the result is still `PASS`. A `FAIL`
line names the probe that failed.

At the APIM edge, the subscription key travels as a header, never in the file:

```text
GERNAS_OTLP_ENDPOINT=https://<apim>/otlp
GERNAS_OTLP_HEADERS=Ocp-Apim-Subscription-Key=<key>
```

---

## Step 10 — check what the dashboards will show

```powershell
gernas config coverage
```

It prints one line per dashboard area and writes **`coverage-report.md`** next to your
`gernas.yaml`: a table of what is covered, what is partial and what is missing, with the one
change that closes each gap. Add `--strict` in CI to fail when an area is missing, or
`--stdout` to print the Markdown instead of writing the file.

```text
dashboard coverage  ./gernas.yaml
  [OK     ] Identity                    all five values set
  [OK     ] Use-case volume, latency …  2 use case(s)
  [PARTIAL] Cost                        model calls are traced but cost is null
  [MISSING] Retrieval quality           no retrievers: entry
  …
  9 of 11 areas covered — 1 missing, 1 partial

  wrote ./coverage-report.md
```

## What you get

One trace per request, with every operation below it:

```text
use_case.request
├── agent.run            agent_id, run id, steps, retries, termination reason
│   ├── llm.call         model, tokens, cost, TTFT, stop reason
│   ├── tool.call        tool id, type, dependency, sizes (never payloads)
│   └── retrieval.search result count, empty flag, score, source id
└── guardrail.check      decision (allow / deny / warn / escalate)
```

No prompts, completions, document content, raw user ids or secrets are recorded. User ids are
HMAC-tokenized; free text is PII-scrubbed; the Collector enforces the same rules again.

---

## Troubleshooting

| You see | Cause | Fix |
|---|---|---|
| `… is not in gernas.yaml … it would run untraced` | decorated name and entry name differ | rename the entry, or add it (`gernas init .` regenerates) |
| every function warns, no spans | the SDK did not find the file | run from the folder holding `gernas.yaml`, or set `GERNAS_CONFIG_PATH` |
| `telemetry is off — Invalid Gernas config` | the file is invalid | `gernas config validate gernas.yaml` |
| `declared but never used` | an entry has no matching `@gernas.trace` | delete the entry or decorate the function |
| a span is missing a value | that key is not in the entry | `gernas config explain <name>` |
| two spans for one call | you decorated something an adapter already traces | remove the decorator, or pass `trace_tools=False` |

---

## Where to read more

- **`docs/gernas-sdk-guide.html`** — the full guide (concepts, YAML reference, recipes,
  privacy, pipeline, troubleshooting). Open it in a browser; it works offline.
- **`src/gernas/README.md`** — the seven-step onboarding for a use-case owner.
- **`src/gernas/gernas.template.yaml`** — every section and key, with comments.
- **`gernas config reference`** (once published) / `gernas config explain <name>` — the same
  reference, at the terminal.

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
