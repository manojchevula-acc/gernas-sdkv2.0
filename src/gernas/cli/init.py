"""``gernas init`` — write a starter ``gernas.yaml``, no questions asked.

The file is built from :mod:`gernas.keys`, the same table the loader validates against,
so it can never offer a key the SDK does not accept. It holds the identity block (every
value overridable by its ``GERNAS_*`` variable), the laptop exporter
(``logs/telemetry.jsonl``), the model SDKs found in the code, and one entry per
``@gernas.trace`` function, filed under the section its name suggests. Each entry has
its REQUIRED keys live; every other key is a span attribute the SDK fills itself, listed
as a commented line — RECOMMENDED first — with what the SDK records when it is left out.

An existing file is never overwritten without ``force`` (the menu asks first), and the
previous file is kept as a backup. ``gernas.schema.json`` is written next to it so the
editor completes and checks the file as it is typed.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
from datetime import UTC, datetime

from gernas import keys
from gernas.settings import DEFAULT_CONFIG_FILE, SECTIONS, validate

#: (name pattern, section, REQUIRED values) — first match wins
_GUESSES: tuple[tuple[str, str, dict[str, str]], ...] = (
    (r"orchestrat", "agents", {"agent_type": "orchestrator"}),
    (r"agent|worker|_run$|^run$", "agents", {"agent_type": "worker"}),
    (r"embed", "embeddings", {"provider": "azure_openai"}),
    (r"llm|chat|completion|gpt|invoke_model|_model$|^model_", "llms", {"provider": "azure_openai"}),
    (r"retriev|search|vector|rag", "retrievers", {}),
    (r"guard|policy|pii|screen", "guardrails", {"policy_id": "TODO-POLICY-ID"}),
    (r"moderat|safety", "content_safety", {"safety_category": "harmful_content"}),
    (r"document|ocr|parse|extract", "documents", {"document_type": "TODO_document_type"}),
    (r"handle|endpoint|entry|request|message|process", "use_cases", {}),
    (r"mcp", "tools", {"tool_type": "mcp"}),
    (r"db|cosmos|sql|mongo|redis|database|table", "tools", {"tool_type": "database"}),
    (r"queue|servicebus|publish|enqueue|topic", "tools", {"tool_type": "messaging"}),
    (r"api|http|post|get_|fetch|lookup|call|read|write|upload|download|blob|tool", "tools", {"tool_type": "api"}),
)

#: REQUIRED values written when the name gives no better guess
_REQUIRED_DEFAULTS = {
    "agent_type": "worker",
    "provider": "azure_openai",
    "tool_type": "api",
    "step_type": "TODO_step_type",
    "memory_operation": "read",
    "policy_id": "TODO-POLICY-ID",
    "safety_category": "TODO_safety_category",
    "document_type": "TODO_document_type",
}

#: kept for ``gernas check``: files written by older versions marked example entries this way
EXAMPLE_MARK = "# EXAMPLE"

_COMMENT_COLUMN = 50
_MAX_COLUMN = 56
#: entries written per section — enough to show the shape without a wall of hints
_MAX_ENTRIES = 2
_KIND_OF = SECTIONS
#: the order sections are written in: the request root first
_ORDER = ("use_cases", "context", *[s for s in SECTIONS if s not in ("use_cases", "context")])


def guess(name: str) -> tuple[str, dict[str, str]]:
    """``(section, REQUIRED values)`` for a function name."""
    lowered = name.lower().split(".")[-1]
    for pattern, section, values in _GUESSES:
        if re.search(pattern, lowered):
            return section, dict(values)
    if re.search(r"memory|history|recall|remember", lowered):
        return "memory", {"memory_operation": "write" if re.search(r"save|store|write|remember", lowered) else "read"}
    return "steps", {"step_type": "TODO_step_type"}


def _quoted(name: str) -> str:
    """*name* as a YAML key: plain when it is safe, quoted otherwise."""
    return name if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.\-]*", name) else f'"{name}"'


def _line(body: str, comment: str, width: int) -> str:
    if not comment:
        return body
    return f"{body:<{width}}{comment}" if len(body) < width else f"{body}  {comment}"


def entry_lines(section: str, name: str, values: dict[str, str] | None = None) -> list[str]:
    """One entry: REQUIRED keys live, then every other key commented, RECOMMENDED first."""
    kind = _KIND_OF[section]
    values = values or {}
    table = keys.KEYS[kind]
    rows: list[tuple[str, str]] = []
    for tier in keys.TIERS:
        for key, (key_tier, example, sdk) in table.items():
            if key_tier != tier:
                continue
            example = name if example == "<entry name>" else example
            if tier == keys.REQUIRED:
                value = values.get(key) or _REQUIRED_DEFAULTS.get(key, example)
                rows.append((f"    {key}: {value}", f"# REQUIRED — {sdk}"))
            else:
                label = "RECOMMENDED" if tier == keys.RECOMMENDED else "optional"
                rows.append((f"    # {key}: {example}", f"# {label} — SDK: {sdk}"))
    head = f"  {_quoted(name)}:"
    # one column for the entry; a line much longer than the rest keeps two spaces instead
    fitting = [len(body) + 2 for body, _ in rows if len(body) + 2 <= _MAX_COLUMN]
    width = max(_COMMENT_COLUMN, *fitting) if fitting else _COMMENT_COLUMN
    out = [head + ("" if rows else " {}")]
    out += [_line(body, comment, width) for body, comment in rows]
    return out


def _by_section(names: list[str], roots: set[str] | None = None) -> dict[str, list[tuple[str, dict[str, str]]]]:
    """``section -> [(name, REQUIRED values)]`` for the functions the scan found.

    A name in *roots* (a route, a queue handler, the function ``__main__`` calls) is the
    request root whatever it is called, so it always goes under ``use_cases:``.
    """
    grouped: dict[str, list[tuple[str, dict[str, str]]]] = {}
    for name in names:
        section, values = ("use_cases", {}) if roots and name in roots else guess(name)
        grouped.setdefault(section, []).append((name, values))
    return grouped


_HEADER = """\
{modeline}
# Gernas SDK config — generated by `gernas init`. Replace every TODO, then: gernas check .
#
# Every key under a section is a span attribute. The SDK fills all of them by itself.
#   REQUIRED     must be set — without it that function is not traced
#   RECOMMENDED  the SDK's fallback is weak (shown after "SDK:"); set it for complete dashboards
#   optional     the SDK fills it (see "SDK:"); uncomment only if the value in the span is wrong
# Values: fixed | ${{ENV:-default}} | $args.<path> (an argument) | $result.<path> (the return value)
#         | {{from: $result.<path>, map: {{FROM: to}}, default: value}}
# Secrets never go here — they stay in environment variables.
# Every option is explained in gernas.template.yaml, shipped with the package (gernas docs).
"""


def render(
    names: list[str],
    project: str,
    llm_clients: list[str] | None = None,
    functions: set[str] = frozenset(),
    roots: set[str] | None = None,
) -> str:
    """The file written by ``gernas init``: identity, export, auto, and one entry per name."""
    from gernas.schema import MODELINE

    slug = re.sub(r"[^a-z0-9-]+", "-", project.lower()).strip("-") or "my-service"
    out = [_HEADER.format(modeline=MODELINE).rstrip("\n"), "", "schema_version: 1", ""]
    width = 68
    identity = (
        ("service_name", f"${{GERNAS_SERVICE_NAME:-{slug}}}", "REQUIRED — the deployable"),
        ("application_id", "${GERNAS_APPLICATION_ID:-TODO_application_id}", "REQUIRED — registered id"),
        ("use_case_id", "${GERNAS_USE_CASE_ID:-TODO_use_case_id}", "REQUIRED — registered id"),
        ("business_domain", "${GERNAS_BUSINESS_DOMAIN:-TODO_business_domain}", "REQUIRED — e.g. trade_finance"),
        ("environment", "${GERNAS_ENVIRONMENT:-local}", "REQUIRED — local | dev | uat | prod"),
        ("service_version", "${GERNAS_SERVICE_VERSION:-0.0.0}", "RECOMMENDED — SDK: 0.0.0; set it from CI"),
    )
    out.append("application:")
    out += [_line(f"  {key}: {value}", f"# {note}", width) for key, value, note in identity]
    out += [
        "",
        "export:",
        _line("  exporter: ${GERNAS_EXPORTER:-jsonl}", "# otlp | console | jsonl | off", width),
        _line("  jsonl_path: ${GERNAS_JSONL_PATH:-logs/telemetry.jsonl}", "# used by exporter: jsonl", width),
        _line("  # otlp_endpoint: ${GERNAS_OTLP_ENDPOINT:-http://127.0.0.1:4318}", "# used by exporter: otlp", width),
        _line("  # otlp_transport: ${GERNAS_OTLP_TRANSPORT:-http}", "# grpc (4317) | http (4318)", width),
        "",
        "auto:",
        _line(
            f"  llm_clients: [{', '.join(llm_clients or ['azure_openai'])}]",
            "# model SDK calls traced with no entry",
            width,
        ),
    ]
    grouped = _by_section(names, roots)
    if not grouped:
        out += [
            "",
            "# No @gernas.trace function was found. Decorate the request root and the agents / tools",
            "# that matter, then run `gernas init --force` (or add the entries by hand):",
            "use_cases: {}",
        ]
    for section in _ORDER:
        if section not in grouped:
            continue
        operation = _operation(section)
        out += ["", f"{section}:{' ' * max(1, width - len(section) - 1)}# {operation}"]
        for name, values in grouped[section][:_MAX_ENTRIES]:
            out += entry_lines(section, name, values)
    return "\n".join(out) + "\n"


def _operation(section: str) -> str:
    from gernas.settings import KIND_OPERATION

    kind = _KIND_OF[section]
    op = KIND_OPERATION.get(kind)
    return f"span {op}" if op else "no span — binds request context"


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
    """The reference template shipped inside the package."""
    from importlib.resources import files

    return files("gernas").joinpath(TEMPLATE_NAME).read_text(encoding="utf-8")


def run(source: str = ".", *, force: bool = False) -> int:
    """Write ``<source>/gernas.yaml`` (and its schema). An existing file is kept unless *force*."""
    from gernas.cli.project import detect
    from gernas.cli.schema import write as write_schema

    output = os.path.join(source, DEFAULT_CONFIG_FILE)
    if os.path.exists(output) and not force:
        print(f"  {output} already exists — nothing written (gernas init --force overwrites it)", file=sys.stderr)
        return 1
    project = detect(source)
    names = list(dict.fromkeys(s.explicit_name or s.function for s in project.traced if s.decorator == "trace"))
    functions = {name.split(".")[-1] for name in project.functions}
    roots = {root.name for root in project.roots}
    text = render(names, os.path.basename(os.path.abspath(source)), project.llm_clients, functions, roots)
    backup = _backup(output) if force else None
    with open(output, "w", encoding="utf-8") as stream:
        stream.write(text)
    schema = write_schema(source)
    if backup:
        print(f"  kept the previous file as {backup}")
    print(f"  created {output} (and {os.path.basename(schema)} for editor completion)")
    for problem in validate(output, environ={}):
        print(f"  TODO {problem}")
    print("  next: fill in application: (ask the platform team for the registered ids) and every TODO,")
    print("        then run Check my setup (gernas check .)")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="gernas init", description="write a starter gernas.yaml")
    ap.add_argument("source", nargs="?", default=".", help="project directory (default: .)")
    ap.add_argument("--force", action="store_true", help="overwrite an existing file (a backup is kept)")
    args = ap.parse_args(argv)
    return run(args.source, force=args.force)


if __name__ == "__main__":
    sys.exit(main())
