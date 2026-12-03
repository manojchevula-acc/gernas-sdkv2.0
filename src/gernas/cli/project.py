"""What kind of project this is — read from the source, nothing imported or run.

Every guided step (``init``, ``instrument``, ``sync``, ``coverage``, ``guide`` and the
menu) asks the same questions: which framework, which model SDK, where does a request
enter, where is the graph built. They all read the answers from :func:`detect`, so the
steps cannot disagree about the project.
"""

from __future__ import annotations

import ast
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from gernas.cli.scan import SKIP_DIRS, TraceSite, is_trace_decorator, scan

#: top-level import -> framework key. Order matters for :attr:`Project.profile`.
_FRAMEWORK_IMPORTS = {
    "langgraph": "langgraph",
    "langchain": "langchain",
    "langchain_core": "langchain",
    "langchain_openai": "langchain",
    "langchain_community": "langchain",
    "agent_framework": "agent_framework",
    "fastapi": "fastapi",
    "starlette": "fastapi",
    "azure.servicebus": "servicebus",
}

FRAMEWORK_LABELS = {
    "langgraph": "LangGraph",
    "langchain": "LangChain",
    "agent_framework": "Microsoft Agent Framework",
    "fastapi": "FastAPI",
    "servicebus": "Service Bus",
}

#: framework -> the ``gernas init --preset`` it maps to, in priority order
_PROFILE_ORDER = (
    ("langgraph", "langgraph"),
    ("agent_framework", "maf"),
    ("langchain", "langchain"),
    ("servicebus", "queue"),
    ("fastapi", "fastapi"),
)

_RETRIEVAL_IMPORTS = ("azure.search", "chromadb", "faiss", "qdrant_client", "pinecone", "weaviate", "pgvector")
_GUARDRAIL_IMPORTS = ("azure.ai.contentsafety", "presidio_analyzer", "presidio_anonymizer", "guardrails")
_TOOL_IMPORTS = (
    "requests",
    "httpx",
    "aiohttp",
    "azure.cosmos",
    "azure.storage",
    "pyodbc",
    "sqlalchemy",
    "psycopg",
    "psycopg2",
    "pymongo",
    "redis",
)
_ROUTE_METHODS = {"get", "post", "put", "patch", "delete", "api_route", "websocket", "route"}
_ADAPTERS = ("track_langgraph", "track_langchain", "track_agent_framework")


@dataclass(frozen=True)
class Root:
    """A function where one request or job enters the service — the ``use_cases:`` root."""

    path: Path
    line: int
    name: str
    why: str  # "POST /check", "called from __main__", "Service Bus handler"
    decorated: bool


@dataclass(frozen=True)
class Build:
    """A single-line expression the adapter wraps or extends (``g.compile()``, ``Agent(...)``)."""

    path: Path
    line: int
    col: int  # character offset, not bytes
    end_col: int
    text: str
    framework: str


@dataclass
class Project:
    """Everything the guided steps need to know about the code."""

    root: Path
    frameworks: list[str] = field(default_factory=list)
    llm_clients: list[str] = field(default_factory=list)
    roots: list[Root] = field(default_factory=list)
    builds: list[Build] = field(default_factory=list)
    adapter: str | None = None  # "track_langgraph in app/graph.py"
    traced: list[TraceSite] = field(default_factory=list)
    functions: dict[str, list[tuple[Path, ast.FunctionDef | ast.AsyncFunctionDef]]] = field(default_factory=dict)
    calls: dict[str, set[str]] = field(default_factory=dict)  # function -> plain names it calls
    retrieval: bool = False
    guardrail: bool = False
    tool: bool = False
    files: int = 0

    @property
    def profile(self) -> str:
        """The ``--preset`` that fits best: ``langgraph`` … ``plain``."""
        for key, preset in _PROFILE_ORDER:
            if key in self.frameworks:
                return preset
        return "batch" if any(r.why == "called from __main__" for r in self.roots) else "plain"

    @property
    def agentic(self) -> bool:
        return any(f in self.frameworks for f in ("langgraph", "langchain", "agent_framework"))

    @property
    def labels(self) -> list[str]:
        return [FRAMEWORK_LABELS[f] for f in self.frameworks]

    @property
    def is_traced(self) -> bool:
        """True when running the code would produce at least one GERNAS span of its own."""
        return bool([s for s in self.traced if s.decorator == "trace"]) or self.adapter is not None

    def rel(self, path: Path) -> str:
        try:
            return str(path.relative_to(self.root))
        except ValueError:
            return str(path)


