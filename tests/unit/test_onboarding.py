"""The onboarding path end to end: detect -> Initialise -> Check my setup.

A use-case owner installs the SDK from a package index and never sees the README, so
the CLI has to get them from "nothing traced" to "check passes" on its own. These tests
walk that path on small, realistic projects.
"""

from __future__ import annotations

from gernas import settings
from gernas.cli import check, init
from gernas.cli.project import detect

PLAIN = '''\
"""A batch job."""
import requests
from openai import AzureOpenAI

client = AzureOpenAI()


def retrieve_policy(query):
    return []


def lookup_customer(customer_id):
    return requests.get("https://crm").json()


def process(item):
    retrieve_policy(item)
    return lookup_customer(item)


def run_batch():
    for item in [1]:
        process(item)


if __name__ == "__main__":
    run_batch()
'''

GRAPH = '''\
"""A LangGraph agent."""
from langgraph.graph import StateGraph, END
from langchain_openai import AzureChatOpenAI


def build_graph():
    g = StateGraph(dict)
    g.add_node("n", lambda s: s)
    g.set_entry_point("n")
    g.add_edge("n", END)
    return g.compile()
'''

API = '''\
from fastapi import FastAPI

app = FastAPI()


@app.post("/check")
async def handle_check(payload: dict) -> dict:
    return payload
'''

MAF_AGENT = '''\
from agent_framework import ChatAgent
from agent_framework.azure import AzureOpenAIChatClient


def build_agent():
    client = AzureOpenAIChatClient()
    return ChatAgent(client, name="kyc", instructions="Check the customer before onboarding", tools=[])


async def run_kyc(request):
    return await build_agent().run(request)
'''

MAF_MAIN = '''\
import asyncio
from agent.kyc import run_kyc

if __name__ == "__main__":
    asyncio.run(run_kyc("check C1"))
'''

WORKER = '''\
from azure.servicebus import ServiceBusClient


def handle_message(message):
    return {"status": "ok"}


def main():
    with ServiceBusClient.from_connection_string("x") as sb:
        for msg in sb.get_queue_receiver("q"):
            handle_message(msg)


if __name__ == "__main__":
    main()
'''


def _plain(tmp_path):
    (tmp_path / "job.py").write_text(PLAIN, encoding="utf-8")
    return tmp_path


def _graph(tmp_path):
    (tmp_path / "graph.py").write_text(GRAPH, encoding="utf-8")
    (tmp_path / "api.py").write_text(API, encoding="utf-8")
    return tmp_path


def _maf(tmp_path):
    (tmp_path / "agent").mkdir()
    (tmp_path / "agent" / "kyc.py").write_text(MAF_AGENT, encoding="utf-8")
    (tmp_path / "main.py").write_text(MAF_MAIN, encoding="utf-8")
    return tmp_path


def _init(tmp_path) -> str:
    assert init.main([str(tmp_path)]) == 0
    return str(tmp_path / "gernas.yaml")


# ── detection ─────────────────────────────────────────────────────────────────


def test_detect_reads_the_framework_the_model_sdk_and_the_roots(tmp_path):
    project = detect(_graph(tmp_path))
    assert project.frameworks == ["langgraph", "langchain", "fastapi"]
    assert project.llm_clients == ["azure_openai"]
    assert [(r.name, r.why) for r in project.roots] == [("handle_check", "POST /check")]
    (build,) = project.builds
    assert (build.path.name, build.line, build.framework) == ("graph.py", 11, "langgraph")


def test_detect_finds_a_batch_job_and_its_main_call(tmp_path):
    project = detect(_plain(tmp_path))
    assert [(r.name, r.why) for r in project.roots] == [("run_batch", "called from __main__")]
    assert not project.agentic and not project.traced


def test_a_root_called_from_main_in_another_module_is_found(tmp_path):
    project = detect(_maf(tmp_path))
    assert [(r.name, r.why, r.path.name) for r in project.roots] == [("run_kyc", "called from __main__", "kyc.py")]
    assert project.llm_clients == ["azure_openai"]  # MAF's own client counts as the model SDK


def test_a_worker_main_loop_is_not_a_second_request_root(tmp_path):
    (tmp_path / "worker.py").write_text(WORKER, encoding="utf-8")
    assert [(r.name, r.why) for r in detect(tmp_path).roots] == [("handle_message", "Service Bus handler")]


