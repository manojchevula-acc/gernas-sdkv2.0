"""The shipped template and `gernas init` come from one key table (gernas.keys), and every
key in it is a span attribute the collector keeps."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from gernas import keys, settings
from gernas.attributes import REGISTRY
from gernas.cli import init
from gernas.cli import template as template_builder

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = Path(settings.__file__).parent / init.TEMPLATE_NAME
TEXT = TEMPLATE.read_text(encoding="utf-8")
_PREFIX = "gernas" + "."


def _allowlist() -> set[str]:
    config = yaml.safe_load((ROOT / "collector" / "otel-collector-config.yaml").read_text(encoding="utf-8"))
    return set(config["processors"]["redaction/deny_by_default"]["allowed_keys"])


# ── the key table ────────────────────────────────────────────────────────────


def test_every_key_is_a_span_attribute_of_its_kind():
    for kind, table in keys.KEYS.items():
        attributes = (
            settings.kind_attributes(kind) | {"execution_status", "error_category"} | set(settings.CONTEXT_KEYS)
        )
        for key in table:
            assert key in attributes, (kind, key)


def test_every_key_reaches_the_dashboards_through_the_collector_allowlist():
    allowed = _allowlist()
    for kind, table in keys.KEYS.items():
        for key in table:
            attribute = _PREFIX + ("tokenized_user_id" if key == "user_id" else key)
            assert attribute in REGISTRY, (kind, key)
            assert attribute in allowed, (kind, key)


def test_no_key_the_sdk_measures_or_generates_is_accepted():
    for kind in keys.KEYS:
        assert not set(keys.KEYS[kind]) & settings.SDK_OWNED_KEYS, kind


def test_every_key_has_one_tier_an_example_and_a_fallback():
    for kind, table in keys.KEYS.items():
        for key, (tier, example, sdk) in table.items():
            assert tier in keys.TIERS and example and sdk, (kind, key)


def test_required_keys_are_the_loader_required_keys():
    for kind in keys.KEYS:
        assert tuple(settings._REQUIRED_BY_KIND.get(kind, ())) == keys.required(kind)


def test_every_removed_key_says_what_to_write_instead():
    for kind in keys.KEYS:
        for key in settings.legacy_keys(kind):
            assert key in keys.REMOVED, (kind, key)


# ── the template ─────────────────────────────────────────────────────────────


def test_the_template_is_generated_from_the_key_table():
    assert TEXT == template_builder.build(), "stale — run: python -m gernas.cli.template"


def test_the_template_validates():
    assert settings.validate(TEMPLATE, environ={}) == []


def test_the_template_has_every_section():
    blocks = set(re.findall(r"^([a-z_]+):", TEXT, re.MULTILINE))
    # use_case: legacy alias of use_cases:; context: hidden (still loaded, use_cases maps the values)
    assert not settings._TOP_LEVEL - blocks - {"use_case", "context"}


def test_context_is_hidden_from_the_template_and_the_starter():
    assert "context" not in template_builder.VISIBLE_SECTIONS
    for text in (TEXT, init.starter_text()):
        assert not re.search(r"^context:", text, re.MULTILINE)


def test_the_template_explains_every_key_with_its_tier():
    for section in template_builder.VISIBLE_SECTIONS:
        kind = settings.SECTIONS[section]
        block = TEXT.split(f"\n#  {section.upper()}  →")[1].split(f"\n{section}: {{}}")[0]
        for key, (tier, _example, _sdk) in keys.KEYS[kind].items():
            label = re.escape(keys.LABELS[tier])
            assert re.search(rf"^#  {re.escape(key)}\s+{label}\s", block, re.MULTILINE), (section, key)


def test_the_template_points_at_every_adapter_and_automatic_capture():
    for needle in (
        "LangGraph",
        "LangChain",
        "Microsoft Agent Framework",
        "auto.asgi",
        "auto.servicebus",
        "auto.threads",
    ):
        assert needle in TEXT


# ── gernas init: the starter file ───────────────────────────────────────────

STARTER = init.starter_text()
#: section of the starter -> its key table kind
_STARTER_SECTIONS = template_builder.VISIBLE_SECTIONS
_BLOCKS = {
    "MANDATORY · YOU DECLARE": (keys.REQUIRED, keys.DECLARE),
    "MANDATORY · YOU MAP": (keys.MAP,),
    "MANDATORY · SDK OBSERVES": (keys.OBSERVED,),
    "optional": (keys.OPTIONAL,),
}


def _starter_entries() -> list[tuple[str, str, dict[str, set[str]]]]:
    """``(section, entry, {block label: keys written under it})`` for every starter entry."""
    out: list[tuple[str, str, dict[str, set[str]]]] = []
    section = block = None
    for line in STARTER.splitlines():
        if top := re.match(r"^([a-z_]+):\s*$", line):
            section = top.group(1)
        elif (entry := re.match(r"^  ([a-z_0-9]+):\s", line)) and section in _STARTER_SECTIONS:
            out.append((section, entry.group(1), {label: set() for label in _BLOCKS}))
        elif header := re.match(r"^    # -- (.+?) [-(]", line):
            block = next(label for label in _BLOCKS if header.group(1).startswith(label))
        elif (key := re.match(r"^    (?:# )?([a-z_]+): ", line)) and out:
            out[-1][2][block].add(key.group(1))
    return out


def test_init_writes_the_packaged_starter_as_it_is(tmp_path):
    assert init.main([str(tmp_path)]) == 0
    assert (tmp_path / settings.DEFAULT_CONFIG_FILE).read_text(encoding="utf-8") == STARTER
    assert STARTER.startswith("# yaml-language-server: $schema=./gernas.schema.json")


def test_the_starter_validates():
    path = Path(settings.__file__).parent / init.STARTER_NAME
    assert settings.validate(path, environ={}) == []


def test_every_starter_entry_is_an_example():
    for _section, name, _blocks in _starter_entries():
        assert re.search(rf"^  {name}:\s+# {re.escape(init.EXAMPLE_MARK)}", STARTER, re.MULTILINE), name


def test_the_starter_blocks_match_the_key_tiers():
    entries = _starter_entries()
    assert {section for section, _n, _b in entries} == set(_STARTER_SECTIONS)
    for section, name, blocks in entries:
        kind = settings.SECTIONS[section]
        for label, tiers in _BLOCKS.items():
            expected = {k for k, (t, _e, _s) in keys.KEYS[kind].items() if t in tiers}
            assert blocks[label] == expected, (section, name, label)


def test_the_starter_writes_mandatory_keys_live_and_observed_keys_commented():
    for line in STARTER.splitlines():
        if key := re.match(r"^    ([a-z_]+): ", line):
            assert any(
                key.group(1) in t and t[key.group(1)][0] in (keys.REQUIRED, *keys.MANDATORY) for t in keys.KEYS.values()
            ), line
        elif key := re.match(r"^    # ([a-z_]+): ", line):
            assert any(
                key.group(1) in t and t[key.group(1)][0] in (keys.OBSERVED, keys.OPTIONAL) for t in keys.KEYS.values()
            ), line
