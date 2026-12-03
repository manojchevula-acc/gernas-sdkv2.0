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
    allowed_keys,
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
_TABLE_ROW = re.compile(r"^#\s{2,}([a-z_]+):\s{2,}(REQUIRED|OPTIONAL)\s{2,}(.*)$")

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

#: the name used in the commented example of a section the scan found nothing for
_EXAMPLE_NAMES = {
    "use_cases": "handle_message",
    "context": "request_values",
    "agents": "lc_compliance",
    "llms": "gpt-4o",
    "embeddings": "embed_query",
    "tools": "lookup_customer",
    "retrievers": "policy_search",
    "memory": "load_history",
    "steps": "call_model",
    "planning": "make_plan",
    "delegations": "hand_off",
    "guardrails": "pii_check",
    "content_safety": "moderate_output",
    "documents": "parse_policy",
    "hitl": "approve_payment",
}

#: a plausible value per key, so the example reads like a real entry
_EXAMPLE_VALUES = {
    "agent_type": "worker",
    "agent_id": "<the entry name>",
    "provider": "azure_openai",
    "model_id": "gpt-4o",
    "deployment_id": "gpt-4o",
    "step_type": "<the entry name>",
    "memory_operation": "read",
    "policy_id": "pii-v1",
    "safety_category": "harmful",
    "tool_type": "api",
    "tool_id": "<the entry name>",
    "dependency": "core-banking",
    "api_operation": "POST /callback",
    "retrieval_strategy": "hybrid",
    "index_id": "policy-index",
    "document_type": "policy",
    "hitl_action": "payment_approval",
    "transaction_id": "{from_arg: message.transactionId}",
    "failed_when": "{field: status, equals: failed}",
}


def _component_sections() -> list[str]:
    """Every per-entry section, in the order the template presents them."""
    return [name for name in template_sections() if name not in _NOT_COMPONENT]


def _parse_notes(section: str) -> dict[str, tuple[bool, str, str]]:
    """``key -> (required, default if omitted, what it is)``, read from that section's table."""
    banner, body = template_sections()[section]
    raw: dict[str, list] = {}
    current: str | None = None
    for line in banner + body:
        if not line.startswith("#"):
            current = None
            continue
        found = _TABLE_ROW.match(line)
        if found:
            current = found.group(1)
            raw[current] = [found.group(2) == "REQUIRED", found.group(3).strip()]
            continue
        text = line.lstrip("#").strip()
        if text.startswith(("SET BY SDK", "EXAMPLE", "key ", "─", "Allowed keys")):
            current = None
            continue
        if current and re.match(r"^#\s{20,}\S", line):
            raw[current][1] += "  " + text

    notes: dict[str, tuple[bool, str, str]] = {}
    for key, (is_required, text) in raw.items():
        parts = re.split(r"\s{2,}", text.strip(), maxsplit=1)
        default = re.sub(r"\s+", " ", parts[0]).strip() if len(parts) > 1 else ""
        what = re.sub(r"\s+", " ", parts[1] if len(parts) > 1 else parts[0]).strip()
        if default.startswith("—") or default == "(FIXED)":
            default = ""
        notes[key] = (is_required, default, what)
    return notes


def key_notes() -> dict[str, tuple[bool, str]]:
    """Every key of every section, with the request-context keys they all accept."""
    merged = _parse_notes("request")
    for section in SECTIONS:
        for key, note in _parse_notes(section).items():
            merged.setdefault(key, note)
    merged.setdefault("failed_when", (False, "a returned value that means the call failed"))
    merged.setdefault("context_from", (False, "read the value from an argument or the request"))
    return merged


#: keys the owner must decide, per kind, beyond the REQUIRED ones. Everything else is
#: derived during the run (ids, counts, retries, context) and is not written to the file.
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


def _kept_keys(section: str) -> list[str]:
    """The keys that belong in the project file: REQUIRED first, then the owner's own facts."""
    kind = SECTIONS[section]
    allowed = allowed_keys(kind)
    required = set(_REQUIRED_BY_KIND.get(kind, ()))
    own = _parse_notes(section)
    first = [key for key in own if key in required and key in allowed]
    then = [key for key in own if key not in required and key in _OWNER_KEYS.get(kind, ()) and key in allowed]
    extra = [key for key in _OWNER_KEYS.get(kind, ()) if key in allowed and key not in own]
    return first + then + extra


