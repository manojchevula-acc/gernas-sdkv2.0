"""``gernas config coverage`` — what the dashboards will and will not show.

Static analysis only: ``gernas.yaml`` plus the source tree. Nothing is imported or run, so
the report can be produced in CI before the service has ever started.

Each area mirrors a dashboard panel — volume and latency per use case, agent runs, model
calls, cost, tool dependency, retrieval quality, guardrails, business outcome and
end-to-end traceability. Every area is ``OK``, ``PARTIAL``, ``MISSING`` or ``n/a``, and
every gap carries the one change that closes it.
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from gernas.cli.scan import SKIP_DIRS
from gernas.settings import DEFAULT_CONFIG_FILE, SettingsError, find_config_path, load

#: adapter calls that instrument a whole run — its steps, model calls and tool calls — from one line
_ADAPTERS = ("track_langgraph", "track_langchain", "track_agent_framework")

#: the five values every span carries; a placeholder here empties every panel
_IDENTITY = ("service_name", "application_id", "use_case_id", "business_domain", "environment")

OK, PARTIAL, MISSING, NA = "OK", "PARTIAL", "MISSING", "n/a"

#: the Markdown file written next to gernas.yaml
REPORT_NAME = "coverage-report.md"


@dataclass(frozen=True)
class Area:
    """One dashboard panel and whether the current configuration fills it."""

    key: str
    title: str
    question: str
    status: str
    detail: str
    fix: str = ""


@dataclass(frozen=True)
class Report:
    """The whole picture for one project."""

    config: str
    project: str
    areas: tuple[Area, ...]

    @property
    def covered(self) -> tuple[Area, ...]:
        return tuple(a for a in self.areas if a.status == OK)

    @property
    def partial(self) -> tuple[Area, ...]:
        return tuple(a for a in self.areas if a.status == PARTIAL)

    @property
    def missing(self) -> tuple[Area, ...]:
        return tuple(a for a in self.areas if a.status == MISSING)

    @property
    def applicable(self) -> tuple[Area, ...]:
        return tuple(a for a in self.areas if a.status != NA)


def _adapter_used(source: str) -> str | None:
    """``track_langgraph in app/graph.py`` when the source tree wraps a graph, else ``None``."""
    root = Path(source)
    if not root.is_dir():
        return None
    for path in root.rglob("*.py"):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:  # pragma: no cover - unreadable file, keep scanning
            continue
        for name in _ADAPTERS:
            if f"{name}(" in text:
                try:
                    shown = path.relative_to(root)
                except ValueError:  # pragma: no cover - outside the tree
                    shown = path
                return f"{name} in {shown}"
    return None


def _placeholders(application: dict[str, object]) -> list[str]:
    return [key for key in _IDENTITY if not application.get(key) or str(application.get(key)).startswith("TODO")]


def _unconfirmed(config: str) -> list[str]:
    """Identity keys still carrying the ``# default — confirm`` mark written by ``gernas init``."""
    from gernas.cli.init import DEFAULT_MARK

    try:
        with open(config, encoding="utf-8") as stream:
            lines = stream.readlines()
    except OSError:
        return []
    return [key for key in _IDENTITY for line in lines if line.startswith(f"  {key}:") and DEFAULT_MARK in line]


def _signals(source: str) -> object | None:
    """What the code does (framework, HTTP / DB clients, search, policy checks); None if unreadable."""
    if not os.path.isdir(source):
        return None
    try:
        from gernas.cli.project import detect

        return detect(source)
    except Exception:  # noqa: BLE001 - the report must still be written
        return None


