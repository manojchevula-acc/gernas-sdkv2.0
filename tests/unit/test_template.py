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
    assert not settings._TOP_LEVEL - blocks - {"use_case"}  # use_case: legacy alias of use_cases:


def test_the_template_explains_every_key_with_its_tier():
    for section, kind in settings.SECTIONS.items():
        block = TEXT.split(f"\n#  {section.upper()}  →")[1].split(f"\n{section}: {{}}")[0]
        for key, (tier, _example, _sdk) in keys.KEYS[kind].items():
            label = {keys.REQUIRED: "REQUIRED", keys.RECOMMENDED: "RECOMMENDED", keys.OPTIONAL: "optional"}[tier]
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


# ── gernas init ──────────────────────────────────────────────────────────────


def _render(names: list[str] | None = None) -> str:
    return init.render(["handle_message"] if names is None else names, "demo", ["azure_openai"])


def test_the_generated_file_carries_the_answers():
    text = _render()
    assert "${GERNAS_SERVICE_NAME:-demo}" in text
    assert "  handle_message:" in text
    assert text.startswith("# yaml-language-server: $schema=./gernas.schema.json")


def test_required_keys_are_live_and_everything_else_is_a_tiered_hint():
    text = _render(["kyc_agent"])
    line = next(line for line in text.splitlines() if line.startswith("    agent_type:"))
    assert "# REQUIRED" in line
    recommended = next(line for line in text.splitlines() if line.startswith("    # agent_version:"))
    assert "# RECOMMENDED — SDK:" in recommended
    optional = next(line for line in text.splitlines() if line.startswith("    # agent_name:"))
    assert "# optional — SDK:" in optional


def test_the_generated_file_offers_only_span_attributes():
    text = _render(["handle_message", "kyc_agent", "fetch_api", "search_docs", "parse_document"])
    for key in re.findall(r"^    (?:# )?([a-z_]+):", text, re.MULTILINE):
        assert any(key in table for table in keys.KEYS.values()), key
    for removed in keys.REMOVED:
        assert f" {removed}:" not in text, removed


def test_the_generated_file_has_at_most_two_entries_per_section(tmp_path):
    steps = ["step_a", "step_b", "step_c", "step_d", "step_e"]  # names guess() files under steps:
    text = _render(steps)
    assert text.count("    step_type:") == 2
    for name in steps[2:]:
        assert f"\n  {name}:" not in text
    target = tmp_path / "gernas.yaml"
    target.write_text(text, encoding="utf-8")
    assert settings.validate(target, environ={}) == []


def test_the_generated_file_has_no_example_entries():
    text = _render([])
    assert "EXAMPLE" not in text
    assert "use_cases: {}" in text


def test_the_generated_file_validates_with_every_hint_uncommented(tmp_path):
    text = _render(["handle_message", "kyc_agent", "chat_llm", "fetch_api", "search_docs", "parse_document"])
    uncommented = re.sub(r"^    # ", "    ", text, flags=re.MULTILINE)
    target = tmp_path / "gernas.yaml"
    target.write_text(uncommented, encoding="utf-8")
    assert settings.validate(target, environ={}) == []
