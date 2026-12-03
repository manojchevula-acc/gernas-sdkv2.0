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


def env_block(endpoint: str, transport: str = "http") -> list[str]:
    """The ``env:`` entries a deployment sets so the same gernas.yaml exports to *endpoint*.

    This is the recommended way to go live: the file keeps the laptop default, so the
    service and ``gernas doctor`` still work on a laptop, and each environment picks its
    destination through ``${GERNAS_X:-default}``.
    """
    return [
        "env:",
        "  - name: GERNAS_EXPORTER",
        "    value: otlp",
        "  - name: GERNAS_OTLP_ENDPOINT",
        f"    value: {endpoint}",
        "  - name: GERNAS_OTLP_TRANSPORT",
        f"    value: {transport}",
        "  - name: GERNAS_ENVIRONMENT",
        "    value: uat            # dev | uat | prod — one value per deployment",
        "  # only when the process does not start in the folder that holds gernas.yaml:",
        "  # - name: GERNAS_CONFIG_PATH",
        "  #   value: /app/gernas.yaml",
    ]


def print_env(endpoint: str, transport: str = "http") -> int:
    print("  Add this to the deployment (Helm values or the pod spec). gernas.yaml stays as it is,")
    print("  so on this laptop the service keeps writing logs/telemetry.jsonl:\n")
    for line in env_block(endpoint, transport):
        print(f"    {line}")
    print("\n  Then run `gernas doctor` inside a pod: it checks the Collector and sends a test span.")
    return 0


def shown(path: str) -> str:
    """*path* relative to where the command runs, when that is shorter."""
    try:
        rel = os.path.relpath(path)
    except ValueError:  # another drive on Windows
        return path
    return path if rel.startswith("..") else rel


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
    name = shown(config)
    if after == before:
        print(f"  {name} already sends telemetry there — nothing to change")
        return 0
    print("".join(difflib.unified_diff(before.splitlines(True), after.splitlines(True), name, name)))
    if destination == "otlp" and endpoint and ".svc.cluster.local" in endpoint:
        print("  Note: this address only resolves inside AKS. Once it is the file's default, the")
        print("  service and `gernas doctor` fail on this laptop unless GERNAS_EXPORTER=jsonl is set.")
    if not yes and not _confirm(f"write this to {name}?"):
        print("  kept as it is")
        return 0
    with open(config, "w", encoding="utf-8") as stream:
        stream.write(after)
    for problem in validate(config, environ={}):
        print(f"  TODO {problem}")
    print(f"  updated {name}")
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
    ap.add_argument(
        "--print-env",
        action="store_true",
        help="print the deployment env: block instead of editing gernas.yaml (recommended for AKS)",
    )
    args = ap.parse_args(argv)

    if args.print_env:
        if args.to not in ("otlp", "apim"):
            print("gernas config export: --print-env needs --to otlp or --to apim", file=sys.stderr)
            return 2
        if args.to == "apim" and not args.endpoint:
            print("gernas config export: --to apim needs --endpoint https://<apim>/otlp", file=sys.stderr)
            return 2
        endpoint = args.endpoint or COLLECTOR.format(namespace=args.namespace or "gernas-telemetry")
        return print_env(endpoint)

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
