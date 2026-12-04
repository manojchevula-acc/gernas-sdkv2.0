"""``gernas init`` — write a starter ``gernas.yaml``, no questions asked.

The file is composed from the shipped template: the identity block (every value can be
overridden by its ``GERNAS_*`` variable), the laptop exporter (``logs/telemetry.jsonl``),
the model SDKs found in the code, and every component section. A ``@gernas.trace``
function already in the code gets its own entry, filed by its name; a section with none
gets one live EXAMPLE entry to rename. An existing file is never overwritten without
``force`` (the menu asks first), and the previous file is kept as a backup.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
from datetime import UTC, datetime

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

def guess(name: str) -> tuple[str, tuple[str, ...]]:
    """``(section, entry lines)`` for a function name."""
    lowered = name.lower().split(".")[-1]
    for pattern, section, lines in _GUESSES:
        if re.search(pattern, lowered):
            return section, lines
    return "steps", (f"step_type: {re.sub(r'[^a-z0-9_]', '_', lowered)}",)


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

#: written on the first line of an example entry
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


def _fill_identity(body: list[str], identity: dict[str, str]) -> list[str]:
    """Replace the template's example defaults with *identity*, keeping the env-var form."""
    out: list[str] = []
    for line in body:
        for key, value in identity.items():
            if line.startswith(f"  {key}: ${{"):
                line = re.sub(r"(\$\{GERNAS_[A-Z_]+:-)[^}]*\}", lambda m, v=value: m.group(1) + v + "}", line)
        out.append(line)
    return out


def _export_block(body: list[str]) -> list[str]:
    """The template's export block for the laptop default: ``logs/telemetry.jsonl``.

    The OTLP keys stay in the file, commented, for the deployment to switch on (or to set
    through ``GERNAS_EXPORTER`` / ``GERNAS_OTLP_ENDPOINT`` without editing the file).
    """
    out: list[str] = []
    for line in body:
        found = re.match(r"^  ([a-z_]+):", line)
        if not found:
            out.append(line)
        elif found.group(1) == "exporter":
            out.append("  exporter: ${GERNAS_EXPORTER:-jsonl}")
        elif found.group(1) in {"jsonl_path", "sampling_rate", "metric_interval_ms"}:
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


def _header(note: str) -> list[str]:
    return [
        note,
        "#",
        "#   check: gernas check .   (this file and the code together)",
        "#   docs : gernas docs      (how to instrument your framework)",
        "#",
        "# Secrets never go here — they stay in environment variables.",
        "# This file is a subset of gernas.template.yaml, which ships with the package:",
        "# every key not shown here is documented there.",
    ]


def render(
    names: list[str],
    project: str,
    llm_clients: list[str] | None = None,
    functions: set[str] = frozenset(),
) -> str:
    """The file written by ``gernas init`` — composed from the shipped template.

    *names* (the decorated functions) get entries; every other section gets one live
    example, left out when its name is one of the project's *functions*, so an example
    never configures real code.
    """
    slug = re.sub(r"[^a-z0-9-]+", "-", project.lower()).strip("-") or "my-service"
    blocks = template_sections()
    identity = {
        "service_name": slug,
        "application_id": slug,
        "use_case_id": slug,
        "business_domain": "TODO_business_domain",
        "environment": "local",
    }
    out = _header("# Gernas SDK config file — generated by `gernas init`. Review every `TODO`.")
    out += ["", "schema_version: 1"]
    out += ["", *blocks["application"][0][:3], *_fill_identity(blocks["application"][1], identity)]
    out += ["", *blocks["export"][0][:3], *_export_block(blocks["export"][1])]
    out += ["", *blocks["auto"][0][:3], *_fill_clients(blocks["auto"][1], llm_clients or ["azure_openai"])]
    out += [
        "",
        "# Every section below lists every key you can set. An entry marked EXAMPLE is live",
        "# config: rename it to your function and change its values, or delete it. Delete the",
        "# keys you do not need. REQUIRED keys must stay — without them the function runs untraced.",
        "# A value is fixed (tool_type: api), read from an argument ({from_arg: message.id}) or",
        "# read from the result ({from_result: status}). A RULE is {field: <path>, <condition>: <value>}",
        "# with one of: equals, not_equals, in, present, empty, gte, lte.",
    ]
    out += _component_sections_text(_by_section(names), set(functions) | set(names))
    return "\n".join(out) + "\n"


def _backup(path: str) -> str | None:
    """Copy an existing file aside before it is overwritten. Returns the backup path."""
    if not os.path.exists(path):
        return None
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup = f"{path}.bak-{stamp}"
    shutil.copy2(path, backup)
    return backup


TEMPLATE_NAME = "gernas" + ".template.yaml"


def template_text() -> str:
    """The starter template shipped inside the package."""
    from importlib.resources import files

    return files("gernas").joinpath(TEMPLATE_NAME).read_text(encoding="utf-8")


def run(source: str = ".", *, force: bool = False) -> int:
    """Write ``<source>/gernas.yaml``. An existing file is kept unless *force* (then backed up)."""
    from gernas.cli.project import detect

    output = os.path.join(source, DEFAULT_CONFIG_FILE)
    if os.path.exists(output) and not force:
        print(f"  {output} already exists — nothing written (gernas init --force overwrites it)", file=sys.stderr)
        return 1
    project = detect(source)
    names = list(dict.fromkeys(s.explicit_name or s.function for s in project.traced if s.decorator == "trace"))
    functions = {name.split(".")[-1] for name in project.functions}
    text = render(names, os.path.basename(os.path.abspath(source)), project.llm_clients, functions)
    backup = _backup(output) if force else None
    with open(output, "w", encoding="utf-8") as stream:
        stream.write(text)
    if backup:
        print(f"  kept the previous file as {backup}")
    print(f"  created {output}")
    for problem in validate(output, environ={}):
        print(f"  TODO {problem}")
    print("  next: fill in application: (ask the platform team for the registered ids),")
    print("        rename or delete the EXAMPLE entries, then run Check my setup (gernas check .)")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="gernas init", description="write a starter gernas.yaml")
    ap.add_argument("source", nargs="?", default=".", help="project directory (default: .)")
    ap.add_argument("--force", action="store_true", help="overwrite an existing file (a backup is kept)")
    args = ap.parse_args(argv)
    return run(args.source, force=args.force)


if __name__ == "__main__":
    sys.exit(main())
