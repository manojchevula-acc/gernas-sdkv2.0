"""The guided set-up behind menu option 1: a few questions, then a file that only fits."""

from __future__ import annotations

import pytest

from gernas import settings
from gernas.cli import init, menu

IDENTITY = {
    "service_name": "svc",
    "application_id": "app",
    "use_case_id": "UC-1",
    "business_domain": "trade_finance",
    "environment": "dev",
}


def _answers(monkeypatch, *values: str) -> None:
    it = iter(values)
    monkeypatch.setattr("builtins.input", lambda *_: next(it))


def _profile(profile: str, export: str, names: list[str] | None = None) -> str:
    return init.render_profile(
        project="demo",
        profile=profile,
        export=export,
        endpoint="http://gernas-otel-agent.ns.svc.cluster.local:4318",
        identity=IDENTITY,
        llm_clients=["azure_openai"],
        names=names or [],
    )


@pytest.mark.parametrize("profile", [key for key, _, _ in init._PROFILES])
@pytest.mark.parametrize("export", [key for key, *_ in init._EXPORTS])
def test_every_answer_combination_writes_a_valid_file(tmp_path, profile, export):
    target = tmp_path / "gernas.yaml"
    target.write_text(_profile(profile, export, ["handle_message"]), encoding="utf-8")
    assert settings.validate(target) == []


@pytest.mark.parametrize("profile", ["1", "2", "3"])
def test_adapter_profiles_still_write_every_section_as_an_example(tmp_path, profile):
    text = _profile(profile, "1")
    for section in init._ENTRY_KEYS:
        assert f"\n{section}:" in text, section
    assert "The adapter instruments the run" in text
    assert "the sections below hold examples only" in text
    target = tmp_path / "gernas.yaml"
    target.write_text(text, encoding="utf-8")
    assert settings.validate(target) == []


@pytest.mark.parametrize("profile", ["1", "2", "3"])
def test_a_decorated_function_still_gets_an_entry_under_an_adapter(tmp_path, profile):
    target = tmp_path / "gernas.yaml"
    target.write_text(_profile(profile, "1", ["handle_message"]), encoding="utf-8")
    text = target.read_text(encoding="utf-8")
    assert "use_cases:" in text and "handle_message" in text
    assert settings.validate(target) == []


def test_non_adapter_profiles_keep_the_scanned_functions():
    text = _profile("5", "1", ["handle_message"])
    assert "use_cases:" in text and "handle_message" in text


def test_no_functions_yet_still_produces_a_usable_file(tmp_path):
    target = tmp_path / "gernas.yaml"
    target.write_text(_profile("7", "1"), encoding="utf-8")
    assert settings.validate(target) == []
    assert "No @gernas.trace functions were found yet" in target.read_text(encoding="utf-8")


