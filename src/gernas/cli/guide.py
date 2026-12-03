"""``gernas guide`` — how instrumentation works, written for *this* project.

The SDK is installed from a package index, so nobody reads its README. This is the
README, printed in the terminal and tailored to what :func:`gernas.cli.project.detect`
finds: the framework, where the graph is built, where requests enter.

Topics: ``gernas guide`` (this project, step by step), ``gernas guide kinds`` (what each
section of gernas.yaml records), ``gernas guide yaml`` (how to write an entry),
``gernas guide aks`` (running in a cluster).
"""

from __future__ import annotations

import argparse
import sys

from gernas.cli.project import Project, detect, slug

#: section -> (span, what to put there)
KINDS: tuple[tuple[str, str, str], ...] = (
    ("use_cases", "use_case.request", "the function where one request or job enters (route, queue handler, main)"),
    ("agents", "agent.run", "an agent you wrote yourself (not needed with an adapter)"),
    ("tools", "tool.call", "a call to an API, database, blob store, queue or MCP server"),
    ("retrievers", "retrieval.search", "a search / RAG query"),
    ("llms", "llm.call", "a model call through a client the SDK does not patch (custom HTTP)"),
    ("embeddings", "embedding.create", "an embedding call through a custom client"),
    ("guardrails", "guardrail.check", "a policy decision: allow / deny / warn / escalate"),
    ("content_safety", "content_safety.check", "a moderation call"),
    ("documents", "document.process", "processing one received document"),
    ("steps", "agent.step", "one step inside a run you want timed on its own"),
    ("memory", "memory.access", "reading or writing conversation memory"),
    ("planning", "agent.plan", "generating a plan"),
    ("delegations", "agent.delegate", "handing work to another agent"),
    ("hitl", "hitl.approval", "waiting for a human approval"),
    ("context", "(no span)", "a function that only sets request values (transaction id …)"),
)

_HOW = (
    "HOW GERNAS WORKS",
    "  1. gernas.yaml (next to your code) says who you are and where telemetry goes.",
    "  2. The SDK starts by itself the first time a traced function runs — there is no",
    "     init() call. It reads ./gernas.yaml, or the file GERNAS_CONFIG_PATH points to.",
    "  3. @gernas.trace on a function records one span per call. What kind of span",
    "     (use case, tool, retrieval …) comes from the section of gernas.yaml the function",
    "     is listed under — so the code only ever says @gernas.trace.",
    "  4. Model SDK calls (auto.llm_clients), outgoing HTTP (requests, httpx), Service Bus",
    "     messages and FastAPI requests are traced with no code at all.",
)


def _provider(project: Project) -> str:
    return project.llm_clients[0] if project.llm_clients else "azure_openai"


def adapter_line(project: Project, framework: str, inner: str | None = None) -> str:
    """The exact adapter code for *framework*, with this project's names."""
    agent_id = slug(project)
    provider = _provider(project)
    # "gernas" + "." keeps the attribute-name lint from reading code text as a span attribute
    module = "gernas" + "."
    if framework == "langgraph":
        wrapped = inner or "builder.compile()"
        return (
            f'{module}track_langgraph({wrapped}, agent_id="{agent_id}", agent_type="orchestrator", provider="{provider}")'
        )
    if framework == "langchain":
        wrapped = inner or "prompt | llm | parser"
        return f'{module}track_langchain({wrapped}, agent_id="{agent_id}", agent_type="worker", provider="{provider}")'
    return f'middleware=gernas.track_agent_framework("{agent_id}", agent_type="worker", provider="{provider}")'


def plan(project: Project) -> list[str]:
    """What still needs instrumenting, one short line each (empty when nothing is left)."""
    todo: list[str] = []
    for build in project.builds:
        what = {"langgraph": "wrap the graph", "langchain": "wrap the chain", "agent_framework": "add the middleware"}
        todo.append(f"{what[build.framework]} at {project.rel(build.path)}:{build.line}")
    if project.agentic and not project.adapter and not project.builds:
        todo.append(f"add the {project.labels[0]} adapter where the agent is built (see `gernas guide`)")
    for root in project.roots:
        if not root.decorated:
            todo.append(f"trace {root.name} ({root.why}, {project.rel(root.path)}:{root.line})")
    if not project.roots and not project.is_traced:
        todo.append("decorate the function where a request or job starts with @gernas.trace")
    return todo


