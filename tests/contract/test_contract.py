"""The frozen contract: public names, span names, attributes, decorators, menu.

This file is the regression guard the review asked for. It records what the SDK
exposes today and fails if any of it moves. It is *generated from the current code*
and must be regenerated only when a contract change is approved:

    python tests/contract/test_contract.py --write

Nothing here asserts behaviour — only names, types, requiredness and signatures.
"""

from __future__ import annotations

import argparse
import inspect
import json
import sys
from pathlib import Path

FIXTURE = Path(__file__).with_name("contract.json")


def snapshot() -> dict[str, object]:
    """Everything that must not change, read from the code as it stands."""
    import gernas
    from gernas import SpanName
    from gernas.attributes import REGISTRY, REQUIRED_ATTRIBUTES, SPAN_KINDS
    from gernas.cli import menu
    from gernas.cli.config import _parser

    parser = _parser()
    sub = next(action for action in parser._actions if isinstance(action, argparse._SubParsersAction))

    decorators = {
        name: str(inspect.signature(getattr(gernas, name)))
        for name in sorted(gernas.__all__)
        if name.startswith("trace")
    }
    return {
        "public_api": sorted(gernas.__all__),
        "span_names": sorted(getattr(SpanName, name) for name in dir(SpanName) if name.isupper()),
        "attributes": {
            key: {"type": spec.type, "required": spec.required} for key, spec in sorted(REGISTRY.items())
        },
        "required_by_span": {span: sorted(keys) for span, keys in sorted(REQUIRED_ATTRIBUTES.items())},
        "span_kinds": dict(sorted(SPAN_KINDS.items())),
        "decorators": decorators,
        "menu_items": [list(item) for item in menu._ITEMS],
        "config_subcommands": sorted(sub.choices),
    }


def _expected() -> dict[str, object]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_public_api_is_unchanged() -> None:
    assert snapshot()["public_api"] == _expected()["public_api"]


def test_span_names_are_unchanged() -> None:
    assert snapshot()["span_names"] == _expected()["span_names"]


def test_attributes_and_types_are_unchanged() -> None:
    assert snapshot()["attributes"] == _expected()["attributes"]


def test_required_attributes_per_span_are_unchanged() -> None:
    assert snapshot()["required_by_span"] == _expected()["required_by_span"]


def test_span_kinds_are_unchanged() -> None:
    assert snapshot()["span_kinds"] == _expected()["span_kinds"]


def test_decorator_signatures_are_unchanged() -> None:
    assert snapshot()["decorators"] == _expected()["decorators"]


def test_menu_items_are_unchanged() -> None:
    assert snapshot()["menu_items"] == _expected()["menu_items"]


def test_config_subcommands_are_unchanged() -> None:
    assert snapshot()["config_subcommands"] == _expected()["config_subcommands"]


if __name__ == "__main__":
    if "--write" not in sys.argv:
        raise SystemExit("usage: python tests/contract/test_contract.py --write")
    FIXTURE.write_text(json.dumps(snapshot(), indent=2) + "\n", encoding="utf-8")
    print(f"wrote {FIXTURE}")
