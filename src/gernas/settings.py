"""``gernas.settings`` — the component catalogue loaded from ``gernas-telemetry.yaml``.

Fixed facts about a component (``agent_type``, ``tool_type``, ``model_id``,
``policy_id``, …) belong in a config file; secrets and per-environment values stay
in environment variables; facts about one request are worked out by the SDK or set
in code. :func:`configure` loads the file, builds an immutable :class:`Catalogue`
and starts the SDK through the existing :func:`gernas.init_gernas`.

Precedence, highest first:

1. an explicit value in code;
2. the component's entry in the file;
3. ``defaults.<kind>`` in the file;
4. ``GERNAS_*`` environment variables (for the application / infrastructure /
   export / runtime sections only);
5. the file's value for those sections;
6. the SDK's built-in fallback.

Nothing in this module runs code from the file. Every key of a component entry is a
span attribute of its kind (the vocabulary and its tiers live in :mod:`gernas.keys`);
a value is fixed, ``${ENV:-default}``, ``$args.<path>`` (an argument), ``$result.<path>``
(the return value) or ``{from: $result.<path>, map: {...}, default: ...}``. The long
forms ``{from_arg: path}`` / ``{from_result: path}`` are accepted too.

Keys that are not span attributes (the old rule language ``failed_when`` & co,
``transaction_id``, ``context_from``, the retrieval ``*_field`` keys, …) are still
accepted and honoured for one release with a deprecation warning — an error under
``GERNAS_STRICT=true`` — see :data:`gernas.keys.REMOVED`.

At runtime the file is loaded leniently: an invalid entry (a missing REQUIRED key) is
dropped on its own and that one function runs untraced; ``gernas check`` and
``GERNAS_STRICT=true`` stay all-or-nothing.
"""

from __future__ import annotations

import copy
import difflib
import os
import re
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from gernas import keys as vocabulary
from gernas.attributes import OPTIONAL_ATTRIBUTES, REGISTRY, REQUIRED_ATTRIBUTES, Ctx, SpanName
from gernas.config import GernasConfig, GernasConfigError
from gernas.declarative import (
    DYNAMIC_KEYS,
    DYNAMIC_OPTIONS,
    FROM_ARG,
    FROM_RESULT,
    RULE_CONDITIONS,
    RULE_OPTIONS,
    dynamic_source,
    is_dynamic,
)

#: Environment variable holding the path to the config file.
CONFIG_PATH_ENV = "GERNAS_CONFIG_PATH"
#: File looked up in the working directory / next to the entry script (built so the
#: attribute-name lint does not read it as a ``gernas.*`` attribute).
DEFAULT_CONFIG_FILE = "gernas" + "-telemetry.yaml"

SCHEMA_VERSION = 1

#: section name -> kind. The section a name appears in decides what it is.
SECTIONS: dict[str, str] = {
    "agents": "agent",
    "llms": "llm",
    "embeddings": "embedding",
    "tools": "tool",
    "retrievers": "retrieval",
    "memory": "memory",
    "steps": "step",
    "planning": "planning",
    "delegations": "delegation",
    "guardrails": "guardrail",
    "content_safety": "content_safety",
    "documents": "document",
    "hitl": "hitl",
    "use_cases": "use_case",
    "context": "context",
}

_TOP_LEVEL = {
    "schema_version",
    "application",
    "infrastructure",
    "export",
    "runtime",
    "privacy",
    "names",
    "auto",
    "request",
    "evaluation",
    "defaults",
    "use_case",
    *SECTIONS,
}

#: deprecated keys (not span attributes) still accepted per kind — see gernas.keys.REMOVED
_BEHAVIOUR_BY_KIND: dict[str, set[str]] = {
    "agent": {"llm"},
    "guardrail": {"blocks_run"},
    "hitl": {"timeout_s"},
    "retrieval": {"result_list", "score_field", "id_field", "version_field"},
    "use_case": {"sticky_context"},
}

#: request-context keys any entry may set (bound as baggage, user_id is tokenized).
CONTEXT_KEYS = (
    "session_id",
    "task_id",
    "transaction_id",
    "channel",
    "user_id",
    "principal_type",
    "tenant",
    "department",
)

#: request-context keys that are span attributes (``transaction_id`` is a deprecated alias)
ATTRIBUTE_CONTEXT_KEYS = tuple(k for k in CONTEXT_KEYS if k != "transaction_id")

#: deprecated rule keys: the field plus exactly one condition. ``failed_when`` applied to every kind.
_RULE_KEYS = {"failed_when", "outcome", "deny_when", "blocked_when", "stale_when"}
_RULES_BY_KIND: dict[str, set[str]] = {
    "use_case": {"outcome"},
    "document": {"outcome"},
    "guardrail": {"deny_when"},
    "content_safety": {"blocked_when"},
    "memory": {"stale_when"},
}
_RULE_CONDITIONS = RULE_CONDITIONS

