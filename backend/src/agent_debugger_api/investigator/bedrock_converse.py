"""Amazon Bedrock adapter for the tool loop: one Converse call per model turn (`investigator-agent.md` §10.2).

It translates the neutral types of `provider.py` to and from Converse and knows
nothing about investigations.

    neutral                     Converse
    system text                 system: [{text}, {cachePoint}]
    ToolDef                     toolConfig.tools[].toolSpec {name, description, inputSchema.json, strict: true}
    ToolChoice(None | name)     toolConfig.toolChoice {auto: {}} | {tool: {name}}
    Text                        {text}
    ToolCall                    {toolUse: {toolUseId, name, input}}
    ToolResultBlock             {toolResult: {toolUseId, content: [{json}], status: success | error}}

`toolConfig` goes with every call: Converse rejects tool blocks in the history
without it. A tool result is one `json` block, never mixed with text.

Thinking is turned off on every call: `additionalModelRequestFields`
`{"thinking": {"type": "disabled"}}`. Claude Haiku 5.5 thinks by default (adaptive),
and the loop forces `submit_findings` with `toolChoice`; the turns here are short
tool calls that need no thinking budget. Source: AWS Bedrock user guide, "Adaptive
thinking" (claude-messages-adaptive-thinking.html, read 2026-12-08): "To turn
thinking off where the model allows it, send `"thinking": {"type": "disabled"}`",
for Converse "inside `additionalModelRequestFields`"; its table allows that on
Claude Haiku 5.5 at effort `high` or below (the default effort is `medium`, and none
is sent). A model that does not accept the field answers with a validation error.

Two cache points: after the system text (tool definitions come before the
system text in the cached prefix, so this covers both) and after the first
block of the first message, which is the overview. Everything before a cache
point is the same on every turn of an attempt.

    stopReason                                   neutral stop reason
    end_turn, tool_use, max_tokens               the same
    guardrail_intervened, content_filtered       refused
    model_context_window_exceeded                context_exceeded
    malformed_model_output, malformed_tool_use,
    stop_sequence, anything else                 malformed

    failure                                               ProviderError kind    retried by the loop
    throttling                                            rate_limited          yes
    model or read / connect timeout                       timeout               yes
    ServiceUnavailable, InternalServer, connection lost   unavailable           yes
    access denied, bad or missing credentials             auth                  no
    validation, model not ready, not found, other         bad_response          no

A `ProviderError` carries its kind and the AWS error code, never the provider's
message. The key is read by boto3 (`AWS_BEARER_TOKEN_BEDROCK`, else the default
credential chain); this module never reads, logs or stores it.

Environment: `INVESTIGATOR_MODEL_ID` (default `DEFAULT_MODEL_ID`), `AWS_REGION`
(default `us-east-1`).
"""

from __future__ import annotations

import os
import time
from collections.abc import Mapping, Sequence
from typing import Any

from .bedrock_provider import error_kind as _aws_error_kind
from .bedrock_provider import make_client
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

# The US cross-region inference profile of Claude Haiku 5.5. Source: the AWS Bedrock
# model card, https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-haiku-5-5.html
# (read 2026-12-08). The model is called through an inference profile, not its base ID.
DEFAULT_MODEL_ID = "us.anthropic.claude-haiku-5-5"
DEFAULT_REGION = "us-east-1"
# The first call with a new strict tool set can compile a grammar for ~90 s.
# The loop keeps its own deadline; this only stops a call that never answers.
READ_TIMEOUT_S = 120.0

CACHE_POINT = {"cachePoint": {"type": "default"}}
# Model-specific request fields, passed through by Converse as they are (module docstring).
THINKING_OFF = {"thinking": {"type": "disabled"}}

_STOP_REASONS: dict[str, StopReason] = {
    "end_turn": "end_turn",
    "tool_use": "tool_use",
    "max_tokens": "max_tokens",
    "guardrail_intervened": "refused",
    "content_filtered": "refused",
    "model_context_window_exceeded": "context_exceeded",
    "malformed_model_output": "malformed",
    "malformed_tool_use": "malformed",
    "stop_sequence": "malformed",
}


def stop_reason(value: object) -> StopReason:
    return _STOP_REASONS.get(value, "malformed") if isinstance(value, str) else "malformed"


def error_kind(error: BaseException) -> tuple[ProviderErrorKind, str]:
    """(kind, AWS error code or exception class name). A model that is not ready is not retried here."""
    kind, code = _aws_error_kind(error)
    if code == "ModelNotReadyException":
        return "bad_response", code
    return kind, code


def tool_config(tools: Sequence[ToolDef], tool_choice: ToolChoice) -> dict:
    return {
        "tools": [
            {
                "toolSpec": {
                    "name": tool.name,
                    "description": tool.description,
                    "inputSchema": {"json": tool.input_schema},
                    "strict": True,
                }
            }
            for tool in tools
        ],
        "toolChoice": {"auto": {}} if tool_choice.name is None else {"tool": {"name": tool_choice.name}},
    }


