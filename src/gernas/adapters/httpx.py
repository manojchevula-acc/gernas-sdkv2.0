"""httpx event hooks that inject GERNAS trace context into outgoing requests.

Built from OTel propagation primitives (no ``opentelemetry-instrumentation-httpx``)::

    httpx.AsyncClient(event_hooks=async_event_hooks())
    httpx.Client(event_hooks=sync_event_hooks())
"""

from __future__ import annotations

from typing import Any

from gernas.context import inject_context
from gernas.tracer import get_config


def _is_external_host(host: str) -> bool:
    cfg = get_config()
    if cfg is None:
        return False
    host = host.lower().rstrip(".")
    return any(host == external or host.endswith(f".{external}") for external in cfg.external_hosts)


def _inject(request: Any) -> None:
    try:
        inject_context(request.headers)
        host = getattr(getattr(request, "url", None), "host", "")
        if host and _is_external_host(host):
            request.headers.pop("baggage", None)
    except Exception:  # noqa: BLE001
        pass


async def _ainject(request: Any) -> None:
    _inject(request)


def sync_event_hooks() -> dict[str, list]:
    return {"request": [_inject]}


def async_event_hooks() -> dict[str, list]:
    return {"request": [_ainject]}
