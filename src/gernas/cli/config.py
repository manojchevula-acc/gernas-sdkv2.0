"""``gernas config`` — validate, show, check or explain a Gernas config file.

* ``validate <file>``      — the file on its own; every problem together, exit 1 on any (CI gate);
* ``show <file>``          — the effective values, their source and every component's kind;
* ``check [dir]``          — the code and the file together: names used in code but missing
  from the file, entries never used, names outside ``names.registry``; exit 1 on errors;
* ``explain <name>``       — exactly what span one function produces and where each value
  comes from.
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sys
from typing import Any

from gernas._version import __version__
from gernas.settings import (
    CONTEXT_KEYS,
    DEFAULT_CONFIG_FILE,
    KIND_OPERATION,
    SECTIONS,
    SettingsError,
    describe,
    load,
    validate,
)

_SECTIONS = ("application", "infrastructure", "export", "runtime")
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
#: required attributes the SDK fills in itself when the file does not (name, version, outcome)
_SDK_DERIVED = {
    "agent_id",
    "agent_name",
    "agent_version",
    "tool_id",
    "step_id",
    "plan_id",
    "use_case_id",
    "attempt_number",
    "authorization_decision",
    "policy_decision",
    "content_blocked",
    "document_status",
    "hitl_ticket_id",
    "hitl_action",
    "hitl_outcome",
    "model_id",
}


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="gernas config", description="validate, show, check or explain gernas.yaml")
    sub = ap.add_subparsers(dest="command", required=True)
    check = sub.add_parser("validate", help="check a gernas.yaml on its own; exit 1 on any problem")
    check.add_argument("path")
    check.add_argument("--json", action="store_true", help="machine-readable report")
    show = sub.add_parser("show", help="print the effective values and the kind of every component")
    show.add_argument("path")
    show.add_argument("--json", action="store_true")
    scan = sub.add_parser("check", help="check the code and gernas.yaml together; exit 1 on errors")
    scan.add_argument("source", nargs="?", default=".", help="project directory or file (default: .)")
    scan.add_argument("--config", help="gernas.yaml (default: <source>/gernas.yaml)")
    scan.add_argument("--include-tests", action="store_true", help="also scan tests/ directories")
    scan.add_argument("--json", action="store_true")
    explain = sub.add_parser("explain", help="show the span one function produces and where each value comes from")
    explain.add_argument("name", help="the name used in code, e.g. kyc_worker or ComplianceAgent.run")
    explain.add_argument("--config", default=None, help=f"default: ./{DEFAULT_CONFIG_FILE}")
    explain.add_argument("--json", action="store_true")
    schema = sub.add_parser("schema", help="write gernas.schema.json and point gernas.yaml at it for autocomplete")
    schema.add_argument("--config", help=f"default: discovered, else ./{DEFAULT_CONFIG_FILE}")
    schema.add_argument("--out", help="schema path (default: gernas.schema.json next to gernas.yaml)")
    schema.add_argument("--stdout", action="store_true", help="print the schema instead of writing it")
    coverage = sub.add_parser("coverage", help="what the dashboards will and will not show; writes coverage-report.md")
    coverage.add_argument("--config", help=f"default: discovered, else ./{DEFAULT_CONFIG_FILE}")
    coverage.add_argument("--source", help="project directory to scan (default: the config's folder)")
    coverage.add_argument("--md", help="Markdown output (default: coverage-report.md next to gernas.yaml)")
    coverage.add_argument("--stdout", action="store_true", help="print the Markdown instead of writing a file")
    coverage.add_argument("--strict", action="store_true", help="exit 1 when an area is missing")
    export = sub.add_parser("export", help="change where telemetry goes (AKS Collector, APIM, laptop)")
    export.add_argument("--to", required=True, choices=("otlp", "apim", "jsonl", "console"))
    export.add_argument("--namespace", help="with --to otlp: the Kubernetes namespace of the Collector")
    export.add_argument("--endpoint", help="with --to apim (or otlp): the OTLP endpoint")
    export.add_argument("--config", help=f"default: discovered, else ./{DEFAULT_CONFIG_FILE}")
    export.add_argument("--yes", action="store_true", help="write without asking (CI)")
    export.add_argument("--print-env", action="store_true", help="print the deployment env: block, edit nothing")
    return ap


def _config_for(source: str, config: str | None) -> str:
    if config:
        return config
    base = source if os.path.isdir(source) else os.path.dirname(os.path.abspath(source))
    return os.path.join(base, DEFAULT_CONFIG_FILE)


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


def _generated_by(path: str) -> str | None:
    """The SDK version written into the file header by `gernas init`, if any."""
    try:
        with open(path, encoding="utf-8") as stream:
            for _ in range(20):
                line = stream.readline()
                if not line:
                    break
                found = re.match(r"#\s*generated by gernas-telemetry (\d+\.\d+\.\d+)", line)
                if found:
                    return found.group(1)
    except OSError:
        return None
    return None


def check(source: str, config: str | None = None, *, include_tests: bool = False) -> dict[str, Any]:
    """Cross-check the decorated functions under *source* with the config file."""
    from gernas.cli.scan import broken, scan

    path = _config_for(source, config)
    errors: list[str] = []
    warnings: list[str] = []
    try:
        catalogue = load(path)
    except SettingsError as exc:
        return {"config": path, "errors": [f"{path}: {e}" for e in exc.errors], "warnings": [], "sites": 0}

    stamp = _generated_by(path)
    if stamp and tuple(int(x) for x in stamp.split(".")[:2]) > tuple(int(x) for x in __version__.split(".")[:2]):
        warnings.append(
            f"{path}: generated by gernas-telemetry {stamp}, this SDK is {__version__} — "
            "regenerate with `gernas init . --force` to pick up newer keys"
        )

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
            f"{site.where}: {site.display_name!r} is not in {os.path.basename(path)}{hint} — it would run untraced"
            " — run `gernas sync .` to add it"
        )

    for name in names:
        if name not in used:
            warnings.append(f"{os.path.basename(path)}: {name!r} is declared but no @gernas.trace uses it")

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
                errors.append(f"{os.path.basename(path)}: {name!r} is not in the approved names registry")

    traced = {n for s in sites for n in s.candidates}
    for entry in catalogue.entrypoints:
        if entry not in traced:
            warnings.append(f"use_case.entrypoints: {entry!r} is not decorated with @gernas.trace anywhere")
        elif catalogue.kind_of(entry) != "use_case":
            warnings.append(f"use_case.entrypoints: {entry!r} — declare it under use_cases: to make it the request root")

    if not [s for s in sites if s.decorator == "trace"] and not _adapter_in(source):
        # a valid file and no traced code is the most common onboarding mistake: it passes
        # every other check and produces no spans, so it must not read as PASS
        errors.append(
            "nothing in this project is traced yet — no @gernas.trace and no track_langgraph / "
            "track_langchain / track_agent_framework call. Run `gernas instrument .` (menu step 2), "
            "or `gernas guide` to see what to add"
        )

    return {"config": path, "errors": errors, "warnings": warnings, "sites": len(sites)}


def _adapter_in(source: str) -> bool:
    """True when the source wraps a graph, chain or agent with a GERNAS adapter."""
    from gernas.cli.coverage import _adapter_used

    if os.path.isfile(source):
        try:
            with open(source, encoding="utf-8", errors="ignore") as stream:
                text = stream.read()
        except OSError:
            return False
        return any(f"{name}(" in text for name in ("track_langgraph", "track_langchain", "track_agent_framework"))
    return _adapter_used(source) is not None


def explain(name: str, config: str | None = None) -> dict[str, Any]:
    """What ``@gernas.trace`` on *name* produces, value by value."""
    from gernas.attributes import REQUIRED_ATTRIBUTES
    from gernas.declarative import dynamic_source
    from gernas.settings import _RULE_KEYS, _SDK_OWNED, _short

    path = config or DEFAULT_CONFIG_FILE
    catalogue = load(path)
    component = catalogue.get(name)
    if component is None:
        close = difflib.get_close_matches(name, catalogue.names(), n=1)
        return {"name": name, "found": False, "hint": close[0] if close else None, "config": path}

    kind = component.kind
    sources: dict[str, str] = {}
    if kind == "use_case":
        sources.update(dict.fromkeys(catalogue.request, "request"))
    sources.update(dict.fromkeys(catalogue.defaults.get(kind, {}), f"defaults.{kind}"))
    sources.update(dict.fromkeys(component.values, f"{_SECTION_OF.get(kind, kind)}.{name}"))
    merged = catalogue.merged(name)

    values, rules, context = [], [], []
    for key, value in merged.items():
        origin = sources.get(key, "?")
        dyn = dynamic_source(value)
        how = f"{dyn.replace('_', ' ')} {value[dyn]!r}" if dyn else repr(value)
        row = {"key": key, "value": how, "source": origin}
        (rules if key in _RULE_KEYS else context if key in (*CONTEXT_KEYS, "context_from") else values).append(row)

    op = KIND_OPERATION.get(kind)
    required = []
    for attribute in REQUIRED_ATTRIBUTES.get(op, ()) if op else ():
        short = _short(attribute)
        if short in merged:
            state = "from the file"
        elif attribute in _SDK_OWNED or short in _SDK_DERIVED:
            state = "worked out by the SDK"
        else:
            state = "not in the file — the decorator's default or the call's value is used"
        required.append({"attribute": attribute, "set": state})
    return {
        "name": name,
        "found": True,
        "config": path,
        "kind": kind,
        "span": op or "(no span — request context only)",
        "values": values,
        "rules": rules,
        "context": context,
        "required": required,
    }


def _has_key(report: dict[str, Any], key: str) -> bool:
    return any(row["key"] == key for group in ("values", "rules", "context") for row in report[group])


def _print_explain(report: dict[str, Any]) -> int:
    if not report["found"]:
        hint = f" (did you mean {report['hint']!r}?)" if report.get("hint") else ""
        print(f"{report['name']!r} is not in {report['config']}{hint}", file=sys.stderr)
        return 1
    config = report["config"]
    try:
        rel = os.path.relpath(config)
        config = config if rel.startswith("..") else rel
    except ValueError:  # another drive on Windows
        pass
    print(f"{report['name']} -> {report['span']}  [{report['kind']}]  ({config})")
    print("  every call records: duration, status (ok / error), the error type, and the request")
    print("  context (application, use case, session, task) — the rows below add to that")
    for title, rows in (("values", report["values"]), ("rules", report["rules"]), ("request context", report["context"])):
        if rows:
            print(f"  {title}:")
            for row in rows:
                print(f"    {row['key']}: {row['value']}   <- {row['source']}")
    from gernas.cli.init import _OWNER_KEYS

    unset = [key for key in _OWNER_KEYS.get(report["kind"], ()) if not _has_key(report, key)]
    hints = {
        "transaction_id": "follow one transaction across services: {from_arg: <arg>.<field>}",
        "failed_when": "a returned value that means failure: {field: status, equals: failed}",
        "business_outcome": "success | partial | failure read from the result",
        "tool_type": "api | database | messaging | mcp | function",
        "dependency": "the system behind the call (core-banking, azure_cosmos, …)",
        "retrieval_strategy": "vector | keyword | hybrid | semantic",
        "index_id": "which index was searched",
        "model_id": "the model name, when the SDK cannot see it",
        "document_type": "invoice | bill_of_lading | lc | …",
        "child_agent_id": "the agent receiving the work",
    }
    if unset:
        print(f"  not set yet — add under {report['name']}: in gernas.yaml to record more:")
        for key in unset:
            print(f"    {key:<20} {hints.get(key, '')}".rstrip())
    if report["required"]:
        print("  required attributes:")
        for row in report["required"]:
            print(f"    {row['attribute']}: {row['set']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)

    if args.command == "validate":
        problems = validate(args.path)
        if args.json:
            print(json.dumps({"valid": not problems, "errors": problems}, indent=2))
        elif problems:
            for problem in problems:
                print(f"  {problem}", file=sys.stderr)
            print(f"RESULT: FAIL ({len(problems)} problem(s))", file=sys.stderr)
        else:
            print(f"RESULT: PASS ({args.path})")
        return 0 if not problems else 1

    if args.command == "check":
        report = check(args.source, args.config, include_tests=args.include_tests)
        if args.json:
            print(json.dumps({"passed": not report["errors"], **report}, indent=2))
        else:
            for line in report["errors"]:
                print(f"  ERROR   {line}", file=sys.stderr)
            for line in report["warnings"]:
                print(f"  WARNING {line}")
            verdict = "FAIL" if report["errors"] else "PASS"
            print(
                f"RESULT: {verdict} ({report['sites']} decorated function(s), "
                f"{len(report['errors'])} error(s), {len(report['warnings'])} warning(s); {report['config']})"
            )
        return 1 if report["errors"] else 0

    if args.command == "explain":
        try:
            report = explain(args.name, args.config)
        except SettingsError as exc:
            print(f"gernas config: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(report, indent=2, default=str))
            return 0 if report["found"] else 1
        return _print_explain(report)

    if args.command == "schema":
        from gernas.cli.schema import main as run

        forwarded: list[str] = []
        for flag, value in (("--config", args.config), ("--out", args.out)):
            if value:
                forwarded += [flag, value]
        if args.stdout:
            forwarded.append("--stdout")
        return int(run(forwarded) or 0)

    if args.command == "export":
        from gernas.cli.golive import main as run

        forwarded = ["--to", args.to]
        for flag, value in (("--namespace", args.namespace), ("--endpoint", args.endpoint), ("--config", args.config)):
            if value:
                forwarded += [flag, value]
        if args.yes:
            forwarded.append("--yes")
        if args.print_env:
            forwarded.append("--print-env")
        return int(run(forwarded) or 0)

    if args.command == "coverage":
        from gernas.cli.coverage import main as run

        forwarded: list[str] = []
        for flag, value in (("--config", args.config), ("--source", args.source), ("--md", args.md)):
            if value:
                forwarded += [flag, value]
        if args.stdout:
            forwarded.append("--stdout")
        if args.strict:
            forwarded.append("--strict")
        return int(run(forwarded) or 0)

    try:
        described = describe(args.path)
    except SettingsError as exc:
        print(f"gernas config: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(described, indent=2, default=str))
        return 0

    print(f"source: {described['source']}")
    for section in _SECTIONS:
        print(f"{section}:")
        for key, value in described[section].items():
            print(f"  {key}: {value or '-'}")
    print(f"names registry: {described['names_registry']}")
    print(f"entrypoints: {', '.join(described['entrypoints']) or '-'}")
    print("components:")
    for name, entry in described["components"].items():
        values = ", ".join(f"{k}={v}" for k, v in entry.items() if k != "kind")
        print(f"  {name} [{entry['kind']}] {values}")
    return 0
