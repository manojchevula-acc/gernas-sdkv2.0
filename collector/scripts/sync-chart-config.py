#!/usr/bin/env python3
"""Keep the Helm chart's copy of the collector config identical to the source.

The chart cannot read files outside its own directory, so
``collector/helm/gernas-otel-gateway/files/collector-config.yaml`` is a copy of
``collector/otel-collector-config.yaml``. This script refreshes the copy; the
test suite fails if the two ever drift.

    python gernas-sdk/collector/scripts/sync-chart-config.py           # write
    python gernas-sdk/collector/scripts/sync-chart-config.py --check   # verify only
"""

from __future__ import annotations

import sys
from pathlib import Path

COLLECTOR = Path(__file__).resolve().parents[1]
SOURCE = COLLECTOR / "otel-collector-config.yaml"
TARGET = COLLECTOR / "helm" / "gernas-otel-gateway" / "files" / "collector-config.yaml"


def main(argv: list[str]) -> int:
    check_only = "--check" in argv
    source_text = SOURCE.read_text(encoding="utf-8")

    if not TARGET.exists():
        if check_only:
            print(f"MISSING: {TARGET}")
            return 1
        TARGET.parent.mkdir(parents=True, exist_ok=True)
        TARGET.write_text(source_text, encoding="utf-8")
        print(f"created {TARGET}")
        return 0

    target_text = TARGET.read_text(encoding="utf-8")
    if source_text == target_text:
        print("in sync")
        return 0

    if check_only:
        print(
            "OUT OF SYNC: "
            f"{SOURCE.relative_to(COLLECTOR)} != {TARGET.relative_to(COLLECTOR)}.\n"
            "Run: python gernas-sdk/collector/scripts/sync-chart-config.py",
            file=sys.stderr,
        )
        return 1

    TARGET.write_text(source_text, encoding="utf-8")
    print(f"updated {TARGET}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
