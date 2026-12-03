"""Metric instruments, created lazily on the global meter (names from ``gernas.Metric``)."""

from __future__ import annotations

import threading
from typing import Any

from opentelemetry import metrics

from gernas._version import __version__
from gernas.attributes import METRIC_UNITS

_lock = threading.Lock()
_counters: dict[str, Any] = {}
_histograms: dict[str, Any] = {}


def _meter() -> metrics.Meter:
    """Gernas's own meter provider once started — not the global one, which another tool
    (Azure Monitor, a framework) may own; before start-up, the global (proxy) provider."""
    from gernas.tracer import get_handle

    handle = get_handle()
    provider = handle.meter_provider if handle is not None and handle.meter_provider is not None else None
    return (provider or metrics.get_meter_provider()).get_meter("gernas", __version__)


def reset() -> None:
    """Forget cached instruments (``init_gernas``): the next write creates them on the new provider."""
    with _lock:
        _counters.clear()
        _histograms.clear()


def _counter(name: str) -> Any:
    inst = _counters.get(name)
    if inst is None:
        with _lock:
            inst = _counters.get(name) or _meter().create_counter(name, unit=METRIC_UNITS.get(name, ""))
            _counters[name] = inst
    return inst


def _histogram(name: str) -> Any:
    inst = _histograms.get(name)
    if inst is None:
        with _lock:
            inst = _histograms.get(name) or _meter().create_histogram(name, unit=METRIC_UNITS.get(name, "ms"))
            _histograms[name] = inst
    return inst


def record(
    counter: str, attrs: dict, *, histogram: str | None = None, duration_ms: float | None = None, n: float = 1
) -> None:
    """Best-effort metric write used by the decorators; never raises."""
    try:
        clean = {k: v for k, v in attrs.items() if v is not None}
        _counter(counter).add(n, clean)
        if histogram and duration_ms is not None:
            _histogram(histogram).record(duration_ms, clean)
    except Exception:  # noqa: BLE001
        pass


def observe(histogram: str, value: float, attrs: dict) -> None:
    """Best-effort histogram observation (non-duration KPIs: steps, TTFT, tokens/s, scores)."""
    try:
        _histogram(histogram).record(value, {k: v for k, v in attrs.items() if v is not None})
    except Exception:  # noqa: BLE001
        pass
