"""``gernas init`` — write a starter ``gernas.yaml`` from the code.

Scans the project for ``@gernas.trace`` functions, guesses each one's kind from its
name, and writes a valid file the developer then reviews. Every guessed entry is marked
``# TODO: check`` so nothing guessed goes to production unseen. An existing file is
never overwritten without ``--force``.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
from datetime import UTC, datetime

from gernas._version import __version__
from gernas.settings import (
    _REQUIRED_BY_KIND,
    DEFAULT_CONFIG_FILE,
    SECTIONS,
    validate,
)

#: (name pattern, section, entry lines) — first match wins
_GUESSES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (r"orchestrat", "agents", ("agent_type: orchestrator",)),
    (r"agent|worker|_run$|^run$", "agents", ("agent_type: worker",)),
    (r"embed", "embeddings", ("provider: azure_openai", "model_id: ${EMBEDDING_MODEL:-text-embedding-3-large}")),
    (r"llm|chat|completion|gpt|invoke_model", "llms", ("provider: azure_openai",)),
    (r"retriev|search|vector|rag", "retrievers", ("retrieval_strategy: vector",)),
    (r"guard|policy|pii|screen", "guardrails", ("policy_id: TODO-POLICY-ID",)),
    (r"moderat|safety", "content_safety", ("safety_category: harmful_content",)),
    (r"document|ocr|parse|extract", "documents", ("document_type: TODO",)),
    (r"handle|endpoint|entry|request|message|process", "use_cases", ()),
    (r"api|http|post|get_|fetch|lookup|call|read|write|upload|download|db|cosmos|blob|sql|tool", "tools", ("tool_type: api",)),
)
_TOP_KEY = re.compile(r"^([a-z_]+):")

_ORDER = (
    "use_cases",
    "agents",
    "llms",
    "embeddings",
    "tools",
    "retrievers",
    "guardrails",
    "content_safety",
    "documents",
    "steps",
)


def guess(name: str) -> tuple[str, tuple[str, ...]]:
    """``(section, entry lines)`` for a function name."""
    lowered = name.lower().split(".")[-1]
    for pattern, section, lines in _GUESSES:
        if re.search(pattern, lowered):
            return section, lines
    return "steps", (f"step_type: {re.sub(r'[^a-z0-9_]', '_', lowered)}",)


_SECTION_NOTES = {
    "use_cases": "the request root: volume, latency, errors, success rate",
    "agents": "steps, retries, loops, termination reason",
    "tools": "latency, failures, dependency map",
    "retrievers": "result count, empty rate, score",
    "guardrails": "allow / deny / warn / escalate",
    "llms": "model calls, tokens, cost",
    "steps": "one entry per step inside a use case",
    "memory": "memory operations",
    "embeddings": "embedding calls",
    "content_safety": "content safety decisions",
    "documents": "document processing",
    "hitl": "human-in-the-loop approvals",
    "evaluation": "quality scores",
    "planning": "planning steps",
    "delegation": "agent-to-agent delegation",
}


def template_sections() -> dict[str, tuple[list[str], list[str]]]:
    """``section -> (banner comment lines, body lines)``, read from the shipped template."""
    lines = template_text().splitlines()
    starts: list[tuple[str, int]] = []
    for index, line in enumerate(lines):
        found = _TOP_KEY.match(line)
        if found:
            starts.append((found.group(1), index))
    out: dict[str, tuple[list[str], list[str]]] = {}
    for position, (name, start) in enumerate(starts):
        end = starts[position + 1][1] if position + 1 < len(starts) else len(lines)
        banner_start = start
        while banner_start > 0 and lines[banner_start - 1].startswith("#"):
            banner_start -= 1
        out[name] = (lines[banner_start:start], lines[start:end])
    return out


#: sections that are not per-entry components (they appear once, with fixed keys)
_NOT_COMPONENT = {
    "schema_version",
    "application",
    "infrastructure",
    "export",
    "runtime",
    "auto",
    "request",
    "evaluation",
    "defaults",
    "names",
}

#: the name of the example entry of a section the scan found nothing for, and the kind of
#: function it stands for (the example is live YAML: the owner renames it to their function)
_EXAMPLE_NAMES = {
    "use_cases": ("handle_message", "entry-point"),
    "context": ("request_values", "request-values"),
    "agents": ("lc_compliance", "agent"),
    "llms": ("gpt-4o", "model-call"),
    "embeddings": ("embed_query", "embedding"),
    "tools": ("lookup_customer", "tool / API"),
    "retrievers": ("policy_search", "search"),
    "memory": ("load_history", "memory"),
    "steps": ("call_model", "step"),
    "planning": ("make_plan", "planning"),
    "delegations": ("hand_off", "hand-off"),
    "guardrails": ("pii_check", "policy-check"),
    "content_safety": ("moderate_output", "moderation"),
    "documents": ("parse_policy", "document"),
    "hitl": ("approve_payment", "approval"),
}

#: written on the first line of an example entry; ``gernas sync`` replaces an entry marked so
EXAMPLE_MARK = "# EXAMPLE"

#: the value that stands for the entry's own name
_NAME = "<the entry name>"

#: every key the owner can supply, per section, in the order it is written:
#: ``(key, example value, what it is)``. REQUIRED comes from the kind, not from this table.
#: Keys the SDK works out during the run (ids, counts, tokens, sizes) are never listed.
_ENTRY_KEYS: dict[str, tuple[tuple[str, str, str], ...]] = {
    "use_cases": (
        ("use_case_id", "UC-MY-USE-CASE", "default: application.use_case_id"),
        ("channel", "servicebus", "how the request arrived"),
        ("request_type", "{from_arg: message.process}", "kind of request"),
        ("transaction_id", "{from_arg: message.transactionId}", "fills session_id and task_id"),
        ("session_id", "{from_arg: message.sessionId}", "only if ≠ transaction"),
        ("task_id", "{from_arg: message.taskId}", "only if ≠ transaction"),
        ("user_id", "{from_arg: message.user_oid}", "HMAC-tokenized, never recorded raw"),
        ("principal_type", "human", "human | agent | service"),
        ("tenant", "{from_arg: message.tenant}", "if you serve several tenants"),
        ("department", "trade-ops", "business unit"),
        ("context_from", "{from_arg: application_properties}", "joins the sender's trace"),
        ("outcome", "{field: success, equals: true}", "RULE: success | failure"),
        (
            "business_outcome",
            "{from_result: outcome}",
            "success | partial | failure | abandoned (wins over outcome)",
        ),
        ("sticky_context", "true", "false for batch handlers"),
        ("failed_when", "{field: status, equals: failed}", "RULE: soft failure"),
    ),
    "context": (
        ("transaction_id", "{from_arg: message.transactionId}", "fills session_id and task_id"),
        ("session_id", "{from_arg: message.sessionId}", "only if ≠ transaction"),
        ("task_id", "{from_arg: message.taskId}", "only if ≠ transaction"),
        ("channel", "{from_arg: message.channel}", "how the request arrived"),
        ("user_id", "{from_arg: message.user_oid}", "HMAC-tokenized, never recorded raw"),
        ("principal_type", "human", "human | agent | service"),
        ("tenant", "{from_arg: message.tenant}", "if you serve several tenants"),
        ("department", "trade-ops", "business unit"),
        ("context_from", "{from_arg: headers}", "continues the caller's trace"),
    ),
    "agents": (
        ("agent_type", "worker", "orchestrator | worker | …"),
        ("agent_id", _NAME, "default: the entry name"),
        ("agent_name", "LC Compliance Agent", "default: agent_id"),
        ("agent_version", "1.2.0", "default: GERNAS_AGENT_VERSION"),
        ("framework", "custom", "agent_framework | langchain | langgraph | custom (default: custom)"),
        ("llm", "gpt-4o", "an entry under llms:"),
        ("failed_when", "{field: status, equals: failed}", "RULE"),
    ),
    "llms": (
        ("provider", "azure_openai", "azure_openai | openai | anthropic | bedrock | …"),
        ("model_id", "gpt-4o", "else the model / model_id argument"),
        ("deployment_id", "gpt-4o-prod", "Azure deployment name"),
        ("prompt_template_id", "lc-review", "prompt template in use"),
        ("prompt_version", '"3"', "version of that template"),
        ("failed_when", "{field: ok, equals: false}", "RULE"),
    ),
    "embeddings": (
        ("provider", "azure_openai", "azure_openai | openai | …"),
        ("model_id", "text-embedding-3-large", "else the model argument"),
        ("deployment_id", "embed-prod", "Azure deployment name"),
        ("failed_when", "{field: ok, equals: false}", "RULE"),
    ),
    "tools": (
        ("tool_id", _NAME, "default: the entry name"),
        ("tool_type", "api", "function | api | mcp | … (default: function)"),
        ("tool_version", "v2", "version of the tool / API"),
        ("api_operation", '"GET /customers/{id}"', "or {from_arg: ...}"),
        ("dependency", "core-banking", "the system called / MCP server"),
        ("authorization_decision", "{from_result: decision}", "allow | deny (default: allow)"),
        ("failed_when", "{field: status_code, gte: 500}", "RULE"),
    ),
    "retrievers": (
        ("index_id", "policy-index", "or {from_arg: index}"),
        ("top_k", "5", "else the top_k / k argument"),
        ("retrieval_strategy", "hybrid", "dense | sparse | hybrid | …"),
        ("knowledge_domain", "trade-policy", "the knowledge area searched"),
        ("query_rewritten", "{from_result: rewritten}", "was the query rewritten"),
        ("authorization_decision", "{from_result: decision}", "allow | deny"),
        ("result_list", "hits", "where the list of hits is in the result"),
        ("score_field", "score", "score field of each hit"),
        ("id_field", "doc_id", "id field of each hit"),
        ("version_field", "version", "version field of each hit"),
        ("failed_when", "{field: ok, equals: false}", "RULE"),
    ),
    "memory": (
        ("memory_operation", "read", "read | write"),
        ("memory_hit", "{from_result: found}", "default: result is not empty"),
        ("memory_stale", "{from_result: stale}", "wins over stale_when"),
        ("stale_when", "{field: age_s, gte: 3600}", "RULE"),
        ("failed_when", "{field: ok, equals: false}", "RULE"),
    ),
    "steps": (
        ("step_type", _NAME, "extraction | classification | validation | llm_task | …"),
        ("step_id", _NAME, "default: the entry name"),
        ("attempt_number", "{from_arg: attempt}", "default: 1"),
        ("plan_id", "{from_arg: plan_id}", "the plan this step belongs to"),
        ("failed_when", "{field: ok, equals: false}", "RULE"),
    ),
    "planning": (
        ("plan_id", "{from_arg: plan_id}", "else generated"),
        ("failed_when", "{field: ok, equals: false}", "RULE"),
    ),
    "delegations": (
        ("child_agent_id", "kyc_agent", "default: the entry name; or {from_arg: target}"),
        ("failed_when", "{field: ok, equals: false}", "RULE"),
    ),
    "guardrails": (
        ("policy_id", "pii-v1", "the policy this check enforces"),
        ("risk_classification", "pii", "else read from the result"),
        ("risk_level", "high", "safe | low | medium | high"),
        ("policy_triggered", "pii-v1", "the policy that fired"),
        ("policy_decision", "{from_result: decision}", "allow | deny | warn | escalate (wins over deny_when)"),
        ("deny_when", "{field: blocked, equals: true}", "RULE"),
        ("blocks_run", "true", "a deny ends the run (default: true)"),
        ("failed_when", "{field: error, equals: true}", "RULE"),
    ),
    "content_safety": (
        ("safety_category", "harmful", "the category checked"),
        ("policy_triggered", "content-v1", "the policy that fired"),
        ("risk_level", "medium", "default: high if blocked, else safe"),
        ("content_blocked", "{from_result: flagged}", "wins over blocked_when"),
        ("blocked_when", "{field: flagged, equals: true}", "RULE"),
        ("failed_when", "{field: error, equals: true}", "RULE"),
    ),
    "documents": (
        ("document_type", "policy", "else the document_type argument"),
        ("document_status", "{from_result: status}", "parsed | rejected | failed (wins over the two below)"),
        ("status_field", "status", "shorthand for the line above"),
        ("outcome", "{field: ok, equals: true}", "RULE: parsed | rejected"),
        ("chunk_count", "{from_result: chunks}", "chunks produced"),
        ("failed_when", "{field: error, equals: true}", "RULE"),
    ),
    "hitl": (
        ("hitl_action", "payment_approval", "default: the entry name"),
        ("hitl_approver_role", "credit-officer", "a role, never a person"),
        ("timeout_s", "3600", "how long the approval may take"),
        ("hitl_ticket_id", "{from_result: ticket_id}", "ticket mode"),
        ("hitl_outcome", "{from_result: decision}", "wait mode: approved | rejected | changed | timed_out"),
    ),
}

_COMMENT_COLUMN = 55

_FROM_MESSAGE = re.compile(r"\{from_arg: message\.")
_TRANSACTION_ARG = re.compile(r"^\{from_arg: ([A-Za-z_][A-Za-z0-9_]*)\.")


def _component_sections() -> list[str]:
    """Every per-entry section, in the order the template presents them."""
    return [name for name in template_sections() if name not in _NOT_COMPONENT]


#: the keys `gernas config explain` suggests when an entry leaves them out
_OWNER_KEYS = {
    "use_case": ("transaction_id", "failed_when", "business_outcome"),
    "agent": ("failed_when",),
    "tool": ("tool_type", "dependency", "failed_when"),
    "retrieval": ("retrieval_strategy", "index_id", "failed_when"),
    "llm": ("model_id", "failed_when"),
    "embedding": ("model_id", "failed_when"),
    "memory": ("failed_when",),
    "step": ("failed_when",),
    "planning": ("failed_when",),
    "delegation": ("child_agent_id", "failed_when"),
    "guardrail": ("failed_when",),
    "content_safety": ("failed_when",),
    "document": ("document_type", "failed_when"),
    "hitl": ("hitl_outcome", "timeout_s"),
    "context": ("transaction_id",),
}


def _entry(
    section: str,
    name: str,
    *,
    overrides: dict[str, str] | None = None,
    example: bool = False,
    llms: list[str] | None = None,
) -> list[str]:
    """One entry with every key the owner can supply, all live YAML; only comments carry ``#``.

    *overrides* (from the scan) replace the example values. A use case's or context's
    ``{from_arg: message.…}`` examples follow the argument its ``transaction_id`` override
    names, so they read as this function's code. ``llm:`` names the first entry of *llms*
    and is left out when the file has none — it must point at an entry that exists.
    """
    overrides = overrides or {}
    required = set(_REQUIRED_BY_KIND.get(SECTIONS[section], ()))
    argument = _TRANSACTION_ARG.match(overrides.get("transaction_id", ""))

    rows: list[tuple[str, str]] = []
    for key, value, what in _ENTRY_KEYS[section]:
        if key == "llm":
            if not llms:
                continue
            value = llms[0]
        value = overrides.get(key, value)
        if value == _NAME:
            value = name
        if argument:
            value = _FROM_MESSAGE.sub("{from_arg: " + argument.group(1) + ".", value)
        label = "REQUIRED" if key in required else "optional"
        rows.append((f"    {key}: {value}", f"# {label} — {what}"))

    head = f"  {_quoted(name)}:"
    if example:
        role = _EXAMPLE_NAMES[section][1]
        note = f"{EXAMPLE_MARK} — rename to your {role} function, or delete this entry"
    else:
        note = "# the function you decorate, or the name you pass to @gernas.trace"
    # one comment column for the whole file, unless an entry's own lines are longer
    width = max(_COMMENT_COLUMN, len(head) + 2, *(len(body) + 2 for body, _ in rows))
    return [f"{head:<{width}}{note}", *(f"{body:<{width}}{comment}" for body, comment in rows)]


def _quoted(name: str) -> str:
    """*name* as a YAML key: plain when it is safe, quoted otherwise."""
    return name if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.\-]*", name) else f'"{name}"'


def _component_section(
    section: str,
    entries: list[tuple[str, dict[str, str]]],
    *,
    taken: set[str] = frozenset(),
    llms: list[str] | None = None,
) -> list[str]:
    """A section with the scanned entries, or its live example entry when there are none.

    The example is left out when its name is *taken* — by a function of the project, or
    by an entry of another section — so it can never configure real code by accident.
    """
    banner, _body = template_sections()[section]
    out = ["", *banner]
    if entries:
        out.append(f"{section}:")
        for name, overrides in entries:
            out += _entry(section, name, overrides=overrides, llms=llms)
        return out
    name = _EXAMPLE_NAMES[section][0]
    if name in taken:
        return [*out, f"{section}: {{}}"]
    return [*out, f"{section}:", *_entry(section, name, example=True, llms=llms)]


def _llm_names(grouped: dict[str, list[tuple[str, dict[str, str]]]], taken: set[str]) -> list[str]:
    """The entries the file will have under ``llms:`` — what an agent's ``llm:`` may name."""
    if grouped.get("llms"):
        return [name for name, _ in grouped["llms"]]
    example = _EXAMPLE_NAMES["llms"][0]
    return [] if example in taken else [example]


