"""The onboarding path end to end: detect -> init -> instrument -> sync -> check -> go live.

A use-case owner installs the SDK from a package index and never sees the README, so
the CLI has to get them from "nothing traced" to "check passes" on its own. These tests
walk that path on small, realistic projects.
"""

from __future__ import annotations

import ast

from gernas import settings
from gernas.cli import config as config_cli
from gernas.cli import golive, guide, init, instrument, sync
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

MAF = '''\
from agent_framework import ChatAgent


def make(client):
    return ChatAgent(client, name="kyc")
'''


def _plain(tmp_path):
    (tmp_path / "job.py").write_text(PLAIN, encoding="utf-8")
    return tmp_path


def _graph(tmp_path):
    (tmp_path / "graph.py").write_text(GRAPH, encoding="utf-8")
    (tmp_path / "api.py").write_text(API, encoding="utf-8")
    return tmp_path


def _init(tmp_path, preset: str | None = None) -> str:
    args = [str(tmp_path), "--yes"] + (["--preset", preset] if preset else [])
    assert init.main(args) == 0
    return str(tmp_path / "gernas.yaml")


# ── detection ─────────────────────────────────────────────────────────────────


def test_detect_reads_the_framework_the_model_sdk_and_the_roots(tmp_path):
    project = detect(_graph(tmp_path))
    assert project.frameworks == ["langgraph", "langchain", "fastapi"]
    assert project.profile == "langgraph"
    assert project.llm_clients == ["azure_openai"]
    assert [(r.name, r.why) for r in project.roots] == [("handle_check", "POST /check")]
    (build,) = project.builds
    assert build.text == "g.compile()" and build.framework == "langgraph"


def test_detect_finds_a_batch_job_and_its_main_call(tmp_path):
    project = detect(_plain(tmp_path))
    assert project.profile == "batch"
    assert [(r.name, r.why) for r in project.roots] == [("run_batch", "called from __main__")]
    assert project.tool and project.retrieval and not project.agentic
    assert not project.is_traced


# ── init ──────────────────────────────────────────────────────────────────────


def test_guided_init_takes_its_defaults_from_the_code(tmp_path, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *_: "")  # Enter on every question
    assert init.guided(str(_graph(tmp_path))) == 0
    text = (tmp_path / "gernas.yaml").read_text(encoding="utf-8")
    assert "(guided set-up)" in text and "track_langgraph" in text  # profile 1 was the default
    assert "llm_clients: [azure_openai]" in text
    assert settings.validate(tmp_path / "gernas.yaml") == []


def test_defaults_nobody_typed_are_marked_for_the_platform_team(tmp_path):
    text = open(_init(_plain(tmp_path)), encoding="utf-8").read()
    assert f"business_domain: ${{GERNAS_BUSINESS_DOMAIN:-trade_finance}}   {init.DEFAULT_MARK}" in text
    assert "environment: ${GERNAS_ENVIRONMENT:-dev}\n" in text  # dev is a real laptop answer


def test_the_new_file_has_every_section_with_live_examples(tmp_path):
    path = _init(_plain(tmp_path))
    text = open(path, encoding="utf-8").read()
    body = [line for line in text.splitlines() if not line.startswith("#")]
    for section in init._ENTRY_KEYS:
        assert any(line.startswith(f"{section}:") for line in body), section
    assert "# Other sections you can add" not in text
    assert settings.validate(path) == []
    catalogue = settings.load(path)
    assert catalogue.kind_of("approve_payment") == "hitl"  # the example is live config
    # lookup_customer is a function of this project, so the tools example is left out
    assert catalogue.get("lookup_customer") is None


def test_renaming_an_example_gives_a_valid_entry(tmp_path):
    path = _init(_plain(tmp_path))
    text = open(path, encoding="utf-8").read()
    # exactly what the comment says: rename it to your function and change its values
    text = text.replace("  handle_message:", "  run_batch:", 1).replace("message.transactionId", "item.id", 1)
    open(path, "w", encoding="utf-8").write(text)
    assert settings.validate(path) == []
    catalogue = settings.load(path)
    assert catalogue.get("run_batch").values["transaction_id"] == {"from_arg": "item.id"}


