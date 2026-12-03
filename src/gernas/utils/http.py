"""HTTP status → GERNAS ``error_category`` (shared by soft-failure predicates)."""

from __future__ import annotations


def http_status_category(status: int) -> str | None:
    """429 rate_limit, 401/403 auth, 5xx dependency, other 4xx validation, else ``None``."""
    if status == 429:
        return "rate_limit"
    if status in (401, 403):
        return "auth"
    if status >= 500:
        return "dependency"
    if 400 <= status < 500:
        return "validation"
    return None
