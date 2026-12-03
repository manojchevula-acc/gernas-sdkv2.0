"""What one function *does*, read from its body — the section it belongs in and its values.

``gernas sync``, ``gernas init`` and ``gernas instrument`` used to file a decorated function
by its name alone, so a route, a model wrapper and a database call could all end up under
``use_cases:``. This module looks at the evidence instead:

* the calls it makes (``chat.completions.create``, ``search_client.search``,
  ``container.read_item``, ``graph.invoke`` …),
* the fields it reads on its arguments (``state.session_id``, ``message.transactionId``),
* the dict it returns (``{"ok": False}``, ``{"agent_run_status": False}``),
* the environment variables behind its model and index names,

and returns a :class:`Finding`: the section, why, the values the code already answers,
the values to double-check, and the inputs only the owner can give. The name is only a
tie-breaker; with no evidence a function goes to ``steps:`` and is marked for checking —
never to ``use_cases:``, which is for request roots only.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

#: placeholder written for a required value nobody but the owner knows (still a valid string)
FILL = "FILL"

#: id-like fields read on an argument -> the request-context key they fill
_ID_FIELDS: tuple[tuple[str, str], ...] = (
    (r"^(transaction_?id|transactionid|txn_?id|correlation_?id|case_?id)$", "transaction_id"),
    (r"^(session_?id|sessionid|conversation_?id|thread_?id|chat_?id)$", "session_id"),
    (r"^(task_?id|taskid|question_?id|request_?id|message_?id|job_?id)$", "task_id"),
)
_USER_FIELD = re.compile(r"^(user_?id|userid|user|principal|employee_?id)$", re.IGNORECASE)
_REQUEST_TYPE_FIELD = re.compile(
    r"^(request_?type|requested_?process|process_?type|operation|intent|action_?type)$", re.IGNORECASE
)
_CHANNEL_FIELD = re.compile(r"^channel$", re.IGNORECASE)
_CONTEXT_FROM = re.compile(r"^(application_properties|properties|headers|metadata_headers)$")

#: the request root kind -> channel
_CHANNEL = {
    "route": "api",
    "Service Bus handler": "servicebus",
    "MCP tool": "mcp",
    "Streamlit chat turn": "ui",
    "called from __main__": "batch",
}

_LLM_METHODS = {"create", "acreate"}
_LLM_CHAINS = ("chat.completions", "responses", "messages", "completions")
_INVOKE = {"invoke", "ainvoke", "stream", "astream", "batch", "abatch", "generate", "agenerate", "predict"}
_EMBED = {"embed_query", "embed_documents", "aembed_query", "aembed_documents", "get_embedding", "get_embeddings"}
_RETRIEVE = {
    "similarity_search",
    "similarity_search_with_score",
    "max_marginal_relevance_search",
    "get_relevant_documents",
    "aget_relevant_documents",
    "query_points",
    "hybrid_search",
}
_COSMOS = {"read_item", "query_items", "upsert_item", "create_item", "replace_item", "delete_item", "read_all_items"}
_BLOB = {"download_blob", "upload_blob", "get_blob_client", "list_blobs", "delete_blob", "readall"}
_SQL = {"execute", "executemany", "read_sql", "read_sql_query", "fetchall", "fetchone"}
_HTTP_VERBS = {"get", "post", "put", "patch", "delete", "request", "head"}
_DOCS = {"begin_analyze_document", "analyze_document", "extract_text", "load_and_split", "partition"}
_GRAPH_RUN = {"invoke", "ainvoke", "stream", "astream", "run", "arun"}

_GENERIC_NAMES = {"main", "run", "invoke", "call", "execute", "handler", "handle", "process", "__call__", "start"}


@dataclass
class Finding:
    """Where one function belongs and what the file should say about it."""

    name: str  # the entry name (the explicit @gernas.trace name, or the function's)
    section: str
    why: str  # one line of evidence, shown to the owner
    where: str = ""  # "app/rag.py:42"
    values: dict[str, str] = field(default_factory=dict)  # key -> YAML literal, from the code
    checks: dict[str, str] = field(default_factory=dict)  # key -> question for a guessed value
    fills: dict[str, str] = field(default_factory=dict)  # key -> what to put (owner-only input)
    suggestions: dict[str, str] = field(default_factory=dict)  # optional key -> commented example
    strong: bool = True  # False when only the name or nothing pointed here

    @property
    def open_inputs(self) -> int:
        return len(self.fills)


# ── AST helpers ───────────────────────────────────────────────────────────────


def _dotted(node: ast.AST) -> str:
    """``client.chat.completions.create`` for a call target; ``""`` when it is not a plain chain."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    elif isinstance(node, ast.Call):
        inner = _dotted(node.func)
        if inner:
            parts.append(inner + "()")
    else:
        return ".".join(reversed(parts)) if parts else ""
    return ".".join(reversed(parts))


