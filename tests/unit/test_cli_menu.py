"""The guided ``gernas`` menu: discovery without a README, and no way to break a project."""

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


def test_menu_flag_opens_the_menu_even_when_redirected(monkeypatch, capsys):
    _answers(monkeypatch, "0")
    assert cli(["--menu"]) == 0
    assert "What do you want to do?" in capsys.readouterr().out


def test_unknown_command_still_fails(capsys):
    assert cli(["nope"]) == 2
    assert "unknown command" in capsys.readouterr().err


def test_status_reports_a_missing_file(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    _answers(monkeypatch, "0")
    assert menu.main([]) == 0
    assert "not found" in capsys.readouterr().out


def test_check_option_runs_config_check(monkeypatch, capsys):
    calls: list[list[str]] = []
    monkeypatch.setattr("gernas.cli.config.main", lambda argv=None: calls.append(argv) or 0)
    _answers(monkeypatch, "2", "0")
    assert menu.main([]) == 0
    assert calls == [["check", "."]]
    assert "next: 6" in capsys.readouterr().out


def test_init_asks_before_overwriting_and_keeps_the_file_when_declined(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "gernas.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    calls: list[bool] = []
    monkeypatch.setattr("gernas.cli.init.guided", lambda source=".", *, force=False: calls.append(force) or 0)
    _answers(monkeypatch, "1", "n", "0")
    assert menu.main([]) == 0
    assert calls == []
    assert "kept the existing file" in capsys.readouterr().out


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
    _answers(monkeypatch, "6", "0")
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


def test_the_menu_shows_exactly_the_six_options(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    _answers(monkeypatch, "0")
    assert menu.main([]) == 0
    out = capsys.readouterr().out
    for label in (
        "Set up telemetry for this project",
        "Check my setup",
        "Add editor autocomplete",
        "What am I missing for dashboards?",
        "Add @gernas.trace to my code",
        "Test the connection",
        "Quit",
    ):
        assert label in out
    for removed in ("Explain one function", "Show the effective configuration", "Check exported spans", "All commands"):
        assert removed not in out


def test_schema_option_runs_the_schema_writer(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    calls: list[list[str]] = []
    monkeypatch.setattr("gernas.cli.schema.main", lambda argv=None: calls.append(list(argv or [])) or 0)
    _answers(monkeypatch, "3", "0")
    assert menu.main([]) == 0
    assert calls == [[]]


def test_instrument_option_runs_the_codemod(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    calls: list[list[str]] = []
    monkeypatch.setattr("gernas.cli.instrument.main", lambda argv=None: calls.append(list(argv or [])) or 0)
    _answers(monkeypatch, "5", "0")
    assert menu.main([]) == 0
    assert calls == [["."]]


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
