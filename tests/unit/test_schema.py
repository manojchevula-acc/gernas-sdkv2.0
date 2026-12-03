"""``gernas config schema``: autocomplete generated from the validator's own registry."""

from __future__ import annotations

import json

from gernas import settings
from gernas.cli import schema
from gernas.cli.schema import build_schema

CONFIG = """\
schema_version: 1
application:
  service_name: svc
export:
  exporter: jsonl
"""


def _write(tmp_path, text: str = CONFIG):
    path = tmp_path / "gernas.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_every_section_and_kind_is_in_the_schema():
    built = schema.build_schema()
    assert set(built["properties"]) >= set(settings.SECTIONS) | {"schema_version", "application", "export"}
    assert set(built["definitions"]) == set(settings.SECTIONS.values())


def test_component_schemas_are_closed_and_carry_the_required_keys():
    built = schema.build_schema()
    agent = built["definitions"]["agent"]
    assert agent["additionalProperties"] is False
    assert agent["required"] == ["agent_type"]
    assert "agent_type" in agent["properties"]
    assert built["definitions"]["guardrail"]["required"] == ["policy_id"]


def test_apply_writes_the_schema_and_the_directive(tmp_path):
    config = _write(tmp_path)
    target, changed, added = schema.apply(str(config))
    assert changed and added
    assert json.loads((tmp_path / "gernas.schema.json").read_text(encoding="utf-8"))["title"] == "gernas.yaml"
    assert config.read_text(encoding="utf-8").splitlines()[0] == schema.DIRECTIVE
    assert settings.validate(config) == []  # the comment does not break the file


def test_a_second_run_changes_nothing(tmp_path):
    config = _write(tmp_path)
    schema.apply(str(config))
    _, changed, added = schema.apply(str(config))
    assert (changed, added) == (False, False)
    assert config.read_text(encoding="utf-8").count("yaml-language-server") == 1


def test_an_existing_directive_is_not_duplicated(tmp_path):
    config = _write(tmp_path, schema.DIRECTIVE + "\n" + CONFIG)
    _, _, added = schema.apply(str(config))
    assert added is False
    assert config.read_text(encoding="utf-8").count("yaml-language-server") == 1


def test_the_cli_reports_what_it_did(tmp_path, capsys):
    config = _write(tmp_path)
    assert schema.main(["--config", str(config)]) == 0
    out = capsys.readouterr().out
    assert "wrote" in out and "added the $schema line" in out
    assert schema.main(["--config", str(config)]) == 0
    assert "unchanged" in capsys.readouterr().out


def test_stdout_prints_the_schema_and_writes_nothing(tmp_path, capsys):
    config = _write(tmp_path)
    assert schema.main(["--config", str(config), "--stdout"]) == 0
    assert json.loads(capsys.readouterr().out)["title"] == "gernas.yaml"
    assert not (tmp_path / "gernas.schema.json").exists()


def test_no_config_is_reported_plainly(tmp_path, capsys):
    assert schema.main(["--config", str(tmp_path / "missing.yaml")]) == 2
    assert "no gernas.yaml found" in capsys.readouterr().err


def test_failed_when_is_typed_as_a_field_plus_one_condition():
    from gernas.settings import RULE_CONDITIONS

    rule = build_schema()["definitions"]["agent"]["properties"]["failed_when"]
    assert rule["required"] == ["field"]
    assert rule["additionalProperties"] is False
    assert set(rule["properties"]) == {"field", *RULE_CONDITIONS}
    assert [list(item["required"]) for item in rule["oneOf"]] == [[name] for name in RULE_CONDITIONS]


def test_context_from_is_typed_as_from_arg():
    rule = build_schema()["definitions"]["use_case"]["properties"]["context_from"]
    assert rule["required"] == ["from_arg"]
    assert rule["properties"] == {"from_arg": {"type": "string"}}


def test_a_kind_without_rules_gets_no_rule_objects():
    properties = build_schema()["definitions"]["context"]["properties"]
    assert "failed_when" not in properties
