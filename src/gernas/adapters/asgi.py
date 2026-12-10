"""Pure-ASGI server middleware: inbound context extraction + one SERVER span per request.

Works with Starlette, FastAPI and any ASGI app without depending on them, and —
unlike ``BaseHTTPMiddleware`` — keeps the span open until a streamed (SSE)
response has been fully sent::

    app.add_middleware(GernasASGIMiddleware)          # Starlette / FastAPI
    app = GernasASGIMiddleware(app, channel="a2a")     # any ASGI app
"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from typing import Any

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode

from gernas.attributes import Ctx, SpanName
from gernas.context import extract_context, reset_entry_span, set_entry_span
from gernas.decorators._core import record_exception, stamp_context, stamp_outcome
from gernas.tracer import get_tracer, safe_set

Scope = dict
Receive = Callable[[], Awaitable[dict]]
Send = Callable[[dict], Awaitable[None]]


class _DeferredGernasHandle:
    def __init__(self, factory: Callable[[], Any]) -> None:
        self._factory = factory
        self._handle: Any = None

    def startup(self) -> None:
        if self._handle is None:
            self._handle = self._factory()

    def flush(self) -> None:
        if self._handle is not None:
            self._handle.flush()

    def shutdown(self) -> None:
        if self._handle is not None:
            self._handle.shutdown()
            self._handle = None


class GernasASGIMiddleware:
    def __init__(
        self,
        app: Callable[..., Awaitable[None]],
        *,
        channel: str | None = None,
        exclude_paths: Iterable[str] = ("/health", "/healthz"),
        extract: bool = True,
    ) -> None:
        self.app = app
        self.channel = channel
        self.exclude = tuple(exclude_paths)
        self.extract = extract

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http" or scope.get("path", "").startswith(self.exclude):
            await self.app(scope, receive, send)
            return
        try:
            span, token = self._start(scope)
        except Exception:  # noqa: BLE001 - never break request handling
            await self.app(scope, receive, send)
            return
        entry_token = set_entry_span(span)
        status_holder: dict[str, int] = {}

        async def send_wrapper(message: dict) -> None:
            if message.get("type") == "http.response.start":
                status_holder["status"] = int(message.get("status", 0))
            await send(message)

        exc: BaseException | None = None
        try:
            await self.app(scope, receive, send_wrapper)
        except BaseException as e:
            exc = e
            raise
        finally:
            self._finish(span, scope, status_holder.get("status"), exc)
            reset_entry_span(entry_token)
            otel_context.detach(token)

    def _start(self, scope: Scope) -> tuple[Any, Any]:
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        parent = extract_context(headers) if self.extract else None
        method = scope.get("method", "GET")
        path = scope.get("path", "/")
        span = get_tracer().start_span(f"{method} {path}", context=parent, kind=SpanKind.SERVER)
        token = otel_context.attach(trace.set_span_in_context(span, parent or otel_context.get_current()))
        stamp_context(span, SpanName.HTTP)
        safe_set(span, Ctx.HTTP_METHOD, method)
        safe_set(span, Ctx.HTTP_ROUTE, path)
        safe_set(span, Ctx.CHANNEL, self.channel)
        return span, token

    @staticmethod
    def _route_template(scope: Scope) -> str | None:
        """The route template for ``http.route``, across framework versions.

        Starlette put the matched route on ``scope["route"]``; 0.52 stopped doing that
        and leaves only ``scope["endpoint"]``, so the template is looked up on the app's
        router by endpoint identity. Without this the raw path (``/items/42``) is
        recorded in a field the registry marks as bounded.
        """
        route = scope.get("route")
        if route is not None:
            return getattr(route, "path", None) or getattr(route, "path_format", None)
        endpoint = scope.get("endpoint")
        routes = getattr(getattr(scope.get("app"), "router", None), "routes", None)
        if endpoint is None or not routes:
            return None
        for candidate in routes:
            if getattr(candidate, "endpoint", None) is endpoint:
                return getattr(candidate, "path", None) or getattr(candidate, "path_format", None)
        return None

    @staticmethod
    def _finish(span: Any, scope: Scope, status: int | None, exc: BaseException | None) -> None:
        try:
            template = GernasASGIMiddleware._route_template(scope)
            if template:
                safe_set(span, Ctx.HTTP_ROUTE, template)
                span.update_name(f"{scope.get('method', 'GET')} {template}")
            if status is not None:
                safe_set(span, Ctx.HTTP_STATUS_CODE, status)
            stamp_outcome(span, exc)
            if exc is not None:
                record_exception(span, exc)
                span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            elif status is not None and status >= 500:
                safe_set(span, Ctx.EXECUTION_STATUS, "error")
                safe_set(span, Ctx.ERROR_CATEGORY, "internal")
                span.set_status(Status(StatusCode.ERROR, f"HTTP {status}"))
        except Exception:  # noqa: BLE001
            pass
        finally:
            span.end()


def _start_sdk(config_path: str | None) -> Any:
    """Start the SDK, publishing the config-file catalogue when one is available."""
    from gernas.settings import CONFIG_PATH_ENV, configure
    from gernas.tracer import init_gernas

    path = config_path or os.environ.get(CONFIG_PATH_ENV)
    if path and os.path.exists(path):
        return configure(path)
    return init_gernas()


def configure_asgi_app(app: Any, *, enabled: bool | None = None, config_path: str | None = None) -> Any:
    """Opt in an ASGI app to Gernas initialization, request spans, and shutdown.

    When *enabled* is omitted, ``GERNAS_ENABLED=true`` enables instrumentation.
    Enabled apps must also provide the mandatory ``GERNAS_*`` identity/exporter
    configuration; invalid configuration fails during app setup.

    ``config_path`` (or ``GERNAS_CONFIG_PATH``) points at the app's ``gernas-telemetry.yaml``: it
    is loaded at startup so ``@gernas.trace`` can resolve a function's kind. When the
    file is absent the app still starts, exactly as before.
    """
    if enabled is None:
        enabled = os.getenv("GERNAS_ENABLED", "").strip().lower() == "true"
    if not enabled:
        return None

    from gernas.tracer import init_gernas

    runtime = _DeferredGernasHandle(lambda: _start_sdk(config_path))
    app.add_middleware(GernasASGIMiddleware)
    router = getattr(app, "router", None)
    original_lifespan = getattr(router, "lifespan_context", None)
    if router is not None and original_lifespan is not None:
        @asynccontextmanager
        async def gernas_lifespan(instance: Any):
            runtime.startup()
            try:
                async with original_lifespan(instance) as state:
                    yield state
            finally:
                runtime.flush()
                runtime.shutdown()

        router.lifespan_context = gernas_lifespan
    else:
        app.add_event_handler("startup", runtime.startup)
        app.add_event_handler("shutdown", runtime.flush)
        app.add_event_handler("shutdown", runtime.shutdown)
    return runtime
