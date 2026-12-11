"""The ``gernas-telemetry.yaml`` vocabulary — one table, used by the loader, ``gernas init``,
``gernas check``, ``gernas schema`` and the shipped template.

Every key of a component entry is a **span attribute** of that kind (``gernas.<key>``,
in ``registry/spans.yaml`` and the collector allowlist). The SDK fills each one itself;
writing the key in the file sets or overrides it. Each key has one tier:

* ``required``    — MANDATORY and enforced by the SDK: without it the function is not traced
* ``declare``     — MANDATORY · YOU DECLARE: only the team knows it (registered ids, versions);
  ``gernas check`` fails when it is missing
* ``map``         — MANDATORY · YOU MAP: in the request or result, but the SDK would only guess
  it; map it with ``$args`` / ``$result``. ``gernas check`` fails when it is missing
* ``observed``    — MANDATORY · SDK OBSERVES: read from the real call; do not hardcode it
* ``optional``    — only some functions have it, or a missing value is harmless

``KEYS[kind]`` maps each key to ``(tier, example value, what the SDK records when it is
omitted)``, in the order ``gernas init`` writes them.
"""

from __future__ import annotations

REQUIRED, DECLARE, MAP, OBSERVED, OPTIONAL = "required", "declare", "map", "observed", "optional"
TIERS = (REQUIRED, DECLARE, MAP, OBSERVED, OPTIONAL)
#: the tiers ``gernas check`` fails on when the key is missing (REQUIRED fails at load)
MANDATORY = (DECLARE, MAP)
#: how each tier is labelled in the template, the schema and ``gernas-telemetry.yaml``
LABELS = {
    REQUIRED: "MANDATORY · YOU DECLARE (SDK-enforced)",
    DECLARE: "MANDATORY · YOU DECLARE",
    MAP: "MANDATORY · YOU MAP",
    OBSERVED: "MANDATORY · SDK OBSERVES",
    OPTIONAL: "optional",
}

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
#: the same two keys as MANDATORY · SDK OBSERVES, for the kinds in the starter file
_OBSERVED_OUTCOME = {key: (OBSERVED, example, sdk) for key, (_t, example, sdk) in _OUTCOME.items()}
_OBSERVED_OUTCOME_EXCEPTIONS_ONLY = {
    key: (OBSERVED, example, sdk) for key, (_t, example, sdk) in _OUTCOME_EXCEPTIONS_ONLY.items()
}

#: ``(kind, key) -> (other key, value)``: a MANDATORY key ``gernas check`` asks for only when
#: the entry's other key has that value (a memory hit means nothing on a write)
MANDATORY_WHEN: dict[tuple[str, str], tuple[str, str]] = {("memory", "memory_hit"): ("memory_operation", "read")}

