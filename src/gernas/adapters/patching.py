"""Automatic tracing for the LLM client libraries — no decorator required.

``patch_llm_clients()`` wraps the client methods the use cases actually call, so a
model call inside *or* outside an agent run becomes an ``llm.call`` (or
``embedding.create``) span carrying the envelope, the active run's ids, the
provider, the model, the tokens and the estimated cost.

GERNAS owns every line of this patch: no ``opentelemetry-instrumentation-*``
package is involved (engineering principle 1). The rules it follows:

* the patch never raises into the application — a failure to wrap a client is a
  warning once, and the client keeps working untraced;
* a library whose version is older than the tested minimum is skipped with one
  warning, not patched on faith;
* a call already inside a GERNAS model span is not wrapped again, so the
  decorator and the patch never produce two spans for one call;
* prompts, completions, tool arguments and results are never read.

Supported today: Azure OpenAI and OpenAI (chat completions, the Responses API, their
``parse()`` structured-output forms and embeddings, sync and async), Anthropic (messages,
sync and async) and Bedrock ``Converse`` and ``InvokeModel``. Not covered: the
``.stream()`` context-manager helpers (``create(stream=True)`` is). ``model_id`` is the model
the provider says served the call (``gpt-4o-2024-08-06``); the model or Azure deployment the
code asked for is kept in ``deployment_id``. Streaming responses are wrapped in a proxy that keeps the span
open until the stream is exhausted, closed or leaves its ``with`` block, and
records time to first token and tokens per second.

**Streaming and the proxy.** The wrapper returns a proxy object that delegates
every attribute to the provider's stream, so ``isinstance`` checks against the
provider's own class do not hold — use duck typing. ``__iter__`` / ``__aiter__``,
``close`` / ``aclose`` and the context-manager protocol all still work.
"""

from __future__ import annotations

import functools
import io
import json
import logging
import time
from collections.abc import Iterable, Sequence
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode

from gernas import content
from gernas.attributes import Ctx, SpanName
from gernas.decorators._core import get_field as _get_field
from gernas.decorators._core import stamp_context, stamp_outcome
from gernas.decorators.llm import extract_stop_reason, extract_usage, record_usage
from gernas.run_state import current_run
from gernas.tracer import get_tracer, safe_set

_log = logging.getLogger("gernas")

#: providers ``patch_llm_clients`` knows how to wrap
PROVIDERS: tuple[str, ...] = ("azure_openai", "openai", "anthropic", "bedrock")

#: oldest client version each patch has been tested against (major.minor)
_MINIMUM: dict[str, tuple[int, int]] = {
    "openai": (1, 0),
    "anthropic": (0, 20),
    "botocore": (1, 26),
}

_patched: set[str] = set()
_warned: set[str] = set()

#: operations whose spans must not be wrapped a second time by the patch
_MODEL_OPS = (SpanName.LLM, SpanName.EMBEDDING)


def _warn_once(key: str, message: str) -> None:
    if key in _warned:
        return
    _warned.add(key)
    _log.warning("gernas: %s", message)


def _version_at_least(installed: str, minimum: tuple[int, int]) -> bool:
    try:
        parts = [int(p) for p in str(installed).split(".")[:2]]
    except (TypeError, ValueError):
        return False
    return tuple(parts) >= minimum


def _current_model_op() -> str | None:
    """The operation of the current span when it is already a GERNAS model span."""
    span = trace.get_current_span()
    attributes = getattr(span, "attributes", None) or {}
    operation = attributes.get(Ctx.OPERATION)
    return operation if operation in _MODEL_OPS else None


def _openai_provider(resource: Any, default: str) -> str:
    """``azure_openai`` when the resource belongs to an ``AzureOpenAI`` / ``AsyncAzureOpenAI`` client."""
    if default != "openai":
        return default
    try:
        client = getattr(resource, "_client", None)
        for cls in type(client).__mro__:
            if cls.__name__ in ("AzureOpenAI", "AsyncAzureOpenAI", "BaseAzureClient"):
                return "azure_openai"
    except Exception:  # noqa: BLE001
        pass
    return default


