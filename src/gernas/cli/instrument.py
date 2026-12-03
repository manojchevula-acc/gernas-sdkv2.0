"""``gernas instrument`` — put the instrumentation in the code, show the diff, ask first.

What is proposed comes from the code, never from a guess about the whole file:

* the **framework adapter** where the agent is built — ``g.compile()`` is wrapped in
  ``gernas.track_langgraph(...)``, a ``prompt | llm`` chain in ``gernas.track_langchain(...)``,
  and ``ChatAgent(...)`` gets ``middleware=gernas.track_agent_framework(...)``;
* ``@gernas.trace`` on every **request root**: a FastAPI / Starlette route, a Service Bus
  handler, a function called from ``if __name__ == "__main__":``, or a name declared in
  ``gernas.yaml`` that no decorator uses yet;
* then, as a separate question, the **calls inside the request** whose names say tool,
  retrieval, guardrail or document (only when no adapter traces them already).

Each edit is insert-only (one decorator line, below any route decorator) or wraps one
single-line expression; nothing is reordered or reformatted, and a file whose result
does not compile, or uses ``gernas.`` without importing it, is never written. A function
that already carries a ``trace`` / ``trace_*`` decorator (the SDK's or a project wrapper's)
is left alone. Afterwards ``gernas sync`` adds the new names to
``gernas.yaml`` so they do not run untraced.
"""

from __future__ import annotations

import argparse
import ast
import difflib
import os
import sys
from dataclasses import dataclass, replace
from pathlib import Path

from gernas.cli.project import Project, _has_trace, detect, reachable
from gernas.cli.scan import binds_gernas, code_problem
from gernas.settings import DEFAULT_CONFIG_FILE, SettingsError, load

#: sections whose functions are worth their own span when called inside a request
_INNER = {
    "tools": "tool call",
    "retrievers": "retrieval",
    "guardrails": "guardrail",
    "content_safety": "content safety",
    "documents": "document",
    "embeddings": "embedding",
}


@dataclass(frozen=True)
class Target:
    """One function that should carry the decorator."""

    path: Path
    line: int
    indent: str
    name: str
    why: str = ""
    label: str | None = None  # ``@gernas.trace("a2a_server.main")`` when *name* alone is ambiguous

    @property
    def decorator(self) -> str:
        return f'@gernas.trace("{self.label}")' if self.label else "@gernas.trace"


@dataclass(frozen=True)
class Wrap:
    """One single-line expression rewritten to add the framework adapter."""

    path: Path
    line: int
    col: int
    end_col: int
    replacement: str
    why: str


def _targets(project: Project, wanted: list[tuple[str, str]]) -> list[Target]:
    targets: list[Target] = []
    seen: set[tuple[Path, int]] = set()
    for name, why in wanted:
        for path, node in project.functions.get(name, []):
            if _has_trace(node) or (path, node.lineno) in seen:
                continue
            seen.add((path, node.lineno))
            text = path.read_text(encoding="utf-8", errors="ignore").splitlines()
            line = text[node.lineno - 1] if node.lineno <= len(text) else ""
            targets.append(Target(path, node.lineno, line[: len(line) - len(line.lstrip())], name, why))
    return sorted(_named(project, targets), key=lambda t: (str(t.path), t.line))


def _module_name(project: Project, path: Path) -> str:
    """``demos.maf_approval_demo`` for ``<root>/demos/maf_approval_demo.py``."""
    try:
        parts = list(path.relative_to(project.root).with_suffix("").parts)
    except ValueError:
        parts = [path.stem]
    if len(parts) > 1 and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _named(project: Project, targets: list[Target]) -> list[Target]:
    """Give each target an explicit name when its function name is not unique.

    A bare ``@gernas.trace`` is named after the function, so eight ``main()`` functions in
    eight files would share one ``gernas.yaml`` entry and one use-case name on the
    dashboards. Each one gets its module in front instead: ``a2a_server.main``.
    """
    places: dict[str, set[Path]] = {}
    for target in targets:
        places.setdefault(target.name, set()).add(target.path)
    for site in project.traced:  # already decorated elsewhere under the same bare name
        if site.explicit_name is None and site.decorator == "trace":
            for name in {site.function, site.qualified}:
                places.setdefault(name, set()).add(project.root / site.path)
    out = []
    for target in targets:
        if len(places.get(target.name, ())) > 1:
            target = replace(target, label=f"{_module_name(project, target.path)}.{target.name}")
        out.append(target)
    return out