def test_next_steps_name_this_projects_targets(tmp_path, capsys):
    _init(_graph(tmp_path))
    out = capsys.readouterr().out
    assert "wrap the graph at graph.py:11" in out
    assert "trace handle_check (POST /check, api.py:" in out


# ── check: nothing traced is not a pass ───────────────────────────────────────


def test_check_fails_while_nothing_is_traced(tmp_path):
    path = _init(_plain(tmp_path))
    report = config_cli.check(str(tmp_path), path)
    assert any("nothing in this project is traced yet" in e for e in report["errors"])


def test_an_adapter_alone_counts_as_traced(tmp_path):
    path = _init(_graph(tmp_path))
    graph = tmp_path / "graph.py"
    graph.write_text(
        "import gernas\n" + GRAPH.replace("return g.compile()", 'return gernas.track_langgraph(g.compile(), agent_id="a", agent_type="orchestrator")'),
        encoding="utf-8",
    )
    report = config_cli.check(str(tmp_path), path)
    assert not any("nothing in this project is traced" in e for e in report["errors"])


# ── instrument ────────────────────────────────────────────────────────────────


def test_instrument_wraps_the_graph_and_traces_the_route(tmp_path):
    path = _init(_graph(tmp_path))
    assert instrument.main([str(tmp_path), "--yes"]) == 0
    graph = (tmp_path / "graph.py").read_text(encoding="utf-8")
    api = (tmp_path / "api.py").read_text(encoding="utf-8")
    flat = " ".join(graph.split())  # the edit may be split over lines when it is long
    assert "return gernas.track_langgraph( g.compile(), agent_id=" in flat or "track_langgraph(g.compile()" in flat
    assert "import gernas" in graph
    lines = api.splitlines()
    assert lines.index('@app.post("/check")') < lines.index("@gernas.trace")
    for text in (graph, api):
        ast.parse(text)
    # sync ran too: the route is the use case, and check now passes
    assert settings.load(path).kind_of("handle_check") == "use_case"
    assert config_cli.check(str(tmp_path), path)["errors"] == []


def test_instrument_traces_the_calls_inside_a_plain_request(tmp_path):
    path = _init(_plain(tmp_path))
    assert instrument.main([str(tmp_path), "--yes"]) == 0
    text = (tmp_path / "job.py").read_text(encoding="utf-8")
    for name in ("run_batch", "retrieve_policy", "lookup_customer"):
        assert f"@gernas.trace\ndef {name}" in text, name
    catalogue = settings.load(path)
    assert catalogue.kind_of("run_batch") == "use_case"
    assert catalogue.kind_of("retrieve_policy") == "retrieval"
    assert catalogue.kind_of("lookup_customer") == "tool"
    assert config_cli.check(str(tmp_path), path)["errors"] == []


def test_roots_only_leaves_the_inner_calls_alone(tmp_path):
    _init(_plain(tmp_path))
    assert instrument.main([str(tmp_path), "--yes", "--roots-only", "--no-sync"]) == 0
    text = (tmp_path / "job.py").read_text(encoding="utf-8")
    assert "@gernas.trace\ndef run_batch" in text
    assert "@gernas.trace\ndef lookup_customer" not in text


def test_instrument_gives_an_agent_framework_agent_its_middleware(tmp_path):
    (tmp_path / "agent.py").write_text(MAF, encoding="utf-8")
    _init(tmp_path, "maf")
    assert instrument.main([str(tmp_path), "--yes", "--no-sync"]) == 0
    text = (tmp_path / "agent.py").read_text(encoding="utf-8")
    call = ast.parse(text).body[-1].body[0].value  # the `return ChatAgent(...)` call
    assert [kw.arg for kw in call.keywords] == ["name", "middleware"]
    assert "gernas.track_agent_framework(" in ast.unparse(call.keywords[-1].value)