def _calls(node: ast.AST) -> list[ast.Call]:
    return [n for n in ast.walk(node) if isinstance(n, ast.Call)]


def _params(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    args = node.args
    names = [a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)]
    return [n for n in names if n not in ("self", "cls")]


def _arg_paths(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    """Dotted reads on the parameters: ``state.session_id``, ``message.request_data.process``."""
    params = set(_params(node))
    out: list[str] = []
    for inner in ast.walk(node):
        parts: list[str] = []
        current: ast.AST = inner
        while True:
            if isinstance(current, ast.Attribute):
                parts.append(current.attr)
                current = current.value
            elif (
                isinstance(current, ast.Subscript)
                and isinstance(current.slice, ast.Constant)
                and isinstance(current.slice.value, str)
            ):
                parts.append(current.slice.value)
                current = current.value
            elif isinstance(current, ast.Call) and isinstance(current.func, ast.Attribute) and current.func.attr == "get":
                # payload.get("transactionId") reads a field too
                if current.args and isinstance(current.args[0], ast.Constant) and isinstance(current.args[0].value, str):
                    parts.append(current.args[0].value)
                current = current.func.value
            else:
                break
        if parts and isinstance(current, ast.Name) and current.id in params:
            path = ".".join([current.id, *reversed(parts)])
            if path not in out:
                out.append(path)
    return out


def _returned_keys(node: ast.AST) -> list[str]:
    """Keys of the dict literals the function returns (``return {"ok": False, ...}``)."""
    keys: list[str] = []
    for inner in ast.walk(node):
        if isinstance(inner, ast.Return) and isinstance(inner.value, ast.Dict):
            for key in inner.value.keys:
                if isinstance(key, ast.Constant) and isinstance(key.value, str) and key.value not in keys:
                    keys.append(key.value)
    return keys


def _env_var(node: ast.AST) -> str | None:
    """``X`` for ``os.getenv("X")``, ``os.environ["X"]`` or ``os.environ.get("X")``."""
    if isinstance(node, ast.Call):
        name = _dotted(node.func)
        if name.endswith(("getenv", "environ.get")) and node.args:
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                return first.value
    if isinstance(node, ast.Subscript) and _dotted(node.value).endswith("environ"):
        if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
            return node.slice.value
    return None


def _env_default(node: ast.AST | None) -> str | None:
    """The default of ``os.getenv("X", "d")`` / ``os.getenv("X") or "d"``, when it is a literal."""
    if isinstance(node, ast.Call) and len(node.args) > 1:
        second = node.args[1]
        if isinstance(second, ast.Constant) and isinstance(second.value, str | int | float):
            return str(second.value)
    if isinstance(node, ast.BoolOp) and len(node.values) > 1:
        last = node.values[-1]
        if isinstance(last, ast.Constant) and isinstance(last.value, str | int | float):
            return str(last.value)
    return None


def module_env(tree: ast.Module) -> dict[str, str]:
    """Module-level ``NAME = os.getenv("ENV", "default")`` -> ``"ENV:-default"`` (or ``"ENV"``)."""
    out: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign | ast.AnnAssign):
            value = node.value
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            env = _env_var(value) if value is not None else None
            if env is None and isinstance(value, ast.BoolOp):  # os.getenv("A") or "default"
                env = next((e for e in (_env_var(v) for v in value.values) if e), None)
            default = _env_default(value)
            if env and default is not None and re.fullmatch(r"[\w.\-/:]+", default):
                env = f"{env}:-{default}"
            if env:
                for target in targets:
                    if isinstance(target, ast.Name):
                        out[target.id] = env
                    elif isinstance(target, ast.Attribute):
                        out[target.attr] = env
    return out


