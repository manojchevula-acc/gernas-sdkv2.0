"""The ``gernas`` command: the menu, the three commands, and the framework docs."""

from __future__ import annotations

import pytest

from gernas import settings
from gernas.cli import docs, main, menu

MENU = """\
========== GERNAS CLI ==========

1. [ ] Initialise
2. [ ] Check my setup
3. [ ] Documentation
0.     Quit
"""

#: the starter's EXAMPLE use case, so the file Initialise writes passes as it is
TRACED = "import gernas\n\n@gernas.trace\ndef handle_request(message):\n    pass\n"


def _answers(monkeypatch, *answers: str) -> None:
    it = iter(answers)

    def ask(*_args):
        try:
            return next(it)
        except StopIteration:
            raise EOFError from None

    monkeypatch.setattr("builtins.input", ask)


def test_the_menu_shows_exactly_the_three_features(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    _answers(monkeypatch, "0")
    assert menu.main() == 0
    assert capsys.readouterr().out.startswith(MENU)


def test_eof_and_ctrl_c_quit_cleanly(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _answers(monkeypatch)
    assert menu.main() == 0

    def interrupt(*_args):
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", interrupt)
    assert menu.main() == 0


def test_an_unknown_choice_shows_the_menu_again(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    _answers(monkeypatch, "7", "0")
    assert menu.main() == 0
    out = capsys.readouterr().out
    assert "'7' is not an option" in out and out.count("========== GERNAS CLI") == 2


def test_initialise_creates_the_file_and_ticks_the_step(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    _answers(monkeypatch, "1", "0")
    assert menu.main() == 0
    assert settings.validate(tmp_path / "gernas-telemetry.yaml", environ={}) == []
    assert "1. [x] Initialise" in capsys.readouterr().out.split("created")[-1]


def test_initialise_asks_before_overwriting(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "gernas-telemetry.yaml").write_text("mine\n", encoding="utf-8")
    _answers(monkeypatch, "1", "", "0")  # Enter = no
    assert menu.main() == 0
    assert (tmp_path / "gernas-telemetry.yaml").read_text(encoding="utf-8") == "mine\n"
    _answers(monkeypatch, "1", "y", "0")
    assert menu.main() == 0
    assert (tmp_path / "gernas-telemetry.yaml").read_text(encoding="utf-8") != "mine\n"
    assert list(tmp_path.glob("gernas-telemetry.yaml.bak-*"))


def test_check_my_setup_reports_and_ticks_only_on_pass(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    _answers(monkeypatch, "2", "0")
    assert menu.main() == 0
    out = capsys.readouterr().out
    assert "RESULT: FAIL" in out and "run Initialise" in out
    assert "2. [ ] Check my setup" in out.split("RESULT")[-1]

    (tmp_path / "app.py").write_text(TRACED, encoding="utf-8")
    _answers(monkeypatch, "1", "2", "0")
    assert menu.main() == 0
    out = capsys.readouterr().out
    assert "RESULT: PASS" in out and "2. [x] Check my setup" in out.split("RESULT")[-1]


def test_documentation_asks_for_the_framework(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    _answers(monkeypatch, "3", "1", "0")
    assert menu.main() == 0
    out = capsys.readouterr().out
    assert "Which framework's documentation do you want to read?" in out
    assert "== LangGraph ==" in out and "gernas.track_langgraph(" in out
    assert "3. [x] Documentation" in out.split("== LangGraph ==")[-1]


def test_documentation_preselects_the_framework_in_the_code(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "api.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n", encoding="utf-8")
    _answers(monkeypatch, "3", "", "0")
    assert menu.main() == 0
    out = capsys.readouterr().out
    assert "FastAPI   (found in your code)" in out and "== FastAPI ==" in out


@pytest.mark.parametrize("key", docs.ORDER)
def test_every_guide_has_the_five_parts_and_a_valid_yaml(key, tmp_path):
    text = docs.render(key)
    for part in ("1. Import", "2. What to use", "3. Where it goes", "4. Example", "5. gernas-telemetry.yaml"):
        assert part in text
    assert "@gernas.trace" in text
    path = tmp_path / "gernas-telemetry.yaml"
    path.write_text(docs.yaml_for(key), encoding="utf-8")
    assert settings.validate(path, environ={}) == []


@pytest.mark.parametrize("key", docs.ORDER)
def test_every_guide_example_compiles_and_uses_only_public_api(key):
    import ast

    import gernas

    tree = ast.parse(docs.GUIDES[key].example)
    used = {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "gernas"
    }
    assert used and used <= set(gernas.__all__)


def test_the_commands_dispatch(tmp_path, capsys):
    assert main(["--help"]) == 0
    help_text = capsys.readouterr().out
    for command in ("gernas init", "gernas check", "gernas docs"):
        assert command in help_text
    assert main(["docs", "python"]) == 0
    assert "== Plain Python / custom agent ==" in capsys.readouterr().out
    assert main(["init", str(tmp_path)]) == 0
    assert main(["check", str(tmp_path)]) == 1  # nothing traced yet
    assert main(["doctor"]) == 2
