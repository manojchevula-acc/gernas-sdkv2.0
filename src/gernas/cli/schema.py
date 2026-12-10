"""``gernas schema`` — write ``gernas.schema.json`` so the editor checks ``gernas-telemetry.yaml`` as you type."""

from __future__ import annotations

import argparse
import os
import sys

from gernas.schema import MODELINE, SCHEMA_FILE, schema_text


def write(directory: str = ".") -> str:
    path = os.path.join(directory, SCHEMA_FILE)
    with open(path, "w", encoding="utf-8") as stream:
        stream.write(schema_text())
    return path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="gernas schema", description="write the JSON Schema of gernas-telemetry.yaml")
    ap.add_argument("directory", nargs="?", default=".", help="where to write gernas.schema.json (default: .)")
    ap.add_argument("--stdout", action="store_true", help="print the schema instead of writing the file")
    args = ap.parse_args(argv)
    if args.stdout:
        sys.stdout.write(schema_text())
        return 0
    path = write(args.directory)
    print(f"  wrote {path}")
    print(f"  first line of gernas-telemetry.yaml: {MODELINE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