def _start(operation: str, provider: str, model: Any) -> Any:
    span = get_tracer().start_span(operation, kind=SpanKind.CLIENT)
    stamp_context(span, operation)
    safe_set(span, Ctx.PROVIDER, provider)
    # until the response names the model that served it, the requested one is all there is
    safe_set(span, Ctx.MODEL_ID, None if model is None else str(model))
    if model is not None and provider in ("azure_openai", "openai"):
        # Azure OpenAI's ``model`` argument is the deployment name; OpenAI's may be an alias
        # (``gpt-4o``) of the dated model that answers. Either way: what the code asked for.
        safe_set(span, Ctx.DEPLOYMENT_ID, str(model))
    run = current_run()
    if run is not None:  # a model call is a step of the run, as with an llms: entry
        run.record_step()
    return span


def _record_request(span: Any, operation: str, params: Any) -> None:
    """Content of a model request (privacy.capture_content): system, messages / input, scrubbed.

    OpenAI / Azure chat ``messages``; Responses ``input`` + ``instructions``; Anthropic
    ``system`` + ``messages``; Bedrock Converse ``system`` + ``messages`` and InvokeModel
    ``body``; embeddings ``input``.
    """
    if not content.enabled() or not isinstance(params, dict):
        return
    try:
        if operation != SpanName.LLM:
            content.record(span, Ctx.INPUT, params.get("input"))
            return
        body = params.get("body")
        if body is not None and params.get("messages") is None:  # Bedrock InvokeModel
            try:
                params = json.loads(body.decode("utf-8") if isinstance(body, bytes | bytearray) else body)
            except (ValueError, UnicodeDecodeError, AttributeError):
                params = {}
            if not isinstance(params, dict):
                params = {}
        system = content.system_instructions(params.get("system") or params.get("instructions"))
        if system:
            content.record(span, content.SYSTEM_INSTRUCTIONS, system)
        sent = params.get("messages")
        if sent is None:
            sent = params.get("input") if params.get("input") is not None else params.get("prompt")
        found = content.messages(sent)
        if found:
            content.record(span, content.INPUT_MESSAGES, found)
        elif sent is not None:
            content.record(span, Ctx.INPUT, sent)
    except Exception:  # noqa: BLE001 - telemetry must never break the application
        pass


def _record_response(span: Any, operation: str, result: Any) -> None:
    """Content of a model response: ``gen_ai.output.messages`` (embedding vectors are never content)."""
    if operation != SpanName.LLM or result is None or not content.enabled():
        return
    try:
        content.record_many(span, content.model_output(result))
    except Exception:  # noqa: BLE001
        pass


def _served_model(result: Any) -> str | None:
    """The model the provider reports for a response or stream event (``.model`` / ``.response.model``)."""
    for source in (result, _get_field(result, "response")):
        model = _get_field(source, "model")
        if isinstance(model, str) and model:
            return model
    return None


def _responses_stop_reason(result: Any) -> str | None:
    """Responses API: ``status`` (``completed``), or why an ``incomplete`` response stopped."""
    if _get_field(result, "object") != "response":
        return None
    status = _get_field(result, "status")
    if status == "incomplete":
        reason = _get_field(_get_field(result, "incomplete_details"), "reason")
        return str(reason) if reason else "incomplete"
    return None if status is None else str(status)


def _finish(
    span: Any,
    operation: str,
    provider: str,
    model: Any,
    result: Any,
    exc: BaseException | None,
    usage: tuple[int | None, int | None, int | None] | None = None,
    served: str | None = None,
    record_content: bool = True,
) -> None:
    if exc is None:
        served = served or _served_model(result)
    if served:
        model = served  # the model that answered; what the code asked for is in deployment_id
    try:
        if exc is None:
            usage = extract_usage(result) if usage is None else usage
            if served:
                safe_set(span, Ctx.MODEL_ID, served)
            record_usage(span, provider, None if model is None else str(model), operation, *usage)
            if operation == SpanName.LLM:
                safe_set(span, Ctx.STOP_REASON, extract_stop_reason(result) or _responses_stop_reason(result))
            if record_content:
                _record_response(span, operation, result)
            stamp_outcome(span, None)
            span.set_status(Status(StatusCode.OK))
        else:
            stamp_outcome(span, exc)
            span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
    except Exception:  # noqa: BLE001 - telemetry must never break the application
        pass
    finally:
        _record_call(span, operation, provider, model, exc)
        try:
            span.end()
        except Exception:  # noqa: BLE001
            pass


