"""``gernas docs`` — how to instrument one framework: imports, decorators, where they go,
a small working example, and the ``gernas-telemetry.yaml`` it needs.

Every name shown here is public SDK API: ``@gernas.trace`` (the only decorator) and the
framework adapters ``gernas.track_langgraph`` / ``track_langchain`` / ``track_agent_framework``.
FastAPI requests, Service Bus messages, model SDK calls and outgoing HTTP need no code
(``auto:`` in gernas-telemetry.yaml).
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass

#: what every gernas-telemetry.yaml needs, whatever the framework
COMMON_YAML = """\
schema_version: 1
application:
  service_name: ${GERNAS_SERVICE_NAME:-my-service}
  application_id: ${GERNAS_APPLICATION_ID:-my-application}
  use_case_id: ${GERNAS_USE_CASE_ID:-UC-MY-USE-CASE}
  business_domain: ${GERNAS_BUSINESS_DOMAIN:-trade_finance}
  environment: ${GERNAS_ENVIRONMENT:-local}
export:
  exporter: ${GERNAS_EXPORTER:-jsonl}     # laptop: logs/telemetry.jsonl; AKS: otlp
auto:
  llm_clients: [azure_openai]             # model SDK calls traced with no code
"""

#: section of gernas-telemetry.yaml -> (span it records, what to put there)
KINDS: tuple[tuple[str, str, str], ...] = (
    ("use_cases", "use_case.request", "the function where one request or job enters"),
    ("agents", "agent.run", "an agent you wrote yourself (not needed with an adapter)"),
    ("planning", "agent.plan", "the function that makes a plan (re-plans are counted by the SDK)"),
    ("steps", "agent.step", "one step inside a run you want timed on its own"),
    ("delegations", "agent.delegate", "a hand-off to another agent (A2A, sub-agent)"),
    ("llms", "llm.call", "a model call through a client the SDK does not patch"),
    ("embeddings", "embedding.create", "an embedding call through your own code"),
    ("tools", "tool.call", "a call to an API, database, blob store, queue or MCP server"),
    ("retrievers", "retrieval.search", "a search / RAG query"),
    ("memory", "memory.access", "a read or write of agent memory"),
    ("documents", "document.process", "processing one received document"),
    ("guardrails", "guardrail.check", "a policy decision: allow / deny / warn / escalate"),
    ("content_safety", "content_safety.check", "a moderation check: blocked or not"),
    ("hitl", "hitl.approval", "a request for a human approval"),
)


def _use_case(name: str, param: str, note: str = "") -> str:
    """A ``use_cases`` entry with every MANDATORY key, mapped from the handler's parameter *param*."""
    comment = f"  # {note}" if note else ""
    return (
        f"use_cases:\n  {name}:{comment}\n"
        "    department: trade-ops                      # MANDATORY · YOU DECLARE\n"
        f"    session_id: $args.{param}.transactionId    # MANDATORY · YOU MAP: the first word is a parameter\n"
        f"    user_id: $args.{param}.user_oid\n"
        f"    task_id: $args.{param}.taskId\n"
        f"    tenant: $args.{param}.tenant\n"
        f"    principal_type: $args.{param}.principalType\n"
        "    business_outcome: $result.outcome\n"
    )


@dataclass(frozen=True)
class Guide:
    label: str
    imports: str
    use: str
    where: tuple[str, ...]
    example: str
    yaml: str  # added to COMMON_YAML