def _recipe(project: Project) -> list[str]:
    out: list[str] = []
    builds = {b.framework: b for b in project.builds}
    fw = project.frameworks

    def where(framework: str) -> str:
        build = builds.get(framework)
        return f"   <- {project.rel(build.path)}:{build.line}" if build else ""

    step = 1
    if "langgraph" in fw:
        out += [
            f"  {step}. Wrap the compiled graph — one line where it is built:{where('langgraph')}",
            f"       graph = {adapter_line(project, 'langgraph')}",
            "     This records the run (agent.run), every node (agent.step), model calls and tool calls.",
        ]
        step += 1
    elif "agent_framework" in fw:
        out += [
            f"  {step}. Give the agent the GERNAS middleware where it is created:{where('agent_framework')}",
            f"       agent = ChatAgent(client, ..., {adapter_line(project, 'agent_framework')})",
            "     This records the run, model calls and function (tool) calls; MAF's own spans are switched off.",
        ]
        step += 1
    elif "langchain" in fw:
        out += [
            f"  {step}. Wrap the chain where it is built:{where('langchain')}",
            f"       chain = {adapter_line(project, 'langchain')}",
            "     This records the run, model calls and tool calls.",
        ]
        step += 1

    roots = project.roots
    if roots:
        out.append(f"  {step}. Put @gernas.trace on the request root — it becomes the use_case.request span")
        out.append("     (volume, latency, errors and the transaction id for the dashboards):")
        for root in roots[:5]:
            state = "done" if root.decorated else "to do"
            out.append(f"       {root.name:<28} {root.why:<22} {project.rel(root.path)}:{root.line}  [{state}]")
        if "fastapi" in fw:
            out.append("     On a route, @gernas.trace goes BELOW @app.post(...). FastAPI itself is traced")
            out.append("     with no code (auto.asgi): it adds the HTTP span and reads the caller's trace context.")
    else:
        out.append(f"  {step}. Put @gernas.trace on the function where one request or job starts and list it")
        out.append("     under use_cases: in gernas.yaml (volume, latency, errors, transaction id).")
    step += 1

    if not project.agentic:
        out += [
            f"  {step}. Decorate each call you want on the dashboards with @gernas.trace and list it",
            "     under its section: tools: (API, DB, blob), retrievers: (search), guardrails: (policy).",
            "     Model SDK calls need nothing — auto.llm_clients traces them.",
        ]
        step += 1
    out += [
        f"  {step}. In gernas.yaml, on the use case: transaction_id: {{from_arg: <arg>.<field>}} to follow one",
        "     transaction across services, and failed_when: {field: status, equals: failed} for the",
        "     business success rate.",
        "",
        "  `gernas instrument .` makes the code changes above (diff first, asks before writing);",
        "  `gernas sync .` then adds every decorated function to gernas.yaml.",
    ]
    return out


def overview(project: Project) -> list[str]:
    """The whole guide for this project."""
    seen = ", ".join(project.labels) or "no framework — plain Python"
    out = [*_HOW, "", f"YOUR PROJECT — {seen}", *_recipe(project), ""]
    out += [
        "THE STEPS (the `gernas` menu walks you through them in this order)",
        "  1 create gernas.yaml   2 instrument   3 sync gernas.yaml   4 check",
        "  5 test run             6 dashboard gaps   7 go live on AKS",
        "",
        "More: gernas guide kinds | gernas guide yaml | gernas guide aks",
    ]
    return out


def kinds() -> list[str]:
    out = ["WHAT EACH SECTION OF gernas.yaml RECORDS", ""]
    out.append(f"  {'section':<16} {'span':<22} put a function here when it is …")
    for section, span, what in KINDS:
        out.append(f"  {section:<16} {span:<22} {what}")
    out += ["", "  A function listed nowhere runs untraced; `gernas config check .` reports it."]
    return out


def yaml_help() -> list[str]:
    return [
        "WRITING AN ENTRY IN gernas.yaml",
        "",
        "  The entry name is the function name (or the name you pass: @gernas.trace(\"name\")):",
        "",
        "    use_cases:",
        "      handle_check:                                   # def handle_check(payload): ...",
        "        transaction_id: {from_arg: payload.transactionId}",
        "        failed_when: {field: status, equals: failed}",
        "    tools:",
        "      lookup_customer:",
        "        tool_type: api            # api | database | messaging | mcp | function",
        "        dependency: core-banking  # the system behind it",
        "",
        "  {from_arg: x.y} reads a value from the call's argument x; {field: f, equals: v} reads",
        "  the returned value. Keys left out are worked out by the SDK during the run.",
        "",
        "  You rarely write entries by hand: `gernas sync .` adds one for every decorated",
        "  function, under the section its name suggests — move it if the guess is wrong.",
        "  `gernas config explain <name>` shows exactly what one function will record.",
        "  `gernas init --template` writes the full commented reference file.",
    ]


def aks() -> list[str]:
    return [
        "RUNNING IN A CLUSTER",
        "",
        "  * Ship gernas.yaml with the image. If the process does not start in its folder, set",
        "    GERNAS_CONFIG_PATH=/app/gernas.yaml.",
        "  * Every ${GERNAS_X:-default} in the file can be overridden by the environment variable",
        "    GERNAS_X — set environment, the exporter and the endpoint per deployment.",
        "  * Send telemetry to the node's Collector: `gernas config export --to otlp --namespace <ns>`",
        "    (menu step 7) — or set GERNAS_EXPORTER=otlp and GERNAS_OTLP_ENDPOINT in the deployment.",
        "  * GERNAS_ENABLED=false switches telemetry off without a code change.",
        "  * `gernas doctor` inside the pod checks the Collector is reachable and a span is accepted.",
    ]


def next_steps(project: Project) -> list[str]:
    """What to do after ``gernas init``: the remaining steps, with this project's targets."""
    todo = plan(project)
    seen = ", ".join(project.labels) or "plain Python"
    out = [f"next steps for this {seen} project:"]
    out.append("  2 instrument  " + ("; ".join(todo[:2]) if todo else "already done") + "  -> gernas instrument .")
    out.append("  3 sync        add the decorated functions to gernas.yaml  -> gernas sync .")
    out.append("  4 check       code + gernas.yaml together                 -> gernas config check .")
    out.append("  5 test        one test span, and where it landed          -> gernas doctor")
    out.append("run `gernas` for the menu, `gernas guide` to read how instrumentation works")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="gernas guide", description="how to instrument this project, step by step")
    ap.add_argument("topic", nargs="?", default="project", choices=("project", "kinds", "yaml", "aks"))
    ap.add_argument("--source", default=".", help="project directory (default: .)")
    args = ap.parse_args(argv)
    if args.topic == "kinds":
        lines = kinds()
    elif args.topic == "yaml":
        lines = yaml_help()
    elif args.topic == "aks":
        lines = aks()
    else:
        lines = overview(detect(args.source))
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