# ── Initialise ────────────────────────────────────────────────────────────────


def test_init_writes_a_valid_file_with_no_example_entries(tmp_path):
    path = _init(_plain(tmp_path))
    text = open(path, encoding="utf-8").read()
    assert settings.validate(path, environ={}) == []
    assert settings.load(path, environ={}).names() == ()  # nothing traced yet: nothing invented
    assert "EXAMPLE" not in text
    assert "exporter: ${GERNAS_EXPORTER:-jsonl}" in text
    assert "llm_clients: [azure_openai]" in text  # read from the code
    assert (tmp_path / "gernas.schema.json").is_file()


def test_init_files_the_decorated_functions_it_finds(tmp_path):
    (tmp_path / "app.py").write_text(
        "import gernas\n\n@gernas.trace\ndef kyc_agent():\n    pass\n\n"
        "@gernas.trace\ndef fetch_profile_api():\n    pass\n\n@gernas.trace\ndef handle_message(m):\n    pass\n",
        encoding="utf-8",
    )
    catalogue = settings.load(_init(tmp_path), environ={})
    assert catalogue.kind_of("kyc_agent") == "agent"
    assert catalogue.kind_of("fetch_profile_api") == "tool"
    assert catalogue.kind_of("handle_message") == "use_case"


def test_init_never_overwrites_without_force_and_keeps_a_backup(tmp_path):
    path = _init(tmp_path)
    open(path, "a", encoding="utf-8").write("# mine\n")
    assert init.main([str(tmp_path)]) == 1
    assert open(path, encoding="utf-8").read().endswith("# mine\n")
    assert init.main([str(tmp_path), "--force"]) == 0
    (backup,) = tmp_path.glob("gernas.yaml.bak-*")
    assert backup.read_text(encoding="utf-8").endswith("# mine\n")
    assert not open(path, encoding="utf-8").read().endswith("# mine\n")


def test_uncommenting_a_hint_gives_a_valid_override(tmp_path):
    (tmp_path / "app.py").write_text("import gernas\n\n@gernas.trace\ndef handle_message(m):\n    pass\n", "utf-8")
    path = _init(tmp_path)
    text = open(path, encoding="utf-8").read()
    # exactly what the comment says: uncomment the key when the value in the span is wrong
    text = text.replace("    # session_id: $args.message.sessionId", "    session_id: $args.m.id", 1)
    open(path, "w", encoding="utf-8").write(text)
    assert settings.validate(path, environ={}) == []
    assert settings.load(path, environ={}).get("handle_message").values["session_id"] == {"from_arg": "m.id"}


# ── Check my setup ────────────────────────────────────────────────────────────


def test_check_without_a_file_points_at_initialise(tmp_path):
    (errors,) = check.check(str(tmp_path))["errors"]
    assert "run Initialise" in errors


def test_check_reports_every_problem_of_an_invalid_file(tmp_path):
    text = "schema_version: 1\nbogus: 1\ntools:\n  x: {bogus_key: 1}\n"
    (tmp_path / "gernas.yaml").write_text(text, encoding="utf-8")
    errors = check.check(str(tmp_path))["errors"]
    assert any("bogus: unknown section" in e for e in errors)
    assert any("tools.x.bogus_key: unknown attribute" in e for e in errors)


def test_check_fails_while_nothing_is_traced(tmp_path):
    path = _init(_plain(tmp_path))
    report = check.check(str(tmp_path), path)
    assert any("nothing in this project is traced yet" in e for e in report["errors"])


def test_check_names_an_unlisted_function_and_how_to_fix_it(tmp_path):
    path = _init(_plain(tmp_path))
    (tmp_path / "job.py").write_text(
        "import gernas\n" + PLAIN.replace("def run_batch", "@gernas.trace\ndef run_btch"), encoding="utf-8"
    )
    errors = check.check(str(tmp_path), path)["errors"]
    assert any("'run_btch' is not in gernas.yaml" in e and "add it under its section" in e for e in errors)