GUIDES: dict[str, Guide] = {
    "langgraph": Guide(
        label="LangGraph",
        imports="import gernas",
        use="gernas.track_langgraph(...) on the compiled graph, @gernas.trace on the request root",
        where=(
            "Wrap the graph once, where it is compiled. This records the run (agent.run), every",
            "node (agent.step), the model calls and the tool calls.",
            "Put @gernas.trace on the function where a request enters and list it under use_cases:.",
        ),
        example='''\
import gernas
from langgraph.graph import END, START, StateGraph

builder = StateGraph(State)
builder.add_node("answer", answer)
builder.add_edge(START, "answer")
builder.add_edge("answer", END)

graph = gernas.track_langgraph(
    builder.compile(), agent_id="faq_orchestrator", agent_type="orchestrator", provider="azure_openai"
)

@gernas.trace
def answer_question(request: dict) -> dict:
    answer = graph.invoke({"question": request["question"]})["answer"]
    return {"answer": answer, "outcome": "success"}
''',
        yaml=_use_case("answer_question", "request"),
    ),
    "langchain": Guide(
        label="LangChain",
        imports="import gernas",
        use="gernas.track_langchain(...) on the chain, @gernas.trace on the request root",
        where=(
            "Wrap the chain once, where it is built. This records the run, the model calls and",
            "the tool calls.",
            "Put @gernas.trace on the function where a request enters and list it under use_cases:.",
        ),
        example='''\
import gernas
from langchain_core.prompts import ChatPromptTemplate
from langchain_openai import AzureChatOpenAI

prompt = ChatPromptTemplate.from_template("Answer briefly: {question}")
chain = gernas.track_langchain(
    prompt | AzureChatOpenAI(azure_deployment="gpt-4o"),
    agent_id="faq_agent", agent_type="worker", provider="azure_openai",
)

@gernas.trace
def answer_question(request: dict) -> dict:
    answer = chain.invoke({"question": request["question"]}).content
    return {"answer": answer, "outcome": "success"}
''',
        yaml=_use_case("answer_question", "request"),
    ),
    "agent_framework": Guide(
        label="Microsoft Agent Framework",
        imports="import gernas",
        use="middleware=gernas.track_agent_framework(...) on the Agent, @gernas.trace on the request root",
        where=(
            "Pass the GERNAS middleware where the agent is created. This records the run, the model",
            "calls and the function (tool) calls; MAF's own duplicate spans are switched off.",
            "Put @gernas.trace on the function where a request enters and list it under use_cases:.",
        ),
        example='''\
import gernas
from agent_framework import Agent
from agent_framework.azure import AzureOpenAIChatClient

agent = Agent(
    AzureOpenAIChatClient(),
    instructions="You quote FX rates.",
    middleware=gernas.track_agent_framework("fx_agent", agent_type="worker", provider="azure_openai"),
)

@gernas.trace
async def quote(request: dict) -> dict:
    text = (await agent.run(request["question"])).text
    return {"quote": text, "outcome": "success"}
''',
        yaml=_use_case("quote", "request"),
    ),
    "fastapi": Guide(
        label="FastAPI",
        imports="import gernas",
        use="nothing for the HTTP span (auto.asgi); @gernas.trace on the route handler",
        where=(
            "Every FastAPI request gets an HTTP span and continues the caller's trace with no code.",
            "Put @gernas.trace BELOW @app.post(...) — never above it — so the route becomes the",
            "use_case.request span (volume, latency, errors, transaction id).",
        ),
        example='''\
import gernas
from fastapi import FastAPI

app = FastAPI()

@app.post("/check")
@gernas.trace
def handle_check(payload: dict) -> dict:
    return {"status": "ok", "outcome": "success"}
''',
        yaml=_use_case("handle_check", "payload", "channel api and the caller's trace: observed"),
    ),
    "servicebus": Guide(
        label="Azure Service Bus worker",
        imports="import gernas",
        use="nothing for send / receive (auto.servicebus); @gernas.trace on the message handler",
        where=(
            "Messages sent with ServiceBusSender carry the trace to the consumer with no code.",
            "Put @gernas.trace on the function that handles ONE message (not on the receive loop)",
            "and list it under use_cases:; the sender's trace is continued by itself.",
        ),
        example='''\
import json

import gernas
from azure.servicebus import ServiceBusClient

@gernas.trace
def handle_message(message: dict, application_properties: dict | None = None) -> dict:
    return {"status": "done", "outcome": "success"}

def main(connection: str) -> None:
    with ServiceBusClient.from_connection_string(connection) as client:
        with client.get_queue_receiver("requests") as receiver:
            for msg in receiver:
                handle_message(json.loads(str(msg)), msg.application_properties)
                receiver.complete_message(msg)
''',
        yaml=_use_case("handle_message", "message", "trace from application_properties: observed"),
    ),
    "python": Guide(
        label="Plain Python / custom agent",
        imports="import gernas",
        use="@gernas.trace on each function that matters; gernas-telemetry.yaml decides what it records",
        where=(
            "Decorate the entry point, your agents and the external calls — not small helpers.",
            "The section a name is listed under decides the span (see the table below).",
            'The entry name is the function name, or the name you pass: @gernas.trace("name").',
        ),
        example='''\
import gernas

@gernas.trace
def lookup_customer(customer_id: str) -> dict:
    return {"id": customer_id, "status": "active"}

@gernas.trace("kyc_agent")
def run_kyc(customer_id: str) -> dict:
    return lookup_customer(customer_id)

@gernas.trace
def handle_request(request: dict) -> dict:
    return run_kyc(request["customerId"])
''',
        yaml=_use_case("handle_request", "request")
        + """\
agents:
  kyc_agent:
    agent_type: worker
    agent_id: kyc_agent
    agent_name: KYC Agent
    agent_version: ${KYC_AGENT_VERSION:-1.0.0}
tools:
  lookup_customer:
    tool_type: api
    tool_id: lookup_customer
    tool_version: v1
""",
    ),
}