#: kind -> span operation (the registry's per-operation attribute lists apply)
KIND_OPERATION: dict[str, str] = {
    "agent": SpanName.AGENT,
    "llm": SpanName.LLM,
    "embedding": SpanName.EMBEDDING,
    "tool": SpanName.TOOL,
    "retrieval": SpanName.RETRIEVAL,
    "memory": SpanName.MEMORY,
    "step": SpanName.STEP,
    "planning": SpanName.PLANNING,
    "delegation": SpanName.DELEGATION,
    "guardrail": SpanName.GUARDRAIL,
    "content_safety": SpanName.CONTENT_SAFETY,
    "document": SpanName.DOCUMENT,
    "hitl": SpanName.HITL,
    "use_case": SpanName.USE_CASE,
}

#: attributes the SDK always works out itself; a config file must not set them.
_SDK_OWNED = frozenset(
    {
        Ctx.AGENT_RUN_ID,
        Ctx.TERMINATION_REASON,
        Ctx.STEP_COUNT,
        Ctx.RETRY_COUNT,
        Ctx.LOOP_DETECTED,
        Ctx.LOOP_REPEAT_COUNT,
        Ctx.MAX_STEP_VIOLATION,
        Ctx.PARENT_RUN_ID,
        Ctx.DELEGATION_PATH,
        Ctx.PARENT_AGENT_ID,
        Ctx.TOKEN_INPUT,
        Ctx.TOKEN_OUTPUT,
        Ctx.TOKEN_CACHED,
        Ctx.ESTIMATED_COST,
        Ctx.TTFT_MS,
        Ctx.TOKENS_PER_SECOND,
        Ctx.RESULT_COUNT,
        Ctx.EMPTY_RESULT,
        Ctx.REQUEST_SIZE_BYTES,
        Ctx.RESPONSE_SIZE_BYTES,
        Ctx.MEMORY_SIZE_BYTES,
        Ctx.BATCH_SIZE,
        Ctx.APPLICATION_ID,
        Ctx.BUSINESS_DOMAIN,
    }
)

#: attributes a decorator writes although the registry lists them under another operation.
_EXTRA_BY_KIND: dict[str, tuple[str, ...]] = {
    "content_safety": (Ctx.POLICY_TRIGGERED,),
    "agent": (Ctx.AGENT_NAME,),
}

#: ``auto:`` keys and the type each one takes
_AUTO_KEYS: dict[str, tuple[type, ...]] = {
    "llm_clients": (list, str),
    "http_clients": (list, str),
    "threads": (bool,),
    "init": (bool,),
    "flush_on_exit": (bool,),
    "asgi": (bool,),
    "servicebus": (bool,),
}
AUTO_HTTP_CLIENTS = ("httpx", "requests")

_REQUEST_KEYS = {*CONTEXT_KEYS, "request_type"}
_EVALUATION_KEYS = {"evaluator"}

#: attributes a component must carry for its kind — the REQUIRED tier of gernas.keys.
_REQUIRED_BY_KIND: dict[str, tuple[str, ...]] = {
    kind: vocabulary.required(kind) for kind in vocabulary.KEYS if vocabulary.required(kind)
}

_SECRET_KEYS = ("api_key", "secret", "password", "token", "connection_string", "private_key")

_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")

# Registry keys are "gernas.<attribute>"; the prefix lives here so no attribute name is
# ever hand-typed in this module (tests/packaging/test_no_handtyped_attrs.py).
_KEY_PREFIX = "gernas."


class SettingsError(GernasConfigError):
    """The config file is invalid. Every problem is reported together."""

    def __init__(self, errors: list[str], source: str = "") -> None:
        self.errors = list(errors)
        self.source = source
        where = f" in {source}" if source else ""
        super().__init__(f"Invalid Gernas config{where} ({len(self.errors)} problem(s)): " + "; ".join(self.errors))


