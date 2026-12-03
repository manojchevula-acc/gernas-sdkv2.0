"""``gernas instrument``: propose only, show the diff, and never write an unparseable file."""

from __future__ import annotations

import ast

from gernas.cli import instrument

CONFIG = """\
schema_version: 1
application:
  service_name: svc
export:
  exporter: jsonl
use_cases:
  handle_message: {}
"""

APP = """\
def handle_message(message):
    return {}


if __name__ == "__main__":
    handle_message({})
"""

ROUTE = """\
from fastapi import FastAPI

app = FastAPI()


@app.post("/submit")
def submit(payload):
    return {"ok": True}
"""


def _project(tmp_path, source: str = APP, config: str = CONFIG):
    (tmp_path / "gernas.yaml").write_text(config, encoding="utf-8")
    (tmp_path / "app.py").write_text(source, encoding="utf-8")
    return tmp_path


def test_it_proposes_a_declared_function_that_is_not_decorated(tmp_path):
    root = _project(tmp_path)
    targets, missing = instrument.find_targets(str(root / "gernas.yaml"), str(root))
    assert [(t.name, t.line) for t in targets] == [("handle_message", 1)]
    assert missing == []


def test_it_does_not_propose_an_already_decorated_function(tmp_path):
    root = _project(tmp_path, "import gernas\n\n\n@gernas.trace\ndef handle_message(message):\n    return {}\n")
    targets, _ = instrument.find_targets(str(root / "gernas.yaml"), str(root))
    assert targets == []


def test_the_diff_is_shown_and_nothing_is_written_until_yes(tmp_path, monkeypatch, capsys):
    root = _project(tmp_path)
    monkeypatch.setattr("builtins.input", lambda *_: "n")
    assert instrument.main([str(root)]) == 0
    out = capsys.readouterr().out
    assert "--- " in out and str(root / "app.py") in out and "+@gernas.trace" in out
    assert (root / "app.py").read_text(encoding="utf-8") == APP


def test_yes_writes_the_decorator_and_the_import(tmp_path):
    root = _project(tmp_path)
    assert instrument.main([str(root), "--yes"]) == 0
    text = (root / "app.py").read_text(encoding="utf-8")
    assert text.startswith("import gernas\n\n@gernas.trace\ndef handle_message")
    ast.parse(text)  # still valid Python


def test_the_decorator_goes_below_a_route_decorator(tmp_path):
    root = _project(tmp_path, ROUTE, "schema_version: 1\napplication:\n  service_name: svc\nuse_cases:\n  submit: {}\n")
    assert instrument.main([str(root), "--yes"]) == 0
    lines = (root / "app.py").read_text(encoding="utf-8").splitlines()
    assert lines.index('@app.post("/submit")') < lines.index("@gernas.trace") < lines.index("def submit(payload):")


def test_an_existing_import_is_not_repeated(tmp_path):
    root = _project(tmp_path, "import gernas\n\n\ndef handle_message(message):\n    return {}\n")
    assert instrument.main([str(root), "--yes"]) == 0
    text = (root / "app.py").read_text(encoding="utf-8")
    assert text.count("import gernas") == 1
    assert "@gernas.trace\ndef handle_message" in text


def test_a_main_block_entry_point_is_proposed_too(tmp_path):
    config = "schema_version: 1\napplication:\n  service_name: svc\nexport:\n  exporter: jsonl\n"
    root = _project(tmp_path, APP, config)
    targets, _ = instrument.find_targets(str(root / "gernas.yaml"), str(root))
    assert [t.name for t in targets] == ["handle_message"]


def test_nothing_to_do_says_so(tmp_path, capsys):
    root = _project(tmp_path, "import gernas\n\n\n@gernas.trace\ndef handle_message(message):\n    return {}\n")
    assert instrument.main([str(root)]) == 0
    assert "nothing to add" in capsys.readouterr().out


def test_a_declared_name_with_no_function_is_reported(tmp_path, capsys):
    config = CONFIG + "agents:\n  ghost_agent:\n    agent_type: worker\n"
    root = _project(tmp_path, "def handle_message(message):\n    return {}\n", config)
    assert instrument.main([str(root), "--yes"]) == 0
    assert "declared in gernas.yaml but not found" in capsys.readouterr().out


def test_no_config_is_reported_plainly(tmp_path, capsys):
    assert instrument.main([str(tmp_path)]) == 2
    assert "no gernas.yaml found" in capsys.readouterr().err