def _record_call(span: Any, operation: str, provider: str, model: Any, exc: BaseException | None) -> None:
    """``gernas.llm.calls`` + ``gernas.llm.duration`` — the same metrics an ``llms:`` entry records."""
    try:
        from gernas._metrics import record
        from gernas.attributes import Metric
        from gernas.run_state import error_category

        started = getattr(span, "start_time", None)
        duration = round((time.time_ns() - started) / 1e6, 3) if isinstance(started, int) else None
        record(
            Metric.LLM_CALLS,
            {
                Ctx.PROVIDER: provider,
                Ctx.MODEL_ID: None if model is None else str(model),
                Ctx.OPERATION: operation,
                Ctx.EXECUTION_STATUS: "error" if exc else "ok",
                Ctx.ERROR_CATEGORY: error_category(exc) if exc else None,
            },
            histogram=Metric.LLM_DURATION,
            duration_ms=duration,
        )
    except Exception:  # noqa: BLE001
        pass


def _wrap(original: Any, operation: str, provider: str) -> Any:
    """Wrap one client method; every failure inside the wrapper falls back to the original."""

    @functools.wraps(original)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        if _current_model_op() is not None:
            return original(self, *args, **kwargs)
        model = kwargs.get("model")
        try:
            call_provider = _openai_provider(self, provider)
            span = _start(operation, call_provider, model)
            _record_request(span, operation, kwargs)
        except Exception:  # noqa: BLE001
            return original(self, *args, **kwargs)
        started = time.perf_counter()
        try:
            result = original(self, *args, **kwargs)
        except BaseException as error:
            _finish(span, operation, call_provider, model, None, error)
            raise
        if kwargs.get("stream") and hasattr(result, "__iter__"):
            return _SyncStreamProxy(result, span, operation, call_provider, model, started)
        _finish(span, operation, call_provider, model, result, None)
        return result

    wrapper.__gernas_patched__ = provider  # type: ignore[attr-defined]
    return wrapper


def _wrap_async(original: Any, operation: str, provider: str) -> Any:
    @functools.wraps(original)
    async def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        if _current_model_op() is not None:
            return await original(self, *args, **kwargs)
        model = kwargs.get("model")
        try:
            call_provider = _openai_provider(self, provider)
            span = _start(operation, call_provider, model)
            _record_request(span, operation, kwargs)
        except Exception:  # noqa: BLE001
            return await original(self, *args, **kwargs)
        started = time.perf_counter()
        try:
            result = await original(self, *args, **kwargs)
        except BaseException as error:
            _finish(span, operation, call_provider, model, None, error)
            raise
        if kwargs.get("stream") and hasattr(result, "__aiter__"):
            return _AsyncStreamProxy(result, span, operation, call_provider, model, started)
        _finish(span, operation, call_provider, model, result, None)
        return result

    wrapper.__gernas_patched__ = provider  # type: ignore[attr-defined]
    return wrapper


def _already_patched(method: Any) -> bool:
    return getattr(method, "__gernas_patched__", None) is not None


def _stream_usage(item: Any) -> tuple[int | None, int | None, int | None]:
    """Tokens from one stream chunk, across the provider shapes.

    OpenAI reports usage on the final chunk (only with ``include_usage``); Anthropic
    reports input tokens on ``message_start`` (nested under ``message.usage``) and
    output tokens on ``message_delta``.
    """
    usage = extract_usage(item)
    if any(part is not None for part in usage):
        return usage
    nested = (
        _get_field(_get_field(item, "message"), "usage")  # Anthropic message_start
        or _get_field(_get_field(item, "response"), "usage")  # Responses API response.completed
        or _get_field(item, "usage")
    )
    if nested is None:
        return usage
    return (
        _as_int(_get_field(nested, "input_tokens", "prompt_tokens", "inputTokens")),
        _as_int(_get_field(nested, "output_tokens", "completion_tokens", "outputTokens")),
        None,
    )


def _as_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


