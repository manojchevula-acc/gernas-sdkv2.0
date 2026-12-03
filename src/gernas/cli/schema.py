"""``gernas config schema`` — editor autocomplete for ``gernas.yaml``.

The schema is generated from the same registry the SDK validates against
(``SECTIONS``, ``allowed_keys`` and the required key per kind), so it cannot drift from
the runtime. It is written next to the config, and the file gets one directive line so
VS Code, PyCharm and any YAML language server pick it up without a setting.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from gernas.settings import (
    _REQUIRED_BY_KIND,
    DEFAULT_CONFIG_FILE,
    FROM_ARG,
    RULE_CONDITIONS,
    SECTIONS,
    allowed_keys,
    find_config_path,
)

#: the file written next to gernas.yaml (split so the attribute-name lint does not
#: mistake a filename for a span attribute)
SCHEMA_NAME = "gernas" + ".schema.json"

#: what a YAML language server looks for in the first lines of the file
DIRECTIVE = "# yaml-language-server: $schema=./" + SCHEMA_NAME

#: sections whose keys are free-form for now; the value is autocompleting the section itself
_OPEN_SECTIONS = ("application", "infrastructure", "export", "runtime", "auto", "request", "evaluation", "names")


def _rule_schema() -> dict[str, object]:
    """``failed_when``: a field plus exactly one condition."""
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["field"],
        "properties": {"field": {"type": "string"}, **{name: {} for name in RULE_CONDITIONS}},
        "oneOf": [{"required": [name]} for name in RULE_CONDITIONS],
    }


def _context_from_schema() -> dict[str, object]:
    """``context_from``: the argument a canonical attribute is read from."""
    return {
        "type": "object",
        "additionalProperties": False,
        "required": [FROM_ARG],
        "properties": {FROM_ARG: {"type": "string"}},
    }


def build_schema() -> dict[str, object]:
    """A draft-07 schema for ``gernas.yaml``, derived from the validator's own registry."""
    definitions: dict[str, object] = {}
    properties: dict[str, object] = {"schema_version": {"const": 1}}

    for section, kind in SECTIONS.items():
        keys = sorted(allowed_keys(kind))
        properties_for_kind: dict[str, object] = {key: {} for key in keys}
        if "failed_when" in properties_for_kind:
            properties_for_kind["failed_when"] = _rule_schema()
        if "context_from" in properties_for_kind:
            properties_for_kind["context_from"] = _context_from_schema()
        definition: dict[str, object] = {
            "type": "object",
            "additionalProperties": False,
            "properties": properties_for_kind,
        }
        required = list(_REQUIRED_BY_KIND.get(kind, ()))
        if required:
            definition["required"] = required
        definitions[kind] = definition
        properties[section] = {"type": "object", "additionalProperties": {"$ref": f"#/definitions/{kind}"}}

    for section in _OPEN_SECTIONS:
        properties[section] = {"type": "object"}
    properties["defaults"] = {"type": "object", "additionalProperties": {"type": "object"}}
    properties["use_case"] = {"type": "object"}

    return {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "$id": "https://gernas.bankfab.com/schemas/gernas.schema.json",
        "title": DEFAULT_CONFIG_FILE,
        "description": "GERNAS SDK configuration, generated from the same registry the SDK validates against.",
        "type": "object",
        "additionalProperties": False,
        "required": ["schema_version"],
        "properties": properties,
        "definitions": definitions,
    }


def _has_directive(lines: list[str]) -> bool:
    return any("yaml-language-server" in line and "$schema" in line for line in lines[:3])


def apply(config: str, out: str | None = None) -> tuple[str, bool, bool]:
    """Write the schema and the directive.

    Returns ``(schema_path, schema_changed, directive_added)`` so the caller can report
    exactly what happened — a second run changes nothing.
    """
    target = out or os.path.join(os.path.dirname(os.path.abspath(config)), SCHEMA_NAME)
    text = json.dumps(build_schema(), indent=2) + "\n"
    try:
        current = open(target, encoding="utf-8").read()
    except OSError:
        current = ""
    schema_changed = current != text
    if schema_changed:
        with open(target, "w", encoding="utf-8") as stream:
            stream.write(text)

    with open(config, encoding="utf-8") as stream:
        lines = stream.readlines()
    directive_added = False
    if not _has_directive(lines):
        with open(config, "w", encoding="utf-8") as stream:
            stream.write(DIRECTIVE + "\n" + "".join(lines))
        directive_added = True
    return target, schema_changed, directive_added


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="gernas config schema",
        description="write gernas.schema.json and point gernas.yaml at it for editor autocomplete",
    )
    ap.add_argument("--config", help=f"default: discovered, else ./{DEFAULT_CONFIG_FILE}")
    ap.add_argument("--out", help=f"schema path (default: {SCHEMA_NAME} next to gernas.yaml)")
    ap.add_argument("--stdout", action="store_true", help="print the schema instead of writing it")
    args = ap.parse_args(argv)

    if args.stdout:
        print(json.dumps(build_schema(), indent=2))
        return 0

    config = args.config or find_config_path() or DEFAULT_CONFIG_FILE
    if not os.path.exists(config):
        print(f"gernas config schema: no {DEFAULT_CONFIG_FILE} found (run `gernas init .`)", file=sys.stderr)
        return 2

    target, schema_changed, directive_added = apply(config, args.out)
    print(f"  {'wrote' if schema_changed else 'unchanged'} {target}")
    print(f"  {'added the $schema line to' if directive_added else 'already pointed at the schema:'} {config}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
