"""``gernas check`` — check the code and ``gernas.yaml`` together.

1. configuration — the file exists and is valid (every problem at once);
2. imports       — no file that uses gernas would fail to import;
3. decorators    — every ``@gernas.trace`` name has an entry, every entry is used,
   no removed ``@gernas.trace_*`` decorator, names approved by ``names.registry``;
4. framework     — the LangGraph / LangChain / Agent Framework adapter is in place and
   every request root (route, queue handler, ``__main__`` call) is traced.

Errors fail the check (exit 1, the CI gate); warnings are advice.
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sys
from typing import Any

from gernas.cli.init import EXAMPLE_MARK
from gernas.cli.project import Project, detect, slug
from gernas.cli.scan import broken, scan
from gernas.settings import DEFAULT_CONFIG_FILE, SECTIONS, SettingsError, load

_SECTION_OF = {kind: section for section, kind in SECTIONS.items()}


def _removed_decorator(site: Any) -> str:
    """The migration message for a per-kind decorator (``@gernas.trace_tool`` …), removed in 0.6."""
    kind = site.decorator.removeprefix("trace_")
    kind = "context" if kind == "request_context" else kind
    section = _SECTION_OF.get(kind)
    where = f" and put {site.display_name!r} under `{section}:` in gernas.yaml" if section else ""
    return (
        f"{site.where}: @gernas.{site.decorator} was removed — use @gernas.trace{where} "
        f'(or @gernas.trace(kind="{kind}", ...) in code); the function cannot be imported until it is changed'
    )


def _config_for(source: str, config: str | None) -> str:
    if config:
        return config
    base = source if os.path.isdir(source) else os.path.dirname(os.path.abspath(source))
    return os.path.join(base, DEFAULT_CONFIG_FILE)


_EXAMPLE = re.compile(r"^  (\"?)([^\s\"#][^\"]*?)\1:\s+" + re.escape(EXAMPLE_MARK) + r"\b")


def _example_names(path: str) -> set[str]:
    """Entries still marked ``# EXAMPLE`` by ``gernas init``."""
    with open(path, encoding="utf-8") as stream:
        return {found.group(2) for line in stream if (found := _EXAMPLE.match(line))}


