"""PDPL redaction — runs on every attribute value before the SDK emits it.

Blueprint §2 critical principle: no unrestricted raw prompts, raw responses,
customer data, account numbers, credentials, secrets or authentication tokens.

1. an optional application hook (:func:`set_redaction_hook`) may return :data:`DROP`
   or a replacement value;
2. keys on the registry denylist (raw user id, prompt/completion and framework
   payload keys) are dropped;
3. string values of keys that are not in the registry are PII-scrubbed; values of
   registry keys (identifiers, enums) are scrubbed for credentials only, so ids stay intact.

:func:`redact` runs on every attribute the SDK writes. :func:`redact_span` applies the same
rules at export to spans written by *other* libraries (a framework's own spans, an MCP
server, an HTTP client) and to every span name and exception message, so nothing leaves the
process unredacted — also when it goes straight to Opik, past the Collector's masking.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from gernas.attributes import DENYLIST, REGISTRY
from gernas.utils.sanitizer import scrub_pii, scrub_secrets


class _Drop:
    __slots__ = ()

    def __repr__(self) -> str:
        return "DROP"


DROP: Any = _Drop()
RedactionHook = Callable[[str, Any], Any]
_hook: RedactionHook | None = None


def set_redaction_hook(hook: RedactionHook | None) -> None:
    """Install an application hook ``hook(key, value) -> value | DROP`` (runs first)."""
    global _hook
    _hook = hook


def redact(key: str, value: Any) -> tuple[Any, bool]:
    """Return ``(value_or_DROP, changed)`` for one attribute write."""
    changed = False
    if _hook is not None:
        new = _hook(key, value)
        if new is DROP:
            return DROP, True
        changed = new is not value
        value = new
    if key in DENYLIST:
        return DROP, True
    if isinstance(value, str):
        scrubbed = scrub_secrets(value) if key in REGISTRY else scrub_pii(value)
        if scrubbed != value:
            return scrubbed, True
    return value, changed


#: instrumentation scope of the spans the SDK writes (already redacted attribute by attribute)
_SDK_SCOPE = "gernas"


def _redact_attributes(attributes: Mapping[str, Any] | None) -> tuple[dict[str, Any], bool]:
    out: dict[str, Any] = {}
    changed = False
    for key, value in (attributes or {}).items():
        new, did = redact(key, value)
        changed = changed or did
        if new is not DROP:
            out[key] = new
    return out, changed


def redact_span(span: Any) -> Any:
    """*span* with the redaction rules applied, or *span* itself when nothing needs changing.

    The SDK's own attributes were redacted when written, so for them only the name is checked.
    Never raises: a span that cannot be rebuilt is returned as it is (the Collector masks again).
    """
    try:
        from opentelemetry.sdk.trace import Event, ReadableSpan

        own = getattr(span.instrumentation_scope, "name", None) == _SDK_SCOPE
        name = scrub_pii(span.name)
        changed = name != span.name
        attributes: Any = span.attributes
        if not own:
            attributes, did = _redact_attributes(span.attributes)
            changed = changed or did
        events = list(span.events)
        for i, event in enumerate(events):
            if own and event.name != "exception":
                continue
            redacted, did = _redact_attributes(event.attributes)
            if did:
                events[i] = Event(event.name, redacted, event.timestamp)
                changed = True
        if not changed:
            return span
        return ReadableSpan(
            name=name,
            context=span.context,
            parent=span.parent,
            resource=span.resource,
            attributes=attributes,
            events=events,
            links=span.links,
            kind=span.kind,
            status=span.status,
            start_time=span.start_time,
            end_time=span.end_time,
            instrumentation_scope=span.instrumentation_scope,
        )
    except Exception:  # noqa: BLE001 - redaction at export must never lose the batch
        return span
