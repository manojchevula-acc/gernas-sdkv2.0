"""Find ``@gernas.trace`` call sites in source code (AST only — nothing is imported or run)."""

from __future__ import annotations

import ast
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

#: directories never scanned
SKIP_DIRS = {
    ".git",
    ".hg",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    "node_modules",
    "site-packages",
    "build",
    "dist",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
}


@dataclass(frozen=True)
class TraceSite:
    """One decorated function."""

    path: str
    line: int
    function: str
    qualified: str  # ``Class.method`` when inside a class, else the function name
    explicit_name: str | None  # ``@gernas.trace("name")``
    kind: str | None  # ``@gernas.trace(kind="tool")``
    decorator: str  # ``trace``, or a removed per-kind form (``trace_agent`` …) that `config check` reports

    @property
    def candidates(self) -> tuple[str, ...]:
        if self.explicit_name:
            return (self.explicit_name,)
        return tuple(dict.fromkeys((self.qualified, self.function)))

    @property
    def display_name(self) -> str:
        return self.explicit_name or self.function

    @property
    def where(self) -> str:
        return f"{self.path}:{self.line}"


def _decorator_name(node: ast.expr, module_aliases: set[str], trace_aliases: set[str]) -> str | None:
    """``trace`` (or a removed ``trace_*`` form, so it can be reported) when *node* is a gernas decorator."""
    target = node.func if isinstance(node, ast.Call) else node
    if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id in module_aliases:
        return target.attr if target.attr == "trace" or target.attr.startswith("trace_") else None
    if isinstance(target, ast.Name) and target.id in trace_aliases:
        return "trace"  # ``from gernas import trace``
    return None


def _sites(tree: ast.Module, path: str) -> Iterator[TraceSite]:
    module_aliases = {"gernas"}
    trace_aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "gernas":
                    module_aliases.add(alias.asname or "gernas")
        elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "gernas":
            for alias in node.names:
                if alias.name == "trace":
                    trace_aliases.add(alias.asname or "trace")

    def visit(body: list[ast.stmt], owner: str | None) -> Iterator[TraceSite]:
        for node in body:
            if isinstance(node, ast.ClassDef):
                yield from visit(node.body, node.name)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for deco in node.decorator_list:
                    name = _decorator_name(deco, module_aliases, trace_aliases)
                    if name is None:
                        continue
                    explicit, kind = None, None
                    if isinstance(deco, ast.Call):
                        if deco.args and isinstance(deco.args[0], ast.Constant) and isinstance(deco.args[0].value, str):
                            explicit = deco.args[0].value
                        for kw in deco.keywords:
                            if kw.arg == "kind" and isinstance(kw.value, ast.Constant):
                                kind = str(kw.value.value)
                    qualified = f"{owner}.{node.name}" if owner else node.name
                    yield TraceSite(path, node.lineno, node.name, qualified, explicit, kind, name)
                yield from visit(node.body, owner)

    yield from visit(tree.body, None)


def scan(root: str | os.PathLike[str], *, include_tests: bool = False) -> list[TraceSite]:
    """Every gernas-decorated function under *root* (a file or a directory).

    ``tests`` / ``test`` directories are skipped unless *include_tests*: test code often
    decorates synthetic functions on purpose.
    """
    root_path = Path(root)
    files = [root_path] if root_path.is_file() else []
    skip = SKIP_DIRS if include_tests else SKIP_DIRS | {"tests", "test"}
    if root_path.is_dir():
        for dirpath, dirnames, filenames in os.walk(root_path):
            dirnames[:] = [d for d in dirnames if d not in skip and not d.startswith(".")]
            files.extend(Path(dirpath) / f for f in filenames if f.endswith(".py"))
    found: list[TraceSite] = []
    for file in sorted(files):
        try:
            tree = ast.parse(file.read_text(encoding="utf-8", errors="replace"), filename=str(file))
        except SyntaxError:
            continue
        rel = os.path.relpath(file, root_path if root_path.is_dir() else root_path.parent)
        found.extend(_sites(tree, rel))
    return found


__all__ = ["TraceSite", "scan"]
