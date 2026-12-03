"""The shipped template is complete, valid, and the only source of generated config."""

from __future__ import annotations

import re
from pathlib import Path

from gernas import settings
from gernas.cli import init

TEMPLATE = Path(settings.__file__).parent / init.TEMPLATE_NAME
TEXT = TEMPLATE.read_text(encoding="utf-8")
_TOP = re.compile(r"^([a-z_]+):", re.MULTILINE)


def _blocks(text: str) -> dict[str, str]:
    starts = [(m.group(1), m.start()) for m in _TOP.finditer(text)]
    ends = [s for _, s in starts[1:]] + [len(text)]
    return {name: text[start:end] for (name, start), end in zip(starts, ends, strict=True)}


def _mentions(block: str, key: str) -> bool:
    # active (`  key:`) or commented-out alternative (`  # key:`)
    return re.search(rf"^[ #]*{re.escape(key)}:", block, re.MULTILINE) is not None


def test_the_template_validates():
    assert settings.validate(TEMPLATE) == []


def test_the_template_has_every_section():
    missing = settings._TOP_LEVEL - set(_blocks(TEXT)) - {"use_case"}  # use_case: legacy alias of use_cases:
    assert not missing


def test_the_template_explains_every_key_of_every_section():
    blocks = _blocks(TEXT)
    generic = {*settings.CONTEXT_KEYS, "context_from", "failed_when"}
    missing = {
        section: sorted(k for k in settings.allowed_keys(kind) - generic if not _mentions(blocks[section], k))
        for section, kind in settings.SECTIONS.items()
    }
    assert not {s: k for s, k in missing.items() if k}
    assert not [k for k in sorted(generic) if not _mentions(TEXT, k)]
    assert not [k for k in settings._AUTO_KEYS if not _mentions(blocks["auto"], k)]


def test_the_template_covers_every_framework_and_adapter():
    for needle in (
        "LangGraph",
        "LangChain",
        "Microsoft Agent Framework",
        "track_langgraph",
        "track_langchain",
        "track_agent_framework",
        "auto.asgi",
        "auto.servicebus",
        "auto.http_clients",
        "auto.threads",
    ):
        assert needle in TEXT


def test_the_template_maps_every_dashboard_panel_to_a_key():
    for panel in (
        "Telemetry export",
        "Identity",
        "Use-case volume",
        "End-to-end traceability",
        "Agent runs",
        "Model calls",
        "Cost",
        "Tool calls",
        "Retrieval quality",
        "Guardrails",
        "Business outcome",
    ):
        assert panel in TEXT


def test_init_template_writes_the_template(tmp_path):
    assert init.main([str(tmp_path), "--template"]) == 0
    assert (tmp_path / settings.DEFAULT_CONFIG_FILE).read_text(encoding="utf-8") == TEXT
    assert init.main([str(tmp_path), "--template"]) == 1  # refuses to overwrite without --force


def _render(**overrides):
    answers = {
        "project": "demo",
        "profile": "7",
        "export": "1",
        "endpoint": None,
        "identity": {
            "service_name": "demo",
            "application_id": "demo",
            "use_case_id": "UC-DEMO",
            "business_domain": "trade_finance",
            "environment": "dev",
        },
        "llm_clients": ["azure_openai"],
        "names": ["handle_message"],
    }
    answers.update(overrides)
    return init.render_profile(**answers)


def test_the_generated_file_reuses_the_template_banners():
    text = _render()
    blocks = init.template_sections()
    for section in ("application", "export", "auto", "use_cases"):
        title = "\n".join(blocks[section][0][:3])  # the three-line heading, not the whole table
        assert title in text


def test_the_generated_file_carries_the_answers():
    text = _render()
    assert "${GERNAS_SERVICE_NAME:-demo}" in text
    assert "${GERNAS_USE_CASE_ID:-UC-DEMO}" in text
    assert "  handle_message:" in text


def test_every_preset_generates_a_valid_file(tmp_path, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *_: (_ for _ in ()).throw(AssertionError("prompted")))
    for preset in sorted(init._PRESETS):
        target = tmp_path / preset
        target.mkdir()
        assert init.main([str(target), "--preset", preset, "--yes"]) == 0
        assert settings.validate(target / "gernas.yaml") == [], preset


def test_the_generated_file_omits_derived_keys():
    text = _render()
    for derived in (
        "agent_id",
        "agent_name",
        "agent_version",
        "framework",
        "step_id",
        "attempt_number",
        "plan_id",
        "session_id",
        "task_id",
        "context_from",
        "principal_type",
        "tenant",
        "department",
        "user_id",
        "model_version",
        "tool_id",
        "tool_version",
        "top_k",
    ):
        assert f"    {derived}:" not in text
        assert f"  # {derived}:" not in text


def test_the_generated_file_keeps_the_owner_facts():
    text = _render()
    for kept in ("transaction_id", "failed_when", "business_outcome", "tool_type", "dependency"):
        assert kept in text
