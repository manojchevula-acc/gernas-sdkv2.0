"""``gernas`` — the guided menu shown when the command runs with no arguments.

The SDK is installed from a package index, so a developer may never see the README.
This menu is the entry point that makes the six things worth doing discoverable: it reads
the project's ``gernas.yaml``, shows its state, and offers the next useful action.

It is a front-end only. Every action calls the same ``main()`` as ``gernas <command>``,
so the menu cannot behave differently from the command line. Nothing is written without
confirmation, nothing starts the SDK, and no failure escapes as a traceback.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable

#: menu choice -> (label, what it does). The order is the order shown to the user.
_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("1", "Set up telemetry for this project", "a few questions, then gernas.yaml"),
    ("2", "Check my setup", "code + gernas.yaml together"),
    ("3", "Add editor autocomplete", "schema + $schema line"),
    ("4", "What am I missing for dashboards?", "gap report, written to coverage-report.md"),
    ("5", "Add @gernas.trace to my code", "shows a diff, asks first"),
    ("6", "Test the connection", "configuration, Collector, test span"),
    ("0", "Quit", ""),
)

_QUIT = {"", "0", "q", "quit", "exit"}


def _ask(prompt: str) -> str:
    """Read one line. EOF returns an empty string (the caller treats it as quit).

    Ctrl-C is deliberately left to the loop, which reports it and exits cleanly.
    """
    try:
        return input(prompt).strip()
    except (EOFError, StopIteration):  # no more input: treat as quit
        print()
        return ""


def _confirm(question: str) -> bool:
    """Yes/no question; anything other than an explicit yes is a no."""
    return _ask(f"  {question} [y/N]: ").lower() in {"y", "yes"}


def _config_path() -> str | None:
    from gernas.settings import find_config_path

    try:
        return find_config_path()
    except Exception:  # noqa: BLE001 - the menu must open even if this fails
        return None


def _status() -> list[str]:
    """Two lines describing the project, read without starting the SDK or writing anything."""
    from gernas._version import __version__
    from gernas.settings import load, validate

    path = _config_path()
    lines = [f"  gernas {__version__} · {os.getcwd()}"]
    if path is None:
        lines.append("  gernas.yaml: not found — choose 1 to create one")
        return lines
    problems = validate(path)
    if problems:
        lines.append(f"  gernas.yaml: found ({path}) · {len(problems)} problem(s) — choose 2 to see them")
        return lines
    try:
        exporter = (load(path).export or {}).get("exporter") or os.environ.get("GERNAS_EXPORTER") or "otlp"
    except Exception:  # noqa: BLE001 - a broken file is reported by validate() above
        exporter = os.environ.get("GERNAS_EXPORTER") or "otlp"
    enabled = os.environ.get("GERNAS_ENABLED", "").strip().lower() != "false"
    state = "ON" if enabled else "OFF"
    lines.append(f"  gernas.yaml: found ({path}) · valid · exporter {exporter} · telemetry {state}")
    return lines


def _print_menu() -> None:
    for line in _status():
        print(line)
    print("\n  What do you want to do?\n")
    for key, label, hint in _ITEMS:
        print(f"   {key}  {label:<38} {hint}")
    print()


def _action_init() -> int:
    from gernas.cli.init import guided
    from gernas.settings import DEFAULT_CONFIG_FILE

    force = False
    if os.path.exists(DEFAULT_CONFIG_FILE):
        if not _confirm(f"{DEFAULT_CONFIG_FILE} already exists — overwrite it?"):
            print("  kept the existing file")
            return 0
        force = True
    return int(guided(".", force=force) or 0)


def _action_check() -> int:
    from gernas.cli.config import main as run

    return int(run(["check", "."]) or 0)


def _action_schema() -> int:
    from gernas.cli.schema import main as run

    return int(run([]) or 0)


def _action_coverage() -> int:
    from gernas.cli.coverage import main as run

    return int(run([]) or 0)


def _action_instrument() -> int:
    from gernas.cli.instrument import main as run

    return int(run(["."]) or 0)


def _action_doctor() -> int:
    from gernas.cli.doctor import main as run

    return int(run([]) or 0)


_ACTIONS: dict[str, Callable[[], int]] = {
    "1": _action_init,
    "2": _action_check,
    "3": _action_schema,
    "4": _action_coverage,
    "5": _action_instrument,
    "6": _action_doctor,
}

#: what to suggest after a successful action (keeps the next step visible)
_NEXT = {
    "1": "next: 2 — check my setup",
    "2": "next: 6 — test the connection",
    "5": "next: 2 — check my setup",
    "6": "next: 0 — quit; traces go to the configured exporter",
}


def main(argv: list[str] | None = None) -> int:
    """Run the menu until the user quits. Always returns 0 — a menu cannot fail a build."""
    print()
    failures = 0
    while True:
        try:
            _print_menu()
            choice = _ask("  Choose [1-6, 0 to quit]: ").lower()
            if choice in _QUIT:
                print("  bye\n")
                return 0
            action = _ACTIONS.get(choice)
            if action is None:
                print(f"  {choice!r} is not an option — pick a number from the list\n")
                continue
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
        hint = _NEXT.get(choice)
        if hint and code == 0:
            print(f"  {hint}")
        print()


if __name__ == "__main__":
    sys.exit(main())
