# Span and LLM attribute catalogue

## Scope and status

This catalogue publishes the **148 input keys** in the matching deny-by-default
allowlists in the checked-in [node collector](../../helm/gernas-otel-agent/files/agent-config.yaml)
and [gateway](../../helm/gernas-otel-gateway/files/collector-config.yaml) configurations.
It is a snapshot of the current configuration, not proof that every SDK emits every key.

The configuration comments refer to a registry and generator, but neither is in this
repository. Consequently, the short descriptions below are **inferred from the key
names**, not an authoritative schema. The configs do not establish formal types,
requiredness, allowed values, units or whether a particular producer populates a key.
Confirm those with the SDK and registry owners before treating this catalogue as a
contract. The `gen_ai.*` keys are not necessarily the latest OpenTelemetry semantic
conventions; see the [GenAI semantic conventions](https://github.com/open-telemetry/semantic-conventions-genai).

## How to read the catalogue

* These are keys permitted by the redaction processor when it runs, not a guarantee of
  emission, delivery, storage, privacy approval or a specific attribute location.
  With the configured Collector version, redaction processes resource, scope, span and
  span-event attribute maps on the trace path. An allowed string value can still be
  masked by a configured pattern.
* The node collector applies the processors to all signals. The gateway applies them
  to traces; its logs pipeline has only the explicit denylist and its metrics pipeline
  has neither privacy processor. Producers sending directly to the gateway bypass the
  node controls.
* Prompts, completions and tool arguments reach the Collector only from an SDK with
  `privacy.capture_content: true`, under `gen_ai.system_instructions`,
  `gen_ai.input.messages`, `gen_ai.output.messages`, `gen_ai.tool.call.arguments`,
  `gen_ai.tool.call.result`, `gernas.input` and `gernas.output`, already PII-scrubbed by the
  SDK. Do not put secrets or personal data in any other attribute, span name, status
  message, link or log body. The allowlist is not a
  comprehensive content scrubber: for example, the trace redaction processor does not
  walk span-link attributes, and the configured patterns cannot recognize every
  sensitive value. `redact_all_types` is not enabled, so do not assume non-string
  attribute values are pattern-masked. See the
  [versioned redaction implementation](https://github.com/open-telemetry/opentelemetry-collector-contrib/blob/v0.161.0/processor/redactionprocessor/processor.go).
* A name such as `gernas.tokenized_user_id` does not prove that a producer actually
  tokenized the value. Validate privacy and data contracts at the producer.

## Allowed attributes

### GenAI and LLM semantic attributes

| Attribute | Description hint |
| --- | --- |
| `gen_ai.agent.description` | Agent description. |
| `gen_ai.agent.id` | Agent identifier. |
| `gen_ai.agent.name` | Agent name. |
| `gen_ai.conversation.id` | Conversation identifier. |
| `gen_ai.output.type` | Output type. |
| `gen_ai.request.max_tokens` | Requested maximum tokens. |
| `gen_ai.request.temperature` | Requested temperature. |
| `gen_ai.request.top_p` | Requested top-p parameter. |
| `gen_ai.response.id` | Response identifier. |
| `gen_ai.system` | GenAI system identifier. |
| `gen_ai.token.type` | Token type. |
| `gen_ai.tool.call.id` | Tool-call identifier. |
| `gen_ai.tool.description` | Tool description. |
| `gen_ai.tool.type` | Tool type. |
| `gen_ai.usage.cache_read.input_tokens` | Input tokens read from cache. |
| `gen_ai.usage.reasoning.output_tokens` | Reasoning output tokens. |

### GERNAS model, call and tool metadata

| Attribute | Description hint |
| --- | --- |
| `gernas.batch_size` | Batch size. |
| `gernas.chunk_count` | Chunk count. |
| `gernas.compute_units` | Compute units. |
| `gernas.estimated_cost` | Estimated cost; currency and units require confirmation. |
| `gernas.model_id` | Model identifier. |
| `gernas.model_version` | Model version. |
| `gernas.prompt_template_id` | Prompt-template identifier, not prompt content. |
| `gernas.prompt_version` | Prompt-template or prompt version; confirm meaning with the producer. |
| `gernas.provider` | Provider identifier. |
| `gernas.request_size_bytes` | Request size, in bytes as indicated by the key. |
| `gernas.request_type` | Request type. |
| `gernas.response_size_bytes` | Response size, in bytes as indicated by the key. |
| `gernas.token_cached` | Cached-token count or value; confirm meaning with the producer. |
| `gernas.token_input` | Input-token count or value. |
| `gernas.token_output` | Output-token count or value. |
| `gernas.token_type` | Token type. |
| `gernas.tokens_per_second` | Token throughput. |
| `gernas.tool_id` | Tool identifier. |
| `gernas.tool_type` | Tool type. |
| `gernas.tool_version` | Tool version. |
| `gernas.top_k` | Top-k parameter; confirm its context with the producer. |
| `gernas.ttft_ms` | Time to first token, indicated in milliseconds by the key. |

### GERNAS identity and deployment context

| Attribute | Description hint |
| --- | --- |
| `gernas.agent_id` | Agent identifier. |
| `gernas.agent_name` | Agent name. |
| `gernas.agent_run_id` | Agent-run identifier. |
| `gernas.agent_type` | Agent type. |
| `gernas.agent_version` | Agent version. |
| `gernas.application_id` | Application identifier. |
| `gernas.business_domain` | Business domain. |
| `gernas.channel` | Channel. |
| `gernas.child_agent_id` | Child-agent identifier. |
| `gernas.cluster` | Cluster identifier or name. |
| `gernas.delegation_path` | Delegation path. |
| `gernas.department` | Department. |
| `gernas.deployment_id` | Deployment identifier. |
| `gernas.environment` | Environment. |
| `gernas.framework` | Framework. |
| `gernas.namespace` | Namespace. |
| `gernas.parent_agent_id` | Parent-agent identifier. |
| `gernas.parent_run_id` | Parent-run identifier. |
| `gernas.pod` | Pod identifier or name. |
| `gernas.region` | Region. |
| `gernas.sdk_version` | SDK version. |
| `gernas.session_id` | Session identifier. |
| `gernas.task_id` | Task identifier. |
| `gernas.tenant` | Tenant identifier or name. |
| `gernas.use_case_id` | Use-case identifier. |

### GERNAS execution and workflow

| Attribute | Description hint |
| --- | --- |
| `gernas.api_operation` | API operation. |
| `gernas.attempt_number` | Attempt number. |
| `gernas.business_outcome` | Business outcome. |
| `gernas.dependency` | Dependency. |
| `gernas.error_category` | Error category. |
| `gernas.execution_status` | Execution status. |
| `gernas.fallback_used` | Whether or how a fallback was used; confirm type. |
| `gernas.loop_detected` | Loop-detection result. |
| `gernas.loop_repeat_count` | Loop repeat count. |
| `gernas.max_step_violation` | Maximum-step violation. |
| `gernas.operation` | Operation. |
| `gernas.plan_id` | Plan identifier. |
| `gernas.plan_step_count` | Plan step count. |
| `gernas.retry_count` | Retry count. |
| `gernas.step_count` | Step count. |
| `gernas.step_id` | Step identifier. |
| `gernas.step_type` | Step type. |
| `gernas.stop_reason` | Stop reason. |
| `gernas.termination_reason` | Termination reason. |

### GERNAS retrieval, documents and memory

| Attribute | Description hint |
| --- | --- |
| `gernas.document_status` | Document status. |
| `gernas.document_type` | Document type. |
| `gernas.document_version` | Document version. |
| `gernas.empty_result` | Empty-result indicator. |
| `gernas.index_id` | Index identifier. |
| `gernas.knowledge_domain` | Knowledge domain. |
| `gernas.memory_hit` | Memory-hit indicator. |
| `gernas.memory_operation` | Memory operation. |
| `gernas.memory_size_bytes` | Memory size, in bytes as indicated by the key. |
| `gernas.memory_stale` | Memory-staleness indicator. |
| `gernas.query_rewritten` | Query-rewrite indicator; not query content. |
| `gernas.ranking_score` | Ranking score. |
| `gernas.result_count` | Result count. |
| `gernas.retrieval_strategy` | Retrieval strategy. |
| `gernas.source_id` | Source identifier. |

### GERNAS policy, safety, evaluation and human approval

| Attribute | Description hint |
| --- | --- |
| `gernas.authorization_decision` | Authorization decision. |
| `gernas.content_blocked` | Content-blocked indicator. |
| `gernas.evaluation_metric` | Evaluation metric. |
| `gernas.evaluation_passed` | Evaluation-pass indicator. |
| `gernas.evaluation_score` | Evaluation score. |
| `gernas.evaluator` | Evaluator. |
| `gernas.hitl_action` | Human-in-the-loop action. |
| `gernas.hitl_approver_role` | Human-in-the-loop approver role. |
| `gernas.hitl_outcome` | Human-in-the-loop outcome. |
| `gernas.hitl_ticket_id` | Human-in-the-loop ticket identifier. |
| `gernas.policy_decision` | Policy decision. |
| `gernas.policy_id` | Policy identifier. |
| `gernas.policy_triggered` | Policy-trigger indicator. |
| `gernas.principal_type` | Principal type. |
| `gernas.redaction_applied` | Redaction-applied indicator; not proof of complete redaction. |
| `gernas.risk_classification` | Risk classification. |
| `gernas.risk_level` | Risk level. |
| `gernas.safety_category` | Safety category. |
| `gernas.tokenized_user_id` | Tokenized user identifier, if the producer actually tokenizes it. |

### Other span and resource context

| Attribute | Description hint |
| --- | --- |
| `agent_framework.function.name` | Agent framework function name. |
| `deployment.environment.name` | Deployment environment name. |
| `edge_group.id` | Edge-group identifier. |
| `edge_group.type` | Edge-group type. |
| `error.message` | Error message; ensure it contains no sensitive content. |
| `exception.escaped` | Exception escaped indicator. |
| `exception.message` | Exception message; ensure it contains no sensitive content. |
| `exception.stacktrace` | Exception stack trace; ensure it contains no sensitive content. |
| `exception.type` | Exception type. |
| `executor.id` | Executor identifier. |
| `executor.type` | Executor type. |
| `host.name` | Host name. |
| `http.request.method` | HTTP request method. |
| `http.response.status_code` | HTTP response status code. |
| `http.route` | HTTP route. |
| `k8s.namespace.name` | Kubernetes namespace name. |
| `k8s.pod.name` | Kubernetes pod name. |
| `message.source_id` | Message source identifier. |
| `message.target_id` | Message target identifier. |
| `message.type` | Message type. |
| `server.address` | Server address. |
| `server.port` | Server port. |
| `service.instance.id` | Service-instance identifier. |
| `service.name` | Service name. |
| `service.namespace` | Service namespace. |
| `service.version` | Service version. |
| `telemetry.sdk.language` | Telemetry SDK language. |
| `telemetry.sdk.name` | Telemetry SDK name. |
| `telemetry.sdk.version` | Telemetry SDK version. |
| `url.path` | URL path; ensure it contains no sensitive content. |
| `workflow.id` | Workflow identifier. |
| `workflow.name` | Workflow name. |

## Explicitly denied keys and value masks

Both configurations explicitly delete these record-attribute keys and omit them from
the allowlist:

`enduser.id`, `gen_ai.completion`, `gen_ai.prompt`, `gernas.user_id`.

The OTel GenAI content keys (`gen_ai.input.messages`, `gen_ai.output.messages`,
`gen_ai.system_instructions`, `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result`) and
`gernas.input` / `gernas.output` are allow-listed: the SDK writes them only with
`privacy.capture_content`, scrubbed first, and the value patterns below mask them again. The
Opik pipeline copies `gernas.input` / `gernas.output` to `input.value` / `output.value`.

Where redaction runs, it also removes these non-allowlisted keys from the other
attribute maps it processes. This does not cover span-link attributes or every
unstructured field.

The configured blocked-value patterns target certain Emirates ID, UAE IBAN, payment
card, bearer-token, provider-key, e-mail and UAE phone strings. They are patterns, not comprehensive
detection of all personal data or secrets. The versioned redaction processor can add
diagnostic attributes such as `redaction.redacted.count`, `redaction.masked.count` and
`redaction.allowed.count`; these are processor-generated, not part of the 148
producer-input keys above.

## Gateway-derived Opik attributes

The gateway's **Opik trace pipeline only** adds these span attributes after redaction,
when the corresponding source attribute exists. They are not input allowlist entries,
and this transform is not used by the ADX trace pipeline.

| Opik output attribute | Source span attribute |
| --- | --- |
| `gen_ai.request.model` | `gernas.model_id` |
| `gen_ai.provider.name` | `gernas.provider` |
| `gen_ai.usage.input_tokens` | `gernas.token_input` |
| `gen_ai.usage.output_tokens` | `gernas.token_output` |
| `thread_id` | `gernas.session_id` |

## Span envelope and ADX lookup

The allowlist describes attributes, not the span envelope. The
[ADX table definition](../../adx/create-tables.kql) separately defines `TraceID`,
`SpanID`, `ParentID`, `SpanName`, `SpanStatus`, `SpanStatusMessage`, `SpanKind`,
`StartTime`, `EndTime`, `ResourceAttributes`, `TraceAttributes`, `Events` and `Links`.
The presence of a column does not guarantee that any particular attribute or span was
emitted, sampled, ingested or retained.

For example, after ADX ingestion, inspect model-call metadata without assuming an
attribute type:

```kusto
OTELTraces
| where isnotempty(TraceAttributes["gernas.model_id"])
| project StartTime, TraceID, SpanID, SpanName,
    model = TraceAttributes["gernas.model_id"],
    provider = TraceAttributes["gernas.provider"],
    input_tokens = TraceAttributes["gernas.token_input"],
    output_tokens = TraceAttributes["gernas.token_output"]
| take 100
```

Update this catalogue when the collector allowlists or Opik transform change. Once the
authoritative registry and SDK schema are available, reconcile descriptions, types,
units, requiredness and examples against them rather than inferring those details.