def test_guided_writes_the_answers(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    # profile 1 (LangGraph), export 1 (jsonl), identity, one model client
    _answers(monkeypatch, "1", "1", "lc-workability", "trade-doc", "UC-LC", "trade_finance", "dev", "1")
    assert init.guided(".") == 0
    text = (tmp_path / "gernas.yaml").read_text(encoding="utf-8")
    assert "service_name: ${GERNAS_SERVICE_NAME:-lc-workability}" in text
    assert "application_id: ${GERNAS_APPLICATION_ID:-trade-doc}" in text
    assert "exporter: ${GERNAS_EXPORTER:-jsonl}" in text
    assert "llm_clients: [azure_openai]" in text
    assert "track_langgraph" in text


def test_guided_records_no_model_clients(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _answers(monkeypatch, "7", "1", "svc", "app", "UC-1", "trade_finance", "dev", "0")
    assert init.guided(".") == 0
    assert "llm_clients: []" in (tmp_path / "gernas.yaml").read_text(encoding="utf-8")


def test_guided_asks_for_the_namespace_only_for_the_collector(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    # profile 7, export 3 -> namespace, then identity, then clients
    _answers(monkeypatch, "7", "3", "my-ns", "svc", "app", "UC-1", "trade_finance", "dev", "1")
    assert init.guided(".") == 0
    text = (tmp_path / "gernas.yaml").read_text(encoding="utf-8")
    assert "otlp_endpoint: ${GERNAS_OTLP_ENDPOINT:-http://gernas-otel-agent.my-ns.svc.cluster.local:4318}" in text


def test_guided_refuses_to_overwrite_without_force(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    existing = tmp_path / "gernas.yaml"
    existing.write_text("schema_version: 1\n", encoding="utf-8")
    assert init.guided(".") == 1
    assert existing.read_text(encoding="utf-8") == "schema_version: 1\n"
    assert "already exists" in capsys.readouterr().err


def test_menu_option_one_runs_the_guided_setup(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    calls: list[tuple[str, bool]] = []
    monkeypatch.setattr("gernas.cli.init.guided", lambda source=".", *, force=False: calls.append((source, force)) or 0)
    _answers(monkeypatch, "1", "0")
    assert menu.main([]) == 0
    assert calls == [(".", False)]


def test_menu_option_one_confirms_before_overwriting(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "gernas.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    calls: list[tuple[str, bool]] = []
    monkeypatch.setattr("gernas.cli.init.guided", lambda source=".", *, force=False: calls.append((source, force)) or 0)
    _answers(monkeypatch, "1", "n", "0")
    assert menu.main([]) == 0
    assert calls == []
    assert "kept the existing file" in capsys.readouterr().out


def test_every_section_of_the_generated_file_has_a_comment_above_it():
    text = init.render_profile(
        project="demo",
        profile="1",
        export="1",
        endpoint=None,
        identity={
            "service_name": "demo",
            "application_id": "demo",
            "use_case_id": "UC-DEMO",
            "business_domain": "trade_finance",
            "environment": "dev",
        },
        llm_clients=["azure_openai"],
        names=["lc_compliance"],
    )
    lines = text.splitlines()
    bare = [
        line
        for i, line in enumerate(lines)
        if line[:1].isalpha() and line.endswith(":") and not lines[i - 1].lstrip().startswith("#")
    ]
    assert bare == []
    assert len(lines) <= 420


def test_a_preset_runs_without_asking_anything(monkeypatch, tmp_path):
    monkeypatch.setattr("builtins.input", lambda *_: (_ for _ in ()).throw(AssertionError("prompted")))
    assert init.main([str(tmp_path), "--preset", "plain", "--yes"]) == 0
    text = (tmp_path / "gernas.yaml").read_text(encoding="utf-8")
    assert "${GERNAS_EXPORTER:-jsonl}" in text


def test_the_otlp_export_takes_the_namespace(monkeypatch, tmp_path):
    monkeypatch.setattr("builtins.input", lambda *_: (_ for _ in ()).throw(AssertionError("prompted")))
    assert init.main([str(tmp_path), "--preset", "plain", "--export", "otlp", "--namespace", "team-ns", "--yes"]) == 0
    text = (tmp_path / "gernas.yaml").read_text(encoding="utf-8")
    assert "gernas-otel-agent.team-ns.svc.cluster.local:4318" in text


def test_llm_none_writes_an_empty_list(monkeypatch, tmp_path):
    monkeypatch.setattr("builtins.input", lambda *_: (_ for _ in ()).throw(AssertionError("prompted")))
    assert init.main([str(tmp_path), "--preset", "plain", "--llm", "none", "--yes"]) == 0
    assert "llm_clients: []" in (tmp_path / "gernas.yaml").read_text(encoding="utf-8")


def test_overwriting_keeps_a_backup(monkeypatch, tmp_path):
    (tmp_path / "gernas.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    assert init.main([str(tmp_path), "--preset", "plain", "--yes", "--force"]) == 0
    assert list(tmp_path.glob("gernas.yaml.bak-*"))
