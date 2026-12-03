"""``gernas instrument`` — propose ``@gernas.trace`` for entry points, show the diff, ask first.

Only two kinds of function are proposed, so the tool cannot decorate the wrong thing:

* a name declared in ``gernas.yaml`` that no ``@gernas.trace`` was found for;
* a function called from an ``if __name__ == "__main__":`` block.

The edit is insert-only: one decorator line above the ``def`` (below any existing
decorator, which is what FastAPI needs) and ``import gernas`` when it is missing. Nothing
is reordered or reformatted, and a file whose result does not parse is never written.
"""

from __future__ import annotations

import argparse
import ast
import difflib
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from gernas.cli.scan import SKIP_DIRS, scan
from gernas.settings import DEFAULT_CONFIG_FILE, SettingsError, load

_SKIP_FILES = ("test_", "conftest.py", "setup.py")


@dataclass(frozen=True)
class Target:
    """One function that should carry the decorator."""

    path: Path
    line: int
    indent: str
    name: str


def _functions(tree: ast.AST) -> list[tuple[str, str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    """``(qualified, plain, node)`` for every function in the module, classes included."""
    out: list[tuple[str, str, ast.FunctionDef | ast.AsyncFunctionDef]] = []

    def walk(body: list[ast.stmt], prefix: str = "") -> None:
        for node in body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                out.append((prefix + node.name, node.name, node))
            elif isinstance(node, ast.ClassDef):
                walk(node.body, prefix + node.name + ".")

    walk(tree.body)
    return out


def _decorated(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for decorator in node.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        if isinstance(target, ast.Attribute) and target.attr == "trace":
            return True
        if isinstance(target, ast.Name) and target.id == "trace":
            return True
    return False


def _main_calls(tree: ast.AST) -> set[str]:
    """Names called from an ``if __name__ == "__main__":`` block."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        test = node.test
        if not (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name) and test.left.id == "__name__"):
            continue
        for inner in ast.walk(node):
            if isinstance(inner, ast.Call):
                func = inner.func
                if isinstance(func, ast.Name):
                    names.add(func.id)
                elif isinstance(func, ast.Attribute):
                    names.add(func.attr)
    return names


def _python_files(source: Path) -> list[Path]:
    files = []
    for path in source.rglob("*.py"):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.name.startswith(_SKIP_FILES[0]) or path.name == _SKIP_FILES[1]:
            continue
        files.append(path)
    return sorted(files)


def find_targets(config: str, source: str) -> tuple[list[Target], list[str]]:
    """``(targets, declared_but_not_found)`` — deterministic, no guessing from names."""
    catalogue = load(config)
    sites = scan(source)
    already = {site.explicit_name or site.qualified for site in sites} | {site.function for site in sites}
    declared = [name for name in catalogue.names() if name not in already]

    root = Path(source)
    index: dict[str, list[tuple[Path, ast.AST]]] = {}
    main_called: set[str] = set()
    for path in _python_files(root):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
        except SyntaxError:  # pragma: no cover - a file that does not parse is not ours to fix
            continue
        for qualified, plain, node in _functions(tree):
            index.setdefault(qualified, []).append((path, node))
            index.setdefault(plain, []).append((path, node))
        main_called |= _main_calls(tree)

    wanted = list(declared) + sorted(main_called)
    targets: list[Target] = []
    seen: set[tuple[Path, int]] = set()
    for name in wanted:
        for path, node in index.get(name, []):
            if _decorated(node) or (path, node.lineno) in seen:  # type: ignore[attr-defined]
                continue
            seen.add((path, node.lineno))  # type: ignore[attr-defined]
            text = path.read_text(encoding="utf-8", errors="ignore").splitlines()
            line = text[node.lineno - 1] if node.lineno <= len(text) else ""  # type: ignore[attr-defined]
            targets.append(
                Target(
                    path=path,
                    line=node.lineno,  # type: ignore[attr-defined]
                    indent=line[: len(line) - len(line.lstrip())],
                    name=name,
                )
            )
    missing = [name for name in declared if name not in index]
    return sorted(targets, key=lambda t: (str(t.path), t.line)), missing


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


def _new_text(text: str, targets: list[Target]) -> str:
    lines = text.splitlines(keepends=True)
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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="gernas instrument",
        description="propose @gernas.trace for entry points, show the diff, write only on yes",
    )
    ap.add_argument("source", nargs="?", default=".", help="project directory (default: .)")
    ap.add_argument("--config", help=f"default: <source>/{DEFAULT_CONFIG_FILE}")
    ap.add_argument("--yes", action="store_true", help="apply every proposal without asking (CI)")
    args = ap.parse_args(argv)

    config = args.config or os.path.join(args.source, DEFAULT_CONFIG_FILE)
    if not os.path.exists(config):
        print(f"gernas instrument: no {DEFAULT_CONFIG_FILE} found (run `gernas init .`)", file=sys.stderr)
        return 2
    try:
        targets, missing = find_targets(config, args.source)
    except SettingsError as exc:
        print(f"gernas: {exc}", file=sys.stderr)
        return 1

    if missing:
        print(f"  declared in gernas.yaml but not found in the code: {', '.join(missing)}")

    if not targets:
        print("  every entry point already has @gernas.trace — nothing to add")
        return 0

    by_file: dict[Path, list[Target]] = {}
    for target in targets:
        by_file.setdefault(target.path, []).append(target)

    applied = 0
    for path, file_targets in sorted(by_file.items(), key=lambda item: str(item[0])):
        before = path.read_text(encoding="utf-8")
        after = _new_text(before, file_targets)
        try:
            ast.parse(after)
        except SyntaxError as exc:
            print(f"  skipped {path}: the result would not parse ({exc})")
            continue
        print(_diff(before, after, path))
        names = ", ".join(sorted({t.name for t in file_targets}))
        if not args.yes and not _confirm(f"apply to {path} ({names})?"):
            print("  kept as it is")
            continue
        path.write_text(after, encoding="utf-8")
        applied += 1

    if applied:
        print(f"\n  {applied} file(s) updated — next: gernas config check .")
    else:
        print("\n  nothing written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