def _kwarg(call: ast.Call, *names: str) -> ast.AST | None:
    for kw in call.keywords:
        if kw.arg in names:
            return kw.value
    return None


def _literal(node: ast.AST | None, env: dict[str, str]) -> str | None:
    """A YAML value for *node*: a literal, ``${ENV:-}`` for an env-backed name, else ``None``."""
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str | int | float) and not isinstance(node.value, bool):
        return str(node.value)
    direct = _env_var(node)
    if direct:
        default = _env_default(node)
        return f"${{{direct}:-{default if default is not None else ''}}}"
    name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None
    if name and name in env:
        value = env[name]
        return f"${{{value}}}" if ":-" in value else f"${{{value}:-}}"
    return None


def _id_key(leaf: str) -> str | None:
    for pattern, key in _ID_FIELDS:
        if re.match(pattern, leaf, re.IGNORECASE):
            return key
    return None


def _request_values(node: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, str]:
    """``session_id`` / ``task_id`` / ``transaction_id`` / ``channel`` / ``user_id`` from the arguments."""
    values: dict[str, str] = {}
    candidates = [*_params(node), *_arg_paths(node)]
    for path in candidates:
        leaf = path.split(".")[-1]
        key = _id_key(leaf)
        if key and key not in values:
            values[key] = f"{{from_arg: {path}}}"
        elif _USER_FIELD.match(leaf) and "user_id" not in values:
            values["user_id"] = f"{{from_arg: {path}}}"
        elif _CHANNEL_FIELD.match(leaf) and "channel" not in values:
            values["channel"] = f"{{from_arg: {path}}}"
    if "transaction_id" in values:  # transaction_id fills session_id AND task_id
        values.pop("session_id", None)
        values.pop("task_id", None)
    for param in _params(node):
        if _CONTEXT_FROM.match(param):
            values["context_from"] = f"{{from_arg: {param}}}"
            break
    return values


def _failed_when(keys: list[str]) -> str | None:
    for flag in ("ok", "success", "agent_run_status", "succeeded", "is_success"):
        if flag in keys:
            return f"{{field: {flag}, equals: false}}"
    if "status" in keys:
        return "{field: status, equals: failed}"
    if "error" in keys:
        return "{field: error, present: true}"
    return None


# ── classification ────────────────────────────────────────────────────────────


@dataclass
class Context:
    """What the classifier knows about the module a function lives in."""

    imports: set[str] = field(default_factory=set)
    env: dict[str, str] = field(default_factory=dict)
    providers: list[str] = field(default_factory=list)  # model providers found in the module
    graph_nodes: dict[str, str] = field(default_factory=dict)  # function -> node name in add_node
    agent_names: set[str] = field(default_factory=set)  # other functions classified as agents


def graph_nodes(tree: ast.AST) -> dict[str, str]:
    """``{function: node_name}`` from ``g.add_node("name", function)``."""
    out: dict[str, str] = {}
    for call in _calls(tree):
        if isinstance(call.func, ast.Attribute) and call.func.attr == "add_node" and len(call.args) >= 2:
            label, target = call.args[0], call.args[1]
            if isinstance(label, ast.Constant) and isinstance(label.value, str):
                fn = target.id if isinstance(target, ast.Name) else target.attr if isinstance(target, ast.Attribute) else None
                if fn:
                    out[fn] = label.value
    return out


def _framework(imports: set[str]) -> str | None:
    if "langgraph" in imports:
        return "langgraph"
    if "agent_framework" in imports:
        return "agent_framework"
    if any(m.startswith("langchain") for m in imports):
        return "langchain"
    return None


def _step_type(name: str) -> str:
    lowered = name.lower()
    if re.search(r"doc_?intel|document|layout|ocr|section", lowered) and re.search(
        r"layout|analy[sz]e|extract|section|ocr|read", lowered
    ):
        return "document_extraction"
    for pattern, kind in (
        (r"extract|layout|analy[sz]e|ocr|parse|section", "extraction"),
        (r"classif|categor|label", "classification"),
        (r"split|segment|chunk", "segmentation"),
        (r"group|cluster|merge", "grouping"),
        (r"valid|check|verify", "validation"),
        (r"enrich|augment", "enrichment"),
        (r"transform|map|normali", "transformation"),
        (r"llm|prompt|generat|summar|draft|pick|answer", "llm_task"),
    ):
        if re.search(pattern, lowered):
            return kind
    return re.sub(r"[^a-z0-9_]", "_", lowered.split(".")[-1])


