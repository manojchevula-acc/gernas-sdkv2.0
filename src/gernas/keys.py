"""The ``gernas.yaml`` vocabulary — one table, used by the loader, ``gernas init``,
``gernas check``, ``gernas schema`` and the shipped template.

Every key of a component entry is a **span attribute** of that kind (``gernas.<key>``,
in ``registry/spans.yaml`` and the collector allowlist). The SDK fills each one itself;
writing the key in the file sets or overrides it. Each key has one tier:

* ``required``    — the SDK cannot know it; without it the function is not traced
* ``recommended`` — the SDK's fallback is generic or empty and a dashboard needs it
* ``optional``    — the SDK fills it reliably; write it only to correct a wrong value

``KEYS[kind]`` maps each key to ``(tier, example value, what the SDK records when it is
omitted)``, in the order ``gernas init`` writes them.
"""

from __future__ import annotations

REQUIRED, RECOMMENDED, OPTIONAL = "required", "recommended", "optional"
TIERS = (REQUIRED, RECOMMENDED, OPTIONAL)

#: ``execution_status`` / ``error_category`` — accepted on every component entry
_OUTCOME = {
    "execution_status": (
        OPTIONAL,
        "{from: $result.status, map: {REJECTED: error}, default: ok}",
        "error on an exception or a failed result (HTTP >= 400, ok false, status failed), else ok",
    ),
    "error_category": (OPTIONAL, "validation", "from the exception or the HTTP status, else internal"),
}
#: the same, for kinds where a negative result (deny, block, miss, empty) is normal behaviour
_OUTCOME_EXCEPTIONS_ONLY = {
    "execution_status": (OPTIONAL, "error", "error only on an exception (a negative result is normal)"),
    "error_category": (OPTIONAL, "dependency", "from the exception"),
}

#: request-context keys: bound around the call, carried to every span of the request
_SESSION = (
    RECOMMENDED,
    "$args.message.sessionId",
    "session / transaction / correlation argument, message id, x-request-id, else the trace id",
)
_USER = (RECOMMENDED, "$args.message.user_oid", "user_id / user_oid / oid argument (HMAC-tokenized); else not recorded")
_CONTEXT = {
    "task_id": (OPTIONAL, "$args.message.taskId", "task_id argument, else = session_id"),
    "channel": (OPTIONAL, "appian", "api for HTTP, servicebus for a message, else a channel argument"),
    "principal_type": (OPTIONAL, "human", "agent under a delegation, human when a user is found, else service"),
    "tenant": (OPTIONAL, "$args.message.tenant", "tenant / tenant_id argument; else not recorded"),
    "department": (OPTIONAL, "trade-ops", "not recorded"),
}

