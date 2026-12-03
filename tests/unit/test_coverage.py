"""The dashboard-coverage report: every gap is named, and every gap carries a fix."""

from __future__ import annotations

from gernas.cli import coverage, menu

COMPLETE = """\
schema_version: 1
application:
  service_name: svc
  application_id: app
  use_case_id: UC-1
  business_domain: trade_finance
  environment: dev
export:
  exporter: otlp
runtime:
  rate_card_path: rate_card.json
auto:
  llm_clients: [azure_openai]
use_cases:
  handle_message:
    transaction_id: {from_arg: message.transactionId}
    failed_when: {field: status, equals: failed}
agents:
  lc_agent:
    agent_type: worker
tools:
  lookup:
    tool_type: api
retrievers:
  policy_search:
    retrieval_strategy: hybrid
guardrails:
  pii_check:
    policy_id: pii-v1
llms:
  gpt:
    provider: azure_openai
    model_id: gpt-4o
"""

MINIMAL = """\
schema_version: 1
application:
  service_name: svc
  application_id: app
  use_case_id: UC-1
  business_domain: trade_finance
  environment: dev
export:
  exporter: jsonl
"""


def _write(tmp_path, text: str, name: str = "gernas.yaml"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _statuses(report: coverage.Report) -> dict[str, str]:
    return {area.key: area.status for area in report.areas}


def test_a_complete_setup_covers_every_area(tmp_path):
    report = coverage.analyse(str(_write(tmp_path, COMPLETE)), str(tmp_path))
    assert report.missing == ()
    assert report.partial == ()
    assert len(report.covered) == 11


AGENTIC_CODE = """\
import requests
from langgraph.graph import StateGraph


def search_policies(query):
    return requests.get("https://search").json()


def pii_guard(text):
    return text
"""


def test_an_empty_setup_names_every_missing_panel(tmp_path):
    # the code uses an agent framework, HTTP, search and a policy check, so every panel applies
    (tmp_path / "app.py").write_text(AGENTIC_CODE, encoding="utf-8")
    report = coverage.analyse(str(_write(tmp_path, MINIMAL)), str(tmp_path))
    statuses = _statuses(report)
    for key in ("use_case", "transaction", "agent", "llm", "tool", "retrieval", "guardrail", "outcome"):
        assert statuses[key] == coverage.MISSING, key
    assert statuses["identity"] == coverage.OK
    assert statuses["cost"] == coverage.NA


def test_a_panel_the_code_has_no_sign_of_is_not_applicable(tmp_path):
    (tmp_path / "job.py").write_text("def run_batch():\n    return 1\n", encoding="utf-8")
    statuses = _statuses(coverage.analyse(str(_write(tmp_path, MINIMAL)), str(tmp_path)))
    for key in ("agent", "tool", "retrieval", "guardrail"):
        assert statuses[key] == coverage.NA, key
    assert statuses["use_case"] == coverage.MISSING  # a root span always applies


def test_a_generated_default_identity_is_partial(tmp_path):
    text = MINIMAL.replace(
        "  business_domain: trade_finance", "  business_domain: trade_finance   # default — confirm with the platform team"
    )
    report = coverage.analyse(str(_write(tmp_path, text)), str(tmp_path))
    identity = next(area for area in report.areas if area.key == "identity")
    assert identity.status == coverage.PARTIAL
    assert "business_domain" in identity.detail and "default" in identity.detail


def test_a_placeholder_identity_is_partial(tmp_path):
    text = MINIMAL.replace("business_domain: trade_finance", "business_domain: TODO_business_domain")
    report = coverage.analyse(str(_write(tmp_path, text)), str(tmp_path))
    identity = next(a for a in report.areas if a.key == "identity")
    assert identity.status == coverage.PARTIAL
    assert "business_domain" in identity.detail


def test_export_off_is_missing(tmp_path):
    text = MINIMAL.replace("exporter: jsonl", "exporter: off")
    report = coverage.analyse(str(_write(tmp_path, text)), str(tmp_path))
    assert _statuses(report)["telemetry"] == coverage.MISSING


def test_an_adapter_call_covers_agents_and_tools(tmp_path):
    _write(tmp_path, MINIMAL)
    (tmp_path / "graph.py").write_text(
        'import gernas\n\ngraph = gernas.track_langgraph(graph, agent_id="x")\n', encoding="utf-8"
    )
    report = coverage.analyse(str(tmp_path / "gernas.yaml"), str(tmp_path))
    statuses = _statuses(report)
    assert statuses["agent"] == coverage.OK and statuses["tool"] == coverage.OK
    agent = next(a for a in report.areas if a.key == "agent")
    assert "track_langgraph" in agent.detail


def test_cost_is_partial_when_models_are_traced_without_a_rate_card(tmp_path):
    text = MINIMAL.replace("  exporter: jsonl", "  exporter: jsonl\nauto:\n  llm_clients: [azure_openai]")
    report = coverage.analyse(str(_write(tmp_path, text)), str(tmp_path))
    assert _statuses(report)["cost"] == coverage.PARTIAL


def test_the_markdown_has_the_table_and_one_section_per_gap(tmp_path):
    report = coverage.analyse(str(_write(tmp_path, MINIMAL)), str(tmp_path))
    text = coverage.render_markdown(report)
    assert text.startswith("# Dashboard coverage — ")
    assert "| # | Area | Status | Detail |" in text
    assert "| 11 | Business outcome | MISSING |" in text
    assert "## What to add" in text
    assert "**Add:**" in text
    assert "8 of 11 areas covered" not in text  # the count is computed, never hard-coded


def test_a_complete_report_says_there_is_nothing_to_add(tmp_path):
    report = coverage.analyse(str(_write(tmp_path, COMPLETE)), str(tmp_path))
    text = coverage.render_markdown(report)
    assert "**11 of 11 areas covered.**" in text
    assert "Nothing to add." in text


def test_the_cli_writes_the_report_next_to_the_config(tmp_path, capsys):
    _write(tmp_path, COMPLETE)
    assert coverage.main(["--config", str(tmp_path / "gernas.yaml")]) == 0
    assert (tmp_path / "coverage-report.md").is_file()
    assert "wrote" in capsys.readouterr().out


def test_stdout_writes_no_file(tmp_path, capsys):
    _write(tmp_path, MINIMAL)
    assert coverage.main(["--config", str(tmp_path / "gernas.yaml"), "--stdout"]) == 0
    assert not (tmp_path / "coverage-report.md").exists()
    assert "# Dashboard coverage" in capsys.readouterr().out


def test_strict_fails_only_when_something_is_missing(tmp_path):
    _write(tmp_path, MINIMAL)
    assert coverage.main(["--config", str(tmp_path / "gernas.yaml"), "--strict"]) == 1
    _write(tmp_path, COMPLETE)
    assert coverage.main(["--config", str(tmp_path / "gernas.yaml"), "--strict"]) == 0


def test_no_config_is_reported_plainly(tmp_path, capsys):
    assert coverage.main(["--config", str(tmp_path / "missing.yaml")]) == 2
    assert "no gernas.yaml found" in capsys.readouterr().err


def test_menu_option_six_runs_the_coverage_report(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    calls: list[list[str]] = []
    monkeypatch.setattr("gernas.cli.coverage.main", lambda argv=None: calls.append(list(argv or [])) or 0)
    answers = iter(["6", "0"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    assert menu.main([]) == 0
    assert calls == [[]]