def wraps(project: Project) -> list[Wrap]:
    """The adapter edits for this project (none when an adapter is already in the code)."""
    from gernas.cli.guide import adapter_line

    out: list[Wrap] = []
    for build in project.builds:
        try:
            line = build.path.read_text(encoding="utf-8", errors="ignore").splitlines()[build.line - 1]
        except (OSError, IndexError):
            continue
        indent = line[: len(line) - len(line.lstrip())]
        room = _LINE - len(line) + (build.end_col - build.col)  # what the expression may take up
        if build.framework == "agent_framework":
            if not build.text.endswith(")"):
                continue
            inside = build.text[build.text.index("(") + 1 : -1].strip()
            middleware = adapter_line(project, "agent_framework")
            replacement = build.text[:-1] + (", " if inside else "") + middleware + ")"
            if len(replacement) > room:  # one argument per line instead of one long line
                replacement = f"{build.text[:-1].rstrip()}{',' if inside else ''}\n{indent}    {middleware},\n{indent})"
            why = "Agent Framework middleware"
        else:
            replacement = adapter_line(project, build.framework, inner=build.text)
            if len(replacement) > room:
                call, _, args = replacement.partition("(")
                replacement = f"{call}(\n{indent}    {args[:-1]},\n{indent})"
            why = "LangGraph adapter" if build.framework == "langgraph" else "LangChain adapter"
        out.append(Wrap(build.path, build.line, build.col, build.end_col, replacement, why))
    return out


#: the line length the adapter edit tries to stay under
_LINE = 110


def find_targets(config: str, source: str, *, include_scripts: bool = False) -> tuple[list[Target], list[str]]:
    """``(targets, declared_but_not_found)`` for the request roots and declared names."""
    targets, missing, _ambiguous, _project = _roots(config, source, include_scripts=include_scripts)
    return targets, missing


def _roots(
    config: str, source: str, *, include_scripts: bool = False
) -> tuple[list[Target], list[str], dict[str, list[Path]], Project]:
    """``(targets, declared_but_not_found, declared_but_ambiguous, project)``.

    A declared name defined in several files (``main``) is not guessed at: decorating all of
    them would give unrelated functions one entry, so the owner picks the one they meant.
    """
    catalogue = load(config)
    project = detect(source, include_scripts=include_scripts)
    already = {s.explicit_name or s.qualified for s in project.traced} | {s.function for s in project.traced}
    declared = [name for name in catalogue.names() if name not in already]
    ambiguous: dict[str, list[Path]] = {}
    for name in declared:
        files = sorted({path for path, _node in project.functions.get(name, [])}, key=str)
        if len(files) > 1:
            ambiguous[name] = files
    wanted = [(name, "declared in gernas.yaml") for name in declared if name not in ambiguous]
    wanted += [(root.name, root.why) for root in project.roots if not root.decorated]
    missing = [name for name in declared if name not in project.functions]
    return _targets(project, wanted), missing, ambiguous, project


def inner_targets(source: str, *, include_scripts: bool = False) -> list[Target]:
    """Calls made inside a request that deserve their own span (tool, retrieval, …)."""
    from gernas.cli.init import guess

    project = detect(source, include_scripts=include_scripts)
    if project.agentic:
        return []  # the adapter records the tool and model calls of the run
    wanted: list[tuple[str, str]] = []
    for name in reachable(project, [root.name for root in project.roots]):
        section, _lines = guess(name)
        if section in _INNER:
            wanted.append((name, _INNER[section]))
    return _targets(project, wanted)