def _component_sections_text(
    grouped: dict[str, list[tuple[str, dict[str, str]]]], functions: set[str] = frozenset()
) -> list[str]:
    """Every component section: the scanned entries, else one live example each."""
    taken = set(functions) | {name for entries in grouped.values() for name, _ in entries}
    llms = _llm_names(grouped, taken)
    out: list[str] = []
    for section in _component_sections():
        out += _component_section(section, grouped.get(section, []), taken=taken, llms=llms)
    return out


def _by_section(
    names: list[str], roots: set[str] | None = None, arguments: dict[str, str] | None = None
) -> dict[str, list[tuple[str, dict[str, str]]]]:
    """``section -> [(name, overrides)]`` for the functions the scan found.

    A name in *roots* (a route, a queue handler, the function ``__main__`` calls) is the
    request root whatever it is called, so it always goes under ``use_cases:``. A use
    case's ``transaction_id`` is read from its first argument (*arguments*), when known.
    """
    grouped: dict[str, list[tuple[str, dict[str, str]]]] = {}
    for name in names:
        section, lines = ("use_cases", ()) if roots and name in roots else guess(name)
        overrides = {}
        for line in lines:
            key, _, value = line.partition(": ")
            overrides[key] = value
        argument = (arguments or {}).get(name)
        if section in ("use_cases", "context") and argument:
            overrides["transaction_id"] = f"{{from_arg: {argument}.transactionId}}"
        grouped.setdefault(section, []).append((name, overrides))
    return grouped


