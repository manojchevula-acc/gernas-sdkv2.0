"""Exporter abstraction (Blueprint §1): OTLP to the Collector or JSONL / console / off.

When enabled, Opik is a direct span destination alongside the configured local sink.
Keep the Collector Opik pipeline disabled for those same spans to avoid duplicates.
"""

from __future__ import annotations

import json
import logging
import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from opentelemetry.sdk.metrics.export import ConsoleMetricExporter, MetricExporter, MetricExportResult
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SpanExporter, SpanExportResult

from gernas.attributes import Ctx
from gernas.config import GernasConfig

_jsonl_lock = threading.Lock()
_log = logging.getLogger(__name__)


class _JsonlStream:
    def __init__(self, path: str) -> None:
        self._path = Path(path).expanduser().resolve()
        self._path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, value: str) -> None:
        with _jsonl_lock, self._path.open("a", encoding="utf-8") as stream:
            stream.write(value)

    def flush(self) -> None:
        pass


def _jsonl_record(signal: str, payload: Any) -> str:
    return json.dumps({"signal": signal, "data": json.loads(payload.to_json(indent=None))}) + "\n"


class NoOpSpanExporter(SpanExporter):
    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        pass


class NoOpMetricExporter(MetricExporter):
    def export(self, metrics_data: Any, timeout_millis: float = 10_000, **kwargs: Any) -> MetricExportResult:
        return MetricExportResult.SUCCESS

    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        return True

    def shutdown(self, timeout_millis: float = 30_000, **kwargs: Any) -> None:
        pass


class _NoOpLogExporter:
    def export(self, batch: Sequence[Any]) -> Any:
        from opentelemetry.sdk._logs.export import LogExportResult

        return LogExportResult.SUCCESS

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return True

    def shutdown(self) -> None:
        pass


def _headers(cfg: GernasConfig) -> dict[str, str] | None:
    headers = {"authorization": f"Bearer {cfg.otlp_api_key}"} if cfg.otlp_api_key else {}
    headers.update(dict(cfg.otlp_headers))
    return headers or None


def _insecure(cfg: GernasConfig) -> bool:
    return cfg.otlp_endpoint.startswith("http://") or "://" not in cfg.otlp_endpoint


def _http_url(cfg: GernasConfig, signal: str) -> str:
    base = cfg.otlp_endpoint.rstrip("/")
    if base.endswith(f"/v1/{signal}"):
        return base
    if base.endswith(":4317"):
        base = base[: -len("4317")] + "4318"
    return f"{base}/v1/{signal}"


def _opik_trace_url(cfg: GernasConfig) -> str:
    base = cfg.opik_site_url.rstrip("/")
    if base.endswith("/v1/traces"):
        return base
    if base.endswith("/api/v1/private/otel"):
        return f"{base}/v1/traces"
    return f"{base}/api/v1/private/otel/v1/traces"


_truststore_warned = False


def _enable_windows_truststore() -> None:
    """Verify TLS against the OS trust store on Windows.

    A corporate build carries the FAB issuing CA in the Windows store, but not in
    ``certifi``. Without this, an OTLP endpoint signed by the FAB chain fails with
    "unable to get local issuer certificate" - the server sends only its leaf, so
    the intermediate is never in the handshake to bridge the gap.

    Every OTLP exporter calls this, not just the Opik one: the APIM edge is signed
    by the same chain. Idempotent, and a no-op off Windows.
    """
    global _truststore_warned
    if sys.platform != "win32":
        return
    try:
        import truststore
    except ImportError:  # pragma: no cover - Windows without the optional dependency
        if _truststore_warned:  # every exporter calls this; once per process is enough
            return
        _truststore_warned = True
        _log.warning(
            "truststore is not installed; TLS will verify against certifi only. "
            "Install truststore or set REQUESTS_CA_BUNDLE to a bundle containing the FAB CA."
        )
        return
    truststore.inject_into_ssl()


def _tls_setup(cfg: GernasConfig) -> None:
    """Use the OS trust store, but only when something leaves the machine over TLS.

    A laptop writing logs/telemetry.jsonl makes no TLS connection, so it should not be
    warned about a missing CA bundle.
    """
    if cfg.exporter == "otlp" or getattr(cfg, "opik_enabled", False):
        _enable_windows_truststore()


class _MultiSpanExporter(SpanExporter):
    def __init__(self, exporters: Sequence[SpanExporter]) -> None:
        self._exporters = exporters

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        succeeded = False
        for exporter in self._exporters:
            try:
                result = exporter.export(spans)
                if result is SpanExportResult.SUCCESS:
                    succeeded = True
                else:
                    _log.warning("span export failed for %s", type(exporter).__name__)
            except Exception as exc:  # noqa: BLE001
                _log.warning("span export failed for %s: %s", type(exporter).__name__, exc)
        return SpanExportResult.SUCCESS if succeeded else SpanExportResult.FAILURE

    def shutdown(self) -> None:
        for exporter in self._exporters:
            try:
                exporter.shutdown()
            except Exception:  # noqa: BLE001
                pass


