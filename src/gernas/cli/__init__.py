"""``gernas`` command-line entry point: the guided menu, then guide | init | instrument | sync | config | doctor."""

from __future__ import annotations

import os
import sys

HELP = (
    "usage: gernas [command] [options]\n\n"
    "  gernas              open the guided menu (what most people want)\n"
    "  gernas --menu       open the menu even when the output is redirected\n\n"
    "  guide         how to instrument this project, step by step (start here)\n"
    "  init          write gernas.yaml — framework and model SDK detected from the code\n"
    "  instrument    add @gernas.trace / the framework adapter; shows a diff and asks first\n"
    "  sync          add decorated functions that are missing from gernas.yaml\n"
    "  config        validate | show | check (code + file) | explain <name> | schema | coverage\n"
    "                | export --to otlp|apim|jsonl (where telemetry goes)\n"
    "  doctor        preflight: configuration, Collector reachability, test span + context\n"
    "  conformance   check exported spans against the GERNAS semantic conventions\n\n"
    "The steps, in order: init -> instrument -> sync -> config check -> doctor -> config export.\n"
    "Every command also works non-interactively: gernas config check ."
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
    if argv and argv[0] == "--menu":
        from gernas.cli.menu import main as menu

        return int(menu(argv[1:]) or 0)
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
    if command == "doctor":
        from gernas.cli.doctor import main as run
    elif command == "conformance":
        from gernas.cli.conformance import main as run
    elif command == "config":
        from gernas.cli.config import main as run
    elif command == "init":
        from gernas.cli.init import main as run
    elif command == "instrument":
        from gernas.cli.instrument import main as run
    elif command == "sync":
        from gernas.cli.sync import main as run
    elif command == "guide":
        from gernas.cli.guide import main as run
    else:
        print(f"gernas: unknown command {command!r}", file=sys.stderr)
        return 2
    return int(run(rest) or 0)


if __name__ == "__main__":
    sys.exit(main())
