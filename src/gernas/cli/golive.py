"""``gernas config export`` — point telemetry somewhere else, editing only ``export:``.

The laptop set-up writes ``logs/telemetry.jsonl``; going live means the node's Collector
(AKS) or the APIM edge. Only the ``export:`` block is rewritten — identity, entries and
every comment stay — and the diff is shown before anything is written.
"""

from __future__ import annotations

import argparse
import difflib
import os
import re
import sys

from gernas.settings import DEFAULT_CONFIG_FILE, find_config_path, validate

#: destination -> (exporter, transport)
DESTINATIONS = {
    "otlp": ("otlp", "http"),
    "apim": ("otlp", "http"),
    "jsonl": ("jsonl", "grpc"),
    "console": ("console", "grpc"),
}

COLLECTOR = "http://gernas-otel-agent.{namespace}.svc.cluster.local:4318"


def _block(lines: list[str]) -> tuple[int, int] | None:
    """``(start, end)`` of the ``export:`` block: its key line through its last indented line."""
    for start, line in enumerate(lines):
        if re.match(r"^export:\s*(#.*)?$", line):
            end = start + 1
            while end < len(lines) and (lines[end].startswith(" ") or not lines[end].strip()):
                end += 1
            while end > start + 1 and not lines[end - 1].strip():
                end -= 1
            return start, end
    return None


def switch(text: str, destination: str, endpoint: str | None) -> str:
    """*text* with its ``export:`` block rewritten for *destination*."""
    from gernas.cli.init import _export_block, template_sections

    exporter, transport = DESTINATIONS[destination]
    template = template_sections()["export"][1]
    body: list[str] = []
    for line in template:
        if body and not (line.startswith(" ") or not line.strip()):
            break
        body.append(line)
    while body and not body[-1].strip():
        body.pop()
    new = _export_block(body, exporter, transport, endpoint)

    lines = text.splitlines()
    span = _block(lines)
    if span is None:
        lines += ["", *new]
    else:
        start, end = span
        lines[start:end] = new
    return "\n".join(lines) + "\n"


def _confirm(question: str) -> bool:
    try:
        return input(f"  {question} [y/N]: ").strip().lower() in {"y", "yes"}
    except EOFError:
        print()
        return False


def apply(config: str, destination: str, endpoint: str | None, *, yes: bool = False) -> int:
    with open(config, encoding="utf-8") as stream:
        before = stream.read()
    after = switch(before, destination, endpoint)
    if after == before:
        print(f"  {config} already sends telemetry there — nothing to change")
        return 0
    print("".join(difflib.unified_diff(before.splitlines(True), after.splitlines(True), config, config)))
    if not yes and not _confirm(f"write this to {config}?"):
        print("  kept as it is")
        return 0
    with open(config, "w", encoding="utf-8") as stream:
        stream.write(after)
    for problem in validate(config, environ={}):
        print(f"  TODO {problem}")
    print(f"  updated {config}")
    if destination in ("otlp", "apim"):
        print("  The value in the file is the default; a deployment can still override it with")
        print("  GERNAS_EXPORTER / GERNAS_OTLP_ENDPOINT. Run `gernas doctor` where the Collector is")
        print("  reachable (inside the cluster) to see a test span accepted.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="gernas config export", description="change where telemetry goes; only export: is edited"
    )
    ap.add_argument("--to", required=True, choices=sorted(DESTINATIONS), help="otlp (AKS Collector) | apim | jsonl")
    ap.add_argument("--namespace", help="with --to otlp: the Kubernetes namespace of the Collector")
    ap.add_argument("--endpoint", help="with --to apim (or otlp): the OTLP endpoint")
    ap.add_argument("--config", help=f"default: discovered, else ./{DEFAULT_CONFIG_FILE}")
    ap.add_argument("--yes", action="store_true", help="write without asking (CI)")
    args = ap.parse_args(argv)

    config = args.config or find_config_path() or DEFAULT_CONFIG_FILE
    if not os.path.exists(config):
        print(f"gernas config export: no {DEFAULT_CONFIG_FILE} found (run `gernas init .`)", file=sys.stderr)
        return 2
    endpoint = args.endpoint
    if args.to == "otlp" and not endpoint:
        endpoint = COLLECTOR.format(namespace=args.namespace or "gernas-telemetry")
    if args.to == "apim" and not endpoint:
        print("gernas config export: --to apim needs --endpoint https://<apim>/otlp", file=sys.stderr)
        return 2
    return apply(config, args.to, endpoint, yes=args.yes)


if __name__ == "__main__":
    sys.exit(main())
