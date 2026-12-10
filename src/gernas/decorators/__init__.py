"""``@gernas.trace`` — the one Gernas decorator. ``gernas-telemetry.yaml`` (or ``kind=``) decides the kind.

The per-kind modules in this package (``agent``, ``tool``, ``llm``, …) are the internal
implementation behind each kind; they are not a public API.
"""

from gernas.decorators.llm import mark_fallback
from gernas.decorators.trace import trace

__all__ = ["trace", "mark_fallback"]