def analyse(config: str, source: str = ".") -> Report:
    """Build the report for *config*, scanning *source* for adapter calls."""
    from gernas.cli.sync import example_names

    catalogue = load(config)
    with open(config, encoding="utf-8") as stream:
        examples = example_names(stream.read().splitlines())

    def configured(kind: str) -> list:
        # an EXAMPLE entry is a placeholder written by `gernas init`, not configured code
        return [c for c in catalogue.of_kind(kind) if c.name not in examples]

    use_cases = configured("use_case")
    agents = configured("agent")
    tools = configured("tool")
    retrievers = configured("retrieval")
    guardrails = configured("guardrail")
    llms = configured("llm")
    adapter = _adapter_used(source)
    # YAML 1.1 reads ``off`` as the boolean False, so normalise before comparing
    exporter = str(catalogue.export.get("exporter", "otlp")).lower()
    rate_card = str(catalogue.runtime.get("rate_card_path") or "")
    clients = [str(c) for c in (catalogue.auto.get("llm_clients") or []) if c]
    placeholders = _placeholders(dict(catalogue.application))
    unconfirmed = [key for key in _unconfirmed(config) if key not in placeholders]
    code = _signals(source)
    # an area is n/a when the code shows no sign of it — a batch job has no agents to chart
    uses_agents = code is None or bool(getattr(code, "agentic", False))
    uses_tools = code is None or bool(getattr(code, "tool", False))
    uses_retrieval = code is None or bool(getattr(code, "retrieval", False))
    uses_guardrails = code is None or bool(getattr(code, "guardrail", False))
    uses_models = code is None or bool(getattr(code, "llm_clients", None)) or uses_agents
    with_transaction = [c for c in use_cases if c.values.get("transaction_id")]
    with_outcome = [c for c in use_cases if c.values.get("failed_when") or c.values.get("success_when")]

    areas: list[Area] = []

    areas.append(
        Area(
            "telemetry",
            "Telemetry export",
            "Does anything leave the process?",
            MISSING if exporter in {"off", "false", "none", "disabled"} else OK,
            "export.exporter is off" if exporter in {"off", "false", "none", "disabled"} else f"exporter {exporter}",
            (
                "set exporter to otlp (AKS) or jsonl (laptop)"
                if exporter in {"off", "false", "none", "disabled"}
                else ""
            ),
        )
    )

    if not catalogue.application:
        areas.append(
            Area(
                "identity",
                "Identity",
                "Can every row be split by use case, application and domain?",
                MISSING,
                "application: is empty",
                "fill service_name, application_id, use_case_id, business_domain and environment",
            )
        )
    elif placeholders:
        areas.append(
            Area(
                "identity",
                "Identity",
                "Can every row be split by use case, application and domain?",
                PARTIAL,
                f"still a placeholder: {', '.join(placeholders)}",
                "set the registered values (ask the platform team)",
            )
        )
    elif unconfirmed:
        areas.append(
            Area(
                "identity",
                "Identity",
                "Can every row be split by use case, application and domain?",
                PARTIAL,
                f"still the generated default: {', '.join(unconfirmed)}",
                "set the registered values (ask the platform team), then delete the '# default' comment",
            )
        )
    else:
        areas.append(
            Area(
                "identity",
                "Identity",
                "Can every row be split by use case, application and domain?",
                OK,
                "all five values set",
            )
        )

    if use_cases:
        areas.append(
            Area(
                "use_case",
                "Use-case volume, latency and errors",
                "Is there a root span per request?",
                OK,
                f"{len(use_cases)} use case(s)",
            )
        )
    else:
        areas.append(
            Area(
                "use_case",
                "Use-case volume, latency and errors",
                "Is there a root span per request?",
                MISSING,
                "no use_cases: entry — no root span, so volume and latency have no row",
                "run `gernas instrument .` (menu step 2) — it decorates the entry point — then `gernas sync .`",
            )
        )

    if with_transaction:
        areas.append(
            Area(
                "transaction",
                "End-to-end traceability",
                "Can one transaction be followed across services?",
                OK,
                f"{len(with_transaction)} of {len(use_cases)} use case(s) carry a transaction id",
            )
        )
    elif use_cases:
        areas.append(
            Area(
                "transaction",
                "End-to-end traceability",
                "Can one transaction be followed across services?",
                PARTIAL,
                "no use_cases entry sets transaction_id",
                "add transaction_id: {from_arg: <field>} (or {from_context: transaction_id})",
            )
        )
    else:
        areas.append(
            Area(
                "transaction",
                "End-to-end traceability",
                "Can one transaction be followed across services?",
                MISSING,
                "no use case to attach a transaction id to",
                "add use_cases: first",
            )
        )

    if agents:
        areas.append(
            Area(
                "agent",
                "Agent runs",
                "Steps, retries, loops and termination reason.",
                OK,
                f"{len(agents)} agent(s)",
            )
        )
    elif adapter:
        areas.append(
            Area(
                "agent",
                "Agent runs",
                "Steps, retries, loops and termination reason.",
                OK,
                f"covered by {adapter}",
            )
        )
    elif not uses_agents:
        areas.append(
            Area(
                "agent",
                "Agent runs",
                "Steps, retries, loops and termination reason.",
                NA,
                "no agent framework in the code — add agents: if you wrote an agent yourself",
            )
        )
    else:
        areas.append(
            Area(
                "agent",
                "Agent runs",
                "Steps, retries, loops and termination reason.",
                MISSING,
                "no agents: entry and no adapter call found",
                "add agents: <name> with agent_type, or wrap the graph with "
                "gernas.track_langgraph / track_langchain / track_agent_framework",
            )
        )

    if llms or clients:
        detail = f"{len(llms)} llm entry(ies)" if llms else f"auto.llm_clients: {', '.join(clients)}"
        areas.append(Area("llm", "Model calls", "Tokens, latency and time to first token.", OK, detail))
    elif not uses_models:
        areas.append(
            Area(
                "llm",
                "Model calls",
                "Tokens, latency and time to first token.",
                NA,
                "no model SDK or agent framework in the code",
            )
        )
    else:
        areas.append(
            Area(
                "llm",
                "Model calls",
                "Tokens, latency and time to first token.",
                MISSING,
                "no llm entry and auto.llm_clients is empty",
                "set auto.llm_clients: [azure_openai], or add llms: for a custom client",
            )
        )

    if rate_card:
        areas.append(
            Area("cost", "Cost", "Is a rate card configured so cost is not null?", OK, f"rate card {rate_card}")
        )
    elif llms or clients:
        areas.append(
            Area(
                "cost",
                "Cost",
                "Is a rate card configured so cost is not null?",
                PARTIAL,
                "model calls are traced but cost is null",
                "set runtime.rate_card_path so tokens become cost",
            )
        )
    else:
        areas.append(
            Area(
                "cost",
                "Cost",
                "Is a rate card configured so cost is not null?",
                NA,
                "no model calls configured, so there is no cost to report",
            )
        )

    if tools:
        areas.append(
            Area(
                "tool",
                "Tool calls",
                "Which tools are slow or failing, and what depends on what?",
                OK,
                f"{len(tools)} tool(s)",
            )
        )
    elif adapter:
        areas.append(
            Area(
                "tool",
                "Tool calls",
                "Which tools are slow or failing, and what depends on what?",
                OK,
                f"covered by {adapter}",
            )
        )
    elif not uses_tools:
        areas.append(
            Area(
                "tool",
                "Tool calls",
                "Which tools are slow or failing, and what depends on what?",
                NA,
                "no HTTP, database or storage client in the code",
            )
        )
    else:
        areas.append(
            Area(
                "tool",
                "Tool calls",
                "Which tools are slow or failing, and what depends on what?",
                MISSING,
                "no tools: entry and no adapter call found",
                "add tools: <name> with tool_type for every external call",
            )
        )

    if retrievers:
        areas.append(
            Area(
                "retrieval",
                "Retrieval quality",
                "Result counts, empty rate and scores.",
                OK,
                f"{len(retrievers)} retriever(s)",
            )
        )
    elif not uses_retrieval:
        areas.append(
            Area(
                "retrieval",
                "Retrieval quality",
                "Result counts, empty rate and scores.",
                NA,
                "no search or vector store in the code",
            )
        )
    else:
        areas.append(
            Area(
                "retrieval",
                "Retrieval quality",
                "Result counts, empty rate and scores.",
                MISSING,
                "no retrievers: entry",
                "add retrievers: <name> for each search — ignore this line if the use case does no retrieval",
            )
        )

    if guardrails:
        areas.append(
            Area(
                "guardrail",
                "Guardrails",
                "Allow / deny / warn / escalate decisions.",
                OK,
                f"{len(guardrails)} guardrail(s)",
            )
        )
    elif not uses_guardrails:
        areas.append(
            Area(
                "guardrail",
                "Guardrails",
                "Allow / deny / warn / escalate decisions.",
                NA,
                "no policy or content-safety check in the code",
            )
        )
    else:
        areas.append(
            Area(
                "guardrail",
                "Guardrails",
                "Allow / deny / warn / escalate decisions.",
                MISSING,
                "no guardrails: entry",
                "add guardrails: <name> for each policy check — ignore this line if there is none",
            )
        )

    if with_outcome:
        areas.append(
            Area(
                "outcome",
                "Business outcome",
                "Success rate, not just error rate.",
                OK,
                f"{len(with_outcome)} use case(s) define an outcome rule",
            )
        )
    elif use_cases:
        areas.append(
            Area(
                "outcome",
                "Business outcome",
                "Success rate, not just error rate.",
                PARTIAL,
                "execution_status is ok/error only — no business success rate",
                "add failed_when: {field: <field>, equals: <value>} to the use_cases entry",
            )
        )
    else:
        areas.append(
            Area(
                "outcome",
                "Business outcome",
                "Success rate, not just error rate.",
                MISSING,
                "no use case, so there is no outcome to score",
                "add use_cases: first",
            )
        )

    project = Path(config).resolve().parent.name or "project"
    return Report(config=config, project=project, areas=tuple(areas))


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def render_markdown(report: Report) -> str:
    """The report as a file a person can read without a terminal."""
    covered = len(report.covered)
    applicable = len(report.applicable)
    lines = [
        f"# Dashboard coverage — {report.project}",
        "",
        f"`{report.config}` · generated by `gernas config coverage`.",
        "",
        f"**{covered} of {applicable} areas covered.** "
        f"{len(report.missing)} missing, {len(report.partial)} partial.",
        "",
        "| # | Area | Status | Detail |",
        "|---|---|---|---|",
    ]
    for number, area in enumerate(report.areas, 1):
        lines.append(f"| {number} | {_cell(area.title)} | {area.status} | {_cell(area.detail)} |")

    gaps = [area for area in report.areas if area.status in (MISSING, PARTIAL)]
    if gaps:
        lines += ["", "## What to add", ""]
        for number, area in enumerate(report.areas, 1):
            if area.status not in (MISSING, PARTIAL):
                continue
            lines += [
                f"### {number}. {area.title} — {area.status.lower()}",
                "",
                area.question,
                "",
                f"**Now:** {area.detail}",
                "",
                f"**Add:** {area.fix}",
                "",
            ]
    else:
        lines += ["", "Every dashboard area is covered. Nothing to add.", ""]
    return "\n".join(lines) + "\n"