def test_no_entry_point_is_explained_not_reported_as_done(tmp_path, capsys):
    (tmp_path / "lib.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
    _init(tmp_path, "plain")
    capsys.readouterr()
    assert instrument.main([str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "no route, queue handler or __main__ call was found" in out
    assert "already has @gernas.trace" not in out


# ── sync ──────────────────────────────────────────────────────────────────────


def test_sync_adds_a_hand_decorated_function_and_keeps_every_comment(tmp_path):
    path = _init(_plain(tmp_path))
    source = (tmp_path / "job.py").read_text(encoding="utf-8")
    (tmp_path / "job.py").write_text(
        "import gernas\n" + source.replace("def lookup_customer", "@gernas.trace\ndef lookup_customer"), encoding="utf-8"
    )
    before = open(path, encoding="utf-8").read()
    assert sync.main([str(tmp_path), "--yes"]) == 0
    after = open(path, encoding="utf-8").read()
    assert settings.load(path).kind_of("lookup_customer") == "tool"
    kept = [line for line in before.splitlines() if line.startswith("#  ")]
    assert all(line in after for line in kept)  # banners and notes survive
    assert "lookup_customer:" in after and "# EXAMPLE" not in after.split("lookup_customer:")[1].splitlines()[0]
    assert "tools: {}" not in after  # the section holds the real entry now


def test_sync_replaces_the_example_of_the_section_it_adds_to(tmp_path):
    path = _init(_graph(tmp_path))  # adapter profile: every section holds its example
    api = (tmp_path / "api.py").read_text(encoding="utf-8")
    (tmp_path / "api.py").write_text(
        "import gernas\n" + api.replace("async def", "@gernas.trace\nasync def"), encoding="utf-8"
    )
    assert sync.main([str(tmp_path), "--yes"]) == 0
    text = open(path, encoding="utf-8").read()
    assert settings.validate(path) == []
    assert settings.load(path).kind_of("handle_check") == "use_case"
    assert "  handle_message:" not in text  # the use_cases example gave way to the real entry
    assert "  lc_compliance:" in text  # other sections keep theirs


def test_sync_takes_over_an_example_that_has_the_functions_name(tmp_path):
    path = _init(tmp_path, "plain")  # no code yet: every example is written
    assert "  make_plan:" in open(path, encoding="utf-8").read()  # the planning example
    (tmp_path / "job.py").write_text(
        "import gernas\n\n\n@gernas.trace\ndef make_plan(item):\n    return []\n", encoding="utf-8"
    )
    assert sync.main([str(tmp_path), "--yes"]) == 0
    text = open(path, encoding="utf-8").read()
    assert settings.validate(path) == []
    head = next(line for line in text.splitlines() if line.startswith("  make_plan:"))
    assert "# EXAMPLE" not in head  # a real entry now, not the example's values


def test_sync_writes_nothing_without_a_yes(tmp_path, monkeypatch):
    path = _init(_plain(tmp_path))
    (tmp_path / "job.py").write_text(
        "import gernas\n" + PLAIN.replace("def run_batch", "@gernas.trace\ndef run_batch"), encoding="utf-8"
    )
    before = open(path, encoding="utf-8").read()
    monkeypatch.setattr("builtins.input", lambda *_: "n")
    assert sync.main([str(tmp_path)]) == 0
    assert open(path, encoding="utf-8").read() == before


def test_sync_with_nothing_missing_says_so(tmp_path, capsys):
    _init(_plain(tmp_path))
    assert sync.main([str(tmp_path)]) == 0
    assert "nothing to add" in capsys.readouterr().out


def test_check_points_at_sync_for_an_unlisted_function(tmp_path):
    path = _init(_plain(tmp_path))
    (tmp_path / "job.py").write_text(
        "import gernas\n" + PLAIN.replace("def run_batch", "@gernas.trace\ndef run_batch"), encoding="utf-8"
    )
    errors = config_cli.check(str(tmp_path), path)["errors"]
    assert any("run `gernas sync .`" in e for e in errors)


# ── go live ───────────────────────────────────────────────────────────────────


def test_go_live_rewrites_only_the_export_block(tmp_path):
    path = _init(_plain(tmp_path))
    before = open(path, encoding="utf-8").read()
    assert golive.main(["--config", path, "--to", "otlp", "--namespace", "team-ns", "--yes"]) == 0
    after = open(path, encoding="utf-8").read()
    assert "exporter: ${GERNAS_EXPORTER:-otlp}" in after
    assert "otlp_endpoint: ${GERNAS_OTLP_ENDPOINT:-http://gernas-otel-agent.team-ns.svc.cluster.local:4318}" in after
    assert settings.validate(path) == []
    head = before.split("export:")[0]
    assert after.startswith(head)  # nothing above export: moved
    assert before.split("auto:")[1] == after.split("auto:")[1]  # nothing below it either


def test_config_export_is_reachable_from_gernas_config(tmp_path):
    path = _init(_plain(tmp_path))
    assert config_cli.main(["export", "--to", "apim", "--endpoint", "https://apim/otlp", "--config", path, "--yes"]) == 0
    assert "https://apim/otlp" in open(path, encoding="utf-8").read()


def test_apim_needs_an_endpoint(tmp_path, capsys):
    path = _init(_plain(tmp_path))
    assert golive.main(["--config", path, "--to", "apim"]) == 2
    assert "--endpoint" in capsys.readouterr().err


# ── guide ─────────────────────────────────────────────────────────────────────


def test_the_guide_is_written_for_the_project_it_reads(tmp_path, capsys):
    assert guide.main(["--source", str(_graph(tmp_path))]) == 0
    out = capsys.readouterr().out
    assert "HOW GERNAS WORKS" in out
    assert "YOUR PROJECT — LangGraph, LangChain, FastAPI" in out
    assert "graph.py:11" in out and "POST /check" in out
    assert "BELOW @app.post" in out


def test_the_guide_topics_print(capsys):
    for topic, expected in (("kinds", "use_case.request"), ("yaml", "from_arg"), ("aks", "GERNAS_CONFIG_PATH")):
        assert guide.main([topic]) == 0
        assert expected in capsys.readouterr().out


# ── second audit: the cases a first run on real projects got wrong ────────────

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


def _maf(tmp_path):
    (tmp_path / "agent").mkdir()
    (tmp_path / "agent" / "kyc.py").write_text(MAF_AGENT, encoding="utf-8")
    (tmp_path / "main.py").write_text(MAF_MAIN, encoding="utf-8")
    return tmp_path


def test_a_root_called_from_main_in_another_module_is_found(tmp_path):
    project = detect(_maf(tmp_path))
    assert [(r.name, r.why, r.path.name) for r in project.roots] == [("run_kyc", "called from __main__", "kyc.py")]
    assert project.llm_clients == ["azure_openai"]  # MAF's own client counts as the model SDK


def test_an_adapter_alone_does_not_tick_the_request_root(tmp_path):
    (tmp_path / "lib.py").write_text(GRAPH, encoding="utf-8")
    project = detect(tmp_path)
    assert any("decorate the function where a request or job starts" in line for line in guide.plan(project))


def test_a_worker_main_loop_is_not_a_second_request_root(tmp_path):
    (tmp_path / "worker.py").write_text(WORKER, encoding="utf-8")
    assert [(r.name, r.why) for r in detect(tmp_path).roots] == [("handle_message", "Service Bus handler")]


def test_a_long_adapter_edit_is_split_over_lines(tmp_path):
    _maf(tmp_path)
    _init(tmp_path, "maf")
    assert instrument.main([str(tmp_path), "--yes", "--no-sync"]) == 0
    text = (tmp_path / "agent" / "kyc.py").read_text(encoding="utf-8")
    edited = next(line for line in text.splitlines() if "ChatAgent(" in line)
    assert "middleware" not in edited  # the original call line is kept as it was written
    assert "\n        middleware=gernas.track_agent_framework(" in text  # the middleware gets its own line
    ast.parse(text)


def test_sync_keeps_code_order_uses_the_real_argument_and_drops_stale_notes(tmp_path):
    (tmp_path / "api.py").write_text(
        API + '\n\n@app.get("/status")\ndef status(request):\n    return {}\n', encoding="utf-8"
    )
    path = _init(tmp_path, "fastapi")
    assert instrument.main([str(tmp_path), "--yes"]) == 0
    text = open(path, encoding="utf-8").read()
    assert text.index("  handle_check:") < text.index("  status:")
    assert "{from_arg: payload.transactionId}" in text and "{from_arg: request.transactionId}" in text
    assert "No @gernas.trace functions were found" not in text


def test_go_live_prints_the_deployment_env_and_leaves_the_file_alone(tmp_path, capsys):
    path = _init(_plain(tmp_path))
    before = open(path, encoding="utf-8").read()
    assert golive.main(["--config", path, "--to", "otlp", "--namespace", "team-ns", "--print-env"]) == 0
    out = capsys.readouterr().out
    assert "- name: GERNAS_EXPORTER" in out and "value: otlp" in out
    assert "http://gernas-otel-agent.team-ns.svc.cluster.local:4318" in out
    assert open(path, encoding="utf-8").read() == before


def test_the_menu_go_live_default_prints_env_and_ticks_the_step(tmp_path, monkeypatch, capsys):
    from gernas.cli import menu

    monkeypatch.chdir(_plain(tmp_path))
    _init(tmp_path)
    before = (tmp_path / "gernas.yaml").read_text(encoding="utf-8")
    answers = iter(["7", "", "team-ns", "0"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    assert menu.main([]) == 0
    out = capsys.readouterr().out
    assert "- name: GERNAS_OTLP_ENDPOINT" in out
    assert "[x] Go live" in out.split("== 7")[-1]
    assert (tmp_path / "gernas.yaml").read_text(encoding="utf-8") == before


def test_doctor_does_not_try_to_export_to_an_unreachable_collector(tmp_path, capsys):
    import socket

    from gernas.cli import doctor

    with socket.socket() as probe:  # a port nothing listens on
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    path = _init(_plain(tmp_path))
    assert golive.main(["--config", path, "--to", "otlp", "--endpoint", f"http://127.0.0.1:{port}", "--yes"]) == 0
    capsys.readouterr()
    assert doctor.main(["--config", path]) == 1
    out = capsys.readouterr().out
    assert "not attempted" in out and "did not answer" in out
    assert "GERNAS_EXPORTER" in out  # it says how to test the rest on this machine


def test_coverage_prints_the_fix_under_each_gap(tmp_path, capsys):
    from gernas.cli import coverage

    path = _init(_plain(tmp_path))
    assert coverage.main(["--config", path]) == 0
    out = capsys.readouterr().out
    assert "add: set the registered values" in out


def test_a_service_with_no_model_calls_has_no_model_gap(tmp_path):
    from gernas.cli import coverage

    (tmp_path / "api.py").write_text(API, encoding="utf-8")
    path = _init(tmp_path, "fastapi")
    statuses = {a.key: a.status for a in coverage.analyse(path, str(tmp_path)).areas}
    assert statuses["llm"] == coverage.NA


def test_explain_says_what_a_bare_entry_records_and_what_to_add(tmp_path, capsys):
    path = _init(_plain(tmp_path))
    assert instrument.main([str(tmp_path), "--yes", "--roots-only"]) == 0
    capsys.readouterr()
    assert config_cli.main(["explain", "run_batch", "--config", path]) == 0
    out = capsys.readouterr().out
    assert "every call records: duration, status" in out
    assert "transaction_id" in out and "failed_when" in out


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