#: written after an identity value the owner accepted without typing it
DEFAULT_MARK = "# default — confirm with the platform team"


def _fill_identity(body: list[str], identity: dict[str, str], unconfirmed: set[str] | None = None) -> list[str]:
    """Replace the template's example defaults with the answers, keeping the env-var form.

    A value in *unconfirmed* was a default nobody typed; it is marked so ``coverage``
    and a reviewer can see that it still needs the registered value.
    """
    out: list[str] = []
    for line in body:
        for key, value in identity.items():
            if line.startswith(f"  {key}: ${{"):
                line = re.sub(r"(\$\{GERNAS_[A-Z_]+:-)[^}]*\}", lambda m, v=value: m.group(1) + v + "}", line)
                if unconfirmed and key in unconfirmed:
                    line = f"{line}   {DEFAULT_MARK}"
        out.append(line)
    return out


def _export_block(
    body: list[str], exporter: str, transport: str, endpoint: str | None
) -> list[str]:
    """The template's export block with only the keys the chosen destination uses active."""
    out: list[str] = []
    for line in body:
        found = re.match(r"^  ([a-z_]+):", line)
        if not found:
            out.append(line)
            continue
        key = found.group(1)
        if key == "exporter":
            out.append(f"  exporter: ${{GERNAS_EXPORTER:-{exporter}}}")
        elif key == "jsonl_path" and exporter == "jsonl":
            out.append(line)
        elif key == "otlp_transport" and exporter == "otlp":
            out.append(f"  otlp_transport: ${{GERNAS_OTLP_TRANSPORT:-{transport}}}")
        elif key == "otlp_endpoint" and exporter == "otlp":
            out.append(f"  otlp_endpoint: ${{GERNAS_OTLP_ENDPOINT:-{endpoint or 'http://127.0.0.1:4317'}}}")
        elif key.startswith("otlp_") and exporter == "otlp":
            out.append(line)
        elif key in {"sampling_rate", "metric_interval_ms"} and exporter != "off":
            out.append(line)
        else:
            out.append("  # " + line.strip())
    return out


