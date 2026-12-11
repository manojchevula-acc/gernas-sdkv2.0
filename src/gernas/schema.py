"""JSON Schema for ``gernas-telemetry.yaml`` — built from :mod:`gernas.keys` and the loader, never by hand.

Editors that speak the YAML language server (VS Code "YAML", IntelliJ, Neovim) read it
through the first line of the file::

    # yaml-language-server: $schema=./gernas.schema.json

and then complete every section and key, offer a dropdown for every closed value, show
the tier and the SDK fallback of each key on hover, and underline a missing REQUIRED key.
The loader and ``gernas check`` stay the authority; the schema is slightly more
permissive (``${VAR:-default}`` is accepted wherever a value is).
"""

from __future__ import annotations

import json
from typing import Any

from gernas import keys, settings

SCHEMA_FILE = "gernas" + ".schema.json"
MODELINE = f"# yaml-language-server: $schema=./{SCHEMA_FILE}"

_IDENTITY_HELP = {
    "service_name": "REQUIRED. Deployable name (OTel service.name), e.g. lc-workability.",
    "service_version": "RECOMMENDED. Version of this build — set it from CI. SDK: 0.0.0.",
    "application_id": "REQUIRED. Registered application id (CMDB). Ask the platform team — never invent it.",
    "use_case_id": "REQUIRED. Registered GERNAS use-case id — the key of every KPI.",
    "business_domain": "REQUIRED. Registered line of business, e.g. trade_finance.",
    "environment": "REQUIRED. local | dev | sit | uat | preprod | prod.",
}
_SCALAR = {"type": ["string", "number", "boolean"]}


def _literal(key: str) -> dict[str, Any]:
    spec = settings.REGISTRY.get(settings._KEY_PREFIX + key)
    if spec is not None and spec.enum:
        return {"anyOf": [{"enum": list(spec.enum)}, {"type": "string", "pattern": r"^\$\{"}]}
    return dict(_SCALAR)


def _value_schema(kind: str, key: str) -> dict[str, Any]:
    tier, example, sdk = keys.KEYS[kind][key]
    label = keys.LABELS[tier]
    description = f"{label}. Span attribute gernas.{key}. When omitted the SDK records: {sdk}."
    literal = _literal(key)
    if key in settings._STATIC_ONLY:
        out = literal
        description += " A fixed value ($args / $result are refused)."
    elif key in settings.CONTEXT_KEYS:
        out = {"anyOf": [literal, {"$ref": "#/definitions/from_arg"}]}
        description += " Request context: known before the call, so only $args."
    else:
        out = {"anyOf": [literal, {"$ref": "#/definitions/dynamic"}]}
    return {**out, "description": description, "examples": [example]}


def _entry_schema(kind: str) -> dict[str, Any]:
    properties = {key: _value_schema(kind, key) for key in keys.KEYS[kind]}
    for key in settings.ATTRIBUTE_CONTEXT_KEYS:  # request context is accepted on every entry
        if key not in properties:
            properties[key] = {
                "anyOf": [_SCALAR, {"$ref": "#/definitions/from_arg"}],
                "description": "Request context, bound for the rest of the request.",
            }
    if kind != "context":
        for key in settings.CONTENT_ENTRY_KEYS:
            properties[key] = {
                "anyOf": [_SCALAR, {"$ref": "#/definitions/dynamic"}],
                "description": f"Only with privacy.capture_content: the {key} to capture instead of the whole call "
                f"(PII-scrubbed, written as gernas.{key}).",
            }
    for key in sorted(settings.legacy_keys(kind)):
        properties[key] = {"deprecated": True, "description": f"Deprecated — {keys.REMOVED[key]}"}
    schema: dict[str, Any] = {"type": ["object", "null"], "additionalProperties": False, "properties": properties}
    if keys.required(kind):
        schema["required"] = list(keys.required(kind))
    return schema


def _privacy() -> dict[str, Any]:
    """``privacy:`` — content capture; ``mask_keys`` is a list of field names."""
    out = _flat(
        settings._SECTION_TO_ENV["privacy"],
        {
            "capture_content": "true: prompts / inputs / outputs on spans, PII-scrubbed first. Off by default.",
            "max_content_chars": "Per attribute, after scrubbing (default 8192).",
        },
    )
    out["properties"]["mask_keys"] = {
        "anyOf": [{"type": "array", "items": {"type": "string"}}, {"type": "string"}],
        "description": "Extra field names whose values are always masked in captured content.",
    }
    return out


