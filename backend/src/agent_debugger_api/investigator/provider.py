"""Provider ports and scripted stubs.

Two ports live here until the single-call path is removed
(`docs/proposals/investigator-agent.md` D11):

- `InvestigatorProvider`: one request, one response (`investigator.md` §7).
- `ToolLoopProvider`: one model turn of a tool loop, in neutral types that no
  provider API defines (`investigator-agent.md` §10.1). An adapter translates
  them to and from its API; the loop never sees a provider's own shapes.

A provider does not validate the output: the caller does, which is what lets a
stub return invalid output on purpose.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from .tools import ToolDef

ProviderErrorKind = Literal["timeout", "rate_limited", "unavailable", "auth", "bad_response"]
# Retried once by the engine. `auth` and `bad_response` fail the same way again.
TRANSIENT_KINDS = frozenset({"timeout", "rate_limited", "unavailable"})


class ProviderError(Exception):
    """The investigator's own provider failed. Never a finding, never evidence.

    The engine stores `kind` only; the message stays in the process.
    `wait_s` is how long to wait before retrying; 0 retries at once.
    """

    def __init__(self, kind: ProviderErrorKind, message: str = "", *, wait_s: float = 0.0) -> None:
        super().__init__(message or kind)
        self.kind = kind
        self.wait_s = wait_s


@dataclass(frozen=True)
class InvestigationRequest:
    instructions: str  # fixed system text; its version is the engine's PROMPT_VERSION
    snapshot_json: str  # evidence; passed as data, never merged into the instructions
    output_schema: dict  # JSON Schema of InvestigatorOutput
    max_output_tokens: int
    timeout_s: float


@dataclass(frozen=True)
class ProviderResponse:
    output: dict | str  # a parsed object, or raw text the engine will parse
    input_tokens: int | None = None
    output_tokens: int | None = None
    latency_ms: int = 0


@runtime_checkable
class InvestigatorProvider(Protocol):
    """Synchronous, like TraceStore. Async callers use a thread."""

    name: str  # e.g. "stub-scripted", "bedrock", "openai-compatible"
    model_id: str

    def investigate(self, request: InvestigationRequest) -> ProviderResponse:
        """One model call. Raises ProviderError; returns the output unvalidated."""
        ...


class ScriptedProvider:
    """Test double: answers each call with the next item of `script`.

    An item is a `ProviderError` (raised), a `ProviderResponse` (returned), or
    a dict / str (returned as the response's output). Requests are recorded in
    `requests`. A call past the end of the script is a test bug and raises
    AssertionError, which the engine does not catch.
    """

    name = "stub-scripted"
    model_id = "scripted-1"

    def __init__(
        self, script: Sequence[ProviderError | ProviderResponse | dict | str], *, repeat_last: bool = False
    ) -> None:
        self._script = list(script)
        self._repeat_last = repeat_last
        self.requests: list[InvestigationRequest] = []

    def investigate(self, request: InvestigationRequest) -> ProviderResponse:
        self.requests.append(request)
        if len(self.requests) > len(self._script) and not (self._repeat_last and self._script):
            raise AssertionError(f"ScriptedProvider was called {len(self.requests)} times; the script has {len(self._script)} items")
        item = self._script[min(len(self.requests), len(self._script)) - 1]
        if isinstance(item, ProviderError):
            raise item
        if isinstance(item, ProviderResponse):
            return item
        return ProviderResponse(output=copy.deepcopy(item))


# Tool loop: neutral types (`investigator-agent.md` §10.1).

Role = Literal["user", "assistant"]
StopReason = Literal["end_turn", "tool_use", "max_tokens", "malformed", "context_exceeded", "refused"]


@dataclass(frozen=True)
class Text:
    text: str


@dataclass(frozen=True)
class ToolCall:
    call_id: str
    name: str
    args: dict


@dataclass(frozen=True)
class ToolResultBlock:
    """The answer to one `ToolCall`, matched by `call_id`. JSON content only."""

    call_id: str
    content: dict
    is_error: bool = False


Block = Text | ToolCall | ToolResultBlock


@dataclass(frozen=True)
class Message:
    role: Role
    blocks: tuple[Block, ...]


@dataclass(frozen=True)
class Usage:
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            self.input + other.input,
            self.output + other.output,
            self.cache_read + other.cache_read,
            self.cache_write + other.cache_write,
        )


@dataclass(frozen=True)
class StepResponse:
    blocks: tuple[Block, ...]  # Text and ToolCall
    stop_reason: StopReason
    usage: Usage = Usage()
    latency_ms: int = 0


@dataclass(frozen=True)
class ToolChoice:
    """`name` None: the model decides. Otherwise it must call that tool."""

    name: str | None = None


AUTO = ToolChoice()


@runtime_checkable
class ToolLoopProvider(Protocol):
    """Synchronous. One call is one model turn."""

    name: str
    model_id: str

    def step(
        self,
        system: str,
        messages: Sequence[Message],
        tools: Sequence[ToolDef],
        tool_choice: ToolChoice,
        max_tokens: int,
    ) -> StepResponse:
        """Raises ProviderError; returns the blocks unvalidated."""
        ...


@dataclass(frozen=True)
class StepRequest:
    """One `step` call as the scripted provider received it."""

    system: str
    messages: tuple[Message, ...]
    tools: tuple[ToolDef, ...]
    tool_choice: ToolChoice
    max_tokens: int


ScriptItem = StepResponse | ProviderError | Callable[[tuple[Message, ...]], "StepResponse | ProviderError"]


class ScriptedToolLoopProvider:
    """Test double: answers each `step` with the next item of `script`.

    An item is a `StepResponse` (returned), a `ProviderError` (raised), or a
    callable that gets the messages of that call and returns either. Every
    call is recorded in `requests`, failed ones too. A call past the end of
    the script is a test bug and raises AssertionError.
    """

    name = "stub-scripted-loop"
    model_id = "scripted-1"

    def __init__(self, script: Sequence[ScriptItem]) -> None:
        self._script = list(script)
        self.requests: list[StepRequest] = []

    def step(
        self,
        system: str,
        messages: Sequence[Message],
        tools: Sequence[ToolDef],
        tool_choice: ToolChoice,
        max_tokens: int,
    ) -> StepResponse:
        request = StepRequest(system, tuple(messages), tuple(tools), tool_choice, max_tokens)
        self.requests.append(request)
        if len(self.requests) > len(self._script):
            raise AssertionError(
                f"ScriptedToolLoopProvider was called {len(self.requests)} times; the script has {len(self._script)} items"
            )
        item = self._script[len(self.requests) - 1]
        if callable(item):
            item = item(request.messages)
        if isinstance(item, ProviderError):
            raise item
        return item
