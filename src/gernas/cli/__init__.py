"""``gernas`` command-line entry point: the menu, or init | check | docs | schema."""

from __future__ import annotations

import importlib
import os
import sys

#: the commands, each a module of this package with a ``main(argv)``
COMMANDS = ("init", "check", "docs", "schema")

HELP = (
    "usage: gernas [command]\n\n"
    "  gernas                 open the menu\n"
    "  gernas init [dir]      write gernas-telemetry.yaml with defaults (--force overwrites, keeping a backup)\n"
    "  gernas check [dir]     check the code and gernas-telemetry.yaml together; exit 1 on errors (CI gate)\n"
    "  gernas docs [name]     how to instrument one framework:\n"
    "                         langgraph | langchain | agent_framework | fastapi | servicebus | python\n"
    "  gernas schema [dir]    write gernas.schema.json: completion and live checks of gernas-telemetry.yaml in the editor"
)


def _interactive() -> bool:
    """True only when a person is at the terminal — never in CI, a pipe or a test."""
    try:
        return bool(sys.stdin.isatty() and sys.stdout.isatty())
    except Exception:  # noqa: BLE001 - a closed stream must not break the CLI
        return False


def main(argv: list[str] | None = None) -> int:
    """Run the CLI. A closed output (``| head``) ends quietly instead of raising."""
    try:
        return _main(argv)
    except BrokenPipeError:
        try:  # stop Python from complaining again while flushing at exit
            sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115 - lives until exit
        except Exception:  # noqa: BLE001 - best effort only
            pass
        return 0


def _main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:  # Windows consoles (cp1252) cannot print every character in the messages
            stream.reconfigure(errors="replace")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        if _interactive():
            from gernas.cli.menu import main as menu

            return int(menu() or 0)
        print(HELP)
        return 0
    if argv[0] in ("-h", "--help"):
        print(HELP)
        return 0
    command, rest = argv[0], argv[1:]
    if command not in COMMANDS:
        print(f"gernas: unknown command {command!r} (see gernas --help)", file=sys.stderr)
        return 2
    run = importlib.import_module(f".{command}", __name__).main
    return int(run(rest) or 0)


if __name__ == "__main__":
    sys.exit(main())
