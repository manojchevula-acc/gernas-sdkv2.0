"""Declarative values and rules read from ``gernas-telemetry.yaml`` — never code.

Two building blocks used by :mod:`gernas.decorators.trace`:

* **dynamic values** — ``{from_arg: message.transactionId}`` reads a function argument
  (dotted path into dicts or attributes); ``{from_result: status}`` reads the return value.
  Options: ``default`` (used when the value is missing or empty), ``map`` (a lookup table,
  case-insensitive for strings; unmapped values fall back to ``default``, else pass through)
  and ``only_if_missing`` (request context only: keep a value the request already carries).
  A list of sources is tried in order — the first one that yields a value wins;
* **rules** — ``{field: status_code, gte: 500}``: a field of the result plus exactly one
  condition (``equals`` / ``not_equals`` / ``in`` / ``present`` / ``empty`` / ``gte`` / ``lte``).

Evaluation never raises: a missing field resolves to "not found".
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable, Mapping
from typing import Any

from gernas.utils.http import http_status_category

FROM_ARG = "from_arg"
FROM_RESULT = "from_result"
DYNAMIC_KEYS = (FROM_ARG, FROM_RESULT)
#: optional keys next to ``from_arg`` / ``from_result``
DYNAMIC_OPTIONS = ("default", "map", "only_if_missing")

RULE_CONDITIONS = ("equals", "not_equals", "in", "present", "empty", "gte", "lte")
#: optional extra keys a rule may carry next to its field and condition
RULE_OPTIONS = ("error_category",)

_MISSING = object()


def _is_source(value: Any) -> bool:
    if not isinstance(value, Mapping):
        return False
    sources = [k for k in value if k in DYNAMIC_KEYS]
    return len(sources) == 1 and all(k in DYNAMIC_KEYS or k in DYNAMIC_OPTIONS for k in value)


def is_dynamic(value: Any) -> bool:
    """``{from_arg: path, …options}`` / ``{from_result: path, …}``, or a non-empty list of them
    (the first one that yields a value wins)."""
    if isinstance(value, list):
        return bool(value) and all(_is_source(v) for v in value)
    return _is_source(value)


def _sources(value: Any) -> list[Mapping[str, Any]]:
    return list(value) if isinstance(value, list) else [value]


def dynamic_source(value: Any) -> str | None:
    """``from_arg`` / ``from_result`` for a dynamic value (of its first item for a list), else ``None``."""
    if not is_dynamic(value):
        return None
    return next(k for k in _sources(value)[0] if k in DYNAMIC_KEYS)


def dynamic_sources(value: Any) -> set[str]:
    """Every source kind used by a dynamic value (a list may mix none: validated by settings)."""
    return {next(k for k in item if k in DYNAMIC_KEYS) for item in _sources(value)} if is_dynamic(value) else set()


def arg_paths(value: Any) -> list[str]:
    """The ``from_arg`` paths of a dynamic value (every item of a list), else ``[]``."""
    if not is_dynamic(value):
        return []
    return [str(item[FROM_ARG]) for item in _sources(value) if FROM_ARG in item]


def only_if_missing(value: Any) -> bool:
    return is_dynamic(value) and any(item.get("only_if_missing") is True for item in _sources(value))


def lookup(obj: Any, path: str) -> Any:
    """Resolve a dotted path across mapping keys and attributes; ``_MISSING`` when absent."""
    current = obj
    for part in str(path).split("."):
        if current is None:
            return _MISSING
        if isinstance(current, Mapping):
            if part not in current:
                return _MISSING
            current = current[part]
        elif isinstance(current, (list, tuple)) and part.isdigit():
            index = int(part)
            if index >= len(current):
                return _MISSING
            current = current[index]
        else:
            if not hasattr(current, part):
                return _MISSING
            try:
                current = getattr(current, part)
            except Exception:  # noqa: BLE001 - a property may raise
                return _MISSING
    return current


def found(value: Any) -> bool:
    return value is not _MISSING


@functools.lru_cache(maxsize=2048)
def _signature(fn: Callable[..., Any]) -> inspect.Signature | None:
    try:
        return inspect.signature(fn)
    except (TypeError, ValueError):
        return None


def bound_arguments(fn: Callable[..., Any], args: tuple, kwargs: Mapping[str, Any]) -> dict[str, Any]:
    """The call's arguments by parameter name (defaults applied); ``{}`` when they cannot be bound."""
    sig = _signature(fn)
    if sig is None:
        return dict(kwargs)
    try:
        bound = sig.bind_partial(*args, **kwargs)
        bound.apply_defaults()
    except TypeError:
        return dict(kwargs)
    values = dict(bound.arguments)
    for name, param in sig.parameters.items():
        if param.kind is param.VAR_KEYWORD and isinstance(values.get(name), Mapping):
            values.update(values.pop(name))
    return values


def read_arg(fn: Callable[..., Any], path: str, args: tuple, kwargs: Mapping[str, Any]) -> Any:
    """Value at *path* (``param.key.attr``) among the call's arguments, or ``None``."""
    value = lookup(bound_arguments(fn, args, kwargs), path)
    return None if value is _MISSING else value


def arg_resolver(fn: Callable[..., Any], path: str) -> Callable[..., Any]:
    """``callable(*args, **kwargs)`` returning the argument at *path* (the decorators' call-time form)."""

    def resolve(*args: Any, **kwargs: Any) -> Any:
        return read_arg(fn, path, args, kwargs)

    return resolve


