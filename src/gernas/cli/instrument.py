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
does not parse is never written. Afterwards ``gernas sync`` adds the new names to
``gernas.yaml`` so they do not run untraced.
"""

from __future__ import annotations

import argparse
import ast
import difflib
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from gernas.cli.project import Project, detect, reachable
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


@dataclass(frozen=True)
class Wrap:
    """One single-line expression rewritten to add the framework adapter."""

    path: Path
    line: int
    col: int
    end_col: int
    replacement: str
    why: str


def _decorated(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for decorator in node.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        if isinstance(target, ast.Attribute) and target.attr == "trace":
            return True
        if isinstance(target, ast.Name) and target.id == "trace":
            return True
    return False


def _targets(project: Project, wanted: list[tuple[str, str]]) -> list[Target]:
    targets: list[Target] = []
    seen: set[tuple[Path, int]] = set()
    for name, why in wanted:
        for path, node in project.functions.get(name, []):
            if _decorated(node) or (path, node.lineno) in seen:
                continue
            seen.add((path, node.lineno))
            text = path.read_text(encoding="utf-8", errors="ignore").splitlines()
            line = text[node.lineno - 1] if node.lineno <= len(text) else ""
            targets.append(Target(path, node.lineno, line[: len(line) - len(line.lstrip())], name, why))
    return sorted(targets, key=lambda t: (str(t.path), t.line))


def wraps(project: Project) -> list[Wrap]:
    """The adapter edits for this project (none when an adapter is already in the code)."""
    from gernas.cli.guide import adapter_line

    out: list[Wrap] = []
    for build in project.builds:
        if build.framework == "agent_framework":
            if not build.text.endswith(")"):
                continue
            inside = build.text[build.text.index("(") + 1 : -1].strip()
            replacement = build.text[:-1] + (", " if inside else "") + adapter_line(project, "agent_framework") + ")"
            why = "Agent Framework middleware"
        else:
            replacement = adapter_line(project, build.framework, inner=build.text)
            why = "LangGraph adapter" if build.framework == "langgraph" else "LangChain adapter"
        out.append(Wrap(build.path, build.line, build.col, build.end_col, replacement, why))
    return out


def find_targets(config: str, source: str) -> tuple[list[Target], list[str]]:
    """``(targets, declared_but_not_found)`` for the request roots and declared names."""
    targets, missing, _project = _roots(config, source)
    return targets, missing


def _roots(config: str, source: str) -> tuple[list[Target], list[str], Project]:
    catalogue = load(config)
    project = detect(source)
    already = {s.explicit_name or s.qualified for s in project.traced} | {s.function for s in project.traced}
    declared = [name for name in catalogue.names() if name not in already]
    wanted = [(name, "declared in gernas.yaml") for name in declared]
    wanted += [(root.name, root.why) for root in project.roots if not root.decorated]
    missing = [name for name in declared if name not in project.functions]
    return _targets(project, wanted), missing, project


def inner_targets(source: str) -> list[Target]:
    """Calls made inside a request that deserve their own span (tool, retrieval, …)."""
    from gernas.cli.init import guess

    project = detect(source)
    if project.agentic:
        return []  # the adapter records the tool and model calls of the run
    wanted: list[tuple[str, str]] = []
    for name in reachable(project, [root.name for root in project.roots]):
        section, _lines = guess(name)
        if section in _INNER:
            wanted.append((name, _INNER[section]))
    return _targets(project, wanted)


def _with_import(text: str) -> str:
    """Add ``import gernas`` after the module docstring when it is not already imported."""
    if "import gernas" in text or "from gernas import" in text:
        return text
    tree = ast.parse(text)
    lines = text.splitlines(keepends=True)
    index = 0
    if tree.body and isinstance(tree.body[0], ast.Expr) and isinstance(tree.body[0].value, ast.Constant):
        if isinstance(tree.body[0].value.value, str):
            index = tree.body[0].end_lineno or 0  # type: ignore[attr-defined]
    if lines and lines[0].startswith("#!"):  # keep a shebang first
        index = max(index, 1)
    lines.insert(index, "import gernas\n\n")
    return "".join(lines)


def _new_text(text: str, targets: list[Target], file_wraps: list[Wrap] | None = None) -> str:
    lines = text.splitlines(keepends=True)
    for wrap in sorted(file_wraps or [], key=lambda w: (w.line, w.col), reverse=True):
        line = lines[wrap.line - 1]
        lines[wrap.line - 1] = line[: wrap.col] + wrap.replacement + line[wrap.end_col :]
    for target in sorted(targets, key=lambda t: t.line, reverse=True):
        lines.insert(target.line - 1, f"{target.indent}@gernas.trace\n")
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
        after = _new_text(before, file_targets, file_wraps)
        try:
            ast.parse(after)
        except SyntaxError as exc:
            print(f"  skipped {_shown(path)}: the result would not parse ({exc})")
            continue
        print(_diff(before, after, Path(_shown(path))))
        for wrap in file_wraps:
            print(f"    line {wrap.line}: {wrap.why}")
        for target in file_targets:
            print(f"    @gernas.trace on {target.name}" + (f"  — {target.why}" if target.why else ""))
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
    args = ap.parse_args(argv)

    config = args.config or os.path.join(args.source, DEFAULT_CONFIG_FILE)
    if not os.path.exists(config):
        print(f"gernas instrument: no {DEFAULT_CONFIG_FILE} found (run `gernas init .`)", file=sys.stderr)
        return 2
    try:
        targets, missing, project = _roots(config, args.source)
    except SettingsError as exc:
        print(f"gernas: {exc}", file=sys.stderr)
        return 1

    if missing:
        print(f"  declared in gernas.yaml but not found in the code: {', '.join(missing)}")

    adapter_edits = wraps(project)
    applied: set[Path] = set()
    if targets or adapter_edits:
        print("  Request roots and the framework adapter:\n")
        applied |= _apply(targets, adapter_edits, yes=args.yes)
    elif project.is_traced or any(r.decorated for r in project.roots):
        print("  nothing to add — every entry point already has @gernas.trace")
    else:
        print("  nothing to add automatically: no route, queue handler or __main__ call was found.")
        print("  Put @gernas.trace on the function where one request or job starts —")
        print("  `gernas guide` shows where, for your framework.")

    if not args.roots_only:
        inner = inner_targets(args.source)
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