def load_names_registry(path: str) -> set[str] | None:
    """Approved names from ``names.registry``: a YAML list, ``{names: [...]}`` or one name per line."""
    if not path or not os.path.isfile(path):
        return None
    import yaml  # type: ignore[import-untyped]

    with open(path, encoding="utf-8") as stream:
        text = stream.read()
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        data = None
    if isinstance(data, dict):
        data = data.get("names")
    if isinstance(data, list):
        return {str(n) for n in data}
    return {line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")}


#: framework -> what its adapter does, for the frameworks that need one
_ADAPTED = {
    "langgraph": "wrap the compiled graph",
    "langchain": "wrap the chain",
    "agent_framework": "add the middleware",
}


def adapter_line(project: Project, framework: str) -> str:
    """The exact adapter code for *framework*, with this project's names."""
    names = f'agent_id="{slug(project)}"'
    provider = project.llm_clients[0] if project.llm_clients else "azure_openai"
    # "gernas" + "." keeps the attribute-name lint from reading code text as a span attribute
    module = "gernas" + "."
    if framework == "langgraph":
        return (
            f"graph = {module}track_langgraph(builder.compile(), {names}, "
            f'agent_type="orchestrator", provider="{provider}")'
        )
    if framework == "langchain":
        return f'chain = {module}track_langchain(chain, {names}, agent_type="worker", provider="{provider}")'
    return (
        f'Agent(client, ..., middleware={module}track_agent_framework("{slug(project)}", '
        f'agent_type="worker", provider="{provider}"))'
    )


def framework_todo(project: Project) -> list[str]:
    """Framework instrumentation still missing, one line each (empty when nothing is left)."""
    todo: list[str] = []
    for build in project.builds:
        where = f"{project.rel(build.path)}:{build.line}"
        todo.append(f"{where}: {_ADAPTED[build.framework]} — {adapter_line(project, build.framework)}")
    if project.agentic and not project.adapter and not project.builds:
        framework = next(f for f in project.frameworks if f in _ADAPTED)
        todo.append(
            f"{project.labels[project.frameworks.index(framework)]} found but no GERNAS adapter — "
            f"where the agent is built: {adapter_line(project, framework)}"
        )
    for root in project.roots:
        if not root.decorated:
            todo.append(
                f"{project.rel(root.path)}:{root.line}: {root.name} is a request root ({root.why}) — "
                "put @gernas.trace on it and list it under use_cases:"
            )
    return todo


def check(source: str = ".", config: str | None = None, *, include_tests: bool = False) -> dict[str, Any]:
    """Cross-check the code under *source* with its ``gernas.yaml``."""
    path = _config_for(source, config)
    if not os.path.isfile(path):
        return {
            "config": path,
            "errors": [f"{path} not found — run Initialise (gernas init) first"],
            "warnings": [],
            "sites": 0,
        }
    try:
        catalogue = load(path)
    except SettingsError as exc:
        return {"config": path, "errors": [f"{path}: {e}" for e in exc.errors], "warnings": [], "sites": 0}

    errors: list[str] = []
    warnings: list[str] = []
    file = os.path.basename(path)

    # a decorator in a file that cannot be imported records nothing — and breaks the service
    errors += [f"{problem} — fix it before running" for problem in broken(source, include_tests=include_tests)]

    sites = scan(source, include_tests=include_tests)
    used: set[str] = set()
    names = catalogue.names()
    for site in sites:
        if site.decorator != "trace":
            errors.append(_removed_decorator(site))
            continue
        matched = catalogue.find(*site.candidates)
        if matched is not None:
            used.add(matched)
            continue
        if site.kind:
            continue  # kind= in code: the file is optional for this one
        close = difflib.get_close_matches(site.display_name, names, n=1)
        hint = f" (did you mean {close[0]!r}?)" if close else ""
        errors.append(
            f"{site.where}: {site.display_name!r} is not in {file}{hint} — it would run untraced; "
            "add it under its section (use_cases:, agents:, tools: …)"
        )

    examples = _example_names(path)
    for name in names:
        if name not in used and name not in examples:
            warnings.append(f"{file}: {name!r} is declared but no @gernas.trace uses it")
    left = sorted(examples & (set(names) - used))
    if left:
        warnings.append(
            f"{file}: {len(left)} EXAMPLE entr{'y' if len(left) == 1 else 'ies'} left from Initialise "
            f"({', '.join(left)}) — rename each to your function or delete it"
        )

    shared: dict[str, list[str]] = {}
    for site in sites:
        if site.decorator == "trace" and site.explicit_name is None:
            shared.setdefault(site.qualified, []).append(site.where)
    for name, wheres in shared.items():
        files = {where.rsplit(":", 1)[0] for where in wheres}
        if len(files) > 1:
            warnings.append(
                f"{name!r} is decorated in {len(files)} files ({', '.join(wheres)}) — they share one entry "
                f'and one name on the dashboards; name each one: @gernas.trace("<module>.{name}")'
            )

    approved = load_names_registry(catalogue.names_registry)
    if catalogue.names_registry and approved is None:
        warnings.append(f"names.registry: {catalogue.names_registry!r} not found — names are not checked")
    elif approved is not None:
        for name in names:
            if name not in approved:
                errors.append(f"{file}: {name!r} is not in the approved names registry")

    traced = {n for s in sites for n in s.candidates}
    for entry in catalogue.entrypoints:
        if entry not in traced:
            warnings.append(f"use_case.entrypoints: {entry!r} is not decorated with @gernas.trace anywhere")
        elif catalogue.kind_of(entry) != "use_case":
            warnings.append(
                f"use_case.entrypoints: {entry!r} — declare it under use_cases: to make it the request root"
            )

    project = detect(source)
    if not [s for s in sites if s.decorator == "trace"] and not project.adapter:
        # a valid file and no traced code is the most common onboarding mistake: it passes
        # every other check and produces no spans, so it must not read as PASS
        errors.append(
            "nothing in this project is traced yet — no @gernas.trace and no track_langgraph / "
            "track_langchain / track_agent_framework call. See Documentation (gernas docs) for your framework"
        )
    warnings += framework_todo(project)

    return {"config": path, "errors": errors, "warnings": warnings, "sites": len(sites)}


def run(source: str = ".", config: str | None = None, *, as_json: bool = False) -> int:
    """Print the check of *source*; 0 when it passes, 1 on any error."""
    report = check(source, config)
    if as_json:
        print(json.dumps({"passed": not report["errors"], **report}, indent=2))
    else:
        for line in report["errors"]:
            print(f"  ERROR   {line}")
        for line in report["warnings"]:
            print(f"  WARNING {line}")
        verdict = "FAIL" if report["errors"] else "PASS"
        print(
            f"RESULT: {verdict} ({report['sites']} decorated function(s), "
            f"{len(report['errors'])} error(s), {len(report['warnings'])} warning(s); {report['config']})"
        )
    return 1 if report["errors"] else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="gernas check", description="check the code and gernas.yaml together")
    ap.add_argument("source", nargs="?", default=".", help="project directory or file (default: .)")
    ap.add_argument("--config", help="gernas.yaml (default: <source>/gernas.yaml)")
    ap.add_argument("--json", action="store_true", help="machine-readable report")
    args = ap.parse_args(argv)
    return run(args.source, args.config, as_json=args.json)


if __name__ == "__main__":
    sys.exit(main())