def python_files(root: Path) -> list[Path]:
    """Project files the guided steps read: no tests, no virtualenvs, no build output."""
    if root.is_file():
        return [root]
    out: list[Path] = []
    skip = SKIP_DIRS | {"tests", "test"}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip and not d.startswith(".")]
        for name in filenames:
            if name.endswith(".py") and not name.startswith("test_") and name not in ("conftest.py", "setup.py"):
                out.append(Path(dirpath) / name)
    return sorted(out)


def _imports(tree: ast.AST) -> set[str]:
    """Every imported module, as dotted names and each of their prefixes."""
    out: set[str] = set()
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names = [node.module]
        for name in names:
            parts = name.split(".")
            out.update(".".join(parts[: i + 1]) for i in range(len(parts)))
    return out


def _imported_names(tree: ast.AST) -> set[str]:
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            out.update(alias.asname or alias.name for alias in node.names)
    return out


def _route(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    """``POST /check`` when *node* is a FastAPI / Starlette route handler."""
    for deco in node.decorator_list:
        if not (isinstance(deco, ast.Call) and isinstance(deco.func, ast.Attribute)):
            continue
        method = deco.func.attr
        if method not in _ROUTE_METHODS:
            continue
        path = ""
        if deco.args and isinstance(deco.args[0], ast.Constant) and isinstance(deco.args[0].value, str):
            path = deco.args[0].value
        label = "WS" if method == "websocket" else ("HTTP" if method in ("api_route", "route") else method.upper())
        return f"{label} {path}".strip()
    return None


def _has_trace(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(is_trace_decorator(decorator) for decorator in node.decorator_list)


def _main_calls(tree: ast.AST) -> list[str]:
    """Names called from an ``if __name__ == "__main__":`` block, in order."""
    names: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        test = node.test
        if not (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name) and test.left.id == "__name__"):
            continue
        for inner in ast.walk(node):
            if isinstance(inner, ast.Call):
                func = inner.func
                name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
                if name and name not in names:
                    names.append(name)
    return names


def _functions(tree: ast.Module) -> list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    out: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]] = []

    def walk(body: list[ast.stmt], prefix: str = "") -> None:
        for node in body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                out.append((prefix + node.name, node))
            elif isinstance(node, ast.ClassDef):
                walk(node.body, prefix + node.name + ".")

    walk(tree.body)
    return out


def _called(node: ast.AST) -> set[str]:
    names: set[str] = set()
    for inner in ast.walk(node):
        if isinstance(inner, ast.Call):
            func = inner.func
            if isinstance(func, ast.Name):
                names.add(func.id)
            elif isinstance(func, ast.Attribute):
                names.add(func.attr)
    return names


def _char_col(line: str, byte_col: int) -> int:
    """AST columns are UTF-8 byte offsets; editing needs character offsets."""
    return len(line.encode("utf-8")[:byte_col].decode("utf-8", errors="ignore"))


def _builds(tree: ast.AST, lines: list[str], path: Path, frameworks: set[str]) -> list[Build]:
    """Where the adapter goes: ``<graph>.compile()``, ``Agent(...)`` or a ``prompt | llm`` chain."""
    out: list[Build] = []

    def single(node: ast.expr, framework: str) -> None:
        start, end = node.lineno, node.end_lineno  # type: ignore[attr-defined]
        if start != end or start > len(lines):
            return
        line = lines[start - 1]
        col = _char_col(line, node.col_offset)
        end_col = _char_col(line, node.end_col_offset)  # type: ignore[arg-type]
        out.append(Build(path, start, col, end_col, line[col:end_col], framework))

    for node in ast.walk(tree):
        if "langgraph" in frameworks and isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "compile" and not node.args:
                single(node, "langgraph")
        if "agent_framework" in frameworks and isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            if name in ("Agent", "ChatAgent") and not any(kw.arg == "middleware" for kw in node.keywords):
                single(node, "agent_framework")
        if (
            "langchain" in frameworks
            and "langgraph" not in frameworks
            and isinstance(node, ast.Assign)
            and isinstance(node.value, ast.BinOp)
            and isinstance(node.value.op, ast.BitOr)
        ):
            single(node.value, "langchain")
    return out


def _clients(imports: set[str], names: set[str], text: str) -> list[str]:
    found: list[str] = []
    azure = {
        "AzureOpenAI",
        "AsyncAzureOpenAI",
        "AzureChatOpenAI",
        "AzureOpenAIChatClient",  # Microsoft Agent Framework
        "AzureOpenAIResponsesClient",
        "AzureOpenAIAssistantsClient",
        "AzureAIAgentClient",
    }
    if names & azure or "AzureOpenAI(" in text:
        found.append("azure_openai")
    elif "openai" in imports or names & {"ChatOpenAI", "OpenAIChatClient", "OpenAIResponsesClient"}:
        found.append("openai")
    if "anthropic" in imports or "langchain_anthropic" in imports:
        found.append("anthropic")
    if ("boto3" in imports and "bedrock" in text) or "langchain_aws" in imports:
        found.append("bedrock")
    return found