def _fill_clients(body: list[str], clients: list[str]) -> list[str]:
    """The template's auto block with the chosen model SDKs."""
    out: list[str] = []
    for line in body:
        if line.startswith("  llm_clients:"):
            out.append(f"  llm_clients: [{', '.join(clients)}]")
        else:
            out.append(line)
    return out


def _header(note: str, stamp: bool) -> list[str]:
    lines = [note]
    if stamp:
        lines.append(f"# generated by gernas-telemetry {__version__} on {datetime.now(UTC):%Y-%m-%d}")
    return lines + [
        "#",
        "#   check  : gernas config check .        (code and this file together)",
        "#   explain: gernas config explain <name> (what one function will record)",
        "#",
        "# Secrets never go here — they stay in environment variables.",
        "# This file is a subset of gernas.template.yaml, which ships with the package:",
        "# every key not shown here is documented there.",
    ]


def render(names: list[str], project: str) -> str:
    """The file written by ``gernas init .`` — composed from the shipped template."""
    slug = re.sub(r"[^a-z0-9-]+", "-", project.lower()).strip("-") or "my-service"
    blocks = template_sections()
    identity = {
        "service_name": slug,
        "application_id": slug,
        "use_case_id": slug,
        "business_domain": "TODO_business_domain",
        "environment": "local",
    }
    out = _header("# Gernas SDK config file — generated by `gernas init`. Review every `TODO: check`.", stamp=False)
    out += ["", "schema_version: 1"]
    out += ["", *blocks["application"][0][:3], *_fill_identity(blocks["application"][1], identity)]
    out += ["", *blocks["export"][0][:3], *_export_block(blocks["export"][1], "jsonl", "grpc", None)]
    out += ["", *blocks["auto"][0][:3], *_fill_clients(blocks["auto"][1], ["azure_openai"])]
    out += _component_sections_text(_by_section(names))
    return "\n".join(out) + "\n"