def _agent_type(name: str, runs_graph: bool, calls_agents: int) -> tuple[str, bool]:
    """``(agent_type, sure)``."""
    lowered = name.lower()
    if re.search(r"quality|gate|validat|review|judge", lowered):
        return "gate", True
    if re.search(r"router|route_|dispatch", lowered):
        return "router", True
    if runs_graph or calls_agents >= 1 or re.search(r"orchestrat|supervisor|coordinator|planner", lowered):
        return "orchestrator", True
    return "worker", bool(re.search(r"worker|agent", lowered))


def classify(
    name: str,
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    path: Path,
    ctx: Context,
    *,
    root_why: str | None = None,
    where: str = "",
) -> Finding:
    """The :class:`Finding` for one function. *root_why* is set when it is a request root."""
    calls = _calls(node)
    dotted = [(_dotted(c.func), c) for c in calls]
    methods = {d.split(".")[-1] for d, _ in dotted}
    returned = _returned_keys(node)
    failed = _failed_when(returned)
    plain = node.name

    # 1. a request root is a use case — and nothing else is
    if root_why:
        kind = "route" if re.match(r"^(GET|POST|PUT|PATCH|DELETE|HTTP|WS)\b", root_why) else root_why
        finding = Finding(name, "use_cases", f"request root — {root_why}", where)
        finding.values["channel"] = _CHANNEL.get(kind, "api")
        typed = next((p for p in _arg_paths(node) if _REQUEST_TYPE_FIELD.match(p.split(".")[-1])), None)
        finding.values["request_type"] = (
            f"{{from_arg: {typed}}}" if typed else re.sub(r"[^a-z0-9_]", "_", name.split(".")[-1].lower())
        )
        request = _request_values(node)
        request.pop("channel", None)  # the root's own channel wins over an argument called channel
        finding.values.update(request)
        if not any(k in finding.values for k in ("transaction_id", "session_id", "task_id")):
            arg = (_params(node) or ["<argument>"])[0]
            finding.suggestions["transaction_id"] = (
                f"{{from_arg: {arg}.<id field>}}   # FILL: which field identifies one transaction?"
            )
        if failed:
            finding.values["failed_when"] = failed
        else:
            finding.suggestions["failed_when"] = (
                "{field: status, equals: failed}   # FILL: what returned value means the request failed?"
            )
        return finding

    # 2. a model call
    llm_call = next(
        (
            c
            for d, c in dotted
            if (d.split(".")[-1] in _LLM_METHODS and any(chain in d for chain in _LLM_CHAINS))
            or (d.split(".")[-1] in _INVOKE and re.search(r"llm|model|chat", d.rsplit(".", 1)[0], re.IGNORECASE))
            or d.endswith(("converse", "invoke_model"))
        ),
        None,
    )
    embed_call = next(
        (c for d, c in dotted if d.split(".")[-1] in _EMBED or (d.endswith(".create") and "embeddings" in d)), None
    )
    if embed_call is not None:
        finding = Finding(name, "embeddings", f"calls {_dotted(embed_call.func)}", where)
        finding.values["provider"] = ctx.providers[0] if ctx.providers else "azure_openai"
        model = _literal(_kwarg(embed_call, "model", "deployment", "azure_deployment"), ctx.env)
        if model:
            finding.values["model_id"] = model
        return finding
    # a function that calls the model *and* reports its own run status is an agent, not a model call
    reports_run = any(k in returned for k in ("agent_run_status", "ok", "success", "succeeded"))
    if llm_call is not None and not reports_run:
        finding = Finding(name, "llms", f"calls {_dotted(llm_call.func)}", where)
        finding.values["provider"] = ctx.providers[0] if ctx.providers else "azure_openai"
        if not ctx.providers:
            finding.checks["provider"] = "azure_openai | openai | anthropic | bedrock | groq — the model's vendor"
        model = _literal(_kwarg(llm_call, "model", "deployment", "azure_deployment", "model_id"), ctx.env)
        if model:
            finding.values["model_id"] = model
        return finding

    # 3. a search
    search_call = next(
        (
            c
            for d, c in dotted
            if d.split(".")[-1] in _RETRIEVE
            or (d.endswith(".search") and ("azure.search" in ctx.imports or re.search(r"search|index", d, re.I)))
            or (d.split(".")[-1] in _INVOKE and "retriever" in d.lower())
        ),
        None,
    )
    if search_call is not None:
        finding = Finding(name, "retrievers", f"calls {_dotted(search_call.func)}", where)
        vector = _kwarg(search_call, "vector_queries", "vector", "vectors", "embedding")
        text = _kwarg(search_call, "search_text", "query", "query_text")
        if search_call.args and text is None:
            text = search_call.args[0]
        strategy = "hybrid" if vector is not None and text is not None else "vector" if vector is not None else None
        if strategy is None:
            strategy = "vector" if re.search(r"similarity|vector|embedding", _dotted(search_call.func), re.I) else "keyword"
            finding.checks["retrieval_strategy"] = "vector | keyword | hybrid | semantic"
        finding.values["retrieval_strategy"] = strategy
        top = _literal(_kwarg(search_call, "top", "k", "top_k", "limit"), ctx.env)
        if top and top.isdigit():
            finding.values["top_k"] = top
        index = next((p for p in _params(node) if re.match(r"^(index|index_name|collection)$", p)), None)
        client_index = next(
            (
                _kwarg(c, "index_name", "index", "collection_name")
                for d, c in dotted
                if re.search(r"SearchClient|Collection|Index|VectorStore|Search$", d)
                and _kwarg(c, "index_name", "index", "collection_name") is not None
            ),
            None,
        )
        if index:
            finding.values["index_id"] = f"{{from_arg: {index}}}"
        elif isinstance(client_index, ast.Name) and client_index.id in _params(node):
            finding.values["index_id"] = f"{{from_arg: {client_index.id}}}"
        elif _literal(client_index, ctx.env):
            finding.values["index_id"] = _literal(client_index, ctx.env)  # type: ignore[assignment]
        else:
            finding.suggestions["index_id"] = "<index name>   # FILL: which index or collection is searched?"
        for key in returned:
            if "score" in key.lower():
                finding.values["score_field"] = key
                break
        if "id" in returned:
            finding.values["id_field"] = "id"
        return finding

    # 4. an external call: HTTP, database, storage, messaging
    tool = _tool(dotted, methods, ctx)
    if tool is not None:
        tool_type, dependency, evidence = tool
        finding = Finding(name, "tools", evidence, where)
        finding.values["tool_type"] = tool_type
        if dependency:
            finding.values["dependency"] = dependency
        else:
            finding.suggestions["dependency"] = "<system>   # FILL: the system behind the call (e.g. core-banking)"
        if tool_type == "api" and ("status_code" in returned or _returns_response(node)):
            finding.values["failed_when"] = "{field: status_code, gte: 500}"
        elif failed:
            finding.values["failed_when"] = failed
        return finding

    # 5. a document being processed. Reading one with Document Intelligence (layout, analyze)
    #    is a step of the pipeline; taking one in (ingest, with a type and a status) is a document.
    takes_document = re.search(r"ingest|parse_document|process_document", plain.lower()) or any(
        p.split(".")[-1] == "document_type" for p in _params(node) + _arg_paths(node)
    )
    if methods & _DOCS and not takes_document:
        finding = Finding(name, "steps", _evidence(dotted, _DOCS), where)
        finding.values["step_type"] = "document_extraction"
        if failed:
            finding.values["failed_when"] = failed
        return finding
    if takes_document:
        finding = Finding(name, "documents", _evidence(dotted, _DOCS) or "processes a document", where)
        doc_type = next((p for p in _arg_paths(node) + _params(node) if p.split(".")[-1] == "document_type"), None)
        if doc_type:
            finding.values["document_type"] = f"{{from_arg: {doc_type}}}"
        else:
            finding.suggestions["document_type"] = "<type>   # FILL: invoice | bill_of_lading | lc | …"
        chunks = next((k for k in returned if re.search(r"chunk", k)), None)
        if chunks:
            finding.values["chunk_count"] = f"{{from_result: {chunks}}}"
        return finding

    # 6. an agent: runs a graph or other agents
    runs_graph = any(
        d.endswith(".compile") or d == "StateGraph" or (d.split(".")[-1] in _GRAPH_RUN and re.search(r"graph|agent|app|workflow", d, re.I))
        for d, _ in dotted
    )
    calls_agents = len({d.split(".")[-1] for d, _ in dotted} & ctx.agent_names)
    node_label = ctx.graph_nodes.get(plain)
    # a function whose own parameters are the request ids (process(txn_id, channel, user_id)) is
    # where the request learns them: context, even when it goes on to call agents
    id_params = [p for p in _params(node) if _id_key(p) or _USER_FIELD.match(p) or _CHANNEL_FIELD.match(p)]
    if len(id_params) >= 2 and not runs_graph and llm_call is None:
        finding = Finding(name, "context", "receives the request ids — they stay for the rest of the request", where)
        finding.values.update({k: v for k, v in _request_values(node).items() if k != "context_from"})
        return finding

    model_and_status = llm_call is not None and reports_run
    if (
        runs_graph
        or calls_agents
        or node_label
        or model_and_status
        or re.search(r"agent|orchestrat|supervisor|worker|chatbot|analy[sz]er|planner", plain.lower())
    ):
        agent_type, sure = _agent_type(name, runs_graph, calls_agents)
        if runs_graph:
            why = "runs a graph / agent"
        elif calls_agents:
            why = "calls other agents"
        elif node_label:
            why = f'node "{node_label}" of a graph'
        elif model_and_status:
            why = "calls the model and returns its own run status"
            sure = True
        else:
            why = "an agent by its name"
        strong = bool(runs_graph or calls_agents or node_label or model_and_status)
        finding = Finding(name, "agents", why, where, strong=strong)
        if node_label and not sure:  # a node can also be one step of its agent
            finding.checks["agent_type"] = "worker | gate | router — or move it to steps: if it is one step"
        finding.values["agent_type"] = agent_type
        if not sure and "agent_type" not in finding.checks:
            finding.checks["agent_type"] = "orchestrator | worker | gate | router"
        framework = _framework(ctx.imports)
        if framework:
            finding.values["framework"] = framework
        if failed:
            finding.values["failed_when"] = failed
        return finding

    # 7. a policy decision
    if re.search(r"guard|pii|moderat|policy|screen|compliance_check", plain.lower()):
        finding = Finding(name, "guardrails", "a policy check by its name", where, strong=False)
        finding.fills["policy_id"] = "the id of the policy this check enforces"
        return finding

    # 8. a graph node, or nothing conclusive: a step
    if plain in ctx.graph_nodes:
        label = ctx.graph_nodes[plain]
        finding = Finding(name, "steps", f'graph node "{label}"', where)
        finding.values["step_type"] = _step_type(label)
        if failed:
            finding.values["failed_when"] = failed
        return finding

    context_values = _request_values(node)
    if sum(k in context_values for k in ("transaction_id", "session_id", "task_id", "channel", "user_id")) >= 2:
        finding = Finding(name, "context", "receives the request ids — binds them for the rest of the request", where)
        finding.values.update({k: v for k, v in context_values.items() if k != "context_from"})
        return finding

    finding = Finding(name, "steps", "no call that says more — filed as a step", where, strong=False)
    finding.values["step_type"] = _step_type(name)
    finding.checks["step_type"] = "what this step does: extraction | classification | validation | llm_task | …"
    if failed:
        finding.values["failed_when"] = failed
    return finding


