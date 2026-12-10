"""Request context the SDK finds by itself at a request root — so ``gernas-telemetry.yaml`` rarely names it.

At a ``use_cases`` / ``context`` entry the SDK looks at the call's arguments (top level,
then one level into a dict / dataclass / message object) for well-known names:

* ``session_id``  ← session_id, sessionId, transaction_id, transactionId, conversation_id,
  conversationId, correlation_id, correlationId; then a Service Bus ``message_id`` or an
  HTTP ``x-request-id`` / ``x-correlation-id`` header
* ``task_id``     ← task_id, taskId (else it mirrors ``session_id``, and the reverse)
* ``user_id``     ← user_id, userId, user_oid, userOid, oid  (HMAC-tokenized downstream)
* ``tenant``      ← tenant, tenant_id, tenantId
* ``channel``     ← channel; else ``api`` for an HTTP request, ``servicebus`` for a message
* ``principal_type`` ← ``agent`` under a delegation, ``human`` when a user was found, else ``service``

and the **carrier** of the caller's trace: an argument named ``headers`` /
``application_properties`` / ``properties``, a received Service Bus message or an HTTP
request object. A value written in the file (or bound by an upstream caller) always wins.
Everything here is best effort and never raises.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from gernas.declarative import bound_arguments

_NAMES: dict[str, tuple[str, ...]] = {
    "session_id": (
        "session_id",
        "sessionId",
        "transaction_id",
        "transactionId",
        "conversation_id",
        "conversationId",
        "correlation_id",
        "correlationId",
    ),
    "task_id": ("task_id", "taskId"),
    "user_id": ("user_id", "userId", "user_oid", "userOid", "oid"),
    "tenant": ("tenant", "tenant_id", "tenantId"),
    "channel": ("channel",),
}
_SESSION_HEADERS = ("x-request-id", "x-correlation-id", "x-ms-client-request-id")
_CARRIER_ARGS = ("headers", "application_properties", "properties")
_PLAIN = (str, bytes, bytearray, int, float, bool, list, tuple, set)


def _get(obj: Any, name: str) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name)
    if obj is None or isinstance(obj, _PLAIN):
        return None
    try:
        return getattr(obj, name, None)
    except Exception:  # noqa: BLE001 - a property may raise
        return None


def _usable(value: Any) -> str | None:
    if value is None or isinstance(value, (bool, Mapping, list, tuple, set)):
        return None
    text = value.decode("utf-8", "replace") if isinstance(value, (bytes, bytearray)) else str(value)
    text = text.strip()
    return text if text and len(text) <= 256 else None


def _first(arguments: Mapping[str, Any], names: tuple[str, ...]) -> str | None:
    for name in names:  # top level
        found = _usable(arguments.get(name))
        if found:
            return found
    for value in arguments.values():  # one level deep: message.transactionId, request.user_id
        if value is None or isinstance(value, _PLAIN):
            continue
        for name in names:
            found = _usable(_get(value, name))
            if found:
                return found
    return None


def _is_message(value: Any) -> bool:
    return hasattr(value, "application_properties") and hasattr(value, "message_id")


def _is_http_request(value: Any) -> bool:
    return hasattr(value, "headers") and hasattr(value, "method") and hasattr(value, "url")


def carrier(fn: Callable[..., Any], args: tuple, kwargs: Mapping[str, Any]) -> Any:
    """The argument carrying the caller's trace headers, or ``None``."""
    try:
        arguments = bound_arguments(fn, args, kwargs)
        for name in _CARRIER_ARGS:
            if isinstance(arguments.get(name), Mapping):
                return arguments[name]
        for value in arguments.values():
            if _is_message(value) or _is_http_request(value):
                return value
    except Exception:  # noqa: BLE001
        pass
    return None


def _header(value: Any, names: tuple[str, ...]) -> str | None:
    headers = _get(value, "headers") if not isinstance(value, Mapping) else value
    if headers is None:
        return None
    try:
        lowered = {str(k).lower(): v for k, v in headers.items()}
    except Exception:  # noqa: BLE001
        return None
    for name in names:
        found = _usable(lowered.get(name))
        if found:
            return found
    return None


def _server_span_route() -> tuple[bool, str | None]:
    """``(inside an HTTP server span, its route)`` from the current span (auto.asgi)."""
    try:
        from opentelemetry import trace

        span = trace.get_current_span()
        attributes = getattr(span, "attributes", None) or {}
        if attributes.get("http.request.method"):
            return True, attributes.get("http.route")
    except Exception:  # noqa: BLE001
        pass
    return False, None


def discover(fn: Callable[..., Any], args: tuple, kwargs: Mapping[str, Any]) -> dict[str, str]:
    """Request-context values found in this call (only the ones found)."""
    out: dict[str, str] = {}
    try:
        arguments = bound_arguments(fn, args, kwargs)
        for key, names in _NAMES.items():
            found = _first(arguments, names)
            if found:
                out[key] = found
        values = list(arguments.values())
        message = next((v for v in values if _is_message(v)), None)
        request = next((v for v in values if _is_http_request(v)), None)
        in_http, _route = _server_span_route()
        if "session_id" not in out:
            found = _usable(_get(message, "message_id")) if message is not None else None
            if not found:
                for value in values:
                    found = _header(value, _SESSION_HEADERS) if not isinstance(value, _PLAIN) else None
                    if found:
                        break
            if found:
                out["session_id"] = found
        if "channel" not in out:
            if message is not None:
                out["channel"] = "servicebus"
            elif request is not None or in_http:
                out["channel"] = "api"
        from gernas.attributes import Ctx
        from gernas.context import baggage_value

        if baggage_value(Ctx.PARENT_AGENT_ID):
            out["principal_type"] = "agent"
        elif "user_id" in out:
            out["principal_type"] = "human"
        else:
            out["principal_type"] = "service"
    except Exception:  # noqa: BLE001 - telemetry must never break the call
        pass
    return out


def request_type(fn: Callable[..., Any], args: tuple, kwargs: Mapping[str, Any]) -> str | None:
    """``request_type`` / ``requested_process`` / ``process`` argument, else the HTTP route."""
    try:
        found = _first(
            bound_arguments(fn, args, kwargs), ("request_type", "requestType", "requested_process", "process")
        )
        if found:
            return found[:64]
        _in_http, route = _server_span_route()
        return str(route) if route else None
    except Exception:  # noqa: BLE001
        return None


__all__ = ["carrier", "discover", "request_type"]
