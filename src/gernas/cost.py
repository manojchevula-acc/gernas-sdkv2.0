"""Rate-card cost estimation (Blueprint §2 cost context ``estimated_cost``, §11 cost model).

The rate card is a JSON file named by ``GERNAS_RATE_CARD_PATH``; costs are in its
``currency`` (AED for FAB)::

    {"version": "2026-04-01", "currency": "AED",
     "rates": [{"model": "gpt-4o", "provider": "azure_openai", "input_per_1k": 0.0092, "output_per_1k": 0.0368}]}

``provider`` may be ``"*"``. Without a card, or without a matching entry, no cost is
recorded — never an invented value and never an error.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path

_lock = threading.Lock()
_cache: dict[str, tuple[float, dict]] = {}


def _load(path: str) -> dict | None:
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    with _lock:
        hit = _cache.get(path)
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    with _lock:
        _cache[path] = (mtime, data)
    return data


def estimate_cost(
    model_id: str | None,
    provider: str | None,
    token_input: int | None,
    token_output: int | None,
    rate_card_path: str | None,
) -> float | None:
    """Estimated cost of one call, or None when it cannot be priced."""
    if not model_id or not rate_card_path or (token_input is None and token_output is None):
        return None
    card = _load(rate_card_path)
    if not card:
        return None
    rate = _match(card.get("rates", []), model_id.lower(), (provider or "").lower())
    if rate is not None:
        try:
            cost = (token_input or 0) / 1000.0 * float(rate["input_per_1k"]) + (token_output or 0) / 1000.0 * float(
                rate.get("output_per_1k", 0.0)
            )
        except (KeyError, TypeError, ValueError):
            return None
        return round(cost, 8)
    return None


#: a version / date suffix: ``-2024-08-06``, ``-0613``, ``-20241022`` — never ``-mini`` or ``-turbo``
_VERSION_SUFFIX = re.compile(r"\d[\d-]*")


def _match(rates: list, model: str, provider: str) -> dict | None:
    """The rate for *model*: an exact entry, else the entry it is a dated version of
    (``gpt-4o`` prices ``gpt-4o-2024-08-06``, the name providers report back — but not
    ``gpt-4o-mini``, which is a different model with its own price)."""
    usable = [r for r in rates if str(r.get("provider", "*")).lower() in ("*", provider)]
    exact = [r for r in usable if str(r.get("model", "")).lower() == model]
    if exact:
        return exact[0]
    for rate in sorted(usable, key=lambda r: -len(str(r.get("model", "")))):
        base = str(rate.get("model", "")).lower()
        if base and model.startswith(base + "-") and _VERSION_SUFFIX.fullmatch(model[len(base) + 1 :]):
            return rate
    return None