def render_terminal(report: Report) -> str:
    """A compact view; the Markdown file carries the detail."""
    lines = [f"dashboard coverage  {report.config}"]
    for area in report.areas:
        lines.append(f"  [{area.status:<7}] {area.title:<38} {area.detail}")
        if area.status in (MISSING, PARTIAL) and area.fix:
            lines.append(f"  {'':9} {'':38} add: {area.fix}")
    lines.append(
        f"\n  {len(report.covered)} of {len(report.applicable)} areas covered — "
        f"{len(report.missing)} missing, {len(report.partial)} partial"
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="gernas config coverage",
        description="what the dashboards will and will not show, written to a Markdown file",
    )
    ap.add_argument("--config", help=f"default: discovered, else ./{DEFAULT_CONFIG_FILE}")
    ap.add_argument("--source", default=None, help="project directory to scan (default: the config's folder)")
    ap.add_argument("--md", default=None, help=f"Markdown output (default: {REPORT_NAME} next to gernas.yaml)")
    ap.add_argument("--stdout", action="store_true", help="print the Markdown instead of writing a file")
    ap.add_argument("--strict", action="store_true", help="exit 1 when an area is missing")
    args = ap.parse_args(argv)

    config = args.config or find_config_path() or DEFAULT_CONFIG_FILE
    if not os.path.exists(config):
        print(f"gernas config coverage: no {DEFAULT_CONFIG_FILE} found (run `gernas init .`)", file=sys.stderr)
        return 2
    source = args.source or os.path.dirname(os.path.abspath(config))
    try:
        report = analyse(config, source)
    except SettingsError as exc:
        print(f"gernas config: {exc}", file=sys.stderr)
        return 1

    print(render_terminal(report))
    if args.stdout:
        print()
        print(render_markdown(report))
    else:
        target = args.md or os.path.join(os.path.dirname(os.path.abspath(config)), REPORT_NAME)
        with open(target, "w", encoding="utf-8") as stream:
            stream.write(render_markdown(report))
        print(f"\n  wrote {target}")
    if args.strict and report.missing:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
