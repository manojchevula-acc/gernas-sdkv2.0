"""Automatic context propagation switched on from ``gernas-telemetry.yaml`` ``auto:`` (default on).

* ``threads`` — ``ThreadPoolExecutor.submit`` and ``threading.Thread.start`` run the
  work in a copy of the caller's context (what :func:`gernas.wrap_in_context` does by
  hand), so spans started in a worker thread join the caller's trace and run.
* ``http_clients`` — ``httpx`` and ``requests`` inject W3C ``traceparent`` on every
  outgoing request, like ``event_hooks=sync_event_hooks()`` / ``GernasRequestsSession``
  do by hand. Gernas baggage (session / task / tokenized user) goes only to
  cluster-internal hosts (``*.svc``, ``*.local``, ``*.internal``, single-label names,
  ``localhost``) and never to ``GERNAS_EXTERNAL_HOSTS``; Azure, SaaS and other external
  endpoints receive ``traceparent`` alone.

Every patch is idempotent, never raises into the application, and is skipped with one
warning when the library cannot be patched.

* ``servicebus`` — ``ServiceBusSender.send_messages`` (sync and aio) adds ``traceparent`` /
  baggage to each message's ``application_properties`` (unless already present), so the
  consumer continues the trace with ``context_from``.
* ``asgi`` — Starlette / FastAPI apps get :class:`~gernas.adapters.asgi.GernasASGIMiddleware`
  (one SERVER span per request, the caller's trace continued) when they build their
  middleware stack; the hook is installed at ``import gernas``.
"""

from __future__ import annotations

import contextvars
import functools
import logging
from collections.abc import Iterable
from typing import Any

_log = logging.getLogger("gernas")
_done: set[str] = set()

_MARK = "__gernas_auto__"
#: host suffixes treated as cluster-internal: only these receive Gernas baggage automatically
_INTERNAL_SUFFIXES = (".svc", ".local", ".internal")


def _baggage_allowed(host: str) -> bool:
    """Automatic propagation sends baggage (session / task / tokenized user) only inside the
    cluster; every other host gets ``traceparent`` alone. ``GERNAS_EXTERNAL_HOSTS`` always wins."""
    from gernas.adapters.httpx import _is_external_host

    host = (host or "").lower().rstrip(".")
    if not host or _is_external_host(host):
        return False
    return "." not in host or host == "localhost" or host.endswith(_INTERNAL_SUFFIXES)


def _inject_headers(headers: Any, host: str) -> None:
    try:
        from gernas.context import inject_context

        inject_context(headers)
        if not _baggage_allowed(host):
            headers.pop("baggage", None)
    except Exception:  # noqa: BLE001 - propagation must not break the request
        pass


def _marked(fn: Any) -> bool:
    return getattr(fn, _MARK, False)


def _observe(method: str, host: str, path: str) -> None:
    """An outgoing HTTP call inside a ``tool.call`` names that tool's dependency and operation."""
    try:
        from gernas.decorators.tool import observe_http

        observe_http(str(method or ""), str(host or ""), str(path or ""))
    except Exception:  # noqa: BLE001 - propagation must not break the request
        pass


def _patch_threads() -> bool:
    import concurrent.futures
    import threading

    pool = concurrent.futures.ThreadPoolExecutor
    if not _marked(pool.submit):
        original_submit = pool.submit

        @functools.wraps(original_submit)
        def submit(self: Any, fn: Any, /, *args: Any, **kwargs: Any) -> Any:
            ctx = contextvars.copy_context()
            return original_submit(self, functools.partial(ctx.run, fn), *args, **kwargs)

        setattr(submit, _MARK, True)
        pool.submit = submit  # type: ignore[method-assign]

    thread = threading.Thread
    if not _marked(thread.start):
        original_start = thread.start

        @functools.wraps(original_start)
        def start(self: Any) -> None:
            try:
                ctx = contextvars.copy_context()
                run = self.run
                self.run = lambda: ctx.run(run)  # instance attribute: subclasses' run() is kept
            except Exception:  # noqa: BLE001 - never break thread start
                pass
            original_start(self)

        setattr(start, _MARK, True)
        thread.start = start  # type: ignore[method-assign]
    return True


