"""Anthropic Messages API adapter for the tool loop: one `messages.create` call per model turn (`investigator-agent.md` §10.3).

It translates the neutral types of `provider.py` to and from the Messages API
(official `anthropic` SDK) and knows nothing about investigations.

    neutral                     Messages API
    system text                 system: [{type: text, text}]
    ToolDef                     tools[] {name, description, input_schema, strict: true}
    ToolChoice(None | name)     tool_choice {type: auto} | {type: tool, name}
    Text                        {type: text, text}
    ToolCall                    {type: tool_use, id, name, input}
    ToolResultBlock             {type: tool_result, tool_use_id, is_error, content: <JSON as text>}

Consecutive messages of one role are merged into one message: the loop may
send a user message of tool results followed by a user message of text.

Thinking is turned off on every call: `thinking: {"type": "disabled"}`. Claude
Haiku 5.5 thinks by default (adaptive); the loop forces `submit_findings`, and
the turns are short tool calls. Source: Anthropic, "Migrating to Claude Haiku
5.5" (platform.claude.com model migration guide, read 2026-12-11):
"`thinking: {"type": "disabled"}` works at effort `low`, `medium`, and `high`"
(no effort is sent; the default is `medium`), and "Claude Haiku 5.5 accepts a
forced `tool_choice` (`any` or a named tool), with thinking on too".

Two cache breakpoints, `cache_control {type: ephemeral}`: on the last tool
definition (tools come first in the prefix, so this covers all of them) and on
the overview (the first block of the first message).

    stop_reason                                  neutral stop reason
    end_turn, tool_use, max_tokens               the same
    refusal                                      refused
    model_context_window_exceeded                context_exceeded
    anything else                                malformed

    failure                                               ProviderError kind    retried by the loop
    APITimeoutError                                       timeout               yes
    RateLimitError (429)                                  rate_limited          yes
    InternalServerError (5xx), overloaded (529),
    APIConnectionError                                    unavailable           yes
    AuthenticationError, PermissionDeniedError            auth                  no
    BadRequestError, NotFoundError, anything else         bad_response          no

A `ProviderError` carries its kind and the exception class name, never the
provider's message. The key is read by the SDK from `ANTHROPIC_API_KEY`; this
module never reads, logs or stores it. The SDK does not retry (`max_retries=0`):
the loop retries a transient error once.

On 429 and 529 (overloaded) the error also says how long to wait before that
retry (`ProviderError.wait_s`): the `retry-after` header in seconds, at most
20 s, or 3 s when the header is missing or is not a number of seconds.

Environment: `ANTHROPIC_API_KEY`, `INVESTIGATOR_MODEL_ID` (default `DEFAULT_MODEL_ID`).
"""

from __future__ import annotations

import json
import math
import os
import time
from collections.abc import Mapping, Sequence
from typing import Any

from .provider import (
    Message,
    ProviderError,
    ProviderErrorKind,
    StepResponse,
    StopReason,
    Text,
    ToolCall,
    ToolChoice,
    ToolResultBlock,
    Usage,
)
from .tools import ToolDef

# Claude API model ID of Claude Haiku 5.5. Source: Anthropic models overview
# (platform.claude.com/docs/en/about-claude/models/overview, read 2026-12-11): `claude-haiku-5-5`.
DEFAULT_MODEL_ID = "claude-haiku-5-5"
TIMEOUT_S = 60.0
EPHEMERAL = {"type": "ephemeral"}
THINKING_OFF = {"type": "disabled"}
BUSY_STATUSES = frozenset({429, 529})  # rate limited, overloaded
MAX_RETRY_WAIT_S = 20.0
DEFAULT_RETRY_WAIT_S = 3.0

_STOP_REASONS: dict[str, StopReason] = {
    "end_turn": "end_turn",
    "tool_use": "tool_use",
    "max_tokens": "max_tokens",
    "refusal": "refused",
    "model_context_window_exceeded": "context_exceeded",
}


def stop_reason(value: object) -> StopReason:
    return _STOP_REASONS.get(value, "malformed") if isinstance(value, str) else "malformed"