def _content(block: object) -> dict | None:
    if isinstance(block, Text):
        return {"text": block.text} if block.text else None  # Converse rejects an empty text block
    if isinstance(block, ToolCall):
        return {"toolUse": {"toolUseId": block.call_id, "name": block.name, "input": block.args}}
    if isinstance(block, ToolResultBlock):
        return {
            "toolResult": {
                "toolUseId": block.call_id,
                "content": [{"json": block.content}],
                "status": "error" if block.is_error else "success",
            }
        }
    raise TypeError(f"not a message block: {type(block).__name__}")


def converse_messages(messages: Sequence[Message]) -> list[dict]:
    """The history in Converse form, with a cache point after the overview (the first block of the first message)."""
    out: list[dict] = []
    for number, message in enumerate(messages):
        content: list[dict] = []
        for position, block in enumerate(message.blocks):
            item = _content(block)
            if item is not None:
                content.append(item)
            if number == 0 and position == 0 and item is not None:
                content.append(dict(CACHE_POINT))
        out.append({"role": message.role, "content": content})
    return out


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


class BedrockToolLoopProvider:
    """`ToolLoopProvider` over Bedrock Converse. Pass `client` in tests; no network then."""

    name = "bedrock"

    def __init__(self, model_id: str = DEFAULT_MODEL_ID, region: str = DEFAULT_REGION, *, client: Any = None) -> None:
        self.model_id = model_id or DEFAULT_MODEL_ID
        self.region = region or DEFAULT_REGION
        self._client = client if client is not None else make_client(self.region, READ_TIMEOUT_S)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None, *, client: Any = None) -> BedrockToolLoopProvider:
        env = os.environ if environ is None else environ
        return cls(
            (env.get("INVESTIGATOR_MODEL_ID") or "").strip(), (env.get("AWS_REGION") or "").strip(), client=client
        )

    def converse_kwargs(
        self, system: str, messages: Sequence[Message], tools: Sequence[ToolDef], tool_choice: ToolChoice, max_tokens: int
    ) -> dict:
        return {
            "modelId": self.model_id,
            "system": [{"text": system}, dict(CACHE_POINT)],
            "messages": converse_messages(messages),
            "toolConfig": tool_config(tools, tool_choice),
            "inferenceConfig": {"maxTokens": max_tokens, "temperature": 0},
            "additionalModelRequestFields": {"thinking": dict(THINKING_OFF["thinking"])},
        }

    def step(
        self,
        system: str,
        messages: Sequence[Message],
        tools: Sequence[ToolDef],
        tool_choice: ToolChoice,
        max_tokens: int,
    ) -> StepResponse:
        kwargs = self.converse_kwargs(system, messages, tools, tool_choice, max_tokens)
        started = time.monotonic()
        try:
            response = self._client.converse(**kwargs)
        except Exception as error:  # noqa: BLE001 - every failure becomes a ProviderError kind
            kind, code = error_kind(error)
            raise ProviderError(kind, code) from None  # no chained exception carrying provider text
        elapsed_ms = int((time.monotonic() - started) * 1000)
        if not isinstance(response, Mapping):
            raise ProviderError("bad_response", "no_response")

        usage = response.get("usage") or {}
        metrics = response.get("metrics") or {}
        return StepResponse(
            blocks=_blocks(response),
            stop_reason=stop_reason(response.get("stopReason")),
            usage=Usage(
                input=_int(usage.get("inputTokens")),
                output=_int(usage.get("outputTokens")),
                cache_read=_int(usage.get("cacheReadInputTokens")),
                cache_write=_int(usage.get("cacheWriteInputTokens")),
            ),
            latency_ms=_int(metrics.get("latencyMs")) or elapsed_ms,
        )


def _blocks(response: Mapping) -> tuple[Text | ToolCall, ...]:
    """Text and tool calls of the answer. Other block kinds (reasoning, citations) are dropped.

    A refused or cut answer may carry no message at all: that is an empty turn, not an error.
    A tool call that is not {toolUseId, name, input object} is dropped; the loop then sees a
    `tool_use` turn without a call and treats it as malformed.
    """
    try:
        content = response["output"]["message"]["content"]
    except (KeyError, TypeError):
        return ()
    blocks: list[Text | ToolCall] = []
    for item in content if isinstance(content, list) else ():
        if not isinstance(item, Mapping):
            continue
        if isinstance(item.get("text"), str):
            blocks.append(Text(item["text"]))
        use = item.get("toolUse")
        if isinstance(use, Mapping):
            call_id, name, args = use.get("toolUseId"), use.get("name"), use.get("input")
            if isinstance(call_id, str) and isinstance(name, str) and isinstance(args, dict):
                blocks.append(ToolCall(call_id, name, args))
    return tuple(blocks)


def provider_from_env(environ: Mapping[str, str] | None = None) -> BedrockToolLoopProvider:
    """What `factory.loop_provider_from_env` calls for INVESTIGATOR_PROVIDER=bedrock."""
    return BedrockToolLoopProvider.from_env(environ)
