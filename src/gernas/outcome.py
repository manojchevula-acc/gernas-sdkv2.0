"""What a returned value means — read by the SDK itself, so ``gernas-telemetry.yaml`` never needs a rule.

Every function here duck-types the result (dict keys or object attributes, one level
deep) against well-known conventions and **never raises**: an unrecognised result means
"nothing found", which leaves the SDK default in place.

* :func:`soft_failure` — did the call fail without raising? (HTTP status, ``success`` /
  ``ok`` / ``agent_run_status`` false, ``status: failed``, a non-empty ``error``)
* :func:`business_outcome` — ``success | partial | failure | abandoned`` of a use case
* :func:`document_status` — ``parsed | rejected | failed`` of one document
* :func:`authorization_decision` — ``allow | deny`` of a tool / knowledge access
* :func:`memory_stale`, :func:`query_rewritten`, :func:`chunk_count` — result fields

Any of these is overridden per entry by writing the attribute in ``gernas-telemetry.yaml``.
"""

from __future__ import annotations

import enum
from collections.abc import Mapping
from typing import Any

from gernas.decorators._core import FailurePredicate, _http_status, get_field
from gernas.utils.http import http_status_category

_FALSE_FLAGS = ("success", "ok", "agent_run_status", "is_success", "succeeded")
_STATUS_FIELDS = ("status", "state")
_FAILED_STATUSES = frozenset({"failed", "failure", "error", "errored", "fail"})
_ERROR_FIELDS = ("error", "errors", "exception")
_ERROR_CATEGORIES = frozenset(
    {"timeout", "rate_limit", "auth", "policy", "validation", "dependency", "internal", "cancelled"}
)
_OUTCOMES = ("success", "partial", "failure", "abandoned")
_DOCUMENT_STATUSES = ("parsed", "rejected", "failed")
_DECISIONS = ("allow", "deny", "not_evaluated")


def _scalar(value: Any) -> Any:
    return value.value if isinstance(value, enum.Enum) else value


def _text(value: Any) -> str | None:
    value = _scalar(value)
    return value.strip().lower() if isinstance(value, str) and value.strip() else None


def _inspectable(result: Any) -> bool:
    """Only mappings and plain objects carry convention fields (not str / bytes / numbers / lists)."""
    if result is None or isinstance(result, (str, bytes, bytearray, int, float, bool, list, tuple, set)):
        return False
    return True


def _field(result: Any, name: str) -> Any:
    if isinstance(result, Mapping):
        return result.get(name)
    try:
        return getattr(result, name, None)
    except Exception:  # noqa: BLE001 - a property may raise
        return None


def _non_empty(value: Any) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, (str, bytes, list, tuple, dict, set)):
        return len(value) > 0
    return True


def soft_failure(result: Any, *, auth_is_failure: bool = True) -> tuple[bool, str | None]:
    """``(failed, error_category)`` for a returned value. First matching convention wins."""
    try:
        if not _inspectable(result):
            return False, None
        status = _http_status(result)
        if status is not None:
            if status in (401, 403) and not auth_is_failure:
                return False, None
            if status >= 400:
                return True, http_status_category(status)
            return False, None
        own = _text(_field(result, "error_category"))
        category = own if own in _ERROR_CATEGORIES else "internal"
        for name in _FALSE_FLAGS:
            if _scalar(_field(result, name)) is False:
                return True, category
        for name in _STATUS_FIELDS:
            if _text(_field(result, name)) in _FAILED_STATUSES:
                return True, category
        if _scalar(_field(result, "is_error")) is True:
            return True, category
        for name in _ERROR_FIELDS:
            if _non_empty(_field(result, name)):
                return True, category
    except Exception:  # noqa: BLE001 - telemetry must never break the call
        pass
    return False, None


class ConventionFailure(FailurePredicate):
    """The default ``failure_from`` of every span kind where a negative result is an error."""

    def __init__(self, *, auth_is_failure: bool = True) -> None:
        self.auth_is_failure = auth_is_failure

    def evaluate(self, result: Any) -> tuple[bool, str | None]:
        return soft_failure(result, auth_is_failure=self.auth_is_failure)


DEFAULT_FAILURE = ConventionFailure()
#: tools: a 401/403 response is an authorization decision (deny), not a failure
TOOL_FAILURE = ConventionFailure(auth_is_failure=False)


def business_outcome(result: Any, failed: bool) -> str:
    """The result's own outcome when it names one; else ``partial`` / ``failure`` / ``success``."""
    try:
        if _inspectable(result):
            for name in ("business_outcome", "outcome", "status"):
                value = _text(_field(result, name))
                if value in _OUTCOMES:
                    return value
            if _scalar(_field(result, "partial")) is True:
                return "partial"
    except Exception:  # noqa: BLE001
        pass
    return "failure" if failed else "success"


def document_status(result: Any, failed: bool) -> str:
    """``parsed | rejected | failed`` for one processed document."""
    try:
        if _inspectable(result):
            for name in ("document_status", "status"):
                value = _text(_field(result, name))
                if value in _DOCUMENT_STATUSES:
                    return value
            if _scalar(_field(result, "valid")) is False or _scalar(_field(result, "accepted")) is False:
                return "rejected"
            if _scalar(_field(result, "rejected")) is True:
                return "rejected"
    except Exception:  # noqa: BLE001
        pass
    return "failed" if failed else "parsed"


def authorization_decision(result: Any) -> str | None:
    """``allow | deny`` from the result, or ``None`` when it says nothing."""
    try:
        if not _inspectable(result):
            return None
        for name in ("authorization_decision", "decision"):
            value = _text(_field(result, name))
            if value in _DECISIONS:
                return value
        status = _http_status(result)
        if status in (401, 403):
            return "deny"
    except Exception:  # noqa: BLE001
        pass
    return None


def _bool_field(result: Any, *names: str) -> bool | None:
    try:
        if not _inspectable(result):
            return None
        for name in names:
            value = _scalar(_field(result, name))
            if isinstance(value, bool):
                return value
    except Exception:  # noqa: BLE001
        pass
    return None


def memory_stale(result: Any) -> bool | None:
    return _bool_field(result, "stale", "is_stale", "memory_stale")


def query_rewritten(result: Any) -> bool | None:
    return _bool_field(result, "query_rewritten", "rewritten")


def chunk_count(result: Any) -> int | None:
    try:
        if not _inspectable(result):
            return None
        count = get_field(result, "chunk_count")
        if isinstance(count, int) and not isinstance(count, bool):
            return count
        chunks = get_field(result, "chunks")
        if isinstance(chunks, int) and not isinstance(chunks, bool):
            return chunks
        if isinstance(chunks, (list, tuple)):
            return len(chunks)
    except Exception:  # noqa: BLE001
        pass
    return None


__all__ = [
    "DEFAULT_FAILURE",
    "TOOL_FAILURE",
    "ConventionFailure",
    "authorization_decision",
    "business_outcome",
    "chunk_count",
    "document_status",
    "memory_stale",
    "query_rewritten",
    "soft_failure",
]
