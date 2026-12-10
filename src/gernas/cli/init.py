"""``gernas init`` — write the starter ``gernas-telemetry.yaml``, no questions asked.

The file is the starter shipped inside the package (``gernas-telemetry.starter.yaml``),
written as it is: the identity block (every value overridable by its ``GERNAS_*``
variable), the laptop exporter (``logs/telemetry.jsonl``), and EXAMPLE entries for every
section, each key labelled MANDATORY · YOU DECLARE, MANDATORY · YOU MAP, MANDATORY · SDK
OBSERVES or optional. The ``@gernas.trace`` functions found in the code are listed so the
EXAMPLE entries can be renamed to them.

An existing file is never overwritten without ``force`` (the menu asks first), and the
previous file is kept as a backup. ``gernas.schema.json`` is written next to it so the
editor completes and checks the file as it is typed.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from datetime import UTC, datetime

from gernas.settings import DEFAULT_CONFIG_FILE, validate

#: entries the starter file marks as samples; ``gernas check`` also accepts the older ``# EXAMPLE``
EXAMPLE_MARK = "<-- EXAMPLE"

STARTER_NAME = "gernas" + "-telemetry.starter.yaml"
TEMPLATE_NAME = "gernas" + ".template.yaml"


def _packaged(name: str) -> str:
    from importlib.resources import files

    return files("gernas").joinpath(name).read_text(encoding="utf-8")


def starter_text() -> str:
    """The starter file ``gernas init`` writes."""
    return _packaged(STARTER_NAME)


def template_text() -> str:
    """The reference template shipped inside the package."""
    return _packaged(TEMPLATE_NAME)


def _backup(path: str) -> str | None:
    """Copy an existing file aside before it is overwritten. Returns the backup path."""
    if not os.path.exists(path):
        return None
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup = f"{path}.bak-{stamp}"
    shutil.copy2(path, backup)
    return backup


def run(source: str = ".", *, force: bool = False) -> int:
    """Write ``<source>/gernas-telemetry.yaml`` (and its schema). An existing file is kept unless *force*."""
    from gernas.cli.project import detect
    from gernas.cli.schema import write as write_schema

    output = os.path.join(source, DEFAULT_CONFIG_FILE)
    if os.path.exists(output) and not force:
        print(f"  {output} already exists — nothing written (gernas init --force overwrites it)", file=sys.stderr)
        return 1
    backup = _backup(output) if force else None
    with open(output, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(starter_text())
    schema = write_schema(source)
    if backup:
        print(f"  kept the previous file as {backup}")
    print(f"  created {output} (and {os.path.basename(schema)} for editor completion)")
    for problem in validate(output, environ={}):
        print(f"  TODO {problem}")
    names = list(dict.fromkeys(s.explicit_name or s.function for s in detect(source).traced if s.decorator == "trace"))
    if names:
        print(f"  your @gernas.trace functions: {', '.join(names)}")
        print("        rename the EXAMPLE entries to these names (one entry each) and delete the rest")
    print("  next: fill in application: (ask the platform team for the registered ids) and every TODO,")
    print("        then run Check my setup (gernas check .)")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="gernas init", description=f"write a starter {DEFAULT_CONFIG_FILE}")
    ap.add_argument("source", nargs="?", default=".", help="project directory (default: .)")
    ap.add_argument("--force", action="store_true", help="overwrite an existing file (a backup is kept)")
    args = ap.parse_args(argv)
    return run(args.source, force=args.force)


if __name__ == "__main__":
    sys.exit(main())