class _StreamState:
    """What a stream accumulates: first-chunk latency, the last usage seen, the stop reason."""

    __slots__ = ("closed", "first_ms", "usage", "stop", "served", "texts", "size")

    def __init__(self) -> None:
        self.texts: list[str] | None = [] if content.enabled() else None
        self.size = 0
        self.closed = False
        self.first_ms: float | None = None
        self.usage: tuple[int | None, int | None, int | None] = (None, None, None)
        self.stop: str | None = None
        self.served: str | None = None

    def observe(self, span: Any, item: Any, started: float) -> None:
        if self.first_ms is None:
            self.first_ms = round((time.perf_counter() - started) * 1000.0, 3)
            safe_set(span, Ctx.TTFT_MS, self.first_ms)
        usage = _stream_usage(item)
        if any(part is not None for part in usage):
            self.usage = usage
        reason = extract_stop_reason(item) or _responses_stop_reason(_get_field(item, "response"))
        if reason:
            self.stop = reason
        self.served = _served_model(item) or self.served
        if self.texts is not None and self.size < content.max_chars():
            text = content.stream_text(item)
            if text:
                self.texts.append(text)
                self.size += len(text)

    def finish(
        self, span: Any, operation: str, provider: str, model: Any, started: float, exc: BaseException | None
    ) -> None:
        if self.closed:
            return
        self.closed = True
        if exc is None:
            safe_set(span, Ctx.STOP_REASON, self.stop)
            output = self.usage[1]
            if output and self.first_ms is not None:
                seconds = max((time.perf_counter() - started) - self.first_ms / 1000.0, 1e-3)
                safe_set(span, Ctx.TOKENS_PER_SECOND, round(output / seconds, 3))
            if self.texts:
                content.record(
                    span, content.OUTPUT_MESSAGES, [content.message("".join(self.texts), "assistant", self.stop)]
                )
        _finish(span, operation, provider, model, None, exc, usage=self.usage, served=self.served)


class _SyncStreamProxy:
    """A provider stream that ends its span when it is exhausted, closed or leaves its block."""

    def __init__(self, inner: Any, span: Any, operation: str, provider: str, model: Any, started: float) -> None:
        self._inner = inner
        self._span = span
        self._operation = operation
        self._provider = provider
        self._model = model
        self._started = started
        self._state = _StreamState()
        self._iterator: Any = None

    def __getattr__(self, name: str) -> Any:  # every other attribute is the provider's
        return getattr(self._inner, name)

    def __iter__(self) -> _SyncStreamProxy:
        if self._iterator is None:
            self._iterator = iter(self._inner)
        return self

    def __next__(self) -> Any:
        if self._iterator is None:
            self._iterator = iter(self._inner)
        try:
            item = next(self._iterator)
        except StopIteration:
            self._state.finish(self._span, self._operation, self._provider, self._model, self._started, None)
            raise
        except BaseException as exc:
            self._state.finish(self._span, self._operation, self._provider, self._model, self._started, exc)
            raise
        self._state.observe(self._span, item, self._started)
        return item

    def __enter__(self) -> _SyncStreamProxy:
        enter = getattr(self._inner, "__enter__", None)
        if enter is not None:
            enter()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        try:
            exit_ = getattr(self._inner, "__exit__", None)
            return exit_(exc_type, exc, tb) if exit_ is not None else False
        finally:
            self._state.finish(self._span, self._operation, self._provider, self._model, self._started, exc)

    def close(self) -> None:
        try:
            close = getattr(self._inner, "close", None)
            if close is not None:
                close()
        finally:
            self._state.finish(self._span, self._operation, self._provider, self._model, self._started, None)


class _AsyncStreamProxy:
    """The async twin of :class:`_SyncStreamProxy`."""

    def __init__(self, inner: Any, span: Any, operation: str, provider: str, model: Any, started: float) -> None:
        self._inner = inner
        self._span = span
        self._operation = operation
        self._provider = provider
        self._model = model
        self._started = started
        self._state = _StreamState()
        self._aiterator: Any = None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def __aiter__(self) -> _AsyncStreamProxy:
        if self._aiterator is None:
            self._aiterator = self._inner.__aiter__()
        return self

    async def __anext__(self) -> Any:
        if self._aiterator is None:
            self._aiterator = self._inner.__aiter__()
        try:
            item = await self._aiterator.__anext__()
        except StopAsyncIteration:
            self._state.finish(self._span, self._operation, self._provider, self._model, self._started, None)
            raise
        except BaseException as exc:
            self._state.finish(self._span, self._operation, self._provider, self._model, self._started, exc)
            raise
        self._state.observe(self._span, item, self._started)
        return item

    async def __aenter__(self) -> _AsyncStreamProxy:
        enter = getattr(self._inner, "__aenter__", None)
        if enter is not None:
            await enter()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        try:
            exit_ = getattr(self._inner, "__aexit__", None)
            return await exit_(exc_type, exc, tb) if exit_ is not None else False
        finally:
            self._state.finish(self._span, self._operation, self._provider, self._model, self._started, exc)

    async def aclose(self) -> None:
        try:
            aclose = getattr(self._inner, "aclose", None)
            if aclose is not None:
                await aclose()
        finally:
            self._state.finish(self._span, self._operation, self._provider, self._model, self._started, None)


