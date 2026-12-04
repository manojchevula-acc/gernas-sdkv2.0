"""``gernas`` — the menu shown when the command runs with no arguments.

A front-end only: each choice calls the same function as ``gernas init`` / ``check`` /
``docs``. Nothing is overwritten without confirmation, nothing starts the SDK, and no
failure escapes as a traceback.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable

from gernas.settings import DEFAULT_CONFIG_FILE

#: (key, label) in the order shown — the frozen contract (tests/contract) records this table
_ITEMS: tuple[tuple[str, str], ...] = (
    ("1", "Initialise"),
    ("2", "Check my setup"),
    ("3", "Documentation"),
    ("0", "Quit"),
)

_QUIT = {"0", "q", "quit", "exit"}

#: choices completed in this session ("2" only while the last check passed)
_done: set[str] = set()


def _ask(prompt: str) -> str | None:
    """Read one line; EOF returns ``None`` (treated as quit)."""
    try:
        return input(prompt).strip()
    except EOFError:
        print()
        return None


def _initialise() -> int:
    from gernas.cli.init import run

    force = False
    if os.path.exists(DEFAULT_CONFIG_FILE):
        answer = _ask(f"  {DEFAULT_CONFIG_FILE} already exists — overwrite it? (a backup is kept) [y/N]: ")
        if (answer or "").lower() not in {"y", "yes"}:
            print("  kept the existing file")
            return 0
        force = True
    return run(".", force=force)


def _check() -> int:
    from gernas.cli.check import run

    code = run(".")
    if code != 0:
        _done.discard("2")
    return code


def _documentation() -> int:
    from gernas.cli.docs import choose, detected, render

    key = choose(detected())
    if key is None:
        return 1
    print()
    print(render(key))
    return 0


_ACTIONS: dict[str, Callable[[], int]] = {"1": _initialise, "2": _check, "3": _documentation}


def _print_menu() -> None:
    done = set(_done)
    if os.path.exists(DEFAULT_CONFIG_FILE):
        done.add("1")
    print("========== GERNAS CLI ==========\n")
    for key, label in _ITEMS:
        mark = "    " if key == "0" else ("[x] " if key in done else "[ ] ")
        print(f"{key}. {mark}{label}")
    print()


def main(argv: list[str] | None = None) -> int:
    """Run the menu until the user quits. Always returns 0 — a menu cannot fail a build."""
    _done.clear()
    failures = 0
    while True:
        try:
            _print_menu()
            answer = _ask("Select an option: ")
            if answer is None or answer.lower() in _QUIT:
                print("bye")
                return 0
            action = _ACTIONS.get(answer)
            if action is None:
                print(f"  {answer!r} is not an option — choose 1, 2, 3 or 0\n")
                continue
            print()
            if action() == 0:
                _done.add(answer)
            failures = 0
            print()
        except BrokenPipeError:  # the reader went away (| head, a closed terminal)
            return 0
        except KeyboardInterrupt:  # Ctrl-C anywhere in the loop is a clean exit
            print("\nstopped")
            return 0
        except Exception as exc:  # noqa: BLE001 - the menu must never close with a traceback
            failures += 1
            print(f"  gernas: {exc}\n")
            if failures >= 3:  # never spin forever on a broken terminal or a bad stream
                print("  stopping after repeated errors")
                return 0


if __name__ == "__main__":
    sys.exit(main())