@dataclass(frozen=True)
class Component:
    """One named component: its kind and the canonical values the file gives it."""

    name: str
    kind: str
    values: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Catalogue:
    """Immutable view of the config file. Replaced wholesale, never mutated."""

    generation: int
    components: Mapping[str, Component] = field(default_factory=dict)
    defaults: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    request: Mapping[str, Any] = field(default_factory=dict)
    evaluation: Mapping[str, Any] = field(default_factory=dict)
    application: Mapping[str, Any] = field(default_factory=dict)
    infrastructure: Mapping[str, Any] = field(default_factory=dict)
    export: Mapping[str, Any] = field(default_factory=dict)
    runtime: Mapping[str, Any] = field(default_factory=dict)
    privacy: Mapping[str, Any] = field(default_factory=dict)
    auto: Mapping[str, Any] = field(default_factory=dict)
    names_registry: str = ""
    entrypoints: tuple[str, ...] = ()
    source: str = ""
    #: entries left out at runtime because they are invalid (lenient load): name -> problems
    dropped: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    #: deprecated keys found in the file (they still work for this release)
    deprecations: tuple[str, ...] = ()

    # -- lookups ---------------------------------------------------------
    def get(self, name: str) -> Component | None:
        return self.components.get(name)

    def kind_of(self, name: str) -> str | None:
        component = self.components.get(name)
        return component.kind if component is not None else None

    def of_kind(self, kind: str) -> tuple[Component, ...]:
        return tuple(c for c in self.components.values() if c.kind == kind)

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self.components))

    def merged(self, name: str, explicit: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """``request`` defaults (use cases), file defaults for the kind, the entry, then explicit code values."""
        component = self.components.get(name)
        values: dict[str, Any] = {}
        if component is not None:
            if component.kind == "use_case":
                values.update(self.request)
            values.update(self.defaults.get(component.kind, {}))
            values.update(component.values)
        values.update({k: v for k, v in (explicit or {}).items() if v is not None})
        return values

    def find(self, *candidates: str) -> str | None:
        """The first of *candidates* declared in the file (e.g. ``Class.method`` then ``method``)."""
        for candidate in candidates:
            if candidate and candidate in self.components:
                return candidate
        return None


# ── module state ─────────────────────────────────────────────────────────────

_catalogue: Catalogue | None = None
_generation = 0


def current() -> Catalogue | None:
    """The active catalogue, or ``None`` before :func:`configure`."""
    return _catalogue


def set_catalogue(catalogue: Catalogue | None) -> None:
    global _catalogue, _generation
    if catalogue is not None:
        _generation += 1
        # The generation is publication state, not content: bump it in place so a caller
        # holding the catalogue keeps its identity (and its cache key stays meaningful).
        object.__setattr__(catalogue, "generation", _generation)
    _catalogue = catalogue


@contextmanager
def use_catalogue(catalogue: Catalogue | None) -> Iterator[Catalogue | None]:
    """Swap the active catalogue for a block (tests). Restores the previous one."""
    global _catalogue
    previous = _catalogue
    _catalogue = catalogue
    try:
        yield catalogue
    finally:
        _catalogue = previous


# ── loading and validation ───────────────────────────────────────────────────


def _resolve_vars(value: Any, environ: Mapping[str, str], errors: list[str], path: str) -> Any:
    """Expand ``${VAR}`` and ``${VAR:-default}``; an unset variable without a default is an error."""
    if isinstance(value, str):

        def replace(match: re.Match[str]) -> str:
            name, default = match.group(1), match.group(2)
            if name in environ and environ[name] != "":
                return environ[name]
            if default is not None:
                return default
            errors.append(f"{path}: ${{{name}}} is not set and has no default")
            return ""

        return _VAR.sub(replace, value)
    if isinstance(value, dict):
        return {k: _resolve_vars(v, environ, errors, f"{path}.{k}") for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_vars(v, environ, errors, f"{path}[{i}]") for i, v in enumerate(value)]
    return value


def _suggest(word: str, options: Any) -> str:
    close = difflib.get_close_matches(word, list(options), n=1)
    return f" (did you mean {close[0]!r}?)" if close else ""


def _short(key: str) -> str:
    return key.split(".", 1)[1] if key.startswith(_KEY_PREFIX) else key


def kind_attributes(kind: str) -> set[str]:
    """Canonical attribute names (short form) a config entry of *kind* may set."""
    op = KIND_OPERATION.get(kind)
    if op is None:
        return set()
    keys = {*REQUIRED_ATTRIBUTES.get(op, ()), *OPTIONAL_ATTRIBUTES.get(op, ()), *_EXTRA_BY_KIND.get(kind, ())}
    return {_short(k) for k in keys - _SDK_OWNED}


def legacy_keys(kind: str) -> set[str]:
    """Deprecated keys (not span attributes) a *kind* still accepts for one release."""
    if kind == "context":
        return {"transaction_id", "context_from"}
    return (
        {"transaction_id", "context_from", "failed_when"}
        | _BEHAVIOUR_BY_KIND.get(kind, set())
        | _RULES_BY_KIND.get(kind, set())
        | ({"status_field"} if kind == "document" else set())
    )


#: content mappings accepted on every entry that records a span (used only with privacy.capture_content)
CONTENT_ENTRY_KEYS = ("input", "output")


def allowed_keys(kind: str) -> set[str]:
    """Every span attribute a config entry of *kind* may set (gernas.keys), plus request context."""
    content = set(CONTENT_ENTRY_KEYS) if kind in KIND_OPERATION and kind != "context" else set()
    return set(vocabulary.KEYS.get(kind, {})) | set(ATTRIBUTE_CONTEXT_KEYS) | content


#: short names of attributes only the SDK writes (measured, generated or from application:)
SDK_OWNED_KEYS = frozenset(
    {_short_key for _short_key in (k.split(".", 1)[1] for k in _SDK_OWNED)}
    | {"environment", "cluster", "namespace", "region", "pod", "operation", "sdk_version", "tokenized_user_id"}
)


def _check_rule(name: str, key: str, rule: Any, errors: list[str]) -> None:
    path = f"{name}.{key}"
    if not isinstance(rule, dict):
        errors.append(f"{path}: a rule must be a mapping with 'field' and one condition")
        return
    unknown = set(rule) - {"field", *_RULE_CONDITIONS, *RULE_OPTIONS}
    if unknown:
        errors.append(f"{path}: unknown rule key(s) {sorted(unknown)}{_suggest(sorted(unknown)[0], _RULE_CONDITIONS)}")
    if not isinstance(rule.get("field"), str):
        errors.append(f"{path}: 'field' is required and must be a string")
    conditions = [c for c in _RULE_CONDITIONS if c in rule]
    if len(conditions) != 1:
        errors.append(f"{path}: exactly one condition is required, got {conditions or 'none'}")
        return
    condition, expected = conditions[0], rule[conditions[0]]
    if condition in ("gte", "lte") and (isinstance(expected, bool) or not isinstance(expected, (int, float))):
        errors.append(f"{path}.{condition}: must be a number")
    if condition == "in" and not isinstance(expected, list):
        errors.append(f"{path}.in: must be a list")
    if condition in ("present", "empty") and not isinstance(expected, bool):
        errors.append(f"{path}.{condition}: must be true or false")
    if key != "failed_when" and "error_category" in rule:
        errors.append(f"{path}.error_category: only failed_when takes an error_category")


def _check_dynamic(path: str, key: str, value: Any, errors: list[str]) -> None:
    items = value if isinstance(value, list) else [value]
    sources = set()
    for item in items:
        source = next(k for k in item if k in DYNAMIC_KEYS)
        sources.add(source)
        target = item[source]
        if not isinstance(target, str) or not target.strip():
            errors.append(f"{path}.{key}.{source}: must be a dotted path such as 'message.transactionId'")
        if "map" in item and not isinstance(item["map"], Mapping):
            errors.append(f"{path}.{key}.map: must be a mapping of value -> replacement")
        if "only_if_missing" in item:
            if not isinstance(item["only_if_missing"], bool):
                errors.append(f"{path}.{key}.only_if_missing: must be true or false")
            elif key not in CONTEXT_KEYS:
                errors.append(f"{path}.{key}.only_if_missing: only applies to request-context keys")
        if isinstance(item.get("default"), (list, dict)):
            errors.append(f"{path}.{key}.default: must be a plain value")
    if len(sources) > 1:
        errors.append(f"{path}.{key}: a list of sources must not mix from_arg and from_result")
    if key in CONTEXT_KEYS and FROM_RESULT in sources:
        errors.append(f"{path}.{key}: request context must be known when the call starts — use from_arg")
    if key == "context_from" and sources != {FROM_ARG}:
        errors.append(f"{path}.context_from: must be {{from_arg: <argument>}}")


#: keys whose value must be fixed in the file (the decorator needs them before the call):
#: every REQUIRED key (except document_type, which may come from an argument) and the
#: deprecated behaviour flags.
_STATIC_ONLY = {"blocks_run", "timeout_s", "llm"}.union(*_REQUIRED_BY_KIND.values())
_STATIC_ONLY -= vocabulary.REQUIRED_MAY_BE_DYNAMIC

#: ``$args.<path>`` / ``$result.<path>`` short forms of ``{from_arg: …}`` / ``{from_result: …}``
_SHORT_FORM = re.compile(r"^\$(args|result)(?:\.(.+))?$")


def _short_form(value: Any) -> Any:
    """``$args.x`` / ``$result.x`` / ``{from: $result.x, …}`` (or a list of them) as the long form."""
    if isinstance(value, str):
        found = _SHORT_FORM.match(value.strip())
        if found is None:
            return value
        source = FROM_ARG if found.group(1) == "args" else FROM_RESULT
        path = found.group(2)
        if path is None:
            return {source: "."} if source == FROM_RESULT else value
        return {source: path}
    if isinstance(value, Mapping) and "from" in value and not any(k in value for k in DYNAMIC_KEYS):
        source = _short_form(value["from"])
        if isinstance(source, Mapping):
            return {**source, **{k: v for k, v in value.items() if k != "from"}}
        return value
    if isinstance(value, list) and value:
        converted = [_short_form(v) for v in value]
        if all(isinstance(c, Mapping) for c in converted):
            return converted
    return value


def normalize_entry(entry: Any, errors: list[str], path: str) -> Any:
    """One entry (or ``defaults.<kind>``) with the short forms expanded.

    ``$args.…`` / ``$result.…`` / ``{from: …}`` become ``{from_arg: …}`` / ``{from_result: …}``;
    a deprecated rule written with ``result:`` gets ``field:``. Anything else is unchanged.
    """
    if not isinstance(entry, Mapping):
        return entry
    out: dict[str, Any] = {}
    for key, value in entry.items():
        if key in _RULE_KEYS and isinstance(value, Mapping) and "result" in value:
            if "field" in value:
                errors.append(f"{path}.{key}: write either 'result' or 'field', not both")
            value = {("field" if k == "result" else k): v for k, v in value.items()}
        out[key] = _short_form(value)
    return out


def _check_value(
    path: str,
    kind: str,
    key: str,
    value: Any,
    llms: set[str],
    errors: list[str],
    deprecations: list[str] | None = None,
) -> None:
    """Check one key of an entry (or of ``defaults.<kind>``) against what *kind* accepts."""
    if key in SDK_OWNED_KEYS:  # first: token_input is a measurement, not a secret
        errors.append(f"{path}.{key}: set by the SDK — it cannot be written in the config file")
        return
    if any(secret in key.lower() for secret in _SECRET_KEYS):
        errors.append(f"{path}.{key}: secrets must not be in the config file — use an environment variable")
        return
    allowed = allowed_keys(kind)
    if key in legacy_keys(kind):
        if deprecations is not None:
            deprecations.append(f"{path}.{key}: deprecated — {vocabulary.REMOVED[key]}")
    elif key not in allowed:
        hint = _suggest(key, allowed)
        elsewhere = sorted(k for k, s in SECTIONS.items() if key in allowed_keys(s))
        where = f" (it belongs under {', '.join(elsewhere)})" if elsewhere and not hint else ""
        errors.append(f"{path}.{key}: unknown attribute for a {kind} entry{hint}{where}")
        return
    if key in _RULE_KEYS:
        _check_rule(path, key, value, errors)
        return
    if key == "status_field":
        if not isinstance(value, str):
            errors.append(f"{path}.{key}: must be a field name")
        return
    if key == "sticky_context":
        if not isinstance(value, bool):
            errors.append(f"{path}.{key}: must be true or false")
        return
    if is_dynamic(value):
        if key in _STATIC_ONLY:
            errors.append(f"{path}.{key}: must be a fixed value, not {dynamic_source(value)}")
            return
        _check_dynamic(path, key, value, errors)
        return
    if key == "context_from":
        errors.append(f"{path}.context_from: must be {{from_arg: <argument>}}")
        return
    if isinstance(value, (Mapping, list)):
        errors.append(
            f"{path}.{key}: a value must be plain, {{{DYNAMIC_KEYS[0]}: <path>}}, {{{DYNAMIC_KEYS[1]}: <path>}} "
            f"(options: {', '.join(DYNAMIC_OPTIONS)}) or a list of those"
        )
        return
    spec = REGISTRY.get(_KEY_PREFIX + key)
    if spec is not None and spec.enum and value not in spec.enum:
        errors.append(f"{path}.{key}: {value!r} is not one of {list(spec.enum)}")
    if key == "llm" and isinstance(value, str) and value not in llms:
        errors.append(f"{path}.llm: {value!r} is not an entry under 'llms'")


def _check_component(
    section: str,
    kind: str,
    name: str,
    entry: Any,
    llms: set[str],
    errors: list[str],
    defaults: Mapping[str, Any] | None = None,
    deprecations: list[str] | None = None,
) -> None:
    path = f"{section}.{name}"
    if entry is None:
        entry = {}
    if not isinstance(entry, Mapping):
        errors.append(f"{path}: must be a mapping of attribute names to values")
        return
    for key, value in entry.items():
        _check_value(path, kind, str(key), value, llms, errors, deprecations)
    for required in _REQUIRED_BY_KIND.get(kind, ()):
        if required not in entry and required not in (defaults or {}):
            errors.append(f"{path}.{required}: required for a {kind} entry")


def _check_mapping_section(
    data: Mapping[str, Any], section: str, keys: Mapping[str, Any] | set[str], errors: list[str]
) -> dict[str, Any]:
    values = data.get(section)
    if values is None:
        return {}
    if not isinstance(values, Mapping):
        errors.append(f"{section}: must be a mapping")
        return {}
    for key in values:
        if key not in keys:
            errors.append(f"{section}.{key}: unknown key{_suggest(str(key), set(keys))}")
    return dict(values)


def load(
    path: str | os.PathLike[str], *, environ: Mapping[str, str] | None = None, lenient: bool = False
) -> Catalogue:
    """Read, resolve and validate *path*; return an immutable :class:`Catalogue`.

    With *lenient* (the runtime start-up), a problem confined to one entry drops that entry
    (listed in :attr:`Catalogue.dropped`) instead of rejecting the whole file. Deprecated
    keys are listed in :attr:`Catalogue.deprecations`; under ``GERNAS_STRICT=true`` they
    are errors.
    """
    import yaml  # type: ignore[import-untyped]  # runtime dependency, imported lazily

    env = os.environ if environ is None else environ
    source = str(path)
    errors: list[str] = []
    try:
        raw = yaml.safe_load(open(path, encoding="utf-8")) or {}
    except OSError as exc:
        raise SettingsError([f"cannot read the file: {exc}"], source) from exc
    except yaml.YAMLError as exc:
        raise SettingsError([f"not valid YAML: {exc}"], source) from exc
    if not isinstance(raw, Mapping):
        raise SettingsError(["the file must be a mapping at the top level"], source)

    data = _resolve_vars(dict(raw), env, errors, "")

    for section in ("application", "infrastructure", "export", "runtime", "privacy"):
        values = data.get(section)
        if values is None:
            continue
        if not isinstance(values, Mapping):
            errors.append(f"{section}: must be a mapping")
            continue
        for key in values:
            if any(secret in str(key).lower() for secret in _SECRET_KEYS):
                errors.append(f"{section}.{key}: secrets must not be in the config file — use an environment variable")

    unknown_top = set(data) - _TOP_LEVEL
    for key in sorted(unknown_top):
        errors.append(f"{key}: unknown section{_suggest(key, _TOP_LEVEL)}")
    if data.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version: must be {SCHEMA_VERSION}, got {data.get('schema_version')!r}")

    components: dict[str, Component] = {}
    dropped: dict[str, tuple[str, ...]] = {}
    deprecations: list[str] = []
    seen_section: dict[str, str] = {}
    llms = {str(k) for k in (data.get("llms") or {})} if isinstance(data.get("llms"), Mapping) else set()

    defaults = data.get("defaults")
    if isinstance(defaults, Mapping):
        defaults = dict(defaults)
    if defaults is None:
        defaults = {}
    elif not isinstance(defaults, Mapping):
        errors.append("defaults: must be a mapping of kind to values")
        defaults = {}
    for kind, values in defaults.items():
        if kind not in set(SECTIONS.values()):
            errors.append(f"defaults.{kind}: unknown kind{_suggest(kind, set(SECTIONS.values()))}")
            continue
        if not isinstance(values, Mapping):
            errors.append(f"defaults.{kind}: must be a mapping")
            continue
        values = normalize_entry(values, errors, f"defaults.{kind}")
        defaults[kind] = values
        for key, value in values.items():
            _check_value(f"defaults.{kind}", kind, str(key), value, llms, errors, deprecations)

    request = _check_mapping_section(data, "request", _REQUEST_KEYS, errors)
    for key, value in request.items():
        if isinstance(value, Mapping):
            errors.append(f"request.{key}: must be a fixed value (use from_arg on a use_cases entry instead)")
    evaluation = _check_mapping_section(data, "evaluation", _EVALUATION_KEYS, errors)
    auto = _check_mapping_section(data, "auto", _AUTO_KEYS, errors)
    for key, value in auto.items():
        types = _AUTO_KEYS.get(key)
        if types and not isinstance(value, types):
            errors.append(f"auto.{key}: must be {' or '.join(t.__name__ for t in types)}")
    http_clients = auto.get("http_clients")
    for client in [http_clients] if isinstance(http_clients, str) else (http_clients or []):
        if client not in AUTO_HTTP_CLIENTS:
            errors.append(f"auto.http_clients: {client!r} is not one of {list(AUTO_HTTP_CLIENTS)}")

    for section, kind in SECTIONS.items():
        entries = data.get(section)
        if entries is None:
            continue
        if not isinstance(entries, Mapping):
            errors.append(f"{section}: must be a mapping of name to entry")
            continue
        for name, entry in entries.items():
            if not isinstance(name, str) or not name:
                errors.append(f"{section}: every entry needs a non-empty name")
                continue
            if name in components:
                errors.append(f"{name}: declared in both '{seen_section[name]}' and '{section}'")
                continue
            seen_section[name] = section
            entry_errors: list[str] = []
            entry = normalize_entry(entry, entry_errors, f"{section}.{name}")
            _check_component(section, kind, name, entry, llms, entry_errors, defaults.get(kind), deprecations)
            if entry_errors:
                if lenient:
                    dropped[name] = tuple(entry_errors)
                    continue
                errors.extend(entry_errors)
            values = dict(entry) if isinstance(entry, Mapping) else {}
            components[name] = Component(name=name, kind=kind, values=values)

    names = data.get("names") or {}
    names_registry = names.get("registry", "") if isinstance(names, Mapping) else ""
    entrypoints = (
        ((data.get("use_case") or {}).get("entrypoints") or []) if isinstance(data.get("use_case"), Mapping) else []
    )

    if deprecations and env.get("GERNAS_STRICT", "").strip().lower() == "true":
        errors.extend(deprecations)
    if errors:
        raise SettingsError(errors, source)

    return Catalogue(
        generation=0,
        components=components,
        defaults=copy.deepcopy(dict(defaults)),
        request=request,
        evaluation=evaluation,
        application=dict(data.get("application") or {}),
        infrastructure=dict(data.get("infrastructure") or {}),
        export=dict(data.get("export") or {}),
        runtime=dict(data.get("runtime") or {}),
        privacy=dict(data.get("privacy") or {}),
        auto=auto,
        names_registry=str(names_registry or ""),
        entrypoints=tuple(str(e) for e in entrypoints),
        source=source,
        dropped=dropped,
        deprecations=tuple(deprecations),
    )


def validate(path: str | os.PathLike[str], *, environ: Mapping[str, str] | None = None) -> list[str]:
    """Return the problems in *path*; an empty list means it is valid."""
    try:
        load(path, environ=environ)
    except SettingsError as exc:
        return exc.errors
    return []


# ── file sections -> GERNAS_* environment variables ──────────────────────────

_SECTION_TO_ENV: dict[str, dict[str, str]] = {
    "application": {
        "service_name": "GERNAS_SERVICE_NAME",
        "service_version": "GERNAS_SERVICE_VERSION",
        "application_id": "GERNAS_APPLICATION_ID",
        "use_case_id": "GERNAS_USE_CASE_ID",
        "business_domain": "GERNAS_BUSINESS_DOMAIN",
        "environment": "GERNAS_ENVIRONMENT",
    },
    "infrastructure": {
        "cluster": "GERNAS_CLUSTER",
        "namespace": "GERNAS_NAMESPACE",
        "region": "GERNAS_REGION",
    },
    "export": {
        "exporter": "GERNAS_EXPORTER",
        "otlp_endpoint": "GERNAS_OTLP_ENDPOINT",
        "otlp_transport": "GERNAS_OTLP_TRANSPORT",
        "sampling_rate": "GERNAS_SAMPLING_RATE",
        "otlp_timeout_s": "GERNAS_OTLP_TIMEOUT_S",
        "metric_interval_ms": "GERNAS_METRIC_INTERVAL_MS",
        "jsonl_path": "GERNAS_JSONL_PATH",
    },
    "runtime": {
        "max_steps": "GERNAS_MAX_STEPS",
        "loop_threshold": "GERNAS_LOOP_THRESHOLD",
        "rate_card_path": "GERNAS_RATE_CARD_PATH",
    },
    "privacy": {
        "capture_content": "GERNAS_CAPTURE_CONTENT",
        "max_content_chars": "GERNAS_MAX_CONTENT_CHARS",
        "mask_keys": "GERNAS_MASK_KEYS",
    },
}


def environment(catalogue: Catalogue, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """``GERNAS_*`` environment for *catalogue*: the file first, the real environment on top."""
    env: dict[str, str] = {}
    for section, mapping in _SECTION_TO_ENV.items():
        values = getattr(catalogue, section)
        for key, variable in mapping.items():
            value = values.get(key)
            if isinstance(value, (list, tuple)):
                value = ",".join(str(v) for v in value)
            elif isinstance(value, bool):
                value = "true" if value else "false"
            if value is not None and value != "":
                env[variable] = str(value)
    env.update({k: v for k, v in (os.environ if environ is None else environ).items() if k.startswith("GERNAS_")})
    return env


# ── start-up ─────────────────────────────────────────────────────────────────


def configure(
    config_path: str | os.PathLike[str] | None = None,
    *,
    service_name: str | None = None,
    patch_clients: bool | None = None,
    lenient: bool = False,
) -> Any:
    """Load the config file (if any), publish the catalogue and start the SDK.

    Without a path — and without ``GERNAS_CONFIG_PATH`` — this behaves exactly like
    :func:`gernas.init_gernas`. The catalogue is process state; exporters are still
    owned by :func:`gernas.init_gernas` and :func:`gernas.runtime`.

    With a file, the model clients named by ``auto.llm_clients`` are patched (all
    supported providers when the key is absent). ``patch_clients=False`` skips it,
    which is what tests of the file itself use.
    """
    from gernas.tracer import init_gernas

    path = config_path or os.environ.get(CONFIG_PATH_ENV) or None
    if path is None:
        return init_gernas(service_name=service_name)
    catalogue = load(path, lenient=lenient)
    set_catalogue(catalogue)
    cfg = GernasConfig.from_env(service_name=service_name, environ=environment(catalogue))
    handle = init_gernas(cfg)
    auto = catalogue.auto or {}
    if patch_clients is not False:
        from gernas.adapters.patching import patch_llm_clients

        providers = auto.get("llm_clients")
        if isinstance(providers, str):
            providers = [providers]
        patch_llm_clients(providers)
        from gernas import auto as auto_propagation

        http_clients = auto.get("http_clients")
        if isinstance(http_clients, str):
            http_clients = [http_clients]
        auto_propagation.enable(
            threads=auto.get("threads", True) is not False,
            http_clients=http_clients,
            servicebus=auto.get("servicebus", True) is not False,
        )
    if auto.get("flush_on_exit", True) is not False:
        _flush_at_exit(handle)
    return handle


_exit_hooked: set[int] = set()


def _flush_at_exit(handle: Any) -> None:
    """Flush once at interpreter exit so a use case never writes ``try/finally: flush()``."""
    import atexit

    if id(handle) in _exit_hooked:
        return
    _exit_hooked.add(id(handle))

    def flush() -> None:
        try:
            handle.flush()
        except Exception:  # noqa: BLE001
            pass

    atexit.register(flush)


_auto_attempted = False
_auto_lock = threading.Lock()


def find_config_path() -> str | None:
    """``GERNAS_CONFIG_PATH``, else ``gernas-telemetry.yaml`` in the working directory or next to the entry script."""
    explicit = os.environ.get(CONFIG_PATH_ENV)
    if explicit:
        return explicit
    import sys

    candidates = [os.path.join(os.getcwd(), DEFAULT_CONFIG_FILE)]
    main = getattr(sys.modules.get("__main__"), "__file__", None) or (sys.argv[0] if sys.argv else "")
    if main:
        candidates.append(os.path.join(os.path.dirname(os.path.abspath(main)), DEFAULT_CONFIG_FILE))
    return next((c for c in candidates if os.path.isfile(c)), None)


def auto_configure() -> Catalogue | None:
    """Start the SDK from ``gernas-telemetry.yaml`` on first use, once per process; never raises.

    Called by ``@gernas.trace`` when no catalogue is published yet. Skipped when
    ``GERNAS_ENABLED=false`` or the file sets ``auto.init: false``. An invalid file is
    logged (with every problem) and the application keeps running untraced. Concurrent
    first calls (worker threads) wait for the one start-up instead of racing it.
    """
    global _auto_attempted
    if _auto_attempted or _catalogue is not None:
        return _catalogue
    with _auto_lock:
        if _auto_attempted or _catalogue is not None:
            return _catalogue
        _start_from_file()
        _auto_attempted = True
    return _catalogue


def _start_from_file() -> None:
    if os.environ.get("GERNAS_ENABLED", "").strip().lower() == "false":
        return
    path = find_config_path()
    if path is None:
        return
    import logging

    log = logging.getLogger("gernas")
    strict = os.environ.get("GERNAS_STRICT", "").strip().lower() == "true"
    try:
        catalogue = load(path, lenient=not strict)
        if (catalogue.auto or {}).get("init", True) is False:
            return
        configure(path, lenient=not strict)
        active = _catalogue if _catalogue is not None else catalogue
        for name, problems in active.dropped.items():
            log.error("gernas: %s runs untraced — its entry in %s is invalid: %s", name, path, "; ".join(problems))
        for message in active.deprecations:
            log.warning("gernas: %s", message)
        log.info("gernas: started from %s", path)
    except GernasConfigError as exc:
        log.error("gernas: telemetry is off — %s", exc)
    except Exception as exc:  # noqa: BLE001 - start-up telemetry must never break the app
        log.error("gernas: telemetry is off — could not start: %s", exc)


def describe(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Effective values and their source. Secrets never appear."""
    catalogue = load(path)
    effective = environment(catalogue)
    return {
        "source": catalogue.source,
        "generation": catalogue.generation,
        "application": {k: effective.get(v, "") for k, v in _SECTION_TO_ENV["application"].items()},
        "infrastructure": {k: effective.get(v, "") for k, v in _SECTION_TO_ENV["infrastructure"].items()},
        "export": {k: effective.get(v, "") for k, v in _SECTION_TO_ENV["export"].items()},
        "runtime": {k: effective.get(v, "") for k, v in _SECTION_TO_ENV["runtime"].items()},
        "privacy": {k: effective.get(v, "") for k, v in _SECTION_TO_ENV["privacy"].items()},
        "names_registry": catalogue.names_registry or "(not set — names are not checked)",
        "entrypoints": list(catalogue.entrypoints),
        "components": {
            name: {"kind": component.kind, **dict(component.values)}
            for name, component in sorted(catalogue.components.items())
        },
    }


__all__ = [
    "CONFIG_PATH_ENV",
    "CONTEXT_KEYS",
    "DEFAULT_CONFIG_FILE",
    "ATTRIBUTE_CONTEXT_KEYS",
    "KIND_OPERATION",
    "SCHEMA_VERSION",
    "SECTIONS",
    "Catalogue",
    "Component",
    "SettingsError",
    "allowed_keys",
    "auto_configure",
    "configure",
    "current",
    "describe",
    "environment",
    "find_config_path",
    "kind_attributes",
    "legacy_keys",
    "normalize_entry",
    "load",
    "set_catalogue",
    "use_catalogue",
    "validate",
]