def _opik_span_exporter(cfg: GernasConfig) -> SpanExporter:
    # build_span_exporter enables the OS trust store before either exporter is built,
    # so this one is covered too and must not enable it a second time.
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    return _OpikThreadSpanExporter(
        OTLPSpanExporter(
            endpoint=_opik_trace_url(cfg),
            headers={
                "Authorization": cfg.opik_api_key,
                "Comet-Workspace": cfg.opik_workspace_name,
                **({"projectName": cfg.opik_project_name} if cfg.opik_project_name else {}),
            },
            timeout=cfg.otlp_timeout_s,
        )
    )


class _OpikThreadSpanExporter(SpanExporter):
    def __init__(self, exporter: SpanExporter) -> None:
        self._exporter = exporter

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        from opentelemetry.sdk.trace import ReadableSpan as Span

        opik_spans = []
        for span in spans:
            attributes = dict(span.attributes or {})
            session_id = attributes.get(Ctx.SESSION_ID)
            if session_id:
                attributes["thread_id"] = session_id
            opik_spans.append(
                Span(
                    name=span.name,
                    context=span.context,
                    parent=span.parent,
                    resource=span.resource,
                    attributes=attributes,
                    events=span.events,
                    links=span.links,
                    kind=span.kind,
                    status=span.status,
                    start_time=span.start_time,
                    end_time=span.end_time,
                    instrumentation_scope=span.instrumentation_scope,
                )
            )
        return self._exporter.export(opik_spans)

    def shutdown(self) -> None:
        self._exporter.shutdown()


def build_span_exporter(cfg: GernasConfig) -> SpanExporter:
    _tls_setup(cfg)
    if cfg.exporter == "jsonl":
        exporter: SpanExporter = ConsoleSpanExporter(
            out=_JsonlStream(cfg.jsonl_path), formatter=lambda span: _jsonl_record("span", span)
        )
    elif cfg.exporter == "off":
        exporter = NoOpSpanExporter()
    elif cfg.exporter == "console":
        exporter = ConsoleSpanExporter()
    elif cfg.otlp_transport == "http":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        exporter = OTLPSpanExporter(
            endpoint=_http_url(cfg, "traces"), headers=_headers(cfg), timeout=cfg.otlp_timeout_s
        )
    else:
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter as GrpcSpanExporter

        exporter = GrpcSpanExporter(
            endpoint=cfg.otlp_endpoint, insecure=_insecure(cfg), headers=_headers(cfg), timeout=cfg.otlp_timeout_s
        )
    if cfg.opik_enabled:
        return _MultiSpanExporter((exporter, _opik_span_exporter(cfg)))
    return exporter


def build_metric_exporter(cfg: GernasConfig) -> MetricExporter:
    _tls_setup(cfg)
    if cfg.exporter == "jsonl":
        return ConsoleMetricExporter(
            out=_JsonlStream(cfg.jsonl_path), formatter=lambda data: _jsonl_record("metrics", data)
        )
    if cfg.exporter == "off":
        return NoOpMetricExporter()
    if cfg.exporter == "console":
        return ConsoleMetricExporter()
    if cfg.otlp_transport == "http":
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter

        return OTLPMetricExporter(endpoint=_http_url(cfg, "metrics"), headers=_headers(cfg), timeout=cfg.otlp_timeout_s)
    from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter as GrpcMetricExporter

    return GrpcMetricExporter(
        endpoint=cfg.otlp_endpoint, insecure=_insecure(cfg), headers=_headers(cfg), timeout=cfg.otlp_timeout_s
    )


def build_log_exporter(cfg: GernasConfig) -> Any:
    _tls_setup(cfg)
    if cfg.exporter == "off":
        return _NoOpLogExporter()
    if cfg.exporter in ("console", "jsonl"):
        try:
            from opentelemetry.sdk._logs.export import ConsoleLogRecordExporter
        except ImportError:  # opentelemetry-sdk < 1.39
            from opentelemetry.sdk._logs.export import ConsoleLogExporter as ConsoleLogRecordExporter

        if cfg.exporter == "jsonl":
            return ConsoleLogRecordExporter(
                out=_JsonlStream(cfg.jsonl_path), formatter=lambda record: _jsonl_record("log", record)
            )
        return ConsoleLogRecordExporter()
    if cfg.otlp_transport == "http":
        from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter

        return OTLPLogExporter(endpoint=_http_url(cfg, "logs"), headers=_headers(cfg), timeout=cfg.otlp_timeout_s)
    from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter as GrpcLogExporter

    return GrpcLogExporter(
        endpoint=cfg.otlp_endpoint, insecure=_insecure(cfg), headers=_headers(cfg), timeout=cfg.otlp_timeout_s
    )