_PROFILES: tuple[tuple[str, str, str | None], ...] = (
    (
        "1",
        "LangGraph graph",
        'graph = gernas.track_langgraph(graph, agent_id="<id>", agent_type="orchestrator", provider="azure_openai")',
    ),
    (
        "2",
        "LangChain chain",
        'chain = gernas.track_langchain(chain, agent_id="<id>", agent_type="worker", provider="azure_openai")',
    ),
    (
        "3",
        "Microsoft Agent Framework agent",
        'middleware=gernas.track_agent_framework("<id>", agent_type="worker", provider="azure_openai")',
    ),
    ("4", "FastAPI / HTTP API", None),
    ("5", "Service Bus / queue worker", None),
    ("6", "Batch job", None),
    ("7", "Plain Python (no framework)", None),
)

_EXPORTS: tuple[tuple[str, str, str, str | None, str | None], ...] = (
    ("1", "This laptop — write logs/telemetry.jsonl", "jsonl", None, None),
    ("2", "This laptop — print spans to the console", "console", None, None),
    (
        "3",
        "AKS — the Collector (gernas-otel-agent:4318)",
        "otlp",
        "http",
        "http://gernas-otel-agent.{namespace}.svc.cluster.local:4318",
    ),
    ("4", "APIM edge", "otlp", "http", None),
)