def _evidence(dotted: list[tuple[str, ast.Call]], methods: set[str]) -> str:
    for d, _ in dotted:
        if d.split(".")[-1] in methods:
            return f"calls {d}"
    return ""


def _returns_response(node: ast.AST) -> bool:
    for inner in ast.walk(node):
        if isinstance(inner, ast.Return) and isinstance(inner.value, ast.Name):
            if re.search(r"^(r|res|resp|response)$", inner.value.id):
                return True
    return False


def _tool(dotted: list[tuple[str, ast.Call]], methods: set[str], ctx: Context) -> tuple[str, str | None, str] | None:
    """``(tool_type, dependency, evidence)`` for the first external call, else ``None``."""
    for d, call in dotted:
        head, _, method = d.rpartition(".")
        root = head.split(".")[0] if head else ""
        if method in _COSMOS or "cosmos" in d.lower():
            return "database", "azure_cosmos", f"calls {d}"
        if method in _BLOB or "blob" in d.lower():
            return "api", "azure_blob_storage", f"calls {d}"
        if method == "send_messages" or "servicebus" in d.lower():
            return "messaging", "azure_service_bus", f"calls {d}"
        if method == "call_tool":
            return "mcp", None, f"calls {d}"
        if root in ("requests", "httpx", "aiohttp", "session", "client", "http") and method in _HTTP_VERBS:
            return "api", None, f"calls {d}"
        if method in _SQL and (root in ("conn", "connection", "cursor", "cur", "engine", "session", "db", "pd") or any(
            m in ctx.imports for m in ("sqlalchemy", "pyodbc", "psycopg", "psycopg2", "pymysql", "sqlite3")
        )):
            return "database", None, f"calls {d}"
    return None


