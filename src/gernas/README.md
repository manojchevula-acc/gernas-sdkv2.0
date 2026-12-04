# Instrumenting your use case with gernas-sdk

This page is for a **use case owner** who wants telemetry (traces, metrics, KPIs) for their
service. You do **not** need to know OpenTelemetry. You write **one file** and add **one
decorator**. The SDK does everything else.

> **Rule:** the only telemetry in your project is `gernas.yaml` + `@gernas.trace` lines.
> No `init()`, no `flush()`, no `request_context(...)`, no other decorator, no lambdas,
> no HTTP hooks, no middleware lines. If you think you need code, there is a YAML key for it
> (see the full guide).

Files next to this README:

| File | What it is |
|---|---|
| [`gernas.template.yaml`](gernas.template.yaml) | **The template you start from.** Every section and every key, with a comment saying what it is, why it matters and what to fill in. |
| `../../docs/gernas-sdk-guide.html` | The full guide (concepts, recipes, privacy, pipeline, troubleshooting). Open it in a browser. |

---

## The 7 steps

### 1. Install the SDK

```powershell
pip install gernas-telemetry          # or, inside this repo: pip install -e <path>\gernas-sdk
```

Add `gernas-telemetry` to your project's `requirements.txt`.

### 2. Create `gernas.yaml`

```powershell
cd <your-project>
gernas                                # menu: 1 Initialise · 2 Check my setup · 3 Documentation
gernas init .                         # or without the menu: writes ./gernas.yaml with defaults
```

Put `gernas.yaml` in the **root of your project** — the folder your app runs from
(`WORKDIR` in the Dockerfile). The SDK looks for it in the working directory, then next to
your main script, or wherever `GERNAS_CONFIG_PATH` points.

> The file has every section with one EXAMPLE entry to rename or delete; functions already
> decorated get their own entry. Look up any key in the template. For your framework's
> adapter and a working example: menu **3**, or `gernas docs <framework>`.

### 3. Fill in `application:` — mandatory

These five ids are stamped on every span and metric. Ask your platform team for the
registered values.

```yaml
application:
  service_name: ${GERNAS_SERVICE_NAME:-lc-workability}
  application_id: ${GERNAS_APPLICATION_ID:-trade-document-processing}
  use_case_id: ${GERNAS_USE_CASE_ID:-UC-LC-WORKABILITY}
  business_domain: ${GERNAS_BUSINESS_DOMAIN:-trade_finance}
  environment: ${GERNAS_ENVIRONMENT:-local}
```

`${VAR:-default}` means "the environment variable if set, else the default" — Helm can set
per-environment values without changing the file.

### 4. Decorate the functions that matter

Walk through one request in your code and decorate the functions that answer *who did what*:

| The function… | Section in gernas.yaml |
|---|---|
| receives the request (Service Bus handler, HTTP endpoint, job) | `use_cases:` |
| runs an agent / LLM worker / orchestrator | `agents:` |
| calls an API, database, blob store, queue, MCP tool | `tools:` |
| searches an index (Azure AI Search, vector DB) | `retrievers:` |
| calls an LLM with **your own** HTTP code | `llms:` |
| calls an LLM with the **OpenAI / Azure OpenAI SDK** | nothing — automatic |
| only knows request values (channel, user) | `context:` |
| checks a policy / moderates / parses a document / asks a human | `guardrails:` / `content_safety:` / `documents:` / `hitl:` |

```python
import gernas

@gernas.trace                                   # name looked up: handle_message
def handle_message(message, tokenizer, application_properties=None):
    ...

class ComplianceAgent:
    @gernas.trace("lc_compliance")              # explicit name when the function name is generic
    def run(self, event):
        ...

@router.post("/submit")
@gernas.trace                                   # FastAPI: put it UNDER the route decorator
async def submit(request: SubmitRequest):
    ...
```

Do not decorate small helpers or loops — tens of spans per request, not thousands.

### 5. Describe each decorated function in `gernas.yaml`

Keep only the sections you use from the template, rename the entry keys to your names, and
fill in the values. Example for the functions above:

```yaml
use_cases:
  handle_message:
    transaction_id: {from_arg: message.transactionId}       # groups the whole request
    request_type: {from_arg: message.request_data.requested_process}
    context_from: {from_arg: application_properties}        # continues the sender's trace

agents:
  lc_compliance:
    agent_type: worker                                      # required
    failed_when: {field: agent_run_status, equals: false}   # returned "failed" = error

tools:
  appian_callback_post:
    tool_type: api
    dependency: appian
    failed_when: {field: status_code, gte: 500}
```

Values are **fixed**, **`${ENV}`**, **`{from_arg: path}`** (read from the call's arguments) or
**`{from_result: path}`** (read from the return value). The template explains every key.

### 6. Check — before every commit (and in CI)

```powershell
gernas check .                        # file valid, imports OK, every decorated name listed, adapter in place
```

`check` exits with 1 on errors — add it to your pipeline. Set `GERNAS_STRICT=true` in test
jobs to turn runtime warnings into failures.

### 7. Run and look

Run your app as usual. On the first traced call the SDK finds `gernas.yaml`, starts itself,
adds HTTP request spans for FastAPI apps, and flushes when the process exits.

| Where | Set (environment variables) |
|---|---|
| your laptop | nothing — `exporter: jsonl` writes `logs/telemetry.jsonl`; `GERNAS_EXPORTER=console` prints spans |
| AKS | `GERNAS_ENABLED=true`, `GERNAS_EXPORTER=otlp`, `GERNAS_OTLP_TRANSPORT=http`, `GERNAS_OTLP_ENDPOINT=http://gernas-otel-agent.<ns>.svc.cluster.local:4318` |
| APIM edge | `GERNAS_OTLP_ENDPOINT=https://<apim>/otlp`, `GERNAS_OTLP_HEADERS=Ocp-Apim-Subscription-Key=<key>` (secret) |
| user identity | `GERNAS_USER_TOKEN_KEY=<secret>` — without it no user id is recorded |
| switch off | `GERNAS_ENABLED=false` |

---

## Checklist before you ship

- [ ] `gernas.yaml` is in the project root and is copied into the image.
- [ ] `application:` has your registered `use_case_id`, `application_id`, `business_domain`.
- [ ] Every request entry point is under `use_cases:` with a `transaction_id`.
- [ ] Every agent has `agent_type`; agents that return a failure flag have `failed_when`.
- [ ] Every API / DB call has `tool_type` and `dependency`.
- [ ] No secrets in `gernas.yaml` (the loader refuses them anyway).
- [ ] No telemetry code besides `@gernas.trace` (no other decorator, no `request_context`, `wrap_in_context`, `configure_asgi_app`, event hooks).
- [ ] `gernas check .` passes and runs in CI.
- [ ] Helm sets `GERNAS_ENABLED`, `GERNAS_EXPORTER`, `GERNAS_OTLP_*`, `GERNAS_USER_TOKEN_KEY`.

## The only code helpers you may still need (rare)

| Need | Call |
|---|---|
| count a retry inside your own retry loop | `gernas.record_retry()` |
| mark the run failed when your code catches the error itself | `gernas.set_termination_reason("error")` |
| record a quality score | `gernas.record_evaluation("groundedness", 0.9)` |
| put the trace id in your own logs | `gernas.correlation()` |

## What is collected — and what never is

- **Collected:** ids (use case, agent, tool, model, run), types, durations, status, error
  category, token counts, cost, result counts, scores, decisions, payload **sizes**.
- **Never:** prompts, answers, payloads, query text, document content, raw user ids, secrets.
  User ids become an HMAC token; free text is PII-scrubbed (cards, IBAN, Emirates ID, e-mail,
  phone…); the Collector removes and masks again before ADX / Opik.

## Something wrong?

| You see | Do |
|---|---|
| `… not in the config file … runs untraced` | add the name to `gernas.yaml` (`gernas check .` lists them) |
| every function warns, no spans | the SDK did not find `gernas.yaml` — run from its folder or set `GERNAS_CONFIG_PATH` |
| `telemetry is off — Invalid Gernas config …` | `gernas check .` lists every problem in the file |
| a value is missing on a span | add the key to the entry (the template lists every key) |

More: section 19 (Troubleshooting) of `docs/gernas-sdk-guide.html`.

A real project done this way: `lc-workability/gernas.yaml`.
