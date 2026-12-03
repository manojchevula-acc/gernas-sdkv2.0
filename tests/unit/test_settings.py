"""The config file: loading, ${VAR} resolution, validation, precedence and ``configure``."""

from __future__ import annotations

import json

import pytest

import gernas
from gernas import settings
from gernas.cli import config as config_cli

BASE = """schema_version: 1
application:
  service_name: onboarding-api
  use_case_id: UC001
  application_id: customer-onboarding
  business_domain: retail-banking
  environment: dev
export:
  exporter: console
  sampling_rate: 1.0
agents:
  kyc_worker:
    agent_name: KycWorker
    agent_type: worker
    framework: agent_framework
    llm: reasoning
llms:
  reasoning: {provider: azure_openai, model_id: o3-mini}
tools:
  fetch_customer_profile:
    tool_type: api
    tool_version: "2.1"
    dependency: core-banking
memory:
  load_session: {memory_operation: read}
"""


def write(tmp_path, text: str, name: str = "gernas.yaml"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_load_builds_the_catalogue(tmp_path):
    catalogue = settings.load(write(tmp_path, BASE))

    assert catalogue.kind_of("kyc_worker") == "agent"
    assert catalogue.kind_of("fetch_customer_profile") == "tool"
    assert catalogue.kind_of("reasoning") == "llm"
    assert catalogue.kind_of("nope") is None
    assert catalogue.names() == ("fetch_customer_profile", "kyc_worker", "load_session", "reasoning")
    assert catalogue.merged("kyc_worker")["agent_type"] == "worker"
    assert catalogue.application["service_name"] == "onboarding-api"


def test_merged_applies_defaults_then_entry_then_explicit(tmp_path):
    text = BASE + "defaults:\n  tool: {tool_type: function, dependency: shared}\n"
    catalogue = settings.load(write(tmp_path, text))

    merged = catalogue.merged("fetch_customer_profile", {"dependency": "override"})
    assert merged["tool_type"] == "api"  # the entry wins over defaults.<kind>
    assert merged["dependency"] == "override"  # explicit code wins over both


def test_variables_are_resolved_with_and_without_a_default(tmp_path):
    text = BASE.replace("environment: dev", "environment: ${DEPLOY_ENV:-dev}")
    catalogue = settings.load(write(tmp_path, text), environ={"GERNAS_REGION": "uaenorth"})
    assert catalogue.application["environment"] == "dev"

    text = BASE.replace("environment: dev", "environment: ${DEPLOY_ENV}")
    problems = settings.validate(write(tmp_path, text), environ={})
    assert any("DEPLOY_ENV" in problem and "no default" in problem for problem in problems)


def test_every_problem_is_reported_together(tmp_path):
    text = """schema_version: 2
agents:
  a1: {agent_name: A}
  a1_dup: {agent_type: worker, agnet_type: worker}
tools:
  t1: {tool_type: api, dependency: d}
agents_typo: {}
memory:
  m1: {memory_operation: delete}
"""
    problems = settings.validate(write(tmp_path, text))

    assert len(problems) >= 5
    joined = " | ".join(problems)
    assert "schema_version" in joined
    assert "a1.agent_type: required" in joined
    assert "agnet_type" in joined and "did you mean 'agent_type'" in joined
    assert "agents_typo" in joined
    assert "memory_operation" in joined and "read" in joined


def test_a_name_may_not_appear_in_two_sections(tmp_path):
    text = BASE + "steps:\n  kyc_worker: {step_type: validation}\n"
    problems = settings.validate(write(tmp_path, text))
    assert any("declared in both 'agents' and 'steps'" in problem for problem in problems)


def test_secrets_are_refused(tmp_path):
    text = BASE + "export_extra:\n  api_key: abc\n"
    problems = settings.validate(write(tmp_path, text))
    assert any("unknown section" in problem for problem in problems)

    text = BASE.replace("  exporter: console", "  exporter: console\n  otlp_api_key: abc")
    problems = settings.validate(write(tmp_path, text))
    assert any("secrets must not be in the config file" in problem for problem in problems)


def test_a_broken_llm_reference_is_reported(tmp_path):
    text = BASE.replace("    llm: reasoning", "    llm: does_not_exist")
    problems = settings.validate(write(tmp_path, text))
    assert any("does_not_exist" in problem and "not an entry under 'llms'" in problem for problem in problems)


def test_environment_gives_the_real_environment_precedence(tmp_path):
    catalogue = settings.load(write(tmp_path, BASE))
    env = settings.environment(catalogue, {"GERNAS_ENVIRONMENT": "prod"})

    assert env["GERNAS_ENVIRONMENT"] == "prod"  # the real environment wins
    assert env["GERNAS_SERVICE_NAME"] == "onboarding-api"  # the file fills the rest
    assert env["GERNAS_USE_CASE_ID"] == "UC001"


def test_configure_without_a_file_is_init_gernas(monkeypatch):
    monkeypatch.delenv(settings.CONFIG_PATH_ENV, raising=False)
    with settings.use_catalogue(None):
        handle = settings.configure()
        assert isinstance(handle, gernas.GernasHandle)
        assert settings.current() is None


def test_configure_publishes_the_catalogue(tmp_path, monkeypatch):
    monkeypatch.delenv(settings.CONFIG_PATH_ENV, raising=False)
    handle = settings.configure(write(tmp_path, BASE))

    assert isinstance(handle, gernas.GernasHandle)
    assert settings.current() is not None
    assert settings.current().kind_of("kyc_worker") == "agent"
    settings.set_catalogue(None)


def test_use_catalogue_restores_the_previous_one(tmp_path):
    catalogue = settings.load(write(tmp_path, BASE))
    settings.set_catalogue(catalogue)
    try:
        with settings.use_catalogue(None):
            assert settings.current() is None
        assert settings.current() is catalogue
    finally:
        settings.set_catalogue(None)


def test_cli_validate_and_show(tmp_path, capsys):
    good = write(tmp_path, BASE)
    assert config_cli.main(["validate", str(good)]) == 0
    assert "PASS" in capsys.readouterr().out

    bad = write(tmp_path, "schema_version: 1\nagents: {a: {}}\n", name="broken.yaml")
    assert config_cli.main(["validate", str(bad)]) == 1
    assert "FAIL" in capsys.readouterr().err

    assert config_cli.main(["show", str(good), "--json"]) == 0
    described = json.loads(capsys.readouterr().out)
    assert described["components"]["kyc_worker"]["kind"] == "agent"
    assert described["application"]["service_name"] == "onboarding-api"


def test_a_missing_file_is_reported(tmp_path):
    with pytest.raises(settings.SettingsError) as raised:
        settings.load(tmp_path / "nope.yaml")
    assert "cannot read the file" in str(raised.value)


def test_invalid_yaml_is_reported(tmp_path):
    problems = settings.validate(write(tmp_path, "agents: [unclosed\n"))
    assert any("not valid YAML" in problem for problem in problems)


def test_the_file_must_be_a_mapping(tmp_path):
    problems = settings.validate(write(tmp_path, "- a\n- b\n"))
    assert any("mapping at the top level" in problem for problem in problems)


def test_sections_and_entries_must_be_mappings(tmp_path):
    problems = settings.validate(write(tmp_path, "schema_version: 1\nagents: []\ntools: {a: 1}\n"))
    assert any("agents: must be a mapping of name to entry" in problem for problem in problems)
    assert any("tools.a: must be a mapping" in problem for problem in problems)


def test_defaults_are_validated(tmp_path):
    problems = settings.validate(write(tmp_path, "schema_version: 1\ndefaults: {nope: {}, tool: []}\n"))
    assert any("defaults.nope: unknown kind" in problem for problem in problems)
    assert any("defaults.tool: must be a mapping" in problem for problem in problems)


def test_defaults_must_be_a_mapping(tmp_path):
    problems = settings.validate(write(tmp_path, "schema_version: 1\ndefaults: []\n"))
    assert any("defaults: must be a mapping of kind" in problem for problem in problems)


def test_names_registry_and_entrypoints_are_read(tmp_path):
    text = BASE + "names: {registry: /etc/gernas/names.yaml}\nuse_case:\n  entrypoints: [process_application]\n"
    catalogue = settings.load(write(tmp_path, text))

    assert catalogue.names_registry == "/etc/gernas/names.yaml"
    assert catalogue.entrypoints == ("process_application",)


def test_a_valid_file_reports_no_problems(tmp_path):
    assert settings.validate(write(tmp_path, BASE)) == []


def test_cli_show_prints_the_components(tmp_path, capsys):
    good = write(tmp_path, BASE)
    assert config_cli.main(["show", str(good)]) == 0

    out = capsys.readouterr().out
    assert "kyc_worker [agent]" in out
    assert "names registry: (not set" in out
    assert "entrypoints: -" in out


def test_rules_are_validated(tmp_path):
    good = BASE + """guardrails:
  pdpl_input_screen:
    policy_id: PDPL-IN-001
    blocks_run: true
    deny_when: {field: flagged, equals: true}
documents:
  emirates_id_upload:
    document_type: emirates_id
    status_field: status
"""
    assert settings.validate(write(tmp_path, good)) == []

    bad = BASE + """guardrails:
  g1: {policy_id: P, deny_when: [not, a, mapping]}
  g2: {policy_id: P, deny_when: {field: f, eqals: true}}
  g3: {policy_id: P, deny_when: {equals: true}}
  g4: {policy_id: P, deny_when: {field: f, equals: 1, present: true}}
documents:
  d1: {document_type: x, status_field: [1]}
"""
    problems = settings.validate(write(tmp_path, bad, name="bad-rules.yaml"))
    joined = " | ".join(problems)

    assert "deny_when: a rule must be a mapping" in joined
    assert "eqals" in joined and "did you mean 'equals'" in joined
    assert "'field' is required" in joined
    assert "exactly one condition is required" in joined
    assert "status_field: must be a field name" in joined


def test_a_secret_inside_a_component_is_refused(tmp_path):
    text = BASE.replace("    dependency: core-banking", "    dependency: core-banking\n    api_key: abc")
    problems = settings.validate(write(tmp_path, text, name="component-secret.yaml"))
    assert any("tools.fetch_customer_profile.api_key: secrets must not be" in p for p in problems)


def test_flat_sections_must_be_mappings(tmp_path):
    problems = settings.validate(write(tmp_path, "schema_version: 1\napplication: []\n"))
    assert any("application: must be a mapping" in p for p in problems)


def test_default_attributes_are_checked(tmp_path):
    problems = settings.validate(write(tmp_path, "schema_version: 1\ndefaults: {tool: {nonsense: 1}}\n"))
    assert any("defaults.tool.nonsense: unknown attribute" in p for p in problems)


def test_a_set_variable_is_used(tmp_path):
    text = BASE.replace("environment: dev", "environment: ${DEPLOY_ENV}")
    catalogue = settings.load(write(tmp_path, text, name="env.yaml"), environ={"DEPLOY_ENV": "uat"})
    assert catalogue.application["environment"] == "uat"


def test_lookup_helpers(tmp_path):
    catalogue = settings.load(write(tmp_path, BASE))

    assert catalogue.get("kyc_worker").kind == "agent"
    assert catalogue.get("missing") is None
    assert [component.name for component in catalogue.of_kind("tool")] == ["fetch_customer_profile"]


PROJECT_CODE = '''import gernas

@gernas.trace
def kyc_worker(application):
    return fetch_customer_profle(application)

@gernas.trace("fetch_customer_profle")
def fetch_customer_profle(application):
    return {}

@gernas.trace_tool("legacy", tool_type="api")  # removed form: config check must report it
def legacy():
    return {}
'''


def test_cli_check_finds_names_missing_from_the_file_and_unused_entries(tmp_path, capsys):
    write(tmp_path, BASE)
    (tmp_path / "app.py").write_text(PROJECT_CODE, encoding="utf-8")

    assert config_cli.main(["check", str(tmp_path)]) == 1
    captured = capsys.readouterr()
    assert "'fetch_customer_profle' is not in gernas.yaml (did you mean 'fetch_customer_profile'?)" in captured.err
    assert "app.py:8" in captured.err
    assert "'load_session' is declared but no @gernas.trace uses it" in captured.out
    assert "app.py:12: @gernas.trace_tool was removed" in captured.err
    assert "use @gernas.trace and put 'legacy' under `tools:` in gernas.yaml" in captured.err


def test_cli_check_enforces_the_names_registry(tmp_path):
    names = tmp_path / "names.yaml"
    names.write_text("names: [kyc_worker]\n", encoding="utf-8")
    write(tmp_path, BASE + f"names: {{registry: {names.as_posix()}}}\n")
    report = config_cli.check(str(tmp_path))
    assert any("'reasoning' is not in the approved names registry" in e for e in report["errors"])


def test_cli_check_fails_on_a_file_the_instrumentation_left_unimportable(tmp_path):
    write(tmp_path, BASE)
    (tmp_path / "future.py").write_text(
        "import gernas\nfrom __future__ import annotations\n\n\n@gernas.trace\ndef reasoning():\n    pass\n",
        encoding="utf-8",
    )
    (tmp_path / "noimport.py").write_text(
        "from x import gernas_telemetry\n\n\n@gernas.trace\ndef kyc_worker():\n    pass\n", encoding="utf-8"
    )
    errors = config_cli.check(str(tmp_path))["errors"]
    assert any(e.startswith("future.py: line 2: from __future__ imports must occur") for e in errors)
    assert any(e.startswith("noimport.py: line 4: uses gernas without `import gernas`") for e in errors)


def test_cli_check_warns_when_one_bare_name_is_decorated_in_several_files(tmp_path):
    write(tmp_path, BASE + "use_cases:\n  main: {}\n")
    for name in ("a.py", "b.py"):
        (tmp_path / name).write_text("import gernas\n\n\n@gernas.trace\ndef main():\n    pass\n", encoding="utf-8")
    warnings = config_cli.check(str(tmp_path))["warnings"]
    assert any(w.startswith("'main' is decorated in 2 files (a.py:5, b.py:5)") for w in warnings)


def test_cli_explain_shows_every_value_and_its_source(tmp_path, capsys):
    path = write(tmp_path, BASE + "defaults:\n  tool: {dependency: shared}\n")
    assert config_cli.main(["explain", "fetch_customer_profile", "--config", str(path)]) == 0
    out = capsys.readouterr().out
    assert "fetch_customer_profile -> tool.call  [tool]" in out
    assert "tool_type: 'api'   <- tools.fetch_customer_profile" in out
    assert config_cli.main(["explain", "kyc_workr", "--config", str(path)]) == 1


def test_cli_init_writes_a_valid_starter_file(tmp_path, capsys):
    from gernas.cli import init as init_cli

    (tmp_path / "app.py").write_text(
        "import gernas\n\n@gernas.trace\ndef kyc_agent():\n    pass\n\n"
        "@gernas.trace\ndef fetch_profile_api():\n    pass\n\n@gernas.trace\ndef handle_message(m):\n    pass\n",
        encoding="utf-8",
    )
    assert init_cli.main([str(tmp_path)]) == 0
    created = tmp_path / "gernas.yaml"
    catalogue = settings.load(created, environ={})
    assert catalogue.kind_of("kyc_agent") == "agent"
    assert catalogue.kind_of("fetch_profile_api") == "tool"
    assert catalogue.kind_of("handle_message") == "use_case"
    assert init_cli.main([str(tmp_path)]) == 1  # never overwrites without --force


def test_doctor_reads_the_config_file(tmp_path, monkeypatch):
    from gernas.cli import doctor

    for key in ("GERNAS_SERVICE_NAME", "GERNAS_CONFIG_PATH"):
        monkeypatch.delenv(key, raising=False)
    cfg, source = doctor._config(str(write(tmp_path, BASE)))
    assert cfg.service_name == "onboarding-api"
    assert source.endswith("gernas.yaml")
    settings.set_catalogue(None)


def test_request_defaults_apply_to_use_cases(tmp_path):
    text = BASE + "request: {channel: mobile}\nuse_cases:\n  handle: {request_type: onboarding}\n"
    catalogue = settings.load(write(tmp_path, text))
    assert catalogue.merged("handle") == {"channel": "mobile", "request_type": "onboarding"}
    assert "channel" not in catalogue.merged("fetch_customer_profile")