def _patch_httpx() -> bool:
    try:
        import httpx
    except ImportError:
        return False

    def inject(request: Any) -> None:
        url = getattr(request, "url", None)
        host = getattr(url, "host", "") or ""
        _inject_headers(request.headers, host)
        _observe(getattr(request, "method", ""), host, getattr(url, "path", "") or "")

    if not _marked(httpx.Client.send):
        original = httpx.Client.send

        @functools.wraps(original)
        def send(self: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
            inject(request)
            return original(self, request, *args, **kwargs)

        setattr(send, _MARK, True)
        httpx.Client.send = send  # type: ignore[method-assign]
    if not _marked(httpx.AsyncClient.send):
        original_async = httpx.AsyncClient.send

        @functools.wraps(original_async)
        async def asend(self: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
            inject(request)
            return await original_async(self, request, *args, **kwargs)

        setattr(asend, _MARK, True)
        httpx.AsyncClient.send = asend  # type: ignore[method-assign]
    return True


def _patch_requests() -> bool:
    try:
        import requests
    except ImportError:
        return False
    from urllib.parse import urlsplit

    if _marked(requests.Session.send):
        return True
    original = requests.Session.send

    @functools.wraps(original)
    def send(self: Any, request: Any, **kwargs: Any) -> Any:
        try:
            # a request already carrying traceparent was propagated explicitly
            # (GernasRequestsSession): its headers are left exactly as that adapter set them
            parts = urlsplit(request.url)
            if "traceparent" not in request.headers:
                _inject_headers(request.headers, parts.hostname or "")
            _observe(getattr(request, "method", "") or "", parts.hostname or "", parts.path)
        except Exception:  # noqa: BLE001 - propagation must not break the request
            pass
        return original(self, request, **kwargs)

    setattr(send, _MARK, True)
    requests.Session.send = send  # type: ignore[method-assign]
    return True


_HTTP = {"httpx": _patch_httpx, "requests": _patch_requests}


def _inject_message(message: Any) -> None:
    """Add traceparent / baggage to one ``ServiceBusMessage`` unless it already carries them."""
    try:
        from gernas.context import inject_context

        props = getattr(message, "application_properties", None)
        if props is None:
            props = {}
        if any((k.decode() if isinstance(k, bytes) else str(k)).lower() == "traceparent" for k in props):
            return
        props = dict(props)
        inject_context(props)
        message.application_properties = props
    except Exception:  # noqa: BLE001 - propagation must not break the send
        pass


def _inject_messages(messages: Any) -> None:
    for message in messages if isinstance(messages, (list, tuple)) else [messages]:
        if hasattr(message, "application_properties"):
            _inject_message(message)


def _patch_servicebus() -> bool:
    """``ServiceBusSender.send_messages`` (sync and aio) carries the caller's trace to the consumer."""
    try:
        from azure.servicebus import ServiceBusSender
    except ImportError:
        return False
    if not _marked(ServiceBusSender.send_messages):
        original = ServiceBusSender.send_messages

        @functools.wraps(original)
        def send_messages(self: Any, message: Any, *args: Any, **kwargs: Any) -> Any:
            _inject_messages(message)
            _observe("", str(getattr(self, "entity_name", "") or ""), "")
            return original(self, message, *args, **kwargs)

        setattr(send_messages, _MARK, True)
        ServiceBusSender.send_messages = send_messages  # type: ignore[method-assign]
    try:
        from azure.servicebus.aio import ServiceBusSender as AsyncSender
    except ImportError:
        return True
    if not _marked(AsyncSender.send_messages):
        original_async = AsyncSender.send_messages

        @functools.wraps(original_async)
        async def send_messages_async(self: Any, message: Any, *args: Any, **kwargs: Any) -> Any:
            _inject_messages(message)
            _observe("", str(getattr(self, "entity_name", "") or ""), "")
            return await original_async(self, message, *args, **kwargs)

        setattr(send_messages_async, _MARK, True)
        AsyncSender.send_messages = send_messages_async  # type: ignore[method-assign]
    return True


def install_asgi_hook() -> bool:
    """Give every Starlette / FastAPI app the Gernas request middleware, with no code in the app.

    Installed at ``import gernas`` at no import cost: each framework module is patched now if it
    is already imported, otherwise the moment the application imports it. The middleware is only
    added when the app builds its middleware stack (at startup / first request) **and** the SDK
    has a ``gernas-telemetry.yaml`` (started then if needed) with ``auto.asgi`` not false. An app that
    already added ``GernasASGIMiddleware`` (``configure_asgi_app``) is left as it is.

    FastAPI (>= 0.133) has its own ``build_middleware_stack`` that does not call Starlette's,
    so both classes are patched.
    """
    import os
    import sys

    if os.environ.get("GERNAS_ENABLED", "").strip().lower() == "false":
        return False
    for module_name, patch in _APP_MODULES.items():
        if module_name in sys.modules:
            patch(sys.modules[module_name])
        elif not any(isinstance(f, _ImportHook) and f.target == module_name for f in sys.meta_path):
            sys.meta_path.insert(0, _ImportHook(module_name, patch))
    return True


class _ImportHook:
    """Runs *patch* on a module right after the application imports it (one shot)."""

    def __init__(self, target: str, patch: Any) -> None:
        self.target = target
        self._patch = patch

    def find_spec(self, name: str, path: Any = None, target: Any = None) -> Any:
        if name != self.target:
            return None
        import importlib.util
        import sys

        sys.meta_path.remove(self)  # one shot; also avoids finding ourselves below
        spec = importlib.util.find_spec(name)
        if spec is None or spec.loader is None:
            return spec
        loader = spec.loader
        original_exec = loader.exec_module
        patch = self._patch

        def exec_module(module: Any) -> None:
            original_exec(module)
            try:
                patch(module)
            except Exception:  # noqa: BLE001 - never break the application's import
                pass

        loader.exec_module = exec_module  # type: ignore[method-assign]
        return spec


def _add_middleware(app_object: Any, app: Any) -> Any:
    """The built stack *app*, wrapped in GernasASGIMiddleware when the SDK is configured for it."""
    try:
        from gernas import settings
        from gernas.adapters.asgi import GernasASGIMiddleware

        if isinstance(app, GernasASGIMiddleware):  # already wrapped (a parent class's patch)
            return app
        if any(getattr(m, "cls", None) is GernasASGIMiddleware for m in getattr(app_object, "user_middleware", [])):
            return app
        catalogue = settings.current() or settings.auto_configure()
        if catalogue is None or (catalogue.auto or {}).get("asgi", True) is False:
            return app
        _done.add("asgi")
        return GernasASGIMiddleware(app)
    except Exception as exc:  # noqa: BLE001 - never break the app's start-up
        _log.warning("gernas: request middleware not added: %s", exc)
        return app


def _patch_app_class(cls: Any) -> bool:
    """Wrap ``build_middleware_stack`` where *cls* defines it itself."""
    if "build_middleware_stack" not in vars(cls) or _marked(cls.build_middleware_stack):
        return True
    original = cls.build_middleware_stack

    @functools.wraps(original)
    def build_middleware_stack(self: Any) -> Any:
        return _add_middleware(self, original(self))

    setattr(build_middleware_stack, _MARK, True)
    cls.build_middleware_stack = build_middleware_stack  # type: ignore[method-assign]
    return True


def _patch_starlette(module: Any = None) -> bool:
    if module is None:
        try:
            import starlette.applications as module  # noqa: PLC0415
        except ImportError:
            return False
    return _patch_app_class(module.Starlette)


def _patch_fastapi(module: Any) -> bool:
    return _patch_app_class(module.FastAPI)


#: framework module -> how to patch it (each is patched when it is imported)
_APP_MODULES = {"starlette.applications": _patch_starlette, "fastapi.applications": _patch_fastapi}


def enable(*, threads: bool = True, http_clients: Iterable[str] | None = None, servicebus: bool = True) -> list[str]:
    """Switch on the automatic propagation; returns what is active. Idempotent."""
    wanted: list[tuple[str, Any]] = []
    if threads:
        wanted.append(("threads", _patch_threads))
    for client in http_clients if http_clients is not None else _HTTP:
        patcher = _HTTP.get(client)
        if patcher is not None:
            wanted.append((client, patcher))
    if servicebus:
        wanted.append(("servicebus", _patch_servicebus))
    for name, patcher in wanted:
        if name in _done:
            continue
        try:
            if patcher():
                _done.add(name)
        except Exception as exc:  # noqa: BLE001 - a patch failure must not break start-up
            _log.warning("gernas: automatic %s propagation could not be enabled: %s", name, exc)
    return sorted(_done)


def active() -> tuple[str, ...]:
    return tuple(sorted(_done))


__all__ = ["active", "enable", "install_asgi_hook"]