def error_kind(error: BaseException) -> tuple[ProviderErrorKind, str]:
    """(kind, exception class name). Checked most specific first."""
    import anthropic

    code = type(error).__name__
    if isinstance(error, anthropic.APITimeoutError):  # a subclass of APIConnectionError
        return "timeout", code
    if isinstance(error, anthropic.RateLimitError):
        return "rate_limited", code
    if isinstance(error, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return "auth", code
    if isinstance(error, (anthropic.BadRequestError, anthropic.NotFoundError)):
        return "bad_response", code
    if isinstance(error, (anthropic.InternalServerError, anthropic.APIConnectionError)):
        return "unavailable", code
    if isinstance(error, anthropic.APIStatusError) and error.status_code >= 500:  # 529 OverloadedError, 504
        return "unavailable", code
    return "bad_response", code


def retry_wait_s(error: BaseException) -> float:
    """Seconds to wait before retrying `error`; 0 unless the API said it is busy."""
    if getattr(error, "status_code", None) not in BUSY_STATUSES:
        return 0.0
    headers = getattr(getattr(error, "response", None), "headers", None) or {}
    try:
        seconds = float(headers.get("retry-after"))
    except (TypeError, ValueError):  # no header, or an HTTP date
        return DEFAULT_RETRY_WAIT_S
    return min(seconds, MAX_RETRY_WAIT_S) if math.isfinite(seconds) and seconds >= 0 else DEFAULT_RETRY_WAIT_S


def tools_param(tools: Sequence[ToolDef]) -> list[dict]:
    out = [
        {"name": tool.name, "description": tool.description, "input_schema": tool.input_schema, "strict": True}
        for tool in tools
    ]
    if out:
        out[-1]["cache_control"] = dict(EPHEMERAL)
    return out


def tool_choice_param(tool_choice: ToolChoice) -> dict:
    return {"type": "auto"} if tool_choice.name is None else {"type": "tool", "name": tool_choice.name}


def _content(block: object) -> dict | None:
    if isinstance(block, Text):
        return {"type": "text", "text": block.text} if block.text else None  # the API rejects empty text
    if isinstance(block, ToolCall):
        return {"type": "tool_use", "id": block.call_id, "name": block.name, "input": block.args}
    if isinstance(block, ToolResultBlock):
        return {
            "type": "tool_result",
            "tool_use_id": block.call_id,
            "is_error": block.is_error,
            "content": json.dumps(block.content, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        }
    raise TypeError(f"not a message block: {type(block).__name__}")


def api_messages(messages: Sequence[Message]) -> list[dict]:
    """The history in Messages API form: same-role runs merged, cache breakpoint on the overview."""
    out: list[dict] = []
    for number, message in enumerate(messages):
        content: list[dict] = []
        for position, block in enumerate(message.blocks):
            item = _content(block)
            if item is None:
                continue
            if number == 0 and position == 0:
                item["cache_control"] = dict(EPHEMERAL)
            content.append(item)
        if out and out[-1]["role"] == message.role:
            out[-1]["content"].extend(content)
        else:
            out.append({"role": message.role, "content": content})
    return out


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def make_client(timeout_s: float = TIMEOUT_S, api_key: str | None = None) -> Any:
    import anthropic

    # Without a key the SDK reads ANTHROPIC_API_KEY itself.
    return anthropic.Anthropic(api_key=api_key, timeout=timeout_s, max_retries=0)


class AnthropicToolLoopProvider:
    """`ToolLoopProvider` over the Messages API. Pass `client` in tests; no network then."""

    name = "anthropic"
    region = None

    def __init__(self, model_id: str = DEFAULT_MODEL_ID, *, client: Any = None) -> None:
        self.model_id = model_id or DEFAULT_MODEL_ID
        self._client = client if client is not None else make_client()

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None, *, client: Any = None) -> AnthropicToolLoopProvider:
        env = os.environ if environ is None else environ
        if client is None:
            api_key = (env.get("ANTHROPIC_API_KEY") or "").strip()
            if not api_key:
                raise ValueError("ANTHROPIC_API_KEY is not set")
            client = make_client(api_key=api_key)
        return cls((env.get("INVESTIGATOR_MODEL_ID") or "").strip(), client=client)

    def create_kwargs(
        self, system: str, messages: Sequence[Message], tools: Sequence[ToolDef], tool_choice: ToolChoice, max_tokens: int
    ) -> dict:
        return {
            "model": self.model_id,
            "max_tokens": max_tokens,
            "system": [{"type": "text", "text": system}],
            "messages": api_messages(messages),
            "tools": tools_param(tools),
            "tool_choice": tool_choice_param(tool_choice),
            "thinking": dict(THINKING_OFF),
        }

    def step(
        self,
        system: str,
        messages: Sequence[Message],
        tools: Sequence[ToolDef],
        tool_choice: ToolChoice,
        max_tokens: int,
    ) -> StepResponse:
        kwargs = self.create_kwargs(system, messages, tools, tool_choice, max_tokens)
        started = time.monotonic()
        try:
            response = self._client.messages.create(**kwargs)
        except Exception as error:  # noqa: BLE001 - every failure becomes a ProviderError kind
            kind, code = error_kind(error)
            raise ProviderError(kind, code, wait_s=retry_wait_s(error)) from None  # no chained exception carrying provider text
        elapsed_ms = int((time.monotonic() - started) * 1000)
        usage = getattr(response, "usage", None)
        return StepResponse(
            blocks=_blocks(response),
            stop_reason=stop_reason(getattr(response, "stop_reason", None)),
            usage=Usage(
                input=_int(getattr(usage, "input_tokens", 0)),
                output=_int(getattr(usage, "output_tokens", 0)),
                cache_read=_int(getattr(usage, "cache_read_input_tokens", 0)),
                cache_write=_int(getattr(usage, "cache_creation_input_tokens", 0)),
            ),
            latency_ms=elapsed_ms,
        )


def _blocks(response: object) -> tuple[Text | ToolCall, ...]:
    """Text and tool calls of the answer; other block kinds (thinking) are dropped.

    A tool call that is not {id, name, input object} is dropped; the loop then sees a
    `tool_use` turn without a call and treats it as malformed.
    """
    content = getattr(response, "content", None)
    blocks: list[Text | ToolCall] = []
    for item in content if isinstance(content, (list, tuple)) else ():
        kind = getattr(item, "type", None)
        if kind == "text" and isinstance(getattr(item, "text", None), str):
            blocks.append(Text(item.text))
        elif kind == "tool_use":
            call_id, name, args = getattr(item, "id", None), getattr(item, "name", None), getattr(item, "input", None)
            if isinstance(call_id, str) and isinstance(name, str) and isinstance(args, dict):
                blocks.append(ToolCall(call_id, name, args))
    return tuple(blocks)


def provider_from_env(environ: Mapping[str, str] | None = None) -> AnthropicToolLoopProvider:
    """What `factory.loop_provider_from_env` calls for INVESTIGATOR_PROVIDER=anthropic."""
    return AnthropicToolLoopProvider.from_env(environ)