def detect(source: str | os.PathLike[str] = ".") -> Project:
    """Read the project under *source* and describe it."""
    root = Path(source).resolve()
    project = Project(root=root if root.is_dir() else root.parent)
    frameworks: set[str] = set()
    clients: list[str] = []
    parsed: list[tuple[Path, ast.Module, list[str], set[str]]] = []

    for path in python_files(root):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(text, filename=str(path))
        except (OSError, SyntaxError, ValueError):
            continue
        project.files += 1
        imports = _imports(tree)
        names = _imported_names(tree)
        local = {fw for module, fw in _FRAMEWORK_IMPORTS.items() if module in imports}
        frameworks |= local
        for client in _clients(imports, names, text):
            if client not in clients:
                clients.append(client)
        project.retrieval |= any(m in imports for m in _RETRIEVAL_IMPORTS) or "vectorstores" in text
        project.guardrail |= any(m in imports for m in _GUARDRAIL_IMPORTS)
        project.tool |= any(m in imports for m in _TOOL_IMPORTS)
        if project.adapter is None:
            for adapter in _ADAPTERS:
                if f"{adapter}(" in text:
                    project.adapter = f"{adapter} in {project.rel(path)}"
                    break
        parsed.append((path, tree, text.splitlines(), local))

    main_calls: list[tuple[Path, str]] = []
    top_level: set[tuple[Path, int]] = set()
    for path, tree, lines, local in parsed:
        main_calls += [(path, name) for name in _main_calls(tree)]
        for qualified, node in _functions(tree):
            project.functions.setdefault(qualified, []).append((path, node))
            plain = qualified.split(".")[-1]
            if plain == qualified:
                top_level.add((path, node.lineno))
            if plain != qualified:
                project.functions.setdefault(plain, []).append((path, node))
            project.calls.setdefault(plain, set()).update(_called(node))
            lowered = plain.lower()
            if re.search(r"retriev|search|vector", lowered):
                project.retrieval = True
            if re.search(r"guard|pii|moderat|policy_check", lowered):
                project.guardrail = True
            route = _route(node) if "fastapi" in local else None
            if route:
                project.roots.append(Root(path, node.lineno, qualified, route, _has_trace(node)))
            elif "servicebus" in local and re.search(r"handle|process|on_message|receive", lowered):
                project.roots.append(Root(path, node.lineno, qualified, "Service Bus handler", _has_trace(node)))
        project.builds += _builds(tree, lines, path, local)

    # A function called from __main__ is the root of a job — but only when the project has no
    # more specific root: in a worker, main() runs the receive loop for the life of the process,
    # and the message handler is the request. The function may live in another module
    # (main.py calling agent/kyc.py), so it is looked up across the whole project.
    if not project.roots:
        seen: set[tuple[Path, int]] = set()
        for path, name in main_calls:
            # module-level functions only: `asyncio.run(...)` must not pick up a method called run
            candidates = [c for c in project.functions.get(name, []) if (c[0], c[1].lineno) in top_level]
            local_first = sorted(candidates, key=lambda item: item[0] != path)
            for where, node in local_first[:1]:
                if (where, node.lineno) in seen:
                    continue
                seen.add((where, node.lineno))
                project.roots.append(Root(where, node.lineno, name, "called from __main__", _has_trace(node)))

    project.frameworks = [key for key in FRAMEWORK_LABELS if key in frameworks]
    project.llm_clients = clients
    project.traced = scan(project.root) if root.is_dir() else scan(root)
    if project.adapter:
        project.builds = []  # the adapter is already in place
    return project


def reachable(project: Project, start: list[str], depth: int = 3) -> list[str]:
    """Project functions called (directly or a few levels down) from *start*, in call order."""
    seen: list[str] = []
    frontier = list(start)
    for _ in range(depth):
        nxt: list[str] = []
        for name in frontier:
            for callee in sorted(project.calls.get(name.split(".")[-1], set())):
                if callee in project.functions and callee not in seen and callee not in start:
                    seen.append(callee)
                    nxt.append(callee)
        frontier = nxt
    return seen


def slug(project: Project) -> str:
    """``lg_app`` — the folder name as an identifier, used for adapter agent ids."""
    return re.sub(r"[^a-z0-9]+", "_", project.root.name.lower()).strip("_") or "my_agent"


__all__ = ["FRAMEWORK_LABELS", "Build", "Project", "Root", "detect", "python_files", "reachable", "slug"]