_CLIENTS = {"1": "azure_openai", "2": "openai", "3": "anthropic", "4": "bedrock"}

_PRESETS = {
    "langgraph": "1",
    "langchain": "2",
    "maf": "3",
    "fastapi": "4",
    "queue": "5",
    "batch": "6",
    "plain": "7",
}

_CLIENT_KEYS = {name: key for key, name in _CLIENTS.items()}

_EXPORTS_BY_KEY = {key: rest for key, *rest in _EXPORTS}

_EXPORT_NAMES = {"jsonl": "1", "console": "2", "otlp": "3", "apim": "4"}


def _ask(prompt: str, default: str = "") -> str:
    """One answer; Enter keeps *default*. EOF ends the wizard with the defaults."""
    suffix = f" [{default}]" if default else ""
    try:
        answer = input(f"  {prompt}{suffix}: ").strip()
    except EOFError:
        print()
        return default
    return answer or default


def _choose(title: str, options: tuple[tuple[str, ...], ...], default: str) -> str:
    print(f"\n  {title}\n")
    for option in options:
        print(f"   {option[0]}  {option[1]}")
    return _ask("Choose", default)


def _clients(answer: str) -> list[str]:
    """``1,3`` -> ``["azure_openai", "anthropic"]``; ``0`` or empty -> ``[]``."""
    picked: list[str] = []
    for part in answer.replace(" ", ",").split(","):
        name = _CLIENTS.get(part.strip())
        if name and name not in picked:
            picked.append(name)
    return picked


def _backup(path: str) -> str | None:
    """Copy an existing file aside before it is overwritten. Returns the backup path."""
    if not os.path.exists(path):
        return None
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup = f"{path}.bak-{stamp}"
    shutil.copy2(path, backup)
    return backup


