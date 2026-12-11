# Instrumenting your use case with gernas-sdk

This page is for a **use case owner** who wants telemetry (traces, metrics, KPIs) for their
service. You do **not** need to know OpenTelemetry. You write **one file** and add **one
decorator**. The SDK does everything else.

> **Rule:** the only telemetry in your project is `gernas-telemetry.yaml` + `@gernas.trace` lines.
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

### 2. Create `gernas-telemetry.yaml`

```powershell
cd <your-project>
gernas                                # menu: 1 Initialise · 2 Check my setup · 3 Documentation
gernas init .                         # or without the menu: writes ./gernas-telemetry.yaml with defaults
```

Put `gernas-telemetry.yaml` in the **root of your project** — the folder your app runs from
(`WORKDIR` in the Dockerfile). The SDK looks for it in the working directory, then next to
your main script, or wherever `GERNAS_CONFIG_PATH` points.

> The file is the starter with EXAMPLE entries (`# <-- EXAMPLE`): rename each to one of your
> decorated functions (init lists them) and delete the rest. Each key is labelled MANDATORY ·
> YOU DECLARE, MANDATORY · YOU MAP, MANDATORY · SDK OBSERVES (commented on purpose) or
> optional. Look up any key in the template. For your framework's adapter and a working example: menu **3**, or
> `gernas docs <framework>`.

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

| The function… | Section in gernas-telemetry.yaml |
|---|---|
| receives the request (Service Bus handler, HTTP endpoint, job) | `use_cases:` |
| runs an agent / LLM worker / orchestrator | `agents:` |
| calls an API, database, blob store, queue, MCP tool | `tools:` |
| searches an index (Azure AI Search, vector DB) | `retrievers:` |
| calls an LLM with **your own** HTTP code | `llms:` |
| calls an LLM with the **OpenAI / Azure OpenAI SDK** | nothing — automatic |
| makes a plan / runs one step of it / hands off to another agent | `planning:` / `steps:` / `delegations:` |
| creates embeddings / reads or writes agent memory | `embeddings:` / `memory:` |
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

### 5. Describe each decorated function in `gernas-telemetry.yaml`

Every key of an entry is a span attribute. The SDK fills each one by itself; you write the
MANDATORY · YOU DECLARE keys, maps the MANDATORY · YOU MAP keys to the real request / result,
and leaves MANDATORY · SDK OBSERVES keys commented. Example for the functions above:

```yaml
use_cases:
  handle_message:
    department: trade-ops                                   # MANDATORY · YOU DECLARE
    session_id: $args.message.transactionId                 # MANDATORY · YOU MAP
    user_id: $args.message.user_oid                         # MANDATORY · YOU MAP
    task_id: $args.message.taskId                           # MANDATORY · YOU MAP
    tenant: $args.message.tenant                            # MANDATORY · YOU MAP
    principal_type: $args.message.principalType             # MANDATORY · YOU MAP
    business_outcome: $result.outcome                       # MANDATORY · YOU MAP
    request_type: $args.message.request_data.requested_process  # optional

agents:
  lc_compliance:
    agent_type: worker                                      # MANDATORY · YOU DECLARE; agent_run_status: false = error
    agent_id: lc_compliance                                 # MANDATORY · YOU DECLARE
    agent_name: LC Compliance Agent                         # MANDATORY · YOU DECLARE
    agent_version: ${LC_AGENT_VERSION:-1.4.0}               # MANDATORY · YOU DECLARE

tools:
  appian_callback_post:
    tool_type: api                                          # MANDATORY · YOU DECLARE; status_code >= 500 = error
    tool_id: appian_callback_post                           # MANDATORY · YOU DECLARE
    tool_version: v2                                        # MANDATORY · YOU DECLARE
```

Values are **fixed**, **`${ENV:-default}`**, **`$args.<path>`** (read from the call's arguments),
**`$result.<path>`** (read from the return value) or **`{from: $result.<path>, map: {...}, default: ...}`**.
There are no rules: to correct a failure the SDK detects, write `execution_status`. The
template lists every key with its tier and what the SDK records without it.

### 6. Check — before every commit (and in CI)

```powershell
gernas check .                        # file valid, imports OK, every decorated name listed, adapter in place
```

`check` exits with 1 on errors — add it to your pipeline. Set `GERNAS_STRICT=true` in test
jobs to turn runtime warnings into failures.

### 7. Run and look

Run your app as usual. On the first traced call the SDK finds `gernas-telemetry.yaml`, starts itself,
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

- [ ] `gernas-telemetry.yaml` is in the project root and is copied into the image.
- [ ] `application:` has your registered `use_case_id`, `application_id`, `business_domain`.
- [ ] Every request entry point is under `use_cases:`; its spans carry your business id as `session_id` (else write `session_id: $args.…`).
- [ ] Every entry has its MANDATORY · YOU DECLARE and YOU MAP keys (`gernas check` fails otherwise) and no `TODO` is left.
- [ ] Every `$args` path starts with a parameter name of its function (`gernas check` fails otherwise).
- [ ] No MANDATORY · SDK OBSERVES key is hardcoded (`model_id`, `deployment_id`, `api_operation`, `index_id` …).
- [ ] No deprecated key is left (`failed_when`, `transaction_id`, `context_from` … — `gernas check` warns).
- [ ] No secrets in `gernas-telemetry.yaml` (the loader refuses them anyway).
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
- **Only with `privacy.capture_content: true`** (off by default): prompts, answers, tool
  arguments / results, queries, inputs and outputs — under the OTel GenAI keys
  (`gen_ai.input.messages`, `gen_ai.output.messages`, `gen_ai.system_instructions`,
  `gen_ai.tool.call.arguments` / `.result`) or `gernas.input` / `gernas.output`. Always
  PII-scrubbed first (cards, IBAN, Emirates ID, e-mail, phone, secrets…), values under sensitive
  field names masked (`password`, `iban`, `token`, … plus `privacy.mask_keys`), binary data
  replaced by its size, truncated to `max_content_chars`. One function out:
  `@gernas.trace(capture_content=False)`. Switching it on in prod needs CISO / Data Governance
  sign-off.
- **Never:** raw user ids, secrets. User ids become an HMAC token; free text is PII-scrubbed;
  the Collector masks again before ADX / Opik.

## Something wrong?

| You see | Do |
|---|---|
| `… not in the config file … runs untraced` | add the name to `gernas-telemetry.yaml` (`gernas check .` lists them) |
| every function warns, no spans | the SDK did not find `gernas-telemetry.yaml` — run from its folder or set `GERNAS_CONFIG_PATH` |
| `telemetry is off — Invalid Gernas config …` | `gernas check .` lists every problem in the file |
| a value is missing on a span | add the key to the entry (the template lists every key) |

More: section 19 (Troubleshooting) of `docs/gernas-sdk-guide.html`.

A real project done this way: `lc-workability/gernas-telemetry.yaml`.