def _flat(names: Any, descriptions: dict[str, str] | None = None, required: list[str] | None = None) -> dict:
    props = {
        k: {**_SCALAR, **({"description": descriptions[k]} if descriptions and k in descriptions else {})}
        for k in names
    }
    out: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": props}
    if required:
        out["required"] = required
    return out


def build_schema() -> dict[str, Any]:
    """The JSON Schema (draft-07) of ``gernas-telemetry.yaml`` for this SDK version."""
    from gernas._version import __version__

    identity = settings._SECTION_TO_ENV["application"]
    application = _flat(identity, _IDENTITY_HELP, [k for k in identity if k != "service_version"])
    sections = {
        section: {
            "type": ["object", "null"],
            "description": (
                f"Entries traced as {settings.KIND_OPERATION.get(kind, 'request context (no span)')}. "
                "The key is the decorated function's name or the name passed to @gernas.trace."
            ),
            "additionalProperties": _entry_schema(kind),
        }
        for section, kind in settings.SECTIONS.items()
    }
    auto = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            **{k: {"type": "boolean"} for k in ("init", "flush_on_exit", "threads", "asgi", "servicebus")},
            "llm_clients": {"type": ["array", "string"], "items": {"type": "string"}},
            "http_clients": {
                "anyOf": [
                    {"type": "array", "items": {"enum": list(settings.AUTO_HTTP_CLIENTS)}},
                    {"enum": list(settings.AUTO_HTTP_CLIENTS)},
                ]
            },
        },
    }
    defaults = {
        "type": "object",
        "additionalProperties": False,
        "description": "Values every entry of a kind inherits (the entry wins).",
        "properties": {kind: {**_entry_schema(kind), "required": []} for kind in keys.KEYS if kind != "context"},
    }
    return {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "$id": f"https://gernas.fab/schemas/gernas-yaml/{__version__}",
        "title": settings.DEFAULT_CONFIG_FILE,
        "description": "Gernas SDK configuration. Generated by `gernas schema` from the SDK's own key table.",
        "type": "object",
        "additionalProperties": False,
        "required": ["schema_version", "application"],
        "properties": {
            "schema_version": {"const": settings.SCHEMA_VERSION, "description": "REQUIRED. Always 1."},
            "application": application,
            "infrastructure": _flat(settings._SECTION_TO_ENV["infrastructure"]),
            "export": _flat(settings._SECTION_TO_ENV["export"]),
            "runtime": _flat(settings._SECTION_TO_ENV["runtime"]),
            "privacy": _privacy(),
            "auto": auto,
            "request": _flat(sorted(settings._REQUEST_KEYS)),
            "evaluation": _flat(sorted(settings._EVALUATION_KEYS)),
            "names": {"type": "object", "properties": {"registry": {"type": "string"}}, "additionalProperties": False},
            "use_case": {
                "type": "object",
                "properties": {"entrypoints": {"type": "array", "items": {"type": "string"}}},
                "additionalProperties": False,
            },
            "defaults": defaults,
            **sections,
        },
        "definitions": {
            "from_arg": {
                "anyOf": [
                    {"type": "string", "pattern": r"^\$args\.[A-Za-z_][\w.]*$"},
                    {
                        "type": "object",
                        "properties": {
                            "from": {"type": "string", "pattern": r"^\$args\."},
                            "default": {},
                            "map": {"type": "object"},
                        },
                        "required": ["from"],
                    },
                    {"type": "object", "required": ["from_arg"]},
                    {"type": "array", "minItems": 1, "items": {"$ref": "#/definitions/from_arg"}},
                ],
                "description": "$args.<parameter>.<field> — read from the call's arguments.",
            },
            "dynamic": {
                "anyOf": [
                    {"type": "string", "pattern": r"^\$(args\.[A-Za-z_][\w.]*|result(\.[\w.@]+)?)$"},
                    {
                        "type": "object",
                        "properties": {
                            "from": {"type": "string", "pattern": r"^\$(args|result)"},
                            "default": {"type": ["string", "number", "boolean", "null"]},
                            "map": {"type": "object"},
                        },
                        "required": ["from"],
                        "additionalProperties": False,
                    },
                    {"type": "object", "oneOf": [{"required": ["from_arg"]}, {"required": ["from_result"]}]},
                    {"type": "array", "minItems": 1, "items": {"$ref": "#/definitions/dynamic"}},
                ],
                "description": "$args.<path> reads an argument; $result.<path> the return value; "
                "{from: …, map: {A: b}, default: c} translates it.",
            },
        },
    }


def schema_text() -> str:
    return json.dumps(build_schema(), indent=2, ensure_ascii=False) + "\n"


__all__ = ["MODELINE", "SCHEMA_FILE", "build_schema", "schema_text"]