def _shorten(text: str, limit: int = 120) -> str:
    """First sentence, capped, so a comment stays one readable line."""
    text = text.split(". ")[0].rstrip(".")
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _entry(section: str, name: str, *, active: bool, overrides: dict[str, str] | None = None) -> list[str]:
    """One entry with only what the owner must supply: REQUIRED keys and their own facts."""
    notes = key_notes()
    values = {**_EXAMPLE_VALUES, **(overrides or {})}

    rows: list[tuple[str, bool, str]] = []
    for key in _kept_keys(section):
        is_required, _default, _what = notes[key]
        value = values.get(key, "")
        if value == "<the entry name>":
            value = name
        body = f"    {key}: {value}".rstrip() if value else f"    {key}:"
        rows.append((body, is_required, key))
    width = max(len(body) for body, _, _ in rows) + 2

    live = [body for body, keep, _ in rows if keep]
    head = f"  {name}: {{}}" if active and not live else f"  {name}:"
    head += (
        "   # the function you decorate, or the name you pass to @gernas.trace"
        if active
        else "   # EXAMPLE — rename it to your function, then delete the \"# \" on this block"
    )

    out = [head if active else "  # " + head.strip()]
    for body, keep, key in rows:
        is_required, _default, what = notes[key]
        label = "REQUIRED" if is_required else "fill if it applies"
        line = f"{body:<{width}} # {label} — {_shorten(what)}"
        # keep the key's indentation inside the comment, so deleting "# " gives valid YAML
        out.append(line if (active and keep) else "  # " + line[2:].rstrip())
    return out


def _component_section(section: str, entries: list[tuple[str, dict[str, str]]]) -> list[str]:
    """A section with the scanned entries, or one commented example when there are none."""
    banner, _body = template_sections()[section]
    if entries:
        out = ["", *banner, f"{section}:"]
        for name, overrides in entries:
            out += _entry(section, name, active=True, overrides=overrides)
        return out
    # no "{}" here: uncommenting the example below must be enough to make it live
    out = ["", *banner, f"{section}:"]
    return out + _entry(section, _EXAMPLE_NAMES[section], active=False)


def _by_section(names: list[str], roots: set[str] | None = None) -> dict[str, list[tuple[str, dict[str, str]]]]:
    """``section -> [(name, overrides)]`` for the functions the scan found.

    A name in *roots* (a route, a queue handler, the function ``__main__`` calls) is the
    request root whatever it is called, so it always goes under ``use_cases:``.
    """
    grouped: dict[str, list[tuple[str, dict[str, str]]]] = {}
    for name in names:
        section, lines = ("use_cases", ()) if roots and name in roots else guess(name)
        overrides = {}
        for line in lines:
            key, _, value = line.partition(": ")
            overrides[key] = value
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
    grouped = _by_section(names)
    for section in _component_sections():
        out += _component_section(section, grouped.get(section, []))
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


#: sections a project without an adapter always gets, as a commented example
_PLAIN_SECTIONS = ("use_cases",)


def relevant_sections(project: object | None, adapter: bool) -> set[str]:
    """Sections worth a commented example in a new file — the rest are listed in one line."""
    if adapter:
        return set()
    wanted = set(_PLAIN_SECTIONS)
    if project is None:
        return wanted | {"tools", "retrievers"}
    if getattr(project, "tool", False):
        wanted.add("tools")
    if getattr(project, "retrieval", False):
        wanted.add("retrievers")
    if getattr(project, "guardrail", False):
        wanted.add("guardrails")
    return wanted


def render_profile(
    *,
    project: str,
    profile: str,
    export: str,
    endpoint: str | None,
    identity: dict[str, str],
    llm_clients: list[str],
    names: list[str],
    sections: set[str] | None = None,
    unconfirmed: set[str] | None = None,
    roots: set[str] | None = None,
) -> str:
    """The ``gernas.yaml`` for one set of answers, composed from the shipped template.

    Only the sections that have an entry, plus the ones in *sections*, are written; every
    other section is named in a closing comment with the command that adds it.
    """
    blocks = template_sections()
    adapter = dict((key, hint) for key, _, hint in _PROFILES)[profile]
    _label, exporter, transport, _endpoint = dict((key, rest) for key, *rest in _EXPORTS)[export]
    shown = relevant_sections(None, bool(adapter)) if sections is None else set(sections)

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
                "# No @gernas.trace functions were found, so no component sections are needed.",
                "# Add one (agents:, tools:, retrievers:, …) only for a call the adapter cannot see.",
            ]

    grouped = _by_section(names, roots or set())
    left_out: list[str] = []
    for section in _component_sections():
        if section in grouped or section in shown:
            out += _component_section(section, grouped.get(section, []))
        else:
            left_out.append(section)

    if not adapter and not grouped:
        out += [
            "",
            "# No @gernas.trace functions were found yet. Run `gernas instrument .` (menu step 2) to",
            "# decorate your entry point, then `gernas sync .` (menu step 3) adds its entry here.",
        ]
    if left_out:
        out += [
            "",
            "# Other sections you can add when the code needs them: " + ", ".join(left_out) + ".",
            "# `gernas sync .` adds them for you; `gernas guide yaml` explains each one.",
        ]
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

    adapter = dict((key, hint) for key, _, hint in _PROFILES)[profile]
    roots = {r.name for r in found.roots}
    names = list(dict.fromkeys(s.explicit_name or s.function for s in found.traced if s.decorator == "trace"))
    text = render_profile(
        project=project_name,
        profile=profile,
        export=export_key,
        endpoint=endpoint,
        identity=identity_out,
        llm_clients=llm_clients,
        names=names,
        sections=relevant_sections(found, bool(adapter)),
        unconfirmed=unconfirmed,
        roots=roots,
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