#: menu order
ORDER = ("langgraph", "langchain", "agent_framework", "fastapi", "servicebus", "python")


def yaml_for(key: str) -> str:
    """The complete gernas-telemetry.yaml of one guide."""
    return COMMON_YAML + GUIDES[key].yaml


def render(key: str) -> str:
    guide = GUIDES[key]

    def indent(text: str) -> list[str]:
        return [f"    {line}".rstrip() for line in text.rstrip("\n").splitlines()]

    out = [f"== {guide.label} ==", "", "1. Import", f"    {guide.imports}", "", "2. What to use", f"    {guide.use}"]
    out += ["", "3. Where it goes", *(f"    {line}" for line in guide.where)]
    out += ["", "4. Example", *indent(guide.example)]
    heading = "5. gernas-telemetry.yaml (next to your code; Initialise writes the first part for you)"
    out += ["", heading, *indent(yaml_for(key))]
    if key == "python":
        out += ["", "    section          span                put a function here when it is …"]
        out += [f"    {section:<16} {span:<19} {what}" for section, span, what in KINDS]
    out += [
        "",
        "Model SDK calls (auto.llm_clients) and outgoing HTTP need no decorator. There is no init()",
        "call: the SDK starts the first time a traced function runs and reads ./gernas-telemetry.yaml",
        "(or GERNAS_CONFIG_PATH). Then run Check my setup (gernas check .).",
    ]
    return "\n".join(out)


def choose(default: str | None = None) -> str | None:
    """Ask which framework; ``None`` to go back."""
    print("  Which framework's documentation do you want to read?\n")
    for number, key in enumerate(ORDER, 1):
        mark = "   (found in your code)" if key == default else ""
        print(f"    {number}. {GUIDES[key].label}{mark}")
    print("    0. Back\n")
    hint = f" [{ORDER.index(default) + 1}]" if default else ""
    try:
        answer = input(f"  Select a framework{hint}: ").strip()
    except EOFError:
        print()
        return None
    if not answer and default:
        return default
    if answer.isdigit() and 1 <= int(answer) <= len(ORDER):
        return ORDER[int(answer) - 1]
    if answer and answer != "0":
        print(f"  {answer!r} is not an option")
    return None


def detected() -> str | None:
    """The guide for the framework found in the current directory, if any."""
    try:
        from gernas.cli.project import detect

        frameworks = detect(".").frameworks
    except Exception:  # noqa: BLE001 - docs must open even if the scan fails
        return None
    return next((key for key in ORDER if key in frameworks), None)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="gernas docs", description="how to instrument one framework")
    ap.add_argument("framework", nargs="?", choices=ORDER)
    args = ap.parse_args(argv)
    key = args.framework
    if key is None:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            print("usage: gernas docs {" + ",".join(ORDER) + "}")
            return 0
        key = choose(detected())
        if key is None:
            return 0
    print(render(key))
    return 0


if __name__ == "__main__":
    sys.exit(main())