KEYS: dict[str, dict[str, tuple[str, str, str]]] = {
    "use_case": {
        "session_id": _SESSION,
        "user_id": _USER,
        **_CONTEXT,
        "request_type": (
            OPTIONAL,
            "$args.message.process",
            "request_type / process argument, HTTP route, else the entry name",
        ),
        "use_case_id": (OPTIONAL, "UC-OTHER-USE-CASE", "application.use_case_id"),
        "business_outcome": (
            OPTIONAL,
            "$result.outcome",
            "the result's outcome when it names one, else failure / abandoned / success",
        ),
        **_OUTCOME,
    },
    "context": {
        "session_id": _SESSION,
        "user_id": _USER,
        **_CONTEXT,
    },
    "agent": {
        "agent_type": (REQUIRED, "worker", "orchestrator | worker | gate | router"),
        "agent_version": (RECOMMENDED, "1.2.0", "GERNAS_AGENT_VERSION, else service_version"),
        "agent_id": (OPTIONAL, "<entry name>", "the entry name"),
        "agent_name": (OPTIONAL, "LC Compliance Agent", "agent_id"),
        "framework": (OPTIONAL, "custom", "the adapter (langgraph, langchain, agent_framework), else custom"),
        **_OUTCOME,
    },
    "llm": {
        "provider": (REQUIRED, "azure_openai", "azure_openai | openai | anthropic | bedrock | …"),
        "model_id": (RECOMMENDED, "gpt-4o", "model argument, else the response's model; else not recorded (no cost)"),
        "prompt_template_id": (RECOMMENDED, "lc-review", "not recorded"),
        "prompt_version": (RECOMMENDED, '"3"', "not recorded"),
        "deployment_id": (OPTIONAL, "gpt-4o-prod", "deployment argument or the Azure URL; else not recorded"),
        "model_version": (OPTIONAL, "2024-08-06", "the response's model"),
        "stop_reason": (OPTIONAL, "stop", "the response's finish_reason"),
        "fallback_used": (OPTIONAL, "false", "false"),
        **_OUTCOME,
    },
    "embedding": {
        "provider": (REQUIRED, "azure_openai", "azure_openai | openai | …"),
        "model_id": (RECOMMENDED, "text-embedding-3-large", "model argument, else the response; else not recorded"),
        "deployment_id": (OPTIONAL, "embed-prod", "deployment argument or the Azure URL; else not recorded"),
        **_OUTCOME,
    },
    "tool": {
        "tool_type": (REQUIRED, "api", "api | database | messaging | mcp | function"),
        "dependency": (
            RECOMMENDED,
            "core-banking",
            "host of the HTTP call / Service Bus entity made inside; else not recorded",
        ),
        "tool_id": (OPTIONAL, "<entry name>", "the entry name"),
        "api_operation": (
            OPTIONAL,
            '"GET /customers/{id}"',
            "METHOD /path of the HTTP call made inside, ids templated",
        ),
        "tool_version": (OPTIONAL, "v2", "not recorded"),
        "authorization_decision": (OPTIONAL, "$result.decision", "the result's decision, 401/403 -> deny, else allow"),
        **_OUTCOME,
    },
    "retrieval": {
        "index_id": (RECOMMENDED, "policy-index", "index argument or the search client's index; else not recorded"),
        "knowledge_domain": (RECOMMENDED, "trade-policy", "not recorded"),
        "top_k": (OPTIONAL, "5", "top_k / k / top argument"),
        "retrieval_strategy": (OPTIONAL, "hybrid", "Azure AI Search query shape; else not recorded"),
        "ranking_score": (OPTIONAL, "$result.hits.0.score", "the top hit's score"),
        "source_id": (OPTIONAL, "$result.hits.0.id", "the top hit's id"),
        "document_version": (OPTIONAL, "$result.hits.0.version", "the top hit's version"),
        "query_rewritten": (OPTIONAL, "$result.rewritten", "the result's query_rewritten; else not recorded"),
        "authorization_decision": (OPTIONAL, "allow", "the result's authorization_decision; else not recorded"),
        **_OUTCOME_EXCEPTIONS_ONLY,
    },
    "memory": {
        "memory_operation": (REQUIRED, "read", "read | write"),
        "memory_hit": (OPTIONAL, "$result.found", "a non-empty result (or its found / hit field)"),
        "memory_stale": (OPTIONAL, "$result.stale", "the result's stale field; else not recorded"),
        **_OUTCOME_EXCEPTIONS_ONLY,
    },
    "step": {
        "step_type": (REQUIRED, "extraction", "a category: extraction | validation | classification | …"),
        "step_id": (OPTIONAL, "<entry name>", "the entry name"),
        "attempt_number": (OPTIONAL, "$args.attempt", "attempt argument, else 1"),
        "plan_id": (OPTIONAL, "$args.plan_id", "plan_id argument, else the run's last plan"),
        "plan_step_count": (OPTIONAL, "3", "the size of that plan"),
        **_OUTCOME,
    },
    "planning": {
        "plan_id": (OPTIONAL, "$args.request_id", "plan_id argument, else generated"),
        "attempt_number": (OPTIONAL, "$args.attempt", "attempt argument, else 1"),
        "plan_step_count": (OPTIONAL, "$result.step_count", "length of the returned plan"),
        **_OUTCOME,
    },
    "delegation": {
        "child_agent_id": (
            RECOMMENDED,
            "kyc_worker",
            "the entry name (the hand-off function, not the receiving agent)",
        ),
        **_OUTCOME,
    },
    "guardrail": {
        "policy_id": (REQUIRED, "PDPL-IN-001", "the registered policy this check enforces"),
        "policy_decision": (OPTIONAL, "$result.decision", "decision / allowed / blocked in the result, allow if none"),
        "policy_triggered": (OPTIONAL, "pii-v1", "the result's policy_triggered / rule_id; else not recorded"),
        "risk_classification": (OPTIONAL, "pii", "the result's category; else not recorded"),
        "risk_level": (OPTIONAL, "high", "the result's risk_level, else high when denied, safe when allowed"),
        **_OUTCOME_EXCEPTIONS_ONLY,
    },
    "content_safety": {
        "safety_category": (
            REQUIRED,
            "harmful_content",
            "what is checked: harmful_content | pii | prompt_injection | …",
        ),
        "content_blocked": (OPTIONAL, "$result.flagged", "blocked / flagged / redacted in the result, else false"),
        "policy_decision": (OPTIONAL, "deny", "deny when blocked, else allow"),
        "policy_triggered": (OPTIONAL, "content-v1", "the result's policy; else not recorded"),
        "risk_level": (OPTIONAL, "medium", "the result's risk_level, else high when blocked, safe when not"),
        **_OUTCOME_EXCEPTIONS_ONLY,
    },
    "document": {
        "document_type": (REQUIRED, "$args.kind", "invoice | bill_of_lading | lc | … (fixed or $args)"),
        "document_status": (
            OPTIONAL,
            "$result.status",
            "the result's status, valid/accepted false -> rejected, failed on error, else parsed",
        ),
        "chunk_count": (OPTIONAL, "$result.chunks", "the result's chunk_count / len(chunks); else not recorded"),
        **_OUTCOME,
    },
    "hitl": {
        "hitl_approver_role": (RECOMMENDED, "credit_officer", "not recorded — a role, never a person"),
        "hitl_action": (OPTIONAL, "<entry name>", "the entry name"),
        "hitl_ticket_id": (OPTIONAL, "$result.ticket_id", "the result's ticket_id / approval_id / id"),
        "hitl_outcome": (OPTIONAL, "$result.decision", "gernas.complete_hitl(...) or the result's decision"),
    },
}