def test_check_reports_a_file_that_would_not_import(tmp_path):
    path = _init(tmp_path)
    (tmp_path / "app.py").write_text("@gernas.trace\ndef handle_message(m):\n    pass\n", encoding="utf-8")
    errors = check.check(str(tmp_path), path)["errors"]
    assert any("uses gernas without `import gernas`" in e for e in errors)


def test_check_reports_a_removed_decorator(tmp_path):
    path = _init(tmp_path)
    (tmp_path / "app.py").write_text("import gernas\n\n@gernas.trace_tool\ndef lookup():\n    pass\n", encoding="utf-8")
    errors = check.check(str(tmp_path), path)["errors"]
    assert any("@gernas.trace_tool was removed" in e and "tools:" in e for e in errors)


def test_check_asks_for_the_adapter_and_the_request_root(tmp_path):
    path = _init(_graph(tmp_path))
    warnings = check.check(str(tmp_path), path)["warnings"]
    assert any(w.startswith("graph.py:11: wrap the compiled graph") and "track_langgraph(" in w for w in warnings)
    assert any("handle_check is a request root (POST /check)" in w for w in warnings)


def test_an_adapter_alone_counts_as_traced(tmp_path):
    path = _init(_graph(tmp_path))
    (tmp_path / "graph.py").write_text(
        "import gernas\n"
        + GRAPH.replace(
            "return g.compile()", 'return gernas.track_langgraph(g.compile(), agent_id="a", agent_type="orchestrator")'
        ),
        encoding="utf-8",
    )
    report = check.check(str(tmp_path), path)
    assert not any("nothing in this project is traced" in e for e in report["errors"])
    assert not any("wrap the compiled graph" in w for w in report["warnings"])


def test_a_traced_project_passes_and_recommended_keys_are_notes(tmp_path):
    (tmp_path / "app.py").write_text("import gernas\n\n@gernas.trace\ndef handle_message(m):\n    pass\n", "utf-8")
    path = _init(tmp_path)
    report = check.check(str(tmp_path), path)
    assert report["errors"] == []
    # the registered ids Initialise could not know: advice on a laptop ...
    assert all("is still 'TODO_" in w for w in report["warnings"]) and len(report["warnings"]) == 3
    (note,) = report["notes"]
    assert note.startswith("use_cases.handle_message: RECOMMENDED not set") and "session_id -> SDK:" in note
    assert check.main([str(tmp_path)]) == 0


def test_a_todo_left_by_initialise_fails_the_check_outside_local(tmp_path, monkeypatch):
    (tmp_path / "app.py").write_text("import gernas\n\n@gernas.trace\ndef handle_message(m):\n    pass\n", "utf-8")
    path = _init(tmp_path)
    monkeypatch.setenv("GERNAS_ENVIRONMENT", "uat")
    errors = check.check(str(tmp_path), path)["errors"]
    assert any("application.use_case_id is still 'TODO_use_case_id'" in e for e in errors)


def test_check_warns_on_a_deprecated_key_and_strict_mode_fails_it(tmp_path, monkeypatch):
    (tmp_path / "app.py").write_text("import gernas\n\n@gernas.trace\ndef handle_message(m):\n    pass\n", "utf-8")
    text = "schema_version: 1\nuse_cases:\n  handle_message: {failed_when: {field: ok, equals: false}}\n"
    (tmp_path / "gernas.yaml").write_text(text, encoding="utf-8")
    report = check.check(str(tmp_path))
    assert report["errors"] == []
    assert any("failed_when: deprecated" in w and "execution_status" in w for w in report["warnings"])
    monkeypatch.setenv("GERNAS_STRICT", "true")
    assert any("failed_when: deprecated" in e for e in check.check(str(tmp_path))["errors"])


def test_a_laptop_exporter_does_not_warn_about_the_bank_ca(monkeypatch):
    from gernas import exporters
    from gernas.config import GernasConfig

    calls: list[int] = []
    monkeypatch.setattr(exporters, "_enable_windows_truststore", lambda: calls.append(1))
    cfg = GernasConfig(
        service_name="s", use_case_id="u", application_id="a", business_domain="b", environment="dev",
        exporter="jsonl", jsonl_path=str(__import__("tempfile").mkdtemp()) + "/t.jsonl",
    )
    exporters.build_span_exporter(cfg)
    exporters.build_metric_exporter(cfg)
    assert calls == []
