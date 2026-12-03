"""W3C trace-context helpers for Azure Service Bus application properties.

The adapter accepts the properties mapping directly, so the SDK does not depend
on the Azure Service Bus package. Inject the returned mapping when constructing a
message and attach the received mapping around consumer processing.
"""

from __future__ import annotations

from collections.abc import Iterator, MutableMapping
from contextlib import contextmanager
from typing import Any

from opentelemetry.context import Context

from gernas.context import attach_headers, carrier_headers, inject_context


def inject_servicebus_context(
    application_properties: MutableMapping[str, Any] | None = None,
) -> MutableMapping[str, str]:
    """Inject W3C trace context and Gernas baggage into message properties."""
    return inject_context(application_properties)


@contextmanager
def attach_servicebus_context(
    application_properties: MutableMapping[str, Any] | None,
) -> Iterator[Context]:
    """Attach context extracted from received message properties."""
    with attach_headers(carrier_headers(application_properties)) as ctx:
        yield ctx