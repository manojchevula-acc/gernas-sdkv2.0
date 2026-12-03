"""The guided ``gernas`` menu: a checklist that needs no README, and no way to break a project."""

from __future__ import annotations

from gernas.cli import main as cli
from gernas.cli import menu

from conftest import run_python


def _answers(monkeypatch, *values: str) -> None:
    it = iter(values)
    monkeypatch.setattr("builtins.input", lambda *_: next(it))


def test_bare_gernas_prints_help_when_the_output_is_not_a_terminal(capsys):
    # pytest captures stdout, so isatty() is False: no prompt, no waiting
    assert cli([]) == 0
    out = capsys.readouterr().out
    assert "usage: gernas" in out and "doctor" in out and "gernas --menu" in out
    assert "guide" in out and "sync" in out  # the new steps are discoverable from the help too


def test_menu_flag_opens_the_menu_even_when_redirected(monkeypatch, capsys):
    _answers(monkeypatch, "0")
    assert cli(["--menu"]) == 0
    assert "Your steps" in capsys.readouterr().out


def test_unknown_command_still_fails(capsys):
    assert cli(["nope"]) == 2
    assert "unknown command" in capsys.readouterr().err


def test_status_reports_a_missing_file(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    _answers(monkeypatch, "0")
    assert menu.main([]) == 0
    out = capsys.readouterr().out
    assert "not found" in out
    assert "New here? Choose g" in out


def test_the_menu_shows_the_seven_steps_and_the_extras(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    _answers(monkeypatch, "0")
    assert menu.main([]) == 0
    out = capsys.readouterr().out
    for label in (
        "Create gernas.yaml",
        "Instrument your code",
        "Sync gernas.yaml with your code",
        "Check my setup",
        "Run a test and see the spans",
        "What is missing for dashboards?",
        "Go live: send telemetry to AKS",
        "How does instrumentation work?",
        "Explain what one function records",
        "Editor autocomplete for gernas.yaml",
        "Quit",
    ):
        assert label in out


def test_enter_runs_the_recommended_step(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    calls: list[bool] = []
    monkeypatch.setattr("gernas.cli.init.guided", lambda source=".", *, force=False: calls.append(force) or 0)
    _answers(monkeypatch, "", "0")  # no gernas.yaml yet, so Enter = step 1
    assert menu.main([]) == 0
    assert calls == [False]


def test_a_new_project_points_at_step_one(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    _answers(monkeypatch, "0")
    assert menu.main([]) == 0
    out = capsys.readouterr().out
    assert "-> 1  [ ] Create gernas.yaml" in out


def test_a_file_with_no_traced_code_points_at_instrument(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "gernas.yaml").write_text(
        "schema_version: 1\napplication:\n  service_name: svc\nexport:\n  exporter: jsonl\n", encoding="utf-8"
    )
    (tmp_path / "job.py").write_text(
        'def run():\n    return 1\n\n\nif __name__ == "__main__":\n    run()\n', encoding="utf-8"
    )
    _answers(monkeypatch, "0")
    assert menu.main([]) == 0
    out = capsys.readouterr().out
    assert "[x] Create gernas.yaml" in out
    assert "-> 2  [ ] Instrument your code" in out
    assert "trace run (called from __main__" in out
    assert "[ ] Check my setup" in out  # nothing traced is not a pass


def test_a_complete_project_is_all_ticked_up_to_the_test_run(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "gernas.yaml").write_text(
        "schema_version: 1\napplication:\n  service_name: svc\nexport:\n  exporter: jsonl\n"
        "use_cases:\n  run: {}\n",
        encoding="utf-8",
    )
    (tmp_path / "job.py").write_text(
        'import gernas\n\n\n@gernas.trace\ndef run():\n    return 1\n\n\nif __name__ == "__main__":\n    run()\n',
        encoding="utf-8",
    )
    _answers(monkeypatch, "0")
    assert menu.main([]) == 0
    out = capsys.readouterr().out
    for done in ("Create gernas.yaml", "Instrument your code", "Sync gernas.yaml with your code", "Check my setup"):
        assert f"[x] {done}" in out, done
    assert "-> 5  [ ] Run a test and see the spans" in out


def test_check_option_runs_config_check(monkeypatch, capsys):
    calls: list[list[str]] = []
    monkeypatch.setattr("gernas.cli.config.main", lambda argv=None: calls.append(argv) or 0)
    _answers(monkeypatch, "4", "0")
    assert menu.main([]) == 0
    assert calls == [["check", "."]]
    assert "next:" in capsys.readouterr().out


def test_init_asks_before_overwriting_and_keeps_the_file_when_declined(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "gernas.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    calls: list[bool] = []
    monkeypatch.setattr("gernas.cli.init.guided", lambda source=".", *, force=False: calls.append(force) or 0)
    _answers(monkeypatch, "1", "n", "0")
    assert menu.main([]) == 0
    assert calls == []
    out = capsys.readouterr().out
    assert "kept the existing file" in out and "step 3" in out


def test_init_overwrites_only_after_an_explicit_yes(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "gernas.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    calls: list[bool] = []
    monkeypatch.setattr("gernas.cli.init.guided", lambda source=".", *, force=False: calls.append(force) or 0)
    _answers(monkeypatch, "1", "y", "0")
    assert menu.main([]) == 0
    assert calls == [True]


def test_unknown_choice_is_reported_and_the_menu_continues(monkeypatch, capsys):
    _answers(monkeypatch, "99", "0")
    assert menu.main([]) == 0
    assert "is not an option" in capsys.readouterr().out


def test_a_failing_command_never_closes_the_menu(monkeypatch, capsys):
    def boom(argv=None):
        raise RuntimeError("collector unreachable")

    monkeypatch.setattr("gernas.cli.doctor.main", boom)
    _answers(monkeypatch, "5", "0")
    assert menu.main([]) == 0
    assert "collector unreachable" in capsys.readouterr().out


def test_ctrl_c_exits_cleanly(monkeypatch, capsys):
    def interrupt(*_):
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", interrupt)
    assert menu.main([]) == 0
    assert "stopped" in capsys.readouterr().out


def test_eof_exits_cleanly(monkeypatch, capsys):
    def eof(*_):
        raise EOFError

    monkeypatch.setattr("builtins.input", eof)
    assert menu.main([]) == 0
    assert "bye" in capsys.readouterr().out


def test_schema_option_runs_the_schema_writer(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    calls: list[list[str]] = []
    monkeypatch.setattr("gernas.cli.schema.main", lambda argv=None: calls.append(list(argv or [])) or 0)
    _answers(monkeypatch, "a", "0")
    assert menu.main([]) == 0
    assert calls == [[]]


def test_instrument_option_runs_the_codemod(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "gernas.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    calls: list[list[str]] = []
    monkeypatch.setattr("gernas.cli.instrument.main", lambda argv=None: calls.append(list(argv or [])) or 0)
    _answers(monkeypatch, "2", "0")
    assert menu.main([]) == 0
    assert calls == [["."]]


def test_steps_that_need_the_file_say_so(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    _answers(monkeypatch, "3", "0")
    assert menu.main([]) == 0
    assert "create gernas.yaml first" in capsys.readouterr().out


def test_sync_option_runs_sync(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "gernas.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    calls: list[list[str]] = []
    monkeypatch.setattr("gernas.cli.sync.main", lambda argv=None: calls.append(list(argv or [])) or 0)
    _answers(monkeypatch, "3", "0")
    assert menu.main([]) == 0
    assert calls == [["."]]


def test_guide_option_prints_the_guide(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    _answers(monkeypatch, "g", "0")
    assert menu.main([]) == 0
    out = capsys.readouterr().out
    assert "HOW GERNAS WORKS" in out and "no\n     init() call" in out


def test_go_live_switches_the_exporter_after_a_yes(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "gernas.yaml").write_text(
        "schema_version: 1\napplication:\n  service_name: svc\nexport:\n  exporter: jsonl\n", encoding="utf-8"
    )
    _answers(monkeypatch, "7", "1", "team-ns", "y", "0")
    assert menu.main([]) == 0
    text = (tmp_path / "gernas.yaml").read_text(encoding="utf-8")
    assert "exporter: ${GERNAS_EXPORTER:-otlp}" in text
    assert "gernas-otel-agent.team-ns.svc.cluster.local:4318" in text


def test_opening_the_menu_does_not_start_the_sdk():
    code = (
        "import builtins\n"
        "from gernas.cli import main\n"
        "builtins.input = lambda *_: '0'\n"
        "main(['--menu'])\n"
        "from gernas.tracer import get_handle\n"
        "print('HANDLE_IS_NONE', get_handle() is None)\n"
    )
    result = run_python(code)
    assert result.returncode == 0, result.stderr
    assert "HANDLE_IS_NONE True" in result.stdout


def test_a_closed_output_ends_the_menu_quietly(monkeypatch):
    def broken() -> None:
        raise BrokenPipeError

    monkeypatch.setattr(menu, "_print_menu", broken)
    assert menu.main([]) == 0


def test_a_closed_output_ends_the_cli_quietly(monkeypatch):
    def broken(argv=None) -> int:
        raise BrokenPipeError

    monkeypatch.setattr("gernas.cli._main", broken)
    assert cli([]) == 0
