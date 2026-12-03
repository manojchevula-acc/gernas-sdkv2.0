"""Configuration: mandatory identity is validated, never invented; values come from GERNAS_* only."""

from __future__ import annotations

import json

import pytest

from gernas.attributes import Ctx
from gernas.config import GernasConfig, GernasConfigError

from conftest import IDENTITY, run_python


def _env(**overrides):
    env = {**IDENTITY, "GERNAS_EXPORTER": "off", **overrides}
    return {k: v for k, v in env.items() if v is not None}


def test_from_env_reads_identity_and_defaults():
    cfg = GernasConfig.from_env(environ=_env(GERNAS_SERVICE_VERSION="1.2.3"))
    assert (cfg.service_name, cfg.use_case_id, cfg.application_id, cfg.business_domain, cfg.environment) == (
        "svc",
        "UC-1",
        "app-1",
        "retail_banking",
        "dev",
    )
    assert cfg.agent_version == "1.2.3"  # defaults to the service version
    assert cfg.envelope == {
        Ctx.BUSINESS_DOMAIN: "retail_banking",
        Ctx.USE_CASE_ID: "UC-1",
        Ctx.APPLICATION_ID: "app-1",
        Ctx.ENVIRONMENT: "dev",
    }


@pytest.mark.parametrize("missing", list(IDENTITY))
def test_each_mandatory_identity_variable_is_enforced(missing):
    with pytest.raises(GernasConfigError, match=missing):
        GernasConfig.from_env(environ=_env(**{missing: None}))


def test_all_missing_variables_are_named_at_once():
    with pytest.raises(GernasConfigError) as err:
        GernasConfig.from_env(environ={"GERNAS_EXPORTER": "off"})
    for name in IDENTITY:
        assert name in str(err.value)


def test_service_name_argument_overrides_env():
    assert GernasConfig.from_env("other", environ=_env()).service_name == "other"


def test_otlp_requires_an_endpoint():
    with pytest.raises(GernasConfigError, match="GERNAS_OTLP_ENDPOINT"):
        GernasConfig.from_env(environ=_env(GERNAS_EXPORTER="otlp"))
    cfg = GernasConfig.from_env(environ=_env(GERNAS_EXPORTER=None, GERNAS_OTLP_ENDPOINT="http://127.0.0.1:4317"))
    assert cfg.exporter == "otlp"


def test_jsonl_exports_all_signals_without_a_collector(tmp_path):
    path = tmp_path / "nested" / "telemetry.jsonl"
    code = r"""
import json, logging
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import gernas
from gernas.tracer import get_tracer
from opentelemetry import metrics

def no_network(*args, **kwargs):
    raise AssertionError("JSONL must not create an OTLP exporter")

with patch('opentelemetry.exporter.otlp.proto.grpc.trace_exporter.OTLPSpanExporter', no_network), \
     patch('opentelemetry.exporter.otlp.proto.grpc.metric_exporter.OTLPMetricExporter', no_network), \
     patch('opentelemetry.exporter.otlp.proto.grpc._log_exporter.OTLPLogExporter', no_network):
    handle = gernas.init_gernas()
    tracer = get_tracer()
    with tracer.start_as_current_span('root'):
        with tracer.start_as_current_span('child'):
            pass
    def record(index):
        with tracer.start_as_current_span('worker'):
            logging.getLogger('gernas.local').warning('local record %s', index)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(record, range(20)))
    metrics.get_meter('local').create_counter('local_counter').add(7)
    assert handle.flush()
    handle.shutdown()
"""
    env = _env(GERNAS_EXPORTER="jsonl", GERNAS_JSONL_PATH=str(path))
    for _ in range(2):
        result = run_python(code, env=env)
        assert result.returncode == 0, result.stderr
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert {record["signal"] for record in records} == {"span", "metrics", "log"}
    spans = [record["data"] for record in records if record["signal"] == "span"]
    assert len(spans) == 44
    roots = {span["context"]["span_id"]: span for span in spans if span["name"] == "root"}
    for child in (span for span in spans if span["name"] == "child"):
        assert child["context"]["trace_id"] == roots[child["parent_id"]]["context"]["trace_id"]
    assert len([record for record in records if record["signal"] == "log"]) == 40
    metric_data = [record["data"] for record in records if record["signal"] == "metrics"]
    assert any(
        metric["name"] == "local_counter" and metric["data"]["data_points"][0]["value"] == 7
        for data in metric_data
        for resource in data["resource_metrics"]
        for scope in resource["scope_metrics"]
        for metric in scope["metrics"]
    )


def test_jsonl_configuration_defaults_and_path():
    cfg = GernasConfig.from_env(environ=_env(GERNAS_EXPORTER="jsonl"))
    assert cfg.jsonl_path == "logs/telemetry.jsonl"
    cfg = GernasConfig.from_env(environ=_env(GERNAS_EXPORTER="jsonl", GERNAS_JSONL_PATH="custom.jsonl"))
    assert cfg.jsonl_path == "custom.jsonl"


def test_opik_configuration_requires_credentials_and_workspace():
    with pytest.raises(GernasConfigError, match="OPIK_API_KEY, OPIK_SITE_URL, OPIK_WORKSPACE_NAME"):
        GernasConfig.from_env(environ=_env(OPIK_ENABLED="true"))

    cfg = GernasConfig.from_env(
        environ=_env(
            GERNAS_EXPORTER="jsonl",
            OPIK_ENABLED="true",
            OPIK_API_KEY="test-key",
            OPIK_SITE_URL="https://opik.example/opik/",
            OPIK_WORKSPACE_NAME="workspace",
        )
    )
    assert cfg.opik_enabled is True
    assert cfg.opik_site_url == "https://opik.example/opik"
    assert cfg.opik_workspace_name == "workspace"