def _with_import(text: str) -> str:
    """Add ``import gernas`` after the module docstring and any ``from __future__`` import.

    Skipped only when the module already binds the name ``gernas`` — decided from the syntax
    tree, so ``from x import gernas_telemetry`` or ``from gernas import trace`` do not count.
    """
    tree = ast.parse(text)
    if binds_gernas(tree):
        return text
    lines = text.splitlines(keepends=True)
    index = 0
    body = list(tree.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        if isinstance(body[0].value.value, str):
            index = body.pop(0).end_lineno or 0
    for node in body:  # `from __future__` must stay the first statement after the docstring
        if not (isinstance(node, ast.ImportFrom) and node.module == "__future__"):
            break
        index = node.end_lineno or index
    if lines and lines[0].startswith("#!"):  # keep a shebang first
        index = max(index, 1)
    lines.insert(index, "import gernas\n\n" if index == 0 else "\nimport gernas\n")
    return "".join(lines)


def _new_text(text: str, targets: list[Target], file_wraps: list[Wrap] | None = None) -> str:
    lines = text.splitlines(keepends=True)
    for wrap in sorted(file_wraps or [], key=lambda w: (w.line, w.col), reverse=True):
        line = lines[wrap.line - 1]
        lines[wrap.line - 1] = line[: wrap.col] + wrap.replacement + line[wrap.end_col :]
    for target in sorted(targets, key=lambda t: t.line, reverse=True):
        lines.insert(target.line - 1, f"{target.indent}{target.decorator}\n")
    return _with_import("".join(lines))


def _diff(before: str, after: str, path: Path) -> str:
    return "".join(
        difflib.unified_diff(before.splitlines(True), after.splitlines(True), fromfile=str(path), tofile=str(path))
    )


def _confirm(question: str) -> bool:
    try:
        return input(f"  {question} [y/N]: ").strip().lower() in {"y", "yes"}
    except EOFError:
        print()
        return False


def _shown(path: Path) -> str:
    """A path as the owner typed it: relative to where they ran the command."""
    try:
        rel = os.path.relpath(path)
    except ValueError:  # another drive on Windows
        return str(path)
    return str(path) if rel.startswith("..") else rel


def _apply(targets: list[Target], all_wraps: list[Wrap], *, yes: bool) -> set[Path]:
    """Show one diff per file and write the files the owner says yes to."""
    by_file: dict[Path, tuple[list[Target], list[Wrap]]] = {}
    for target in targets:
        by_file.setdefault(target.path, ([], []))[0].append(target)
    for wrap in all_wraps:
        by_file.setdefault(wrap.path, ([], []))[1].append(wrap)

    applied: set[Path] = set()
    for path, (file_targets, file_wraps) in sorted(by_file.items(), key=lambda item: str(item[0])):
        before = path.read_text(encoding="utf-8")
        try:
            after = _new_text(before, file_targets, file_wraps)
        except SyntaxError as exc:
            print(f"  skipped {_shown(path)}: the result would not parse ({exc})")
            continue
        problem = code_problem(after, str(path))
        if problem:  # compiled, not just parsed: also a misplaced __future__ or a missing import
            print(f"  skipped {_shown(path)}: the result would not import ({problem})")
            continue
        print(_diff(before, after, Path(_shown(path))))
        for wrap in file_wraps:
            print(f"    line {wrap.line}: {wrap.why}")
        for target in file_targets:
            print(f"    {target.decorator} on {target.name}" + (f"  — {target.why}" if target.why else ""))
            if target.label:
                print(f"      named {target.label!r}: {target.name}() is defined in more than one file")
        names = ", ".join(sorted({t.name for t in file_targets} | {w.why for w in file_wraps}))
        if not yes and not _confirm(f"apply to {_shown(path)} ({names})?"):
            print("  kept as it is")
            continue
        path.write_text(after, encoding="utf-8")
        applied.add(path)
    return applied


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="gernas instrument",
        description="add @gernas.trace and the framework adapter, show the diff, write only on yes",
    )
    ap.add_argument("source", nargs="?", default=".", help="project directory (default: .)")
    ap.add_argument("--config", help=f"default: <source>/{DEFAULT_CONFIG_FILE}")
    ap.add_argument("--yes", action="store_true", help="apply every proposal without asking (CI)")
    ap.add_argument("--roots-only", action="store_true", help="do not offer the calls inside the request")
    ap.add_argument("--no-sync", action="store_true", help="do not offer to add the new names to gernas.yaml")
    ap.add_argument(
        "--include-scripts",
        action="store_true",
        help="also treat __main__ in demos/, examples/, scripts/, *_evaluations/ … as request roots",
    )
    args = ap.parse_args(argv)

    config = args.config or os.path.join(args.source, DEFAULT_CONFIG_FILE)
    if not os.path.exists(config):
        print(f"gernas instrument: no {DEFAULT_CONFIG_FILE} found (run `gernas init .`)", file=sys.stderr)
        return 2
    try:
        targets, missing, ambiguous, project = _roots(config, args.source, include_scripts=args.include_scripts)
    except SettingsError as exc:
        print(f"gernas: {exc}", file=sys.stderr)
        return 1

    if missing:
        print(f"  declared in gernas.yaml but not found in the code: {', '.join(missing)}")
    for name, files in ambiguous.items():
        print(f"  {name!r} is declared in gernas.yaml but defined in {len(files)} files — not decorated:")
        print(f"    {', '.join(_shown(f) for f in files)}")
        print(f'    put @gernas.trace("{name}") on the one you mean, by hand')

    adapter_edits = wraps(project)
    applied: set[Path] = set()
    if targets or adapter_edits:
        print("  Request roots and the framework adapter:\n")
        applied |= _apply(targets, adapter_edits, yes=args.yes)
    elif project.is_traced or any(r.decorated for r in project.roots):
        print("  nothing to add — every entry point already has @gernas.trace")
    else:
        print("  nothing to add automatically: no route, queue handler or __main__ call was found.")
        print("  (a main() that runs a server or an endless loop is not one request, and")
        print("  scripts in demos/, examples/ … count only with --include-scripts)")
        print("  Put @gernas.trace on the function where one request or job starts —")
        print("  `gernas guide` shows where, for your framework.")

    if not args.roots_only:
        inner = inner_targets(args.source, include_scripts=args.include_scripts)
        if inner:
            print("\n  Calls inside the request that would get their own span on the dashboards:\n")
            applied |= _apply(inner, [], yes=args.yes)

    if applied:
        print(f"\n  {len(applied)} file(s) updated")
    elif targets or adapter_edits:
        print("\n  nothing written")

    if not args.no_sync:
        from gernas.cli.sync import run as sync

        print()
        sync(config, args.source, yes=args.yes, quiet_when_done=True)
    if applied:
        print("  next: gernas config check .")
    return 0


if __name__ == "__main__":
    sys.exit(main())