def result_resolver(path: str) -> Callable[[Any], Any]:
    """``callable(result)`` returning the field at *path* of the returned value (``.`` = the result)."""

    def resolve(result: Any) -> Any:
        if path in ("", "."):
            return result
        value = lookup(result, path)
        return None if value is _MISSING else value

    return resolve


def _apply_options(item: Mapping[str, Any], raw: Any) -> Any:
    """``map`` (case-insensitive for strings) then ``default`` for a missing / empty value."""
    if raw is not None and raw != "" and isinstance(item.get("map"), Mapping):
        table = {str(k).strip().lower(): v for k, v in item["map"].items()}
        key = str(raw).strip().lower()
        if key in table:
            return table[key]
        return item["default"] if "default" in item else raw
    if raw is None or raw == "":
        return item.get("default")
    return raw


def _first_value(value: Any, read: Callable[[str, str], Any]) -> Any:
    for item in _sources(value):
        source = next(k for k in item if k in DYNAMIC_KEYS)
        resolved = _apply_options(item, read(source, item[source]))
        if resolved is not None and resolved != "":
            return resolved
    return None


def read_value(fn: Callable[..., Any], value: Any, args: tuple, kwargs: Mapping[str, Any], result: Any = _MISSING) -> Any:
    """Resolve a dynamic *value* (with its options / fallbacks) for one call. Never raises."""

    def read(source: str, path: str) -> Any:
        if source == FROM_ARG:
            return read_arg(fn, path, args, kwargs)
        if result is _MISSING:
            return None
        return result_resolver(path)(result)

    try:
        return _first_value(value, read)
    except Exception:  # noqa: BLE001 - telemetry must never break the call
        return None


def value_arg_resolver(fn: Callable[..., Any], value: Any) -> Callable[..., Any]:
    """``callable(*args, **kwargs)`` for a ``from_arg`` value, honouring its options and fallbacks."""

    def resolve(*args: Any, **kwargs: Any) -> Any:
        return read_value(fn, value, args, kwargs)

    return resolve


def value_result_resolver(value: Any) -> Callable[[Any], Any]:
    """``callable(result)`` for a ``from_result`` value, honouring its options and fallbacks."""

    def resolve(result: Any) -> Any:
        try:
            return _first_value(value, lambda source, path: result_resolver(path)(result))
        except Exception:  # noqa: BLE001
            return None

    return resolve


# ── rules ────────────────────────────────────────────────────────────────────


def rule_condition(rule: Mapping[str, Any]) -> str | None:
    conditions = [c for c in RULE_CONDITIONS if c in rule]
    return conditions[0] if len(conditions) == 1 else None


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def rule_matches(rule: Mapping[str, Any], obj: Any) -> bool:
    """True when *obj*'s ``field`` satisfies the rule's condition. Never raises."""
    try:
        condition = rule_condition(rule)
        if condition is None:
            return False
        field = rule.get("field")
        value = obj if field in (None, "", ".") else lookup(obj, str(field))
        expected = rule[condition]
        if condition == "present":
            is_present = found(value) and value is not None
            return is_present if expected is not False else not is_present
        if condition == "empty":
            is_empty = (not found(value)) or value is None or (hasattr(value, "__len__") and len(value) == 0)
            return is_empty if expected is not False else not is_empty
        if not found(value):
            return False
        if condition == "equals":
            return value == expected
        if condition == "not_equals":
            return value != expected
        if condition == "in":
            return isinstance(expected, (list, tuple, set)) and value in expected
        number, limit = _number(value), _number(expected)
        if number is None or limit is None:
            return False
        return number >= limit if condition == "gte" else number <= limit
    except Exception:  # noqa: BLE001 - telemetry must never break the agent
        return False


class RuleFailure:
    """``failed_when`` from the config file: the result is a failure when the rule matches.

    Duck-types :class:`gernas.decorators._core.FailurePredicate` (``evaluate``). The
    error category is the rule's ``error_category``; for an HTTP status field
    (``status_code``) without one it follows :func:`gernas.failed_on_http_status`.
    """

    def __init__(self, rule: Mapping[str, Any]) -> None:
        self.rule = dict(rule)

    def matches(self, result: Any) -> bool:
        return rule_matches(self.rule, result)

    def category(self, result: Any) -> str | None:
        category = self.rule.get("error_category")
        if isinstance(category, str) and category:
            return category
        field = str(self.rule.get("field", ""))
        if field.split(".")[-1] == "status_code":
            value = lookup(result, field)
            if found(value) and _number(value) is not None:
                return http_status_category(int(value))
        return None

    def evaluate(self, result: Any) -> tuple[bool, str | None]:
        if not self.matches(result):
            return False, None
        try:
            return True, self.category(result)
        except Exception:  # noqa: BLE001
            return True, None


__all__ = [
    "DYNAMIC_KEYS",
    "DYNAMIC_OPTIONS",
    "FROM_ARG",
    "FROM_RESULT",
    "RULE_CONDITIONS",
    "RULE_OPTIONS",
    "RuleFailure",
    "arg_resolver",
    "bound_arguments",
    "dynamic_source",
    "dynamic_sources",
    "found",
    "is_dynamic",
    "lookup",
    "only_if_missing",
    "read_arg",
    "read_value",
    "result_resolver",
    "rule_condition",
    "rule_matches",
    "value_arg_resolver",
    "value_result_resolver",
]
