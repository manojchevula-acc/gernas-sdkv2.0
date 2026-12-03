"""``gernas`` — the guided menu shown when the command runs with no arguments.

The SDK is installed from a package index, so a developer may never see the README.
This menu is the README: a checklist of the seven onboarding steps, each marked done or
not from the project's real state (the code and ``gernas.yaml``), with the next step
pre-selected — pressing Enter always does the next useful thing. ``g`` prints the
instrumentation guide for the framework found in the code.

It is a front-end only. Every action calls the same ``main()`` as ``gernas <command>``,
so the menu cannot behave differently from the command line. Nothing is written without
confirmation, nothing starts the SDK, and no failure escapes as a traceback.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from typing import Any

_QUIT = {"0", "q", "quit", "exit"}

#: steps the owner has completed in this session (the ones a file cannot show)
_session: set[str] = set()


def _ask(prompt: str) -> str | None:
    """Read one line. EOF returns ``None`` (the caller treats it as quit).

    Ctrl-C is deliberately left to the loop, which reports it and exits cleanly.
    """
    try:
        return input(prompt).strip()
    except (EOFError, StopIteration):  # no more input: treat as quit
        print()
        return None


def _confirm(question: str) -> bool:
    """Yes/no question; anything other than an explicit yes is a no."""
    return (_ask(f"  {question} [y/N]: ") or "").lower() in {"y", "yes"}


def _config_path() -> str | None:
    from gernas.settings import find_config_path

    try:
        return find_config_path()
    except Exception:  # noqa: BLE001 - the menu must open even if this fails
        return None


def _state() -> dict[str, Any]:
    """Everything the checklist shows, read without starting the SDK or writing anything."""
    from gernas.settings import load, validate

    state: dict[str, Any] = {
        "path": _config_path(),
        "problems": [],
        "project": None,
        "exporter": None,
        "missing": [],
        "errors": None,
        "todo": [],
    }
    try:
        from gernas.cli.guide import plan
        from gernas.cli.project import detect

        state["project"] = detect(".")
        state["todo"] = plan(state["project"])
    except Exception:  # noqa: BLE001 - a project the scanner cannot read still gets a menu
        pass
    path = state["path"]
    if path is None:
        return state
    try:
        state["problems"] = validate(path)
    except Exception as exc:  # noqa: BLE001
        state["problems"] = [str(exc)]
    if state["problems"]:
        return state
    try:
        from gernas.settings import environment

        effective = environment(load(path))
        exporter = effective.get("GERNAS_EXPORTER")
        state["endpoint"] = effective.get("GERNAS_OTLP_ENDPOINT") or ""
    except Exception:  # noqa: BLE001 - a broken file is reported by validate() above
        exporter = None
    state["exporter"] = str(os.environ.get("GERNAS_EXPORTER") or exporter or "otlp").lower()
    try:
        from gernas.cli.config import check
        from gernas.cli.sync import missing

        state["missing"] = missing(path, ".")
        state["errors"] = check(".", path)["errors"]
    except Exception:  # noqa: BLE001
        pass
    return state


def _steps(state: dict[str, Any]) -> list[tuple[str, str, bool, str]]:
    """``(key, label, done, detail)`` for the seven steps, in order."""
    path, problems, exporter = state["path"], state["problems"], state["exporter"]
    has_file = path is not None and not problems
    if path is None:
        first = (False, "a few questions — framework and model SDK are read from your code")
    elif problems:
        first = (False, f"{len(problems)} problem(s) in gernas.yaml — choose 4 to see them")
    else:
        first = (True, f"{os.path.basename(path)} · exporter {exporter}")

    todo = state["todo"]
    second = (not todo and has_file, "; ".join(todo[:2]) if todo else "adapter and request roots in place")

    gap = state["missing"]
    if not has_file:
        third = (False, "after step 2: list the decorated functions in gernas.yaml")
    elif gap:
        third = (False, f"{len(gap)} decorated function(s) not in gernas.yaml: " + ", ".join(g[0] for g in gap[:3]))
    else:
        third = (not todo, "every decorated function is listed")

    errors = state["errors"]
    if errors is None:
        fourth = (False, "code + gernas.yaml together")
    elif errors:
        fourth = (False, f"{len(errors)} error(s) — choose 4 to see them")
    else:
        fourth = (True, "passes")

    live = exporter == "otlp"
    if live:
        seventh = (True, "exporter otlp — telemetry goes to the Collector")
    elif "7" in _session:
        seventh = (True, "deployment env: printed — this laptop keeps the file exporter")
    else:
        seventh = (False, "the env: block your AKS deployment needs (this laptop keeps working)")
    return [
        ("1", "Create gernas.yaml", *first),
        ("2", "Instrument your code", *second),
        ("3", "Sync gernas.yaml with your code", *third),
        ("4", "Check my setup", *fourth),
        ("5", "Run a test and see the spans", "5" in _session, "one test span, and where it landed"),
        ("6", "What is missing for dashboards?", "6" in _session, "gap report, written to coverage-report.md"),
        ("7", "Go live: send telemetry to AKS", *seventh),
    ]


_EXTRAS: tuple[tuple[str, str, str], ...] = (
    ("g", "How does instrumentation work?", "the guide for your framework — read this first"),
    ("e", "Explain what one function records", "span, values and where each comes from"),
    ("a", "Editor autocomplete for gernas.yaml", "schema + $schema line"),
    ("0", "Quit", ""),
)


#: every choice, in the order shown, with what it does when nothing is known about the
#: project yet — the frozen contract (tests/contract) records this table
_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("1", "Create gernas.yaml", "a few questions — framework and model SDK are read from your code"),
    ("2", "Instrument your code", "adapter + @gernas.trace on the request roots; diff first"),
    ("3", "Sync gernas.yaml with your code", "add decorated functions that are not listed yet"),
    ("4", "Check my setup", "code + gernas.yaml together"),
    ("5", "Run a test and see the spans", "one test span, and where it landed"),
    ("6", "What is missing for dashboards?", "gap report, written to coverage-report.md"),
    ("7", "Go live: send telemetry to AKS", "switch the exporter to the Collector or APIM"),
    *_EXTRAS,
)


def _next(steps: list[tuple[str, str, bool, str]]) -> str:
    for key, _label, done, _detail in steps:
        if not done:
            return key
    return "0"


def _header(state: dict[str, Any]) -> list[str]:
    from gernas._version import __version__

    project = state["project"]
    seen = ", ".join(project.labels) if project is not None and project.labels else "plain Python"
    models = ", ".join(project.llm_clients) if project is not None and project.llm_clients else "none found"
    lines = [f"  gernas {__version__} · {os.path.basename(os.getcwd()) or os.getcwd()} · {seen} · model SDK {models}"]
    path = state["path"]
    if path is None:
        lines.append("  gernas.yaml: not found — step 1 creates it")
    elif state["problems"]:
        lines.append(f"  gernas.yaml: {len(state['problems'])} problem(s) — choose 4 to see them")
    else:
        enabled = os.environ.get("GERNAS_ENABLED", "").strip().lower() != "false"
        where = os.path.relpath(path) if not os.path.relpath(path).startswith("..") else path
        lines.append(
            f"  {where}: valid · exporter {state['exporter']} · telemetry {'ON' if enabled else 'OFF (GERNAS_ENABLED=false)'}"
        )
        endpoint = str(state.get("endpoint") or "")
        in_cluster = bool(os.environ.get("KUBERNETES_SERVICE_HOST"))
        if state["exporter"] == "otlp" and ".svc.cluster.local" in endpoint and not in_cluster:
            lines.append("  note: the Collector address only resolves inside AKS — on this laptop, step 5 and")
            lines.append("  the service fail here until GERNAS_EXPORTER is jsonl (7 -> 4 restores that default)")
    return lines


def _print_menu(state: dict[str, Any] | None = None) -> str:
    """Print the checklist; return the recommended choice."""
    state = state if state is not None else _state()
    steps = _steps(state)
    recommended = _next(steps)
    for line in _header(state):
        print(line)
    if state["path"] is None:
        print("\n  New here? Choose g to read how GERNAS works, or press Enter to start with step 1.")
    print("\n  Your steps — what do you want to do?\n")
    for key, label, done, detail in steps:
        arrow = "->" if key == recommended else "  "
        mark = "[x]" if done else "[ ]"
        print(f" {arrow} {key}  {mark} {label:<34} {detail}")
    print()
    for key, label, hint in _EXTRAS:
        print(f"    {key}      {label:<34} {hint}")
    print()
    return recommended


def _need_file() -> str | None:
    path = _config_path()
    if path is None:
        print("  create gernas.yaml first — choose 1")
    return path


def _action_init() -> int:
    from gernas.cli.init import guided
    from gernas.settings import DEFAULT_CONFIG_FILE

    force = False
    if os.path.exists(DEFAULT_CONFIG_FILE):
        if not _confirm(f"{DEFAULT_CONFIG_FILE} already exists — overwrite it? (a backup is kept)"):
            print("  kept the existing file — step 3 adds new functions to it without overwriting")
            return 0
        force = True
    return int(guided(".", force=force) or 0)


def _action_instrument() -> int:
    from gernas.cli.instrument import main as run

    if _need_file() is None:
        return 1
    return int(run(["."]) or 0)


def _action_sync() -> int:
    from gernas.cli.sync import main as run

    if _need_file() is None:
        return 1
    return int(run(["."]) or 0)


def _action_check() -> int:
    from gernas.cli.config import main as run

    return int(run(["check", "."]) or 0)


def _action_doctor() -> int:
    from gernas.cli.doctor import main as run

    return int(run([]) or 0)


def _action_coverage() -> int:
    from gernas.cli.coverage import main as run

    return int(run([]) or 0)


def _action_golive() -> int:
    from gernas.cli.golive import COLLECTOR, apply, print_env

    path = _need_file()
    if path is None:
        return 1
    print("\n  Where should telemetry go once the service is deployed?\n")
    print("   1  AKS Collector — print the deployment's env: block (recommended;")
    print("      gernas.yaml keeps the laptop default, so this laptop keeps working)")
    print("   2  AKS Collector — make it the default inside gernas.yaml")
    print("   3  APIM edge (outside the cluster) — print the env: block")
    print("   4  Back to this laptop — logs/telemetry.jsonl as the default")
    choice = _ask("  Choose [1]: ")
    if choice is None:
        return 0
    choice = choice or "1"
    if choice in ("1", "2"):
        answer = _ask("  Kubernetes namespace of the Collector [gernas-telemetry]: ")
        endpoint = COLLECTOR.format(namespace=answer or "gernas-telemetry")
        return print_env(endpoint) if choice == "1" else apply(path, "otlp", endpoint)
    if choice == "3":
        endpoint = _ask("  APIM OTLP endpoint (https://<apim>/otlp): ") or ""
        if not endpoint:
            print("  no endpoint given — nothing changed")
            return 1
        return print_env(endpoint)
    if choice == "4":
        return apply(path, "jsonl", None)
    print(f"  {choice!r} is not an option — nothing changed")
    return 1


def _action_guide() -> int:
    from gernas.cli.guide import main as run

    return int(run([]) or 0)


def _action_explain() -> int:
    from gernas.cli.config import main as run
    from gernas.settings import load

    path = _need_file()
    if path is None:
        return 1
    names = list(load(path).names())
    if not names:
        print("  gernas.yaml has no entries yet — steps 2 and 3 add them")
        return 0
    print(f"  entries: {', '.join(names[:12])}" + (" …" if len(names) > 12 else ""))
    name = _ask(f"  Which one? [{names[0]}]: ")
    if name is None:
        return 0
    return int(run(["explain", name or names[0], "--config", path]) or 0)


def _action_schema() -> int:
    from gernas.cli.schema import main as run

    return int(run([]) or 0)


_ACTIONS: dict[str, Callable[[], int]] = {
    "1": _action_init,
    "2": _action_instrument,
    "3": _action_sync,
    "4": _action_check,
    "5": _action_doctor,
    "6": _action_coverage,
    "7": _action_golive,
    "g": _action_guide,
    "e": _action_explain,
    "a": _action_schema,
}

_LABELS = {key: label for key, label, _hint in _ITEMS}


def main(argv: list[str] | None = None) -> int:
    """Run the menu until the user quits. Always returns 0 — a menu cannot fail a build."""
    print()
    failures = 0
    _session.clear()
    while True:
        try:
            recommended = _print_menu()
            default = f"Enter = {recommended}, " if recommended != "0" else ""
            answer = _ask(f"  Choose [{default}0 to quit]: ")
            if answer is None:
                print("  bye\n")
                return 0
            choice = (answer or recommended).lower()
            if choice in _QUIT:
                print("  bye\n")
                return 0
            action = _ACTIONS.get(choice)
            if action is None:
                print(f"  {choice!r} is not an option — pick a number or letter from the list\n")
                continue
            print(f"\n  == {choice}  {_LABELS.get(choice, '')} ==\n")
            code = action()
            failures = 0
        except BrokenPipeError:  # the reader went away (| head, a closed terminal)
            return 0
        except KeyboardInterrupt:  # Ctrl-C anywhere in the loop is a clean exit
            print("\n  stopped\n")
            return 0
        except Exception as exc:  # noqa: BLE001 - the menu must never close with a traceback
            failures += 1
            print(f"  gernas: {exc}\n")
            if failures >= 3:  # never spin forever on a broken terminal or a bad stream
                print("  stopping after repeated errors\n")
                return 0
            continue
        if code == 0 and choice in ("5", "6", "7"):
            _session.add(choice)
        try:
            after = _next(_steps(_state()))
            if after != "0":
                print(f"\n  next: {after} — {_LABELS[after]}   (press Enter on the menu)")
            else:
                print("\n  every step is done — your service is instrumented and exporting")
        except Exception:  # noqa: BLE001 - the hint is a convenience
            pass
        print()


if __name__ == "__main__":
    sys.exit(main())