def _patch_openai() -> bool:
    try:
        import openai
    except ImportError:
        return False
    if not _version_at_least(getattr(openai, "__version__", "0"), _MINIMUM["openai"]):
        _warn_once(
            "openai-version",
            f"openai {getattr(openai, '__version__', '?')} is older than the tested "
            f"{_MINIMUM['openai'][0]}.{_MINIMUM['openai'][1]}; LLM calls are not traced",
        )
        return False

    from openai.resources.chat.completions import AsyncCompletions, Completions
    from openai.resources.embeddings import AsyncEmbeddings, Embeddings

    targets: list[tuple[Any, str, bool]] = [
        (Completions, SpanName.LLM, False),
        (AsyncCompletions, SpanName.LLM, True),
        (Embeddings, SpanName.EMBEDDING, False),
        (AsyncEmbeddings, SpanName.EMBEDDING, True),
    ]
    try:  # the Responses API exists from openai 1.66; an older pinned version simply lacks it
        from openai.resources.responses import AsyncResponses, Responses

        targets += [(Responses, SpanName.LLM, False), (AsyncResponses, SpanName.LLM, True)]
    except ImportError:
        pass
    # Azure OpenAI is the same SDK; the provider is decided per call from the client class.
    # ``parse()`` (structured outputs) posts by itself rather than through ``create()``.
    for cls, operation, is_async in targets:
        for method in ("create", "parse"):
            original = vars(cls).get(method)
            if original is None or _already_patched(original):
                continue
            setattr(cls, method, (_wrap_async if is_async else _wrap)(original, operation, "openai"))
    _patched.update({"openai", "azure_openai"})
    return True


def _patch_anthropic() -> bool:
    try:
        import anthropic
    except ImportError:
        return False
    if not _version_at_least(getattr(anthropic, "__version__", "0"), _MINIMUM["anthropic"]):
        _warn_once(
            "anthropic-version",
            f"anthropic {getattr(anthropic, '__version__', '?')} is older than the tested "
            f"{_MINIMUM['anthropic'][0]}.{_MINIMUM['anthropic'][1]}; LLM calls are not traced",
        )
        return False

    from anthropic.resources.messages import AsyncMessages, Messages

    for cls, is_async in ((Messages, False), (AsyncMessages, True)):
        original = cls.create
        if _already_patched(original):
            continue
        cls.create = (_wrap_async if is_async else _wrap)(original, SpanName.LLM, "anthropic")
    _patched.add("anthropic")
    return True


def _patch_bedrock() -> bool:
    try:
        import botocore
        from botocore.client import BaseClient
    except ImportError:
        return False
    if not _version_at_least(getattr(botocore, "__version__", "0"), _MINIMUM["botocore"]):
        _warn_once(
            "botocore-version",
            f"botocore {getattr(botocore, '__version__', '?')} is older than the tested "
            f"{_MINIMUM['botocore'][0]}.{_MINIMUM['botocore'][1]}; Bedrock calls are not traced",
        )
        return False

    original = BaseClient._make_api_call
    if _already_patched(original):
        return True
    BaseClient._make_api_call = _wrap_make_api_call(original)
    _patched.add("bedrock")
    return True


def _bedrock_usage(result: Any) -> tuple[int | None, int | None, int | None]:
    """Bedrock reports ``inputTokens`` / ``outputTokens`` (camelCase), not the OpenAI names."""
    usage = result.get("usage") if isinstance(result, dict) else None
    if not isinstance(usage, dict):
        return (None, None, None)

    def number(key: str) -> int | None:
        value = usage.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    return (number("inputTokens"), number("outputTokens"), number("cacheReadInputTokens"))


_BEDROCK_OPERATIONS = ("Converse", "InvokeModel")


def _bedrock_invoke_usage(payload: Any) -> tuple[int | None, int | None, int | None]:
    """Tokens from an ``InvokeModel`` response body (Anthropic-style or Titan-style)."""
    if not isinstance(payload, dict):
        return (None, None, None)
    usage = payload.get("usage")
    if isinstance(usage, dict):
        return (
            _as_int(usage.get("input_tokens")),
            _as_int(usage.get("output_tokens")),
            _as_int(usage.get("cache_read_input_tokens")),
        )
    results = payload.get("results")
    output = None
    if isinstance(results, list) and results and isinstance(results[0], dict):
        output = _as_int(results[0].get("tokenCount"))
    return (_as_int(payload.get("inputTextTokenCount")), output, None)