KEYS: dict[str, dict[str, tuple[str, str, str]]] = {
    "use_case": {
        "department": (DECLARE, "trade-ops", "not recorded"),
        "session_id": (
            MAP,
            "$args.message.sessionId",
            "a guess from argument names, last resort the trace id (not a session)",
        ),
        "user_id": (MAP, "$args.message.user_oid", "a guess: user_id / user_oid / oid argument (HMAC-tokenized)"),
        "task_id": (MAP, "$args.message.taskId", "a copy of session_id, which is a different thing"),
        "tenant": (MAP, "$args.message.tenant", "a guess: tenant / tenant_id argument"),
        "principal_type": (
            MAP,
            "$args.message.principalType",
            "a guess; map it from the caller's identity — never a literal (one entry point serves people AND services)",
        ),
        "business_outcome": (
            MAP,
            "$result.outcome",
            "derived from technical success, which is not a business outcome",
        ),
        **_OBSERVED_OUTCOME,
        "channel": (OPTIONAL, "appian", "api for HTTP, servicebus for a message, else a channel argument"),
        "request_type": (
            OPTIONAL,
            "$args.message.process",
            "request_type / process argument, HTTP route, else the entry name",
        ),
        "use_case_id": (OPTIONAL, "UC-OTHER-USE-CASE", "application.use_case_id"),
    },
    "context": {  # hidden: still loaded, no longer in the starter or the docs — use_cases maps these
        "session_id": (OPTIONAL, "$args.message.sessionId", "the value the use case mapped"),
        "user_id": (OPTIONAL, "$args.user_id", "the value the use case mapped (HMAC-tokenized)"),
        "task_id": (OPTIONAL, "$args.message.taskId", "the value the use case mapped"),
        "channel": (OPTIONAL, "appian", "the value the use case found"),
        "principal_type": (OPTIONAL, "$args.claims.principalType", "the value the use case mapped"),
        "tenant": (OPTIONAL, "$args.claims.tenant", "the value the use case mapped"),
        "department": (OPTIONAL, "trade-ops", "the value the use case declared"),
    },
    "agent": {
        "agent_type": (REQUIRED, "worker", "orchestrator | worker | gate | router"),
        "agent_id": (DECLARE, "<entry name>", "the function name, not the id in the agent registry"),
        "agent_name": (DECLARE, "LC Compliance Agent", "a repeat of agent_id"),
        "agent_version": (
            DECLARE,
            "${AGENT_VERSION:-1.2.0}",
            "GERNAS_AGENT_VERSION, else service_version — the app's version, not the agent's",
        ),
        **_OBSERVED_OUTCOME,
        "framework": (OPTIONAL, "custom", "the adapter (langgraph, langchain, agent_framework), else custom"),
    },
    "llm": {
        "provider": (REQUIRED, "azure_openai", "azure_openai | openai | anthropic | bedrock | …"),
        "prompt_template_id": (DECLARE, "lc-review", "not recorded"),
        "prompt_version": (DECLARE, '"3"', "not recorded"),
        "model_id": (OBSERVED, "gpt-4o", "model argument, else the response's model"),
        "deployment_id": (
            OBSERVED,
            "gpt-4o-prod",
            "deployment argument or the Azure URL — differs per environment, so never a literal",
        ),
        "model_version": (OBSERVED, "2024-08-06", "the response's model — the version actually served"),
        **_OBSERVED_OUTCOME,
        "stop_reason": (OPTIONAL, "stop", "the response's finish_reason"),
        "fallback_used": (OPTIONAL, "false", "false unless you call gernas.mark_fallback()"),
    },
    "embedding": {
        "provider": (REQUIRED, "azure_openai", "azure_openai | openai | …"),
        "model_id": (OBSERVED, "text-embedding-3-large", "model argument, else the response's model"),
        "deployment_id": (
            OBSERVED,
            "embed-prod",
            "deployment argument or the Azure URL — differs per environment, so never a literal",
        ),
        **_OBSERVED_OUTCOME,
    },
    "tool": {
        "tool_type": (REQUIRED, "api", "api | database | messaging | mcp | function"),
        "tool_id": (DECLARE, "<entry name>", "the function name, not the id in the tool registry"),
        "tool_version": (DECLARE, "v2", "not recorded"),
        "api_operation": (
            OBSERVED,
            '"GET /customers/{id}"',
            "METHOD /path of the HTTP call actually made, ids templated; declare it only for a non-HTTP tool",
        ),
        **_OBSERVED_OUTCOME,
        "dependency": (OPTIONAL, "core-banking", "host of the HTTP call / Service Bus entity actually used"),
        "authorization_decision": (
            OPTIONAL,
            "$result.decision",
            "401/403 -> deny, else allow (assumed from success, not an authorization check)",
        ),
    },
    "retrieval": {
        "knowledge_domain": (DECLARE, "trade-policy", "not recorded"),
        "index_id": (
            OBSERVED,
            "policy-index",
            "index argument or the search client's index — the one actually queried",
        ),
        "retrieval_strategy": (
            OBSERVED,
            "hybrid",
            "from the Azure AI Search query shape; other vector stores: not recorded, so map it",
        ),
        "source_id": (OBSERVED, "$result.hits.0.id", "the top hit's id"),
        **_OBSERVED_OUTCOME_EXCEPTIONS_ONLY,
        "top_k": (OPTIONAL, "5", "top_k / k / top argument"),
        "ranking_score": (OPTIONAL, "$result.hits.0.score", "the top hit's score"),
        "document_version": (OPTIONAL, "$result.hits.0.version", "the top hit's version"),
        "query_rewritten": (OPTIONAL, "$result.rewritten", "the result's query_rewritten; else not recorded"),
        "authorization_decision": (OPTIONAL, "allow", "the result's authorization_decision; else not recorded"),
    },
    "memory": {
        "memory_operation": (REQUIRED, "read", "read | write"),
        "memory_hit": (
            MAP,
            "$result.found",
            "a found / hit field, else 'non-empty result' — a wrapper like {messages: []} counts as a hit (reads)",
        ),
        **_OBSERVED_OUTCOME_EXCEPTIONS_ONLY,
        "memory_stale": (OPTIONAL, "$result.stale", "the result's stale field; else not recorded"),
    },
    "step": {
        "step_type": (REQUIRED, "extraction", "a category: extraction | validation | classification | …"),
        "step_id": (DECLARE, "<entry name>", "the function name, not a stable step id"),
        "attempt_number": (
            MAP,
            "$args.attempt",
            "1 when there is no attempt argument — a retry would look like a first try",
        ),
        "plan_id": (MAP, "$args.plan_id", "the run's LAST plan, which can be the wrong one"),
        **_OBSERVED_OUTCOME,
        "plan_step_count": (OPTIONAL, "3", "the size of that plan"),
    },
    "planning": {
        "plan_id": (
            OBSERVED,
            "$args.request_id",
            "generated and shared with the run's steps; map it only to match a business id",
        ),
        "attempt_number": (
            OBSERVED,
            "$args.attempt",
            "an attempt argument, else the n-th plan of this agent run (1 = first plan, 2+ = re-plan)",
        ),
        "plan_step_count": (OBSERVED, "$result.step_count", "the length of the returned plan (a list or its steps)"),
        **_OBSERVED_OUTCOME,
    },
    "delegation": {
        "child_agent_id": (
            DECLARE,
            "kyc_worker",
            "the hand-off function's name, not the receiving agent; $args.<param> when it routes to several",
        ),
        **_OBSERVED_OUTCOME,
    },
    "guardrail": {
        "policy_id": (REQUIRED, "PDPL-IN-001", "the registered policy this check enforces"),
        "policy_decision": (
            MAP,
            "$result.decision",
            "ALLOW when the result has no decision — false assurance",
        ),
        "risk_classification": (
            MAP,
            "$result.category",
            "the result's category; a literal would label every call, clean ones too",
        ),
        **_OBSERVED_OUTCOME_EXCEPTIONS_ONLY,
        "policy_triggered": (OPTIONAL, "pii-v1", "the result's policy_triggered / rule_id; else not recorded"),
        "risk_level": (OPTIONAL, "high", "the result's risk_level, else ASSUMED high when denied, safe when allowed"),
    },
    "content_safety": {
        "safety_category": (
            REQUIRED,
            "harmful_content",
            "what is checked: harmful_content | pii | prompt_injection | …",
        ),
        "content_blocked": (
            MAP,
            "$result.flagged",
            "a blocked / flagged / redacted field, else NOT blocked — false assurance (Azure returns severities)",
        ),
        "policy_decision": (OBSERVED, "deny", "derived: deny when content_blocked, else allow"),
        **_OBSERVED_OUTCOME_EXCEPTIONS_ONLY,
        "policy_triggered": (OPTIONAL, "content-v1", "the result's policy; else not recorded"),
        "risk_level": (OPTIONAL, "medium", "the result's risk_level, else ASSUMED high when blocked, safe when not"),
    },
    "document": {
        "document_type": (REQUIRED, "invoice", "invoice | bill_of_lading | lc | … (fixed, or $args.<param>)"),
        "document_status": (
            MAP,
            "$result.status",
            "a parsed / rejected / failed status or valid: false, else ASSUMED parsed "
            "— a rejection would count as parsed",
        ),
        "chunk_count": (OBSERVED, "$result.chunks", "chunk_count, else the length of chunks; else not recorded"),
        **_OBSERVED_OUTCOME,
    },
    "hitl": {
        "hitl_action": (DECLARE, "<entry name>", "the function name, not the registered action"),
        "hitl_approver_role": (DECLARE, "credit_officer", "not recorded — a role, never a person"),
        "hitl_ticket_id": (
            MAP,
            "$result.ticket_id",
            "a guess: ticket_id / approval_id / request_id / id — complete_hitl() must use the same id",
        ),
        "hitl_outcome": (
            OPTIONAL,
            "$result.decision",
            "gernas.complete_hitl(...); write it only when this function waits for the decision itself",
        ),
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


def mandatory(kind: str, values: dict | None = None) -> tuple[str, ...]:
    """MANDATORY · YOU DECLARE and YOU MAP keys: ``gernas check`` fails when one is missing.

    With the entry's *values*, a key of :data:`MANDATORY_WHEN` is asked for only when its
    condition holds (``memory_hit`` on a ``read``).
    """
    out = []
    for key, (t, _e, _s) in KEYS.get(kind, {}).items():
        if t not in MANDATORY:
            continue
        condition = MANDATORY_WHEN.get((kind, key))
        if condition and values is not None and values.get(condition[0]) != condition[1]:
            continue
        out.append(key)
    return tuple(out)


__all__ = [
    "DECLARE",
    "KEYS",
    "LABELS",
    "MANDATORY",
    "MANDATORY_WHEN",
    "MAP",
    "OBSERVED",
    "OPTIONAL",
    "REMOVED",
    "REQUIRED",
    "REQUIRED_MAY_BE_DYNAMIC",
    "TIERS",
    "keys_of",
    "mandatory",
    "required",
    "tier",
]
