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


def _compiles(text: str) -> None:
    compile(text, "app.py", "exec", dont_inherit=True)  # stricter than ast.parse: __future__ placement


def test_the_import_goes_below_a_future_import(tmp_path):
    source = '"""Doc."""\nfrom __future__ import annotations\n\nimport os\n\n\n' + APP
    root = _project(tmp_path, source)
    assert instrument.main([str(root), "--yes"]) == 0
    text = (root / "app.py").read_text(encoding="utf-8")
    assert text.index("from __future__") < text.index("import gernas") < text.index("import os")
    _compiles(text)


def test_the_import_goes_below_a_future_import_with_no_docstring(tmp_path):
    root = _project(tmp_path, "from __future__ import annotations\n\n" + APP)
    assert instrument.main([str(root), "--yes"]) == 0
    text = (root / "app.py").read_text(encoding="utf-8")
    assert text.startswith("from __future__ import annotations\n")
    _compiles(text)


def test_a_module_whose_name_starts_with_gernas_is_not_mistaken_for_the_import(tmp_path):
    for line in ("from src.observability import gernas_telemetry", "import gernas_telemetry as _gt"):
        root = _project(tmp_path, f"{line}\n# import gernas — not yet\n\n\n" + APP)
        assert instrument.main([str(root), "--yes"]) == 0
        text = (root / "app.py").read_text(encoding="utf-8")
        assert "\nimport gernas\n" in text or text.startswith("import gernas\n"), line
        assert ast.parse(text).body[0].names[0].name == "gernas"


def test_from_gernas_import_trace_still_gets_the_module_import(tmp_path):
    root = _project(tmp_path, "from gernas import trace\n\n\n" + APP)
    assert instrument.main([str(root), "--yes"]) == 0
    text = (root / "app.py").read_text(encoding="utf-8")
    assert text.startswith("import gernas\n")


def test_a_project_wrapper_decorator_counts_as_traced(tmp_path):
    source = (
        "from src.observability import gernas_telemetry as _gt\n\n\n"
        "@_gt.trace_use_case(channel='api')\ndef handle_message(message):\n    return {}\n"
    )
    root = _project(tmp_path, source)
    targets, _ = instrument.find_targets(str(root / "gernas.yaml"), str(root))
    assert targets == []


NO_USE_CASES = "schema_version: 1\napplication:\n  service_name: svc\nexport:\n  exporter: jsonl\n"

STARLETTE = """\
from starlette.applications import Starlette
from starlette.routing import Route, WebSocketRoute

import uvicorn


async def health(request):
    return None


async def post_query(request):
    return None


async def stream(websocket):
    return None


async def get_logs(request):
    return None


app = Starlette(routes=[
    Route("/health", health, methods=["GET"]),
    Route("/api/query", post_query, methods=["POST"]),
    WebSocketRoute("/ws", endpoint=stream),
])
app.add_route("/api/logs", get_logs, methods=["GET"])


def main():
    uvicorn.run(app, port=8000)


if __name__ == "__main__":
    main()
"""


def _files(tmp_path, files: dict[str, str], config: str = NO_USE_CASES):
    (tmp_path / "gernas.yaml").write_text(config, encoding="utf-8")
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    return tmp_path


def test_starlette_route_tables_are_request_roots_and_probes_are_not(tmp_path):
    from gernas.cli.project import detect

    root = _files(tmp_path, {"api_server.py": STARLETTE})
    roots = {r.name: r.why for r in detect(str(root)).roots}
    assert roots == {"post_query": "POST /api/query", "stream": "WS /ws", "get_logs": "GET /api/logs"}


def test_a_main_that_serves_forever_is_not_a_root(tmp_path):
    from gernas.cli.project import detect

    files = {
        "server.py": "import uvicorn\n\n\ndef main():\n    uvicorn.run('app:app')\n\n\nif __name__ == '__main__':\n    main()\n",
        "node.py": (
            "import asyncio\n\n\ndef serve_node(port):\n    async def _run():\n        while True:\n"
            "            await asyncio.sleep(1)\n    asyncio.run(_run())\n\n\n"
            "def main():\n    serve_node(8016)\n\n\nif __name__ == '__main__':\n    main()\n"
        ),
        "launch.py": "import subprocess\n\n\ndef main():\n    subprocess.Popen(['x'])\n\n\nif __name__ == '__main__':\n    main()\n",
        "repl.py": "def main():\n    while True:\n        input('> ')\n\n\nif __name__ == '__main__':\n    main()\n",
        "job.py": "def run_job():\n    return 1\n\n\nif __name__ == '__main__':\n    run_job()\n",
    }
    root = _files(tmp_path, files)
    assert [r.name for r in detect(str(root)).roots] == ["run_job"]


def test_scripts_in_demo_and_evaluation_folders_are_not_roots_unless_asked(tmp_path):
    from gernas.cli.project import detect

    script = "def main():\n    return 1\n\n\nif __name__ == '__main__':\n    main()\n"
    root = _files(tmp_path, {"demos/approval_demo.py": script, "workflow_evaluations/ci_gate.py": script})
    assert detect(str(root)).roots == []
    assert len(detect(str(root), include_scripts=True).roots) == 2
    targets, _ = instrument.find_targets(str(root / "gernas.yaml"), str(root), include_scripts=True)
    assert sorted(t.label for t in targets) == ["demos.approval_demo.main", "workflow_evaluations.ci_gate.main"]


def test_a_name_defined_in_several_files_gets_one_explicit_name_each(tmp_path):
    script = "def main():\n    return 1\n\n\nif __name__ == '__main__':\n    main()\n"
    root = _files(tmp_path, {"jobs/a.py": script, "jobs/b.py": script})
    assert instrument.main([str(root), "--yes"]) == 0
    assert '@gernas.trace("jobs.a.main")\ndef main' in (root / "jobs" / "a.py").read_text(encoding="utf-8")
    assert '@gernas.trace("jobs.b.main")\ndef main' in (root / "jobs" / "b.py").read_text(encoding="utf-8")
    config = (root / "gernas.yaml").read_text(encoding="utf-8")
    assert "  jobs.a.main:" in config and "  jobs.b.main:" in config  # sync: one entry each


def test_a_unique_name_keeps_the_bare_decorator(tmp_path):
    root = _project(tmp_path)
    targets, _ = instrument.find_targets(str(root / "gernas.yaml"), str(root))
    assert [(t.name, t.label, t.decorator) for t in targets] == [("handle_message", None, "@gernas.trace")]


def test_a_declared_name_defined_in_several_files_is_reported_not_guessed(tmp_path, capsys):
    func = "def handle_message(message):\n    return {}\n"
    root = _files(tmp_path, {"a.py": func, "b.py": func}, CONFIG)
    assert instrument.main([str(root), "--yes", "--no-sync"]) == 0
    out = capsys.readouterr().out
    assert "'handle_message' is declared in gernas.yaml but defined in 2 files — not decorated" in out
    assert "gernas" not in (root / "a.py").read_text(encoding="utf-8")


def test_a_result_that_would_not_import_is_never_written(tmp_path, monkeypatch, capsys):
    root = _project(tmp_path)
    monkeypatch.setattr(instrument, "_with_import", lambda text: text)  # simulate a lost import
    assert instrument.main([str(root), "--yes"]) == 0
    assert "would not import" in capsys.readouterr().out
    assert (root / "app.py").read_text(encoding="utf-8") == APP
