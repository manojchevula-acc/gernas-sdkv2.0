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

> The file has one entry per decorated function: REQUIRED keys filled in, every other key a
> commented hint (RECOMMENDED first) saying what the SDK records without it. Look up any key
> in the template. For your framework's adapter and a working example: menu **3**, or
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

Every key of an entry is a span attribute. The SDK fills each one by itself; you write the
REQUIRED keys and correct only what it cannot know. Example for the functions above:

```yaml
use_cases:
  handle_message:                                           # session = message.transactionId,
    request_type: $args.message.request_data.requested_process  # trace continued, outcome: by the SDK

agents:
  lc_compliance:
    agent_type: worker                                      # REQUIRED; agent_run_status: false = error

tools:
  appian_callback_post:
    tool_type: api                                          # REQUIRED; status_code >= 500 = error
    dependency: appian                                      # RECOMMENDED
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
- [ ] Every request entry point is under `use_cases:`; its spans carry your business id as `session_id` (else write `session_id: $args.…`).
- [ ] Every entry has its REQUIRED keys (`gernas check` fails otherwise) and no `TODO` is left.
- [ ] The RECOMMENDED keys `gernas check` lists as NOTE are filled where the dashboards need them (`dependency`, `model_id`, `index_id`, `agent_version` …).
- [ ] No deprecated key is left (`failed_when`, `transaction_id`, `context_from` … — `gernas check` warns).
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