def _slug(project: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", project.lower()).strip("-") or "my-service"


def render_profile(
    *,
    project: str,
    profile: str,
    export: str,
    endpoint: str | None,
    identity: dict[str, str],
    llm_clients: list[str],
    names: list[str],
    unconfirmed: set[str] | None = None,
    roots: set[str] | None = None,
    functions: set[str] | None = None,
    arguments: dict[str, str] | None = None,
) -> str:
    """The ``gernas.yaml`` for one set of answers, composed from the shipped template.

    Every component section is written with every key the owner can supply, as live
    YAML: the scanned functions as entries, else one example entry per section. An
    example whose name is one of the project's *functions* is left out, so it never
    configures real code. *arguments* maps a function to its first argument.
    """
    blocks = template_sections()
    adapter = dict((key, hint) for key, _, hint in _PROFILES)[profile]
    _label, exporter, transport, _endpoint = dict((key, rest) for key, *rest in _EXPORTS)[export]

    out = _header("# Gernas SDK config file — generated by `gernas init` (guided set-up).", stamp=True)
    out += ["", "schema_version: 1"]
    out += ["", *blocks["application"][0][:3], *_fill_identity(blocks["application"][1], identity, unconfirmed)]
    out += ["", *blocks["export"][0][:3], *_export_block(blocks["export"][1], exporter, transport, endpoint)]
    out += ["", *blocks["auto"][0][:3], *_fill_clients(blocks["auto"][1], llm_clients)]

    if adapter:
        out += [
            "",
            "# The adapter instruments the run, its steps, its model calls and its tool calls:",
            f"#     {adapter}",
        ]
        if names:
            out += [
                "#",
                "# You also decorated these functions yourself, so each needs an entry — otherwise",
                "# they would run untraced. Add more only for a call the adapter cannot see.",
            ]
        else:
            out += [
                "#",
                "# No @gernas.trace functions were found, so the sections below hold examples only.",
                "# Keep an entry only for a call the adapter cannot see.",
            ]

    grouped = _by_section(names, roots or set(), arguments)
    if not adapter and not grouped:
        out += [
            "",
            "# No @gernas.trace functions were found yet. Run `gernas instrument .` (menu step 2) to",
            "# decorate your entry point, then `gernas sync .` (menu step 3) adds its entry here.",
        ]
    out += [
        "",
        "# Every section below lists every key you can set. An entry marked EXAMPLE is live",
        "# config: rename it to your function and change its values, or delete it. Delete the",
        "# keys you do not need. REQUIRED keys must stay — without them the function runs untraced.",
        "# A value is fixed (tool_type: api), read from an argument ({from_arg: message.id}) or",
        "# read from the result ({from_result: status}). A RULE is {field: <path>, <condition>: <value>}",
        "# with one of: equals, not_equals, in, present, empty, gte, lte.",
    ]
    out += _component_sections_text(grouped, functions or set())
    return "\n".join(out) + "\n"


def _clients_from_names(text: str) -> list[str]:
    """``azure_openai,openai`` -> ``["azure_openai", "openai"]``; ``none`` -> ``[]``."""
    picked: list[str] = []
    for part in text.replace(" ", ",").split(","):
        name = part.strip()
        if name and name != "none" and name in _CLIENT_KEYS and name not in picked:
            picked.append(name)
    return picked


def guided(
    source: str = ".",
    *,
    force: bool = False,
    preset: str | None = None,
    export: str | None = None,
    llm: str | None = None,
    identity: dict[str, str] | None = None,
    namespace: str | None = None,
    otlp_endpoint: str | None = None,
    yes: bool = False,
) -> int:
    """Write a ``gernas.yaml`` from the answers; ask only for what was not supplied.

    The defaults come from the code: the framework, the model SDK and the entry points
    are detected first, so pressing Enter through the questions gives a file that fits.
    """
    from gernas.cli.guide import next_steps
    from gernas.cli.project import detect

    project_name = os.path.basename(os.path.abspath(source))
    output = os.path.join(source, DEFAULT_CONFIG_FILE)
    if os.path.exists(output) and not force:
        print(f"gernas init: {output} already exists (use --force to overwrite)", file=sys.stderr)
        return 1

    found = detect(source)
    detected_profile = _PRESETS[found.profile]
    given = identity or {}
    if not yes:
        print("\n  Set up telemetry — a few questions, then a file you can read.")
        seen = ", ".join(found.labels) or "no framework (plain Python)"
        models = ", ".join(found.llm_clients) or "none found"
        print(f"  Found in your code: {seen} · model SDK: {models} · {len(found.roots)} entry point(s)")
        print("  Each [default] is what the code shows — press Enter to keep it.")
    profile = (
        _PRESETS[preset]
        if preset
        else (detected_profile if yes else _choose("What does your service run?", _PROFILES, detected_profile))
    )
    if profile not in {key for key, _, _ in _PROFILES}:
        profile = detected_profile
    export_key = (
        _EXPORT_NAMES[export]
        if export
        else ("1" if yes else _choose("Where should telemetry go first? (start on this laptop)", _EXPORTS, "1"))
    )
    if export_key not in _EXPORTS_BY_KEY:
        export_key = "1"
    endpoint: str | None = None
    if export_key == "3":
        where = namespace or ("gernas-telemetry" if yes else _ask("Kubernetes namespace", "gernas-telemetry"))
        endpoint = str(_EXPORTS[2][4]).format(namespace=where)
    elif export_key == "4":
        endpoint = otlp_endpoint or ("https://<apim>/otlp" if yes else _ask("APIM OTLP endpoint", "https://<apim>/otlp"))

    slug = _slug(project_name)
    defaults = {
        "service_name": slug,
        "application_id": slug,
        "use_case_id": "UC-" + re.sub(r"[^A-Z0-9]+", "_", project_name.upper()).strip("_"),
        "business_domain": "trade_finance",
        "environment": "dev",
    }
    questions = {
        "service_name": "service name",
        "application_id": "application id",
        "use_case_id": "use case id",
        "business_domain": "business domain",
        "environment": "environment (local/dev/uat/prod)",
    }
    if not yes:
        print("\n  Identity — stamped on every span. Ask the platform team for the registered values;")
        print("  a value you keep as the default is marked in the file so it is not forgotten.")
    identity_out: dict[str, str] = {}
    unconfirmed: set[str] = set()
    for key, question in questions.items():
        if given.get(key):
            identity_out[key] = given[key]
        elif yes:
            identity_out[key] = defaults[key]
            unconfirmed.add(key)
        else:
            identity_out[key] = _ask(question, defaults[key])
            if identity_out[key] == defaults[key]:
                unconfirmed.add(key)
    unconfirmed.discard("environment")  # "dev" is a real answer on a laptop

    detected_clients = ",".join(_CLIENT_KEYS[c] for c in found.llm_clients if c in _CLIENT_KEYS) or "0"
    if llm is not None:
        llm_clients = _clients_from_names(llm)
    else:
        if not yes:
            print("\n  Which model SDKs does your code call?  1 azure_openai  2 openai  3 anthropic  4 bedrock  0 none")
            print("  Calls through these SDKs are traced with no code (tokens, latency, model).")
        llm_clients = _clients(detected_clients if yes else _ask("Choose (comma-separated)", detected_clients))

    from gernas.cli.sync import _first_argument

    roots = {r.name for r in found.roots}
    traced = [s for s in found.traced if s.decorator == "trace"]
    names = list(dict.fromkeys(s.explicit_name or s.function for s in traced))
    arguments = {}
    for site in traced:
        argument = _first_argument(found, site.qualified, site.function)
        if argument:
            arguments.setdefault(site.explicit_name or site.function, argument)
    functions = {name.split(".")[-1] for name in getattr(found, "functions", {})}
    text = render_profile(
        project=project_name,
        profile=profile,
        export=export_key,
        endpoint=endpoint,
        identity=identity_out,
        llm_clients=llm_clients,
        names=names,
        unconfirmed=unconfirmed,
        roots=roots,
        functions=functions | set(names),
        arguments=arguments,
    )
    backup = _backup(output) if force else None
    with open(output, "w", encoding="utf-8") as stream:
        stream.write(text)
    if backup:
        print(f"  kept the previous file as {backup}")

    label = dict((key, text) for key, text, _ in _PROFILES)[profile]
    exporter = dict((key, rest[1]) for key, *rest in _EXPORTS)[export_key]
    print(f"\n  created {output}   ({label} · exporter {exporter} · {len(llm_clients)} model client(s))")
    if unconfirmed:
        print(f"  still the default — confirm with the platform team: {', '.join(sorted(unconfirmed))}")
    for problem in validate(output, environ={}):
        print(f"  TODO {problem}")
    print()
    for line in next_steps(found):
        print(f"  {line}")
    return 0


TEMPLATE_NAME = "gernas" + ".template.yaml"


def template_text() -> str:
    """The starter template shipped inside the package."""
    from importlib.resources import files

    return files("gernas").joinpath(TEMPLATE_NAME).read_text(encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    from gernas.cli.scan import scan

    ap = argparse.ArgumentParser(prog="gernas init", description="write a starter gernas.yaml from the code")
    ap.add_argument("source", nargs="?", default=".", help="project directory (default: .)")
    ap.add_argument("--output", help=f"default: <source>/{DEFAULT_CONFIG_FILE}")
    ap.add_argument("--force", action="store_true", help="overwrite an existing file")
    ap.add_argument(
        "--template",
        action="store_true",
        help="write the starter template (required blocks, one commented example per section) instead of scanning",
    )
    ap.add_argument("--preset", choices=sorted(_PRESETS), help="non-interactive: the framework to configure")
    ap.add_argument("--export", choices=sorted(_EXPORT_NAMES), help="non-interactive: jsonl | console | otlp | apim")
    ap.add_argument("--llm", help="non-interactive: azure_openai,openai,anthropic,bedrock or none")
    ap.add_argument("--service-name")
    ap.add_argument("--application-id")
    ap.add_argument("--use-case-id")
    ap.add_argument("--business-domain")
    ap.add_argument("--environment")
    ap.add_argument("--namespace", help="with --export otlp: the Kubernetes namespace of the Collector")
    ap.add_argument("--otlp-endpoint", help="with --export apim: the APIM OTLP endpoint")
    ap.add_argument("--yes", action="store_true", help="take the defaults for anything not given")
    args = ap.parse_args(argv)

    output = args.output or os.path.join(args.source, DEFAULT_CONFIG_FILE)
    if os.path.exists(output) and not args.force:
        print(f"gernas init: {output} already exists (use --force to overwrite)", file=sys.stderr)
        return 1
    if args.template:
        backup = _backup(output) if args.force else None
        with open(output, "w", encoding="utf-8") as stream:
            stream.write(template_text())
        if backup:
            print(f"kept the previous file as {backup}")
        print(f"created {output} from the commented template")
        print("next: fill in application:, keep only the sections you use, rename entries to your function names,")
        print("      then run `gernas config check .`")
        return 0
    identity = {
        "service_name": args.service_name,
        "application_id": args.application_id,
        "use_case_id": args.use_case_id,
        "business_domain": args.business_domain,
        "environment": args.environment,
    }
    if any([args.preset, args.export, args.llm, args.yes, args.namespace, args.otlp_endpoint, *identity.values()]):
        return guided(
            args.source,
            force=args.force,
            preset=args.preset,
            export=args.export,
            llm=args.llm,
            identity={k: v for k, v in identity.items() if v},
            namespace=args.namespace,
            otlp_endpoint=args.otlp_endpoint,
            yes=args.yes,
        )
    sites = [s for s in scan(args.source) if s.decorator == "trace"]
    names = list(dict.fromkeys(s.explicit_name or s.function for s in sites))
    text = render(names, os.path.basename(os.path.abspath(args.source)))
    backup = _backup(output) if args.force else None
    with open(output, "w", encoding="utf-8") as stream:
        stream.write(text)
    if backup:
        print(f"kept the previous file as {backup}")
    problems = validate(output, environ={})
    counts: dict[str, int] = {}
    for name in names:
        section = guess(name)[0]
        counts[section] = counts.get(section, 0) + 1
    summary = ", ".join(f"{n} {s}" for s, n in counts.items()) or "no @gernas.trace functions found yet"
    print(f"created {output} ({summary})")
    for problem in problems:
        print(f"  TODO {problem}")
    print("next: review every 'TODO: check', then run `gernas config check .`")
    return 0


if __name__ == "__main__":
    sys.exit(main())