def test_opik_direct_export_rejects_collector_exporter():
    with pytest.raises(GernasConfigError, match="avoid duplicating Opik export through the Collector"):
        GernasConfig.from_env(
            environ=_env(
                GERNAS_EXPORTER="otlp",
                GERNAS_OTLP_ENDPOINT="http://127.0.0.1:4317",
                OPIK_ENABLED="true",
                OPIK_API_KEY="test-key",
                OPIK_SITE_URL="https://opik.example/opik",
                OPIK_WORKSPACE_NAME="workspace",
            )
        )


def test_windows_truststore_is_enabled_only_on_windows():
    from types import SimpleNamespace
    from unittest.mock import patch

    from gernas.exporters import _enable_windows_truststore

    calls = []
    truststore = SimpleNamespace(inject_into_ssl=lambda: calls.append("injected"))
    with patch("gernas.exporters.sys.platform", "win32"), patch.dict("sys.modules", {"truststore": truststore}):
        _enable_windows_truststore()
    assert calls == ["injected"]

    with patch("gernas.exporters.sys.platform", "linux"):
        _enable_windows_truststore()
    assert calls == ["injected"]


def test_jsonl_span_exporter_fans_out_to_opik(tmp_path):
    from unittest.mock import patch

    from gernas.exporters import _MultiSpanExporter, build_span_exporter
    from opentelemetry.sdk.trace import ReadableSpan
    from opentelemetry.sdk.trace.export import SpanExportResult

    cfg = GernasConfig.from_env(
        environ=_env(
            GERNAS_EXPORTER="jsonl",
            GERNAS_JSONL_PATH=str(tmp_path / "telemetry.jsonl"),
            OPIK_ENABLED="true",
            OPIK_API_KEY="test-key",
            OPIK_SITE_URL="https://opik.example/opik",
            OPIK_WORKSPACE_NAME="workspace",
            OPIK_PROJECT_NAME="synthetic-project",
        )
    )
    initialization_order = []
    with patch(
        "gernas.exporters._enable_windows_truststore",
        side_effect=lambda: initialization_order.append("truststore"),
    ), patch("opentelemetry.exporter.otlp.proto.http.trace_exporter.OTLPSpanExporter") as exporter_type:
        exporter_type.return_value.export.return_value = SpanExportResult.SUCCESS
        exporter_type.side_effect = lambda **kwargs: (
            initialization_order.append("exporter") or exporter_type.return_value
        )
        exporter = build_span_exporter(cfg)
        span = ReadableSpan(name="child", attributes={"gernas.session_id": "request-1"})
        assert exporter.export((span,)) is SpanExportResult.SUCCESS

    assert initialization_order == ["truststore", "exporter"]
    assert isinstance(exporter, _MultiSpanExporter)
    exported_span = exporter_type.return_value.export.call_args.args[0][0]
    assert exported_span.attributes["thread_id"] == "request-1"
    assert "thread_id" not in span.attributes
    jsonl_span = json.loads((tmp_path / "telemetry.jsonl").read_text(encoding="utf-8"))["data"]
    assert "thread_id" not in jsonl_span["attributes"]
    exporter_type.return_value.export.return_value = SpanExportResult.FAILURE
    assert exporter.export((span,)) is SpanExportResult.SUCCESS
    exporter_type.assert_called_once_with(
        endpoint="https://opik.example/opik/api/v1/private/otel/v1/traces",
        headers={"Authorization": "test-key", "Comet-Workspace": "workspace", "projectName": "synthetic-project"},
        timeout=10.0,
    )


@pytest.mark.parametrize(
    "var,value",
    [
        ("GERNAS_EXPORTER", "file"),
        ("GERNAS_OTLP_TRANSPORT", "udp"),
        ("GERNAS_SAMPLING_RATE", "2"),
        ("GERNAS_MAX_STEPS", "lots"),
    ],
)
def test_invalid_values_are_rejected(var, value):
    with pytest.raises(GernasConfigError, match=var):
        GernasConfig.from_env(environ=_env(**{var: value}))


def test_pod_is_derived_only_inside_kubernetes():
    assert GernasConfig.from_env(environ=_env(HOSTNAME="laptop")).pod == ""
    cfg = GernasConfig.from_env(environ=_env(HOSTNAME="agent-7f9c", KUBERNETES_SERVICE_HOST="10.0.0.1"))
    assert cfg.pod == "agent-7f9c"
    assert dict(cfg.resource.attributes)[Ctx.POD] == "agent-7f9c"


def test_resource_carries_identity_and_sdk_version():
    res = dict(
        GernasConfig.from_env(environ=_env(GERNAS_CLUSTER="aks-1", GERNAS_REGION="uaenorth")).resource.attributes
    )
    assert res["service.name"] == "svc" and res[Ctx.SDK_VERSION]
    assert res[Ctx.CLUSTER] == "aks-1" and res[Ctx.REGION] == "uaenorth" and Ctx.NAMESPACE not in res


def test_init_fails_loudly_and_decorators_invent_nothing_without_config():
    code = r"""
import json, gernas
from gernas.tracer import get_config
out = {"config": get_config() is None}
try:
    gernas.init_gernas()
except gernas.GernasConfigError as exc:
    out["error"] = str(exc)

@gernas.trace_agent("a", agent_type="worker")
def run():
    return 1
out["result"] = run()
print(json.dumps(out))
"""
    result = run_python(code)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout.strip().splitlines()[-1])
    assert out["config"] is True and "GERNAS_SERVICE_NAME" in out["error"] and out["result"] == 1


def test_init_is_idempotent(sdk):
    import gernas

    assert gernas.init_gernas() is sdk