def _replay_invoke_model(result: Any) -> tuple[Any, tuple[int | None, int | None, int | None], Any]:
    """Read the InvokeModel body to count tokens, then hand the caller an identical stream.

    ``InvokeModel`` returns a ``StreamingBody``; reading it for telemetry would consume
    the payload, so it is replaced with a new ``StreamingBody`` over the same bytes. If
    the replay cannot be built, the body is not read at all.
    """
    body = result.get("body") if isinstance(result, dict) else None
    if body is None or not hasattr(body, "read"):
        return result, (None, None, None), None
    try:
        from botocore.response import StreamingBody
    except ImportError:  # pragma: no cover - botocore is present whenever this runs
        return result, (None, None, None), None
    raw = body.read()
    result["body"] = StreamingBody(io.BytesIO(raw), len(raw))
    try:
        payload = json.loads(raw.decode("utf-8") if isinstance(raw, bytes | bytearray) else raw)
    except (ValueError, UnicodeDecodeError):
        return result, (None, None, None), None
    return result, _bedrock_invoke_usage(payload), payload


def _wrap_make_api_call(original: Any) -> Any:
    """Wrap ``botocore``'s single dispatch point for ``Converse`` and ``InvokeModel``."""

    @functools.wraps(original)
    def wrapper(self: Any, operation_name: str, api_params: dict) -> Any:
        if operation_name not in _BEDROCK_OPERATIONS or _current_model_op() is not None:
            return original(self, operation_name, api_params)
        model = (api_params or {}).get("modelId")
        try:
            span = _start(SpanName.LLM, "bedrock", model)
            _record_request(span, SpanName.LLM, api_params)
        except Exception:  # noqa: BLE001
            return original(self, operation_name, api_params)
        try:
            result = original(self, operation_name, api_params)
        except BaseException as error:
            _finish(span, SpanName.LLM, "bedrock", model, None, error)
            raise
        usage = _bedrock_usage(result)
        if operation_name == "InvokeModel":
            result, usage, payload = _replay_invoke_model(result)
            _record_response(span, SpanName.LLM, payload)  # the decoded body, not the stream object
            _finish(span, SpanName.LLM, "bedrock", model, result, None, usage=usage, record_content=False)
        else:
            _finish(span, SpanName.LLM, "bedrock", model, result, None, usage=usage)
        return result

    wrapper.__gernas_patched__ = "bedrock"  # type: ignore[attr-defined]
    return wrapper


_PATCHERS = {
    "openai": _patch_openai,
    "azure_openai": _patch_openai,
    "anthropic": _patch_anthropic,
    "bedrock": _patch_bedrock,
}


def patch_llm_clients(providers: Iterable[str] | None = None) -> list[str]:
    """Patch the model clients in *providers* (default: all supported). Returns what was patched.

    Idempotent: a second call patches nothing twice. A provider whose library is not
    installed is skipped silently (most services use only one); a provider whose
    library is too old, or whose wrapping raises, is skipped with one warning.

    Nothing is left unpatched on purpose: streaming responses are wrapped (see the
    module docstring for what that means for ``isinstance``), and Bedrock
    ``InvokeModel`` is traced by replaying its body.
    """
    wanted: Sequence[str] = list(providers) if providers is not None else list(PROVIDERS)
    done: list[str] = []
    for provider in wanted:
        patcher = _PATCHERS.get(provider)
        if patcher is None:
            _warn_once(f"unknown-provider-{provider}", f"unknown LLM provider {provider!r} in auto.llm_clients")
            continue
        if provider in _patched:
            done.append(provider)
            continue
        try:
            if patcher():
                done.append(provider)
        except Exception as exc:  # noqa: BLE001 - a patch failure must not break start-up
            _warn_once(f"patch-failed-{provider}", f"{provider} could not be patched: {exc}")
    return done


def patched_providers() -> tuple[str, ...]:
    """Providers whose clients are currently wrapped (for tests and diagnostics)."""
    return tuple(sorted(_patched))


__all__ = ["PROVIDERS", "patch_llm_clients", "patched_providers"]