#: keys a REQUIRED value may take from an argument (every other REQUIRED key is fixed)
REQUIRED_MAY_BE_DYNAMIC = frozenset({"document_type"})

#: keys that are not span attributes any more: accepted (and still honoured) for one
#: release with a warning, an error under GERNAS_STRICT=true. key -> what to write instead.
REMOVED: dict[str, str] = {
    "failed_when": (
        "the SDK detects failures itself; to correct it write execution_status: {from: $result.<field>, map: {...}}"
    ),
    "outcome": "the SDK infers it; to correct it write business_outcome (use_cases) / document_status (documents)",
    "deny_when": "the SDK infers the decision; to correct it write policy_decision: $result.<field>",
    "blocked_when": "the SDK infers it; to correct it write content_blocked: $result.<field>",
    "stale_when": "the SDK reads the result's stale field; to correct it write memory_stale: $result.<field>",
    "status_field": "the SDK reads the result's status; to correct it write document_status: $result.<field>",
    "result_list": "the SDK finds the hits itself; to correct it write ranking_score / source_id / document_version",
    "score_field": "the SDK reads common score fields; to correct it write ranking_score: $result.<path>",
    "id_field": "the SDK reads common id fields; to correct it write source_id: $result.<path>",
    "version_field": "the SDK reads common version fields; to correct it write document_version: $result.<path>",
    "transaction_id": "not a span attribute — write session_id (task_id copies it)",
    "context_from": (
        "the SDK finds the caller's trace headers itself (headers / application_properties / message / request)"
    ),
    "sticky_context": "behaviour, not data — pass it in code: @gernas.trace(sticky_context=False)",
    "blocks_run": "behaviour, not data — pass it in code: @gernas.trace(blocks_run=False)",
    "timeout_s": "behaviour, not data — pass it in code: @gernas.trace(timeout_s=86400)",
    "llm": "has no effect — model calls are already linked to the agent run",
}


def tier(kind: str, key: str) -> str | None:
    entry = KEYS.get(kind, {}).get(key)
    return entry[0] if entry else None


def keys_of(kind: str, which: str | None = None) -> tuple[str, ...]:
    return tuple(k for k, (t, _e, _s) in KEYS.get(kind, {}).items() if which is None or t == which)


def required(kind: str) -> tuple[str, ...]:
    return keys_of(kind, REQUIRED)


__all__ = [
    "KEYS",
    "OPTIONAL",
    "RECOMMENDED",
    "REMOVED",
    "REQUIRED",
    "REQUIRED_MAY_BE_DYNAMIC",
    "TIERS",
    "keys_of",
    "required",
    "tier",
]