def by_name(name: str) -> Finding:
    """The fallback when the function's code cannot be read: the old name-based guess, marked."""
    from gernas.cli.init import guess

    section, lines = guess(name)
    finding = Finding(name, section, "by its name only — the code was not found", strong=False)
    for line in lines:
        key, _, value = line.partition(": ")
        if value.startswith("TODO"):
            finding.fills[key] = "a value only you know"
        else:
            finding.values[key] = value
    if section == "use_cases":  # a name is never enough to make something a request root
        finding.section, finding.values = "steps", {"step_type": re.sub(r"[^a-z0-9_]", "_", name.lower())}
        finding.checks["step_type"] = "what this step does"
    return finding


def locate(project: object, qualified: str, function: str, path_hint: str = "") -> tuple[Path, ast.AST] | None:
    functions = getattr(project, "functions", {})
    nodes = functions.get(qualified) or functions.get(function) or []
    if path_hint:
        for path, node in nodes:
            if str(path).replace("\\", "/").endswith(path_hint.replace("\\", "/").split(":")[0]):
                return path, node
    return nodes[0] if nodes else None


def findings(project: object, items: list[tuple[str, str, str, str]]) -> list[Finding]:
    """A :class:`Finding` per ``(entry name, qualified, function, path hint)``.

    Two passes: the first learns which functions are agents, so the second can tell an
    orchestrator (calls two or more agents) from a worker.
    """
    roots = {(r.path, r.line): r for r in getattr(project, "roots", [])}
    project_rel = getattr(project, "rel", str)

    def rel(path: Path) -> str:
        return str(project_rel(path)).replace("\\", "/")

    def one(item: tuple[str, str, str, str], agents: set[str]) -> Finding:
        name, qualified, function, hint = item
        found = locate(project, qualified, function, hint)
        if found is None:
            return by_name(name)
        path, node = found
        ctx = getattr(project, "modules", {}).get(path) or Context()
        ctx.agent_names = agents
        root = roots.get((path, node.lineno))  # type: ignore[attr-defined]
        return classify(
            name,
            node,  # type: ignore[arg-type]
            path,
            ctx,
            root_why=root.why if root else None,
            where=f"{rel(path)}:{node.lineno}",  # type: ignore[attr-defined]
        )

    first = [one(item, set()) for item in items]
    agents = {item[2] for item, f in zip(items, first, strict=True) if f.section == "agents"}
    return [one(item, agents) for item in items] if agents else first


def explicit_name(name: str, path: Path, clashes: bool) -> str | None:
    """A readable ``@gernas.trace("...")`` name when the function's own is generic or clashes."""
    stem = re.sub(r"^\d+[_-]*", "", path.stem).replace("-", "_") or path.parent.name
    if name in _GENERIC_NAMES:
        return stem if stem not in ("main", "__main__", "app") else f"{path.parent.name}_{name}"
    if clashes:
        return f"{stem}.{name}"
    return None


__all__ = [
    "FILL",
    "Context",
    "Finding",
    "by_name",
    "classify",
    "explicit_name",
    "findings",
    "graph_nodes",
    "locate",
    "module_env",
]
