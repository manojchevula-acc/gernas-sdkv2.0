"""Content capture — prompts, inputs and outputs on spans, always scrubbed first.

Off by default. ``privacy.capture_content: true`` in gernas-telemetry.yaml (or
``GERNAS_CAPTURE_CONTENT=true``) switches it on; ``@gernas.trace(capture_content=False)``
keeps one function out.

Keys (the OTel GenAI semantic conventions where they exist):

* ``gen_ai.system_instructions`` / ``gen_ai.input.messages`` / ``gen_ai.output.messages`` —
  model calls and agents, as OTel message JSON ``[{role, parts: [{type, content}]}]``;
* ``gen_ai.tool.call.arguments`` / ``gen_ai.tool.call.result`` — tool calls;
* ``gernas.input`` / ``gernas.output`` — every other span (use case, retrieval, memory, …).

Every value goes through one pipeline, in this order:

1. normalise — provider messages to OTel messages; binary data to ``{type: blob, size}``;
2. scrub — walk the structure: values under a sensitive field name (password, token, iban,
   account number, … plus ``privacy.mask_keys``) become ``[REDACTED]``; every string goes
   through :func:`gernas.utils.sanitizer.scrub_pii` (secrets, Emirates ID, IBAN, cards,
   email, phone, account numbers);
3. encode — JSON, then truncated to ``privacy.max_content_chars``. Scrubbing always comes
   before truncation, so a cut can never leave half a card number unmatched.

The value is then written through :func:`gernas.tracer.safe_set`, so the application's
redaction hook still runs last and may drop it.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from gernas.attributes import Ctx
from gernas.utils.sanitizer import scrub_pii

SYSTEM_INSTRUCTIONS = "gen_ai.system_instructions"
INPUT_MESSAGES = "gen_ai.input.messages"
OUTPUT_MESSAGES = "gen_ai.output.messages"
TOOL_ARGUMENTS = "gen_ai.tool.call.arguments"
TOOL_RESULT = "gen_ai.tool.call.result"
#: the OTel GenAI content keys (also written by frameworks' own spans)
GEN_AI_KEYS = frozenset({SYSTEM_INSTRUCTIONS, INPUT_MESSAGES, OUTPUT_MESSAGES, TOOL_ARGUMENTS, TOOL_RESULT})
#: every attribute that carries content: written only while capture is on, always scrubbed
CONTENT_KEYS = GEN_AI_KEYS | {Ctx.INPUT, Ctx.OUTPUT}

REDACTED = "[REDACTED]"
TRUNCATED = "…[truncated]"
_MAX_DEPTH = 8
_MAX_ITEMS = 200

#: field names whose values are always masked (compared lower-case, without - _ . or spaces)
_SENSITIVE = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "secret",
        "clientsecret",
        "token",
        "accesstoken",
        "refreshtoken",
        "idtoken",
        "apikey",
        "subscriptionkey",
        "authorization",
        "auth",
        "cookie",
        "setcookie",
        "privatekey",
        "connectionstring",
        "iban",
        "accountnumber",
        "accountno",
        "cardnumber",
        "pan",
        "cvv",
        "cvc",
        "pin",
        "emiratesid",
        "nationalid",
        "passport",
        "passportnumber",
        "ssn",
        "dob",
        "dateofbirth",
        # raw user identity: only ever recorded as tokenized_user_id (HMAC)
        "userid",
        "useroid",
        "oid",
        "upn",
        "enduserid",
        "userprincipalname",
    }
)


def _norm(name: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def _config() -> Any:
    from gernas.tracer import get_config

    return get_config()


def enabled(spec: Any = None) -> bool:
    """Capture is on globally and not switched off for this function."""
    cfg = _config()
    if cfg is None or not getattr(cfg, "capture_content", False):
        return False
    return getattr(spec, "capture_content", None) is not False


def max_chars() -> int:
    cfg = _config()
    return int(getattr(cfg, "max_content_chars", 8192) or 8192)


@functools.lru_cache(maxsize=32)
def _masked(extra: tuple[str, ...]) -> frozenset[str]:
    return _SENSITIVE | {_norm(k) for k in extra}


def _mask_names() -> frozenset[str]:
    cfg = _config()
    return _masked(tuple(getattr(cfg, "mask_keys", ()) or ()))


# ── scrub ────────────────────────────────────────────────────────────────────


def _get(obj: Any, name: str) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name)
    try:
        return getattr(obj, name, None)
    except Exception:  # noqa: BLE001 - a property may raise
        return None


def _plain(obj: Any) -> Any:
    """A pydantic model, dataclass or simple object as a mapping; anything else unchanged."""
    if isinstance(obj, str | bytes | bytearray | memoryview | Mapping | list | tuple | set | frozenset):
        return obj
    dump = getattr(obj, "model_dump", None)
    if callable(dump):
        try:
            return dump(mode="json")
        except Exception:  # noqa: BLE001
            try:
                return dump()
            except Exception:  # noqa: BLE001
                pass
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        try:
            return dataclasses.asdict(obj)
        except Exception:  # noqa: BLE001
            pass
    return obj


def scrub(obj: Any, *, limit: int | None = None) -> Any:
    """*obj* with sensitive field values masked and every string PII-scrubbed (a new structure)."""
    budget = [limit if limit is not None else max_chars() * 4]
    return _scrub(obj, 0, _mask_names(), budget)


def _scrub(obj: Any, depth: int, masked: frozenset[str], budget: list[int]) -> Any:
    if obj is None or isinstance(obj, bool | float):
        return obj
    if isinstance(obj, int):
        # a long number may be a card / account number: the same patterns as for text
        if abs(obj) < 10**11:
            return obj
        text = str(obj)
        scrubbed = scrub_pii(text)
        return obj if scrubbed == text else scrubbed
    if budget[0] <= 0:
        return TRUNCATED
    if isinstance(obj, str):
        # cut far beyond the final limit before scrubbing (bounded cost), never at the final limit
        text = scrub_pii(obj[: budget[0]])
        budget[0] -= len(text)
        return text
    if isinstance(obj, bytes | bytearray | memoryview):
        return {"type": "blob", "size": len(obj)}
    if depth >= _MAX_DEPTH:
        return "[…]"
    obj = _plain(obj)
    if isinstance(obj, Mapping):
        out: dict[str, Any] = {}
        for i, (key, value) in enumerate(obj.items()):
            if i >= _MAX_ITEMS:
                out["…"] = f"{len(obj) - _MAX_ITEMS} more"
                break
            name = scrub_pii(str(key))
            empty = value is None or (isinstance(value, str) and not value)
            out[name] = REDACTED if _norm(key) in masked and not empty else _scrub(value, depth + 1, masked, budget)
        return out
    if isinstance(obj, list | tuple | set | frozenset):
        items = list(obj)
        out_list = [_scrub(v, depth + 1, masked, budget) for v in items[:_MAX_ITEMS]]
        if len(items) > _MAX_ITEMS:
            out_list.append(f"… {len(items) - _MAX_ITEMS} more")
        return out_list
    if hasattr(obj, "__dict__") and not callable(obj):
        fields = {k: v for k, v in vars(obj).items() if not k.startswith("_")}
        if fields:
            return _scrub(fields, depth, masked, budget)
    return _scrub(repr(obj), depth, masked, budget)


def encode(obj: Any) -> str:
    """Scrub, then the attribute value: a plain string stays a string, anything else is JSON; truncated last."""
    limit = max_chars()
    clean = scrub(obj, limit=limit * 4)
    text = clean if isinstance(clean, str) else json.dumps(clean, ensure_ascii=False, default=str)
    if len(text) > limit:
        text = text[: limit - len(TRUNCATED)] + TRUNCATED
    return text


def record(span: Any, key: str, value: Any, spec: Any = None) -> None:
    """Write *value* under *key* when capture is on: normalised, scrubbed, encoded. Never raises."""
    if value is None or not enabled(spec):
        return
    try:
        from gernas.tracer import safe_set

        safe_set(span, key, encode(value))
    except Exception:  # noqa: BLE001 - telemetry must never break the call
        pass


def record_many(span: Any, values: Mapping[str, Any] | None, spec: Any = None) -> None:
    for key, value in (values or {}).items():
        record(span, key, value, spec)


def redact_value(value: Any) -> Any:
    """A content attribute written by someone else (a framework's own span): scrubbed again.

    A JSON string is parsed so field names can be masked; anything else is scrubbed as it is.
    """
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return encode(value)
        return encode(parsed)
    if isinstance(value, list | tuple):
        return encode(list(value))
    return value


# ── OTel GenAI messages ──────────────────────────────────────────────────────

_ROLES = {
    "human": "user",
    "humanmessage": "user",
    "ai": "assistant",
    "aimessage": "assistant",
    "aimessagechunk": "assistant",
    "model": "assistant",
    "system": "system",
    "developer": "system",
    "systemmessage": "system",
    "tool": "tool",
    "toolmessage": "tool",
    "function": "tool",
}
_MEDIA = {
    "image": "image",
    "image_url": "image",
    "input_image": "image",
    "audio": "audio",
    "input_audio": "audio",
    "document": "document",
    "file": "document",
    "input_file": "document",
    "video": "video",
}


def _role(message: Any, default: str) -> str:
    raw = _get(message, "role") or _get(message, "type")
    raw = getattr(raw, "value", raw)
    if not isinstance(raw, str) or not raw:
        return default
    return _ROLES.get(_norm(raw), raw.lower())


def _uri(value: Any) -> str | None:
    """A media URL without its query string (signed URLs carry tokens); data: URIs are never copied."""
    if not isinstance(value, str) or value.startswith("data:"):
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    return f"{parts.scheme}://{parts.netloc}{parts.path}" if parts.scheme and parts.netloc else None


def _media(block: Any, kind: str) -> dict[str, Any]:
    modality = _MEDIA.get(kind, "file")
    source = _get(block, "image_url") or _get(block, "source") or block
    url = _get(source, "url") if not isinstance(source, str) else source
    part: dict[str, Any] = {"type": "uri" if _uri(url) else "blob", "modality": modality}
    if _uri(url):
        part["uri"] = _uri(url)
    mime = _get(source, "media_type") or _get(source, "mime_type") or _get(block, "mime_type")
    if isinstance(mime, str):
        part["mime_type"] = mime
    return part


def _tool_call(call: Any) -> dict[str, Any]:
    function = _get(call, "function")
    name = _get(function, "name") if function is not None else _get(call, "name")
    arguments = _get(function, "arguments") if function is not None else (_get(call, "args") or _get(call, "input"))
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            pass
    return {
        "type": "tool_call",
        "id": _get(call, "id") or _get(call, "call_id") or _get(call, "toolUseId"),
        "name": name,
        "arguments": arguments,
    }


def _first(obj: Any, *names: str) -> Any:
    """The first of *names* that *obj* carries (not None)."""
    for name in names:
        value = _get(obj, name)
        if value is not None:
            return value
    return None


def _finish(generation: Any) -> Any:
    """A LangChain generation's finish reason."""
    info = _get(generation, "generation_info")
    return info.get("finish_reason") if isinstance(info, Mapping) else None


def _parts(content: Any) -> list[dict[str, Any]]:
    if content is None:
        return []
    if isinstance(content, str):
        return [{"type": "text", "content": content}] if content else []
    if not isinstance(content, list | tuple):
        content = [content]
    parts: list[dict[str, Any]] = []
    for block in content:
        if isinstance(block, str):
            parts.append({"type": "text", "content": block})
            continue
        kind = _get(block, "type")
        kind = kind if isinstance(kind, str) else ""
        text = _get(block, "text")
        if kind in ("tool_use", "function_call") or _get(block, "toolUse") is not None:
            parts.append(_tool_call(_get(block, "toolUse") or block))
        elif kind in ("tool_result", "function_call_output") or _get(block, "toolResult") is not None:
            result = _get(block, "toolResult") or block
            parts.append(
                {
                    "type": "tool_call_response",
                    "id": _get(result, "tool_use_id") or _get(result, "toolUseId") or _get(result, "call_id"),
                    "response": _first(result, "content", "output"),
                }
            )
        elif kind in _MEDIA or any(_get(block, k) is not None for k in ("image", "document", "video")):
            media = kind or next(k for k in ("image", "document", "video") if _get(block, k) is not None)
            parts.append(_media(block, media))
        elif isinstance(text, str):
            parts.append({"type": "text", "content": text})
        elif kind in ("reasoning", "thinking"):
            parts.append({"type": "reasoning", "content": _get(block, "thinking") or _get(block, "summary")})
        else:
            parts.append({"type": kind or "generic", "content": _plain(block)})
    return parts


def message(obj: Any, default_role: str = "user", finish_reason: Any = None) -> dict[str, Any]:
    """One OTel GenAI message from an OpenAI / Anthropic / Bedrock / LangChain / MAF message or a string."""
    if isinstance(obj, str):
        out: dict[str, Any] = {"role": default_role, "parts": [{"type": "text", "content": obj}]}
    else:
        role = _role(obj, default_role)
        content = _get(obj, "content")
        if content is None and _get(obj, "contents") is None and isinstance(_get(obj, "text"), str):
            content = _get(obj, "text")  # Agent Framework ChatMessage
        if content is None:
            content = _get(obj, "contents")
        if role == "tool" and not isinstance(content, list | tuple):
            parts = [{"type": "tool_call_response", "id": _get(obj, "tool_call_id"), "response": content}]
        else:
            parts = _parts(content)
        for call in _get(obj, "tool_calls") or ():
            parts.append(_tool_call(call))
        out = {"role": role, "parts": parts}
    if finish_reason is not None:
        out["finish_reason"] = str(getattr(finish_reason, "value", finish_reason))
    return out


def messages(value: Any, default_role: str = "user") -> list[dict[str, Any]] | None:
    """A list of OTel messages from a message list, one message or a prompt string; None if not message-shaped."""
    if value is None:
        return None
    if isinstance(value, str):
        return [message(value, default_role)]
    if isinstance(value, list | tuple):
        if not value:
            return None
        if all(isinstance(v, str) for v in value):  # LangChain prompts / MAF text inputs
            return [message(v, default_role) for v in value]
        if all(_looks_like_message(v) for v in value):
            return [message(v, default_role) for v in value]
        return None
    if _looks_like_message(value):
        return [message(value, default_role)]
    return None


def _looks_like_message(value: Any) -> bool:
    if isinstance(value, str):
        return True
    has_role = _get(value, "role") is not None or isinstance(_get(value, "type"), str)
    has_body = any(_get(value, k) is not None for k in ("content", "contents", "text", "tool_calls"))
    return has_role and has_body


def system_instructions(value: Any) -> list[dict[str, Any]] | None:
    """``gen_ai.system_instructions`` parts from a system string / block list (Anthropic, Bedrock, Responses)."""
    if value is None or value == "":
        return None
    return _parts(value if not isinstance(value, Mapping) else [value]) or None


def output_messages(result: Any) -> list[dict[str, Any]] | None:
    """OTel output messages from a model / agent response of any supported provider; None if unknown."""
    if result is None:
        return None
    if isinstance(result, str):
        return [message(result, "assistant")]
    choices = _get(result, "choices")
    if isinstance(choices, list | tuple) and choices:  # OpenAI / Azure chat
        return [
            message(_get(c, "message") or _get(c, "delta") or {}, "assistant", _get(c, "finish_reason"))
            for c in choices
        ]
    output = _get(result, "output")
    if isinstance(output, list | tuple):  # OpenAI Responses
        parts: list[dict[str, Any]] = []
        for item in output:
            kind = _get(item, "type")
            if kind == "message":
                parts += _parts(_get(item, "content"))
            elif kind == "function_call":
                parts.append(_tool_call(item))
        return [{"role": "assistant", "parts": parts, "finish_reason": str(_get(result, "status") or "stop")}]
    if isinstance(output, Mapping) and _get(output, "message") is not None:  # Bedrock Converse
        return [message(_get(output, "message"), "assistant", _get(result, "stopReason"))]
    if isinstance(_get(result, "content"), list | tuple) and _get(result, "role") is not None:  # Anthropic
        return [message(result, "assistant", _get(result, "stop_reason"))]
    generations = _get(result, "generations")
    if isinstance(generations, list | tuple) and generations:  # LangChain LLMResult
        first = generations[0] if isinstance(generations[0], list | tuple) else generations
        return [message(_get(g, "message") or _get(g, "text") or "", "assistant", _finish(g)) for g in first]
    msgs = _get(result, "messages")
    if isinstance(msgs, list | tuple) and msgs and all(_looks_like_message(m) for m in msgs):  # MAF responses
        return [message(m, "assistant") for m in msgs]
    if _looks_like_message(result) and not isinstance(result, Mapping):  # LangChain AIMessage, MAF ChatMessage
        return [message(result, "assistant")]
    return None


def stream_text(item: Any) -> str | None:
    """The text delta of one streamed chunk (OpenAI chat / Responses, Anthropic, LangChain), or None."""
    if isinstance(item, str):
        return item
    choices = _get(item, "choices")
    if isinstance(choices, list | tuple) and choices:
        delta = _get(choices[0], "delta")
        text = _get(delta, "content") if delta is not None else _get(choices[0], "text")
        return text if isinstance(text, str) else None
    delta = _get(item, "delta")
    if isinstance(delta, str):  # Responses response.output_text.delta
        return delta
    text = _get(delta, "text") if delta is not None else None
    if isinstance(text, str):  # Anthropic content_block_delta
        return text
    content = _get(item, "content")  # LangChain AIMessageChunk
    return content if isinstance(content, str) else None


#: argument names that carry a model's / agent's messages or prompt, in order of preference
_MESSAGE_ARGS = ("messages", "prompt", "prompts", "input", "inputs", "contents", "query", "question", "text")
_SYSTEM_ARGS = ("system", "system_prompt", "instructions", "system_instructions")


def model_input(call: Any) -> dict[str, Any]:
    """Content keys for a model / agent call: OTel messages when an argument is message-shaped."""
    out: dict[str, Any] = {}
    values = bound_input(call)
    if isinstance(values, Mapping):
        for name in _SYSTEM_ARGS:
            system = system_instructions(values.get(name))
            if system:
                out[SYSTEM_INSTRUCTIONS] = system
                break
        for name in _MESSAGE_ARGS:
            found = messages(values.get(name))
            if found:
                out[INPUT_MESSAGES] = found
                return out
    elif values is not None:  # an adapter's payload: message list / texts
        found = messages(values)
        if found:
            out[INPUT_MESSAGES] = found
            return out
    out[Ctx.INPUT] = values
    return out


def model_output(result: Any) -> dict[str, Any]:
    """Content keys for a model / agent result; a completed stream arrives as its list of chunks."""
    if isinstance(result, list) and result and not _looks_like_message(result[0]):
        texts = [t for t in (stream_text(item) for item in result) if t]
        if texts:
            return {OUTPUT_MESSAGES: [message("".join(texts), "assistant")]}
    found = output_messages(result)
    return {OUTPUT_MESSAGES: found} if found else {Ctx.OUTPUT: result}


def bound_input(call: Any) -> Any:
    """A call's input for ``gernas.input``: the adapter's payload, else the arguments by name (no ``self``)."""
    if "payload" in call.state:
        return call.state["payload"]
    from gernas.declarative import bound_arguments

    values = bound_arguments(call.fn, call.args, call.kwargs)
    if values:
        values.pop("self", None)
        values.pop("cls", None)
        return values
    return {"args": list(call.args), "kwargs": dict(call.kwargs)} if (call.args or call.kwargs) else None


__all__ = [
    "CONTENT_KEYS",
    "GEN_AI_KEYS",
    "INPUT_MESSAGES",
    "OUTPUT_MESSAGES",
    "SYSTEM_INSTRUCTIONS",
    "TOOL_ARGUMENTS",
    "TOOL_RESULT",
    "bound_input",
    "enabled",
    "encode",
    "message",
    "messages",
    "model_input",
    "model_output",
    "output_messages",
    "record",
    "record_many",
    "redact_value",
    "scrub",
    "stream_text",
    "system_instructions",
]
