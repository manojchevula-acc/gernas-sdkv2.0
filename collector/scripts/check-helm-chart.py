#!/usr/bin/env python3
"""Static checks for the gernas-otel-gateway Helm chart.

`helm lint` is the real gate and runs in CI (image nexus.bankfab.com:5000/helm-kubectl-docker).
This script catches the mistakes that survive a YAML parser: unbalanced Go template
actions, a `.Values.x.y` that does not exist in values.yaml, an `include` of a helper
that is not defined, and a `.Files.Get` of a file that is not in the chart.

    python gernas-sdk/collector/scripts/check-helm-chart.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

CHARTS = sorted((Path(__file__).resolve().parents[1] / "helm").glob("*/Chart.yaml"))

VALUES_REF = re.compile(r"\.Values\.([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*)")
INCLUDE_REF = re.compile(r'(?:include|template)\s+"([A-Za-z0-9_.-]+)"')
FILES_GET = re.compile(r'\.Files\.Get\s+"([^"]+)"')
DEFINE = re.compile(r'define\s+"([A-Za-z0-9_.-]+)"')


def flatten(node: dict, prefix: str = "") -> set[str]:
    out: set[str] = set()
    for key, value in node.items():
        path = f"{prefix}.{key}" if prefix else key
        out.add(path)
        if isinstance(value, dict):
            out |= flatten(value, path)
    return out


def check_chart(chart: Path) -> list[str]:
    """Static checks for one chart directory."""
    errors: list[str] = []
    templates = chart / "templates"

    values = yaml.safe_load((chart / "values.yaml").read_text(encoding="utf-8"))
    known = flatten(values)

    helpers = (templates / "_helpers.tpl").read_text(encoding="utf-8")
    defined = set(DEFINE.findall(helpers))

    for path in sorted(templates.glob("*")):
        if path.name == "_helpers.tpl":
            continue
        text = path.read_text(encoding="utf-8")

        if text.count("{{") != text.count("}}"):
            errors.append(f"{path.name}: unbalanced template actions")

        for ref in VALUES_REF.findall(text):
            # .Values.serviceAccount.name -> serviceAccount.name
            if ref not in known and not any(k.startswith(ref + ".") for k in known):
                errors.append(f"{path.name}: unknown value .Values.{ref}")

        for name in INCLUDE_REF.findall(text):
            if name not in defined:
                errors.append(f"{path.name}: include of undefined helper {name!r}")

        for rel in FILES_GET.findall(text):
            if not (chart / rel).is_file():
                errors.append(f"{path.name}: .Files.Get {rel!r} missing from the chart")

    for extra in sorted(p.name for p in chart.glob("values-*.yaml")):
        try:
            yaml.safe_load((chart / extra).read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:  # pragma: no cover - defensive
            errors.append(f"{extra}: {exc}")

    if errors:
        print(f"FAIL  chart={chart.name}")
        for err in errors:
            print(f"  - {err}")
    else:
        print(f"OK  chart={chart.name} templates={len(list(templates.glob('*'))) - 1} helpers={len(defined)}")
    return errors


def main() -> int:
    """Check every chart under collector/helm - the gateway and the node agent."""
    failed = 0
    for chart_yaml in CHARTS:
        if check_chart(chart_yaml.parent):
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
