"""Agent loop: model turns, tool calls, budgets and the forced submit (`investigator-agent.md` §6).

`run_loop` gives the model the overview, runs the tools it asks for and stops
when it calls `submit_findings`. When a budget is reached, or a turn ends in a
way that cannot continue, one last turn is forced with `submit_findings` as the
only allowed tool.

A turn is one model call. `max_turns` counts the forced submit, so exploring
gets one turn less.

    stop reason of an exploring turn    what happens
    tool_use                            calls run in order; results go back, one per call_id
    end_turn                            first time: a reminder to submit; second time: forced submit
    max_tokens, malformed               nothing in the turn is executed; forced submit
    context_exceeded                    the loop fails: context_exceeded
    refused                             the loop fails: provider_refused

`context_exceeded` is not followed by a forced submit: that call would send the
same context again, plus one message, and be refused the same way. This differs
from §6.2 of the spec (user decision 2026-12-08).

A provider error may ask for a wait before its retry (`ProviderError.wait_s`).
All waits of one run together stay within `max_retry_wait_s` and never go past
the wall-clock deadline.

The result is the arguments of `submit_findings` as the model sent them. They
are not validated or grounded here, and nothing here is wired into the engine
or the API yet.

The system text and the tool definitions are the same objects on every call,
and the message list only grows at its end (a new message, or one more block
on the last user message), so a provider can cache the prefix.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Literal

from .prompts import INSTRUCTIONS_V6
from .provider import (
    AUTO,
    TRANSIENT_KINDS,
    Message,
    ProviderError,
    StepResponse,
    Text,
    ToolCall,
    ToolChoice,
    ToolLoopProvider,
    ToolResultBlock,
    Usage,
)
from .schema import SUBMIT_FINDINGS, submit_findings_tool
from .tools import TOOLS, ToolContext, ToolDef, run_tool

SUBMIT_REMINDER = "Call submit_findings to finish."
BUDGET_MESSAGE = (
    "Budget reached. Submit findings now from evidence already read. Use limitations for anything unverified."
)
BUDGET_REACHED = "budget reached"  # the result of a tool call that was not run
CHARS_PER_TOKEN = 4

LOOP_TOOLS: tuple[ToolDef, ...] = (*TOOLS, submit_findings_tool())

FailureCode = Literal["provider_error", "provider_refused", "invalid_output", "context_exceeded"]
StepKind = Literal["model", "tool", "submit"]
# Why the submit was forced. The first four are budgets, the rest are turns that could not continue.
ForcedReason = Literal["turns", "tool_calls", "wall_clock", "input_tokens", "end_turn", "max_tokens", "malformed"]


@dataclass(frozen=True)
class Budgets:
    max_turns: int = 12  # 11 exploring + 1 kept for the forced submit
    max_tool_calls: int = 20
    wall_clock_s: float = 90.0
    submit_reserve_s: float = 20.0  # exploring stops this long before the deadline
    max_input_tokens: int = 100_000  # estimated: characters of system, tools and messages / 4
    explore_max_tokens: int = 2048
    submit_max_tokens: int = 8192
    max_retry_wait_s: float = 25.0  # all waits before retries in one run; they count as wall clock


@dataclass(frozen=True)
class StepRecord:
    """One model turn, one tool call, or the `submit_findings` call, in the order they happened."""

    kind: StepKind
    tool: str | None = None
    args: dict | None = None  # of a tool call; never the findings
    stop_reason: str | None = None  # of a model turn
    result_chars: int | None = None  # of a tool result as JSON
    is_error: bool = False
    latency_ms: int = 0
    usage: Usage | None = None  # of a model turn
    call_id: str | None = None  # of a tool or submit call, as the provider named it
    call_no: int | None = None  # of a tool call that ran: its number in the ledger (`LedgerText.call_no`)


@dataclass(frozen=True)
class LoopResult:
    final_args: dict | None  # what submit_findings was called with; unvalidated
    failure_code: FailureCode | None
    forced_submit: bool
    turns: int
    tool_calls: int  # calls that ran, errors and duplicates included
    usage: Usage
    steps: tuple[StepRecord, ...]
    forced_reason: ForcedReason | None = None
    provider_error_kind: str | None = None  # with failure_code provider_error; the message is never kept
    provider_retries: int = 0


def _block_chars(block: object) -> int:
    if isinstance(block, Text):
        return len(block.text)
    if isinstance(block, ToolCall):
        return len(block.name) + len(_dump(block.args))
    return len(_dump(block.content))


def _dump(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def estimate_input_tokens(system: str, tools: Sequence[ToolDef], messages: Sequence[Message]) -> int:
    """Characters / 4. Deliberately crude: it is a safety net, not a count (§6.3)."""
    chars = len(system)
    chars += sum(len(tool.name) + len(tool.description) + len(_dump(tool.input_schema)) for tool in tools)
    chars += sum(_block_chars(block) for message in messages for block in message.blocks)
    return chars // CHARS_PER_TOKEN


def _to_user(messages: list[Message], block: Text) -> None:
    """Add text for the model, keeping roles alternating: after tool results it joins that message."""
    if messages[-1].role == "user":
        messages[-1] = Message("user", (*messages[-1].blocks, block))
    else:
        messages.append(Message("user", (block,)))


@dataclass
class _Run:
    provider: ToolLoopProvider
    ctx: ToolContext
    budgets: Budgets
    clock: Callable[[], float]
    messages: list[Message]
    sleep: Callable[[float], None]
    deadline: float
    waited: float = 0.0
    steps: list[StepRecord] = field(default_factory=list)
    usage: Usage = Usage()
    turns: int = 0
    tool_calls: int = 0
    retries: int = 0
    forced_reason: ForcedReason | None = None

    def step(self, tool_choice: ToolChoice, max_tokens: int) -> StepResponse:
        """One turn. A transient provider error is retried once; the retry is not a turn."""
        try:
            response = self._call(tool_choice, max_tokens)
        except ProviderError as error:
            if error.kind not in TRANSIENT_KINDS:
                raise
            self._wait(error.wait_s)
            self.retries += 1
            response = self._call(tool_choice, max_tokens)
        self.turns += 1
        self.usage = self.usage + response.usage
        self.steps.append(
            StepRecord("model", stop_reason=response.stop_reason, latency_ms=response.latency_ms, usage=response.usage)
        )
        return response

    def _wait(self, seconds: float) -> None:
        seconds = min(seconds, self.budgets.max_retry_wait_s - self.waited, self.deadline - self.clock())
        if seconds > 0:
            self.waited += seconds
            self.sleep(seconds)

    def _call(self, tool_choice: ToolChoice, max_tokens: int) -> StepResponse:
        return self.provider.step(INSTRUCTIONS_V6, self.messages, LOOP_TOOLS, tool_choice, max_tokens)

    def result(self, final_args: dict | None = None, failure: FailureCode | None = None, kind: str | None = None) -> LoopResult:
        return LoopResult(
            final_args=final_args,
            failure_code=failure,
            forced_submit=self.forced_reason is not None,
            turns=self.turns,
            tool_calls=self.tool_calls,
            usage=self.usage,
            steps=tuple(self.steps),
            forced_reason=self.forced_reason,
            provider_error_kind=kind,
            provider_retries=self.retries,
        )

    def budget_reached(self) -> ForcedReason | None:
        if self.turns >= self.budgets.max_turns - 1:
            return "turns"
        if self.tool_calls >= self.budgets.max_tool_calls:
            return "tool_calls"
        if self.clock() > self.deadline - self.budgets.submit_reserve_s:
            return "wall_clock"
        if estimate_input_tokens(INSTRUCTIONS_V6, LOOP_TOOLS, self.messages) > self.budgets.max_input_tokens:
            return "input_tokens"
        return None

    def run_calls(self, response: StepResponse, calls: list[ToolCall]) -> dict | None:
        """Run a turn's tool calls in order. Returns the submit arguments if one of them is the submit."""
        results: list[ToolResultBlock] = []
        for call in calls:
            if call.name == SUBMIT_FINDINGS:
                self.steps.append(StepRecord("submit", tool=SUBMIT_FINDINGS, call_id=call.call_id))
                return call.args  # the loop ends here: calls after it are not run
            call_no = None
            if self.tool_calls >= self.budgets.max_tool_calls:
                content, is_error, latency = {"error": BUDGET_REACHED}, True, 0
            else:
                started = self.clock()
                result = run_tool(self.ctx, call.name, call.args)
                latency = round((self.clock() - started) * 1000)
                self.tool_calls += 1
                call_no = self.ctx.tool_calls
                content, is_error = result.content, result.is_error
            results.append(ToolResultBlock(call.call_id, content, is_error))
            self.steps.append(
                StepRecord(
                    "tool",
                    tool=call.name,
                    args=call.args if isinstance(call.args, dict) else None,
                    result_chars=len(_dump(content)),
                    is_error=is_error,
                    latency_ms=latency,
                    call_id=call.call_id,
                    call_no=call_no,
                )
            )
        self.messages.append(Message("assistant", response.blocks))
        self.messages.append(Message("user", tuple(results)))
        return None

    def force_submit(self, reason: ForcedReason) -> LoopResult:
        self.forced_reason = reason
        _to_user(self.messages, Text(BUDGET_MESSAGE))
        response = self.step(ToolChoice(SUBMIT_FINDINGS), self.budgets.submit_max_tokens)
        if response.stop_reason == "refused":
            return self.result(failure="provider_refused")
        if response.stop_reason == "context_exceeded":
            return self.result(failure="context_exceeded")
        if response.stop_reason == "tool_use":  # anything else may hold a call that was cut short
            for block in response.blocks:
                if isinstance(block, ToolCall) and block.name == SUBMIT_FINDINGS and isinstance(block.args, dict):
                    self.steps.append(StepRecord("submit", tool=SUBMIT_FINDINGS, call_id=block.call_id))
                    return self.result(final_args=block.args)
        return self.result(failure="invalid_output")

    def run(self) -> LoopResult:
        reminded = False
        while True:
            reason = self.budget_reached()
            if reason is not None:
                return self.force_submit(reason)
            response = self.step(AUTO, self.budgets.explore_max_tokens)
            calls = [block for block in response.blocks if isinstance(block, ToolCall)]
            if response.stop_reason == "refused":
                return self.result(failure="provider_refused")
            if response.stop_reason == "context_exceeded":
                return self.result(failure="context_exceeded")  # nothing in the turn is run
            if response.stop_reason == "tool_use" and calls:
                final_args = self.run_calls(response, calls)
                if final_args is not None:
                    return self.result(final_args=final_args)
            elif response.stop_reason == "end_turn" and not reminded:
                reminded = True
                text = tuple(block for block in response.blocks if isinstance(block, Text) and block.text)
                if text:  # an empty assistant message is not sent back
                    self.messages.append(Message("assistant", text))
                _to_user(self.messages, Text(SUBMIT_REMINDER))
            else:
                # end_turn again, max_tokens, malformed, or tool_use without a call.
                # The turn's blocks are dropped: a call in them may be cut short and has no result.
                forced = "malformed" if response.stop_reason == "tool_use" else response.stop_reason
                return self.force_submit(forced)


def run_loop(
    provider: ToolLoopProvider,
    overview_text: str,
    tool_ctx: ToolContext,
    budgets: Budgets = Budgets(),
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> LoopResult:
    """Run one investigation's tool loop. Never raises for a provider failure: see `failure_code`."""
    messages = [Message("user", (Text(overview_text),))]
    run = _Run(provider, tool_ctx, budgets, clock, messages, sleep, clock() + budgets.wall_clock_s)
    try:
        return run.run()
    except ProviderError as error:
        return run.result(failure="provider_error", kind=error.kind)
