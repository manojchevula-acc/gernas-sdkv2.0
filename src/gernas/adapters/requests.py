"""Requests session that injects W3C trace context on outbound HTTP calls.

Import this adapter only in services that already use ``requests``. Configured
external hosts receive traceparent/tracestate but not Gernas baggage.
"""

from __future__ import annotations

from urllib.parse import urlsplit

try:
    import requests
except ImportError as exc:  # pragma: no cover - exercised in subprocess tests
    raise ImportError("Install the optional requests dependency: pip install gernas-telemetry[requests]") from exc

from gernas.context import inject_context
from gernas.tracer import get_config


class GernasRequestsSession(requests.Session):
    """A ``requests.Session`` that propagates W3C trace context per request."""

    def prepare_request(self, request):
        prepared = super().prepare_request(request)
        try:
            inject_context(prepared.headers)
            host = (urlsplit(prepared.url).hostname or "").lower().rstrip(".")
            config = get_config()
            if config is not None and any(
                host == external or host.endswith(f".{external}") for external in config.external_hosts
            ):
                prepared.headers.pop("baggage", None)
        except Exception:  # noqa: BLE001 - propagation must not break the request
            pass
        return prepared