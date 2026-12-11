"""Anthropic Messages tool-loop adapter (anthropic_messages.py) against a fake client: no network."""

import json
import unittest
from types import SimpleNamespace as NS

import anthropic
import httpx2

from agent_debugger_api.investigator.anthropic_messages import (
    DEFAULT_MODEL_ID,
    AnthropicToolLoopProvider,
    api_messages,
    error_kind,
    retry_wait_s,
    stop_reason,
)
from agent_debugger_api.investigator.loop import run_loop
from agent_debugger_api.investigator.provider import (
    Message,
    ProviderError,
    Text,
    ToolCall,
    ToolChoice,
    ToolLoopProvider,
    ToolResultBlock,
)
from agent_debugger_api.investigator.schema import SUBMIT_FINDINGS, submit_findings_tool
from agent_debugger_api.investigator.tools import TOOLS

ALL_TOOLS = (*TOOLS, submit_findings_tool())
REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
SECRET = "provider text secret-value"


def response(content=(), stop="end_turn", **usage):
    return NS(content=list(content), stop_reason=stop, usage=NS(**{"input_tokens": 0, "output_tokens": 0, **usage}))


def status_error(cls, status, headers=None):
    return cls(SECRET, response=httpx2.Response(status, request=REQUEST, headers=headers), body={"error": {"message": SECRET}})


class FakeClient:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []
        self.messages = self

    def create(self, **kwargs):
        self.calls.append(json.loads(json.dumps(kwargs)))  # a copy, as sent
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


def provider(*answers):
    return AnthropicToolLoopProvider(client=FakeClient(*answers))


HISTORY = (
    Message("user", (Text("OVERVIEW"), Text("task"))),
    Message("assistant", (Text("looking"), ToolCall("c1", "get_span", {"span_id": "a"}))),
    Message("user", (ToolResultBlock("c1", {"b": 1, "a": "é"}, is_error=True),)),
    Message("user", (Text("reminder"),)),
)


class RequestShapeTests(unittest.TestCase):
    def send(self, tool_choice=ToolChoice(), history=HISTORY):
        p = provider(response())
        p.step("SYSTEM", history, ALL_TOOLS, tool_choice, 512)
        return p._client.calls[0]

    def test_it_is_a_tool_loop_provider_with_the_haiku_default(self):
        p = provider()
        self.assertIsInstance(p, ToolLoopProvider)
        self.assertEqual((p.name, p.model_id, DEFAULT_MODEL_ID), ("anthropic", "claude-haiku-5-5", "claude-haiku-5-5"))

    def test_top_level_fields(self):
        call = self.send()
        self.assertEqual(
            set(call), {"model", "max_tokens", "system", "messages", "tools", "tool_choice", "thinking"}
        )
        self.assertEqual((call["model"], call["max_tokens"]), ("claude-haiku-5-5", 512))
        self.assertEqual(call["system"], [{"type": "text", "text": "SYSTEM"}])

    def test_thinking_is_disabled_on_every_call(self):
        for choice in (ToolChoice(), ToolChoice(SUBMIT_FINDINGS)):
            self.assertEqual(self.send(choice)["thinking"], {"type": "disabled"})

    def test_every_tool_is_strict_and_only_the_last_carries_the_cache_breakpoint(self):
        tools = self.send()["tools"]
        self.assertEqual([t["name"] for t in tools], [t.name for t in ALL_TOOLS])
        for tool, source in zip(tools, ALL_TOOLS):
            self.assertIs(tool["strict"], True)
            self.assertEqual(tool["input_schema"], source.input_schema)
            self.assertEqual(tool["description"], source.description)
        self.assertEqual([("cache_control" in t) for t in tools], [False] * (len(tools) - 1) + [True])
        self.assertEqual(tools[-1]["cache_control"], {"type": "ephemeral"})

    def test_tool_choice_auto_or_named(self):
        self.assertEqual(self.send()["tool_choice"], {"type": "auto"})
        self.assertEqual(self.send(ToolChoice(SUBMIT_FINDINGS))["tool_choice"], {"type": "tool", "name": SUBMIT_FINDINGS})

    def test_messages_blocks_roles_merged_and_overview_cached(self):
        messages = self.send()["messages"]
        self.assertEqual([m["role"] for m in messages], ["user", "assistant", "user"])
        self.assertEqual(
            messages[0]["content"],
            [{"type": "text", "text": "OVERVIEW", "cache_control": {"type": "ephemeral"}}, {"type": "text", "text": "task"}],
        )
        self.assertEqual(
            messages[1]["content"],
            [{"type": "text", "text": "looking"}, {"type": "tool_use", "id": "c1", "name": "get_span", "input": {"span_id": "a"}}],
        )
        result, reminder = messages[2]["content"]
        self.assertEqual(
            result, {"type": "tool_result", "tool_use_id": "c1", "is_error": True, "content": '{"a":"é","b":1}'}
        )
        self.assertEqual(json.loads(result["content"]), {"b": 1, "a": "é"})
        self.assertEqual(reminder, {"type": "text", "text": "reminder"})
        cached = [b for m in messages for b in m["content"] if "cache_control" in b]
        self.assertEqual(len(cached), 1)

    def test_empty_text_is_dropped_and_the_overview_breakpoint_stays_on_the_first_block(self):
        out = api_messages((Message("user", (Text(""), Text("OVERVIEW"))),))
        self.assertEqual(out, [{"role": "user", "content": [{"type": "text", "text": "OVERVIEW"}]}])

    def test_a_successful_tool_result_says_so(self):
        out = api_messages((Message("user", (ToolResultBlock("c", {}),)),))
        self.assertIs(out[0]["content"][0]["is_error"], False)

    def test_an_unknown_block_is_a_type_error(self):
        with self.assertRaises(TypeError):
            api_messages((Message("user", (object(),)),))


class ResponseTests(unittest.TestCase):
    def test_text_and_tool_calls_come_back_other_blocks_are_dropped(self):
        answer = response(
            [
                NS(type="thinking", thinking="x"),
                NS(type="text", text="hi"),
                NS(type="tool_use", id="u1", name="list_spans", input={"status": "ERROR"}),
                NS(type="tool_use", id="u2", name="bad", input="not an object"),
            ],
            stop="tool_use",
            input_tokens=10,
            output_tokens=5,
            cache_read_input_tokens=7,
            cache_creation_input_tokens=3,
        )
        result = provider(answer).step("s", HISTORY, ALL_TOOLS, ToolChoice(), 100)
        self.assertEqual(result.blocks, (Text("hi"), ToolCall("u1", "list_spans", {"status": "ERROR"})))
        self.assertEqual(result.stop_reason, "tool_use")
        self.assertEqual(
            (result.usage.input, result.usage.output, result.usage.cache_read, result.usage.cache_write), (10, 5, 7, 3)
        )

    def test_missing_cache_usage_counts_as_zero(self):
        result = provider(response(cache_read_input_tokens=None)).step("s", HISTORY, ALL_TOOLS, ToolChoice(), 100)
        self.assertEqual((result.usage.cache_read, result.usage.cache_write), (0, 0))

    def test_every_stop_reason(self):
        table = {
            "end_turn": "end_turn",
            "tool_use": "tool_use",
            "max_tokens": "max_tokens",
            "refusal": "refused",
            "model_context_window_exceeded": "context_exceeded",
            "stop_sequence": "malformed",
            "pause_turn": "malformed",
            "something_new": "malformed",
            None: "malformed",
        }
        for value, expected in table.items():
            self.assertEqual(stop_reason(value), expected, value)
            self.assertEqual(provider(response(stop=value)).step("s", HISTORY, ALL_TOOLS, ToolChoice(), 1).stop_reason, expected)


class ErrorTests(unittest.TestCase):
    CASES = [
        (anthropic.APITimeoutError(request=REQUEST), "timeout"),
        (status_error(anthropic.RateLimitError, 429), "rate_limited"),
        (status_error(anthropic.InternalServerError, 500), "unavailable"),
        (status_error(anthropic.OverloadedError, 529), "unavailable"),
        (status_error(anthropic.APIStatusError, 503), "unavailable"),
        (anthropic.APIConnectionError(request=REQUEST), "unavailable"),
        (status_error(anthropic.AuthenticationError, 401), "auth"),
        (status_error(anthropic.PermissionDeniedError, 403), "auth"),
        (status_error(anthropic.BadRequestError, 400), "bad_response"),
        (status_error(anthropic.NotFoundError, 404), "bad_response"),
        (ValueError(SECRET), "bad_response"),
    ]

    def test_each_failure_maps_to_its_kind_and_class_name(self):
        for error, kind in self.CASES:
            with self.subTest(type(error).__name__):
                self.assertEqual(error_kind(error), (kind, type(error).__name__))

    def test_a_provider_error_carries_no_provider_text_and_no_cause(self):
        for error, kind in self.CASES:
            with self.subTest(type(error).__name__), self.assertRaises(ProviderError) as raised:
                provider(error).step("s", HISTORY, ALL_TOOLS, ToolChoice(), 1)
            self.assertEqual(raised.exception.kind, kind)
            self.assertNotIn("secret-value", str(raised.exception))
            self.assertIsNone(raised.exception.__cause__)
            self.assertTrue(raised.exception.__suppress_context__)


class RetryWaitTests(unittest.TestCase):
    BUSY = ((anthropic.RateLimitError, 429), (anthropic.OverloadedError, 529))

    def test_the_header_seconds_up_to_twenty_or_three_without_a_usable_header(self):
        table = {"7": 7, "0": 0, "1.5": 1.5, "20": 20, "21": 20, "3600": 20, None: 3, "": 3, "-1": 3, "nan": 3, "inf": 3,
                 "Wed, 21 Oct 2026 07:28:00 GMT": 3}
        for cls, status in self.BUSY:
            for value, expected in table.items():
                with self.subTest(status=status, value=value):
                    error = status_error(cls, status, None if value is None else {"Retry-After": value})
                    self.assertEqual(retry_wait_s(error), expected)

    def test_other_failures_wait_nothing_even_with_the_header(self):
        header = {"retry-after": "9"}
        for error in (
            status_error(anthropic.InternalServerError, 500, header),
            status_error(anthropic.APIStatusError, 503, header),
            status_error(anthropic.BadRequestError, 400, header),
            anthropic.APITimeoutError(request=REQUEST),
            ValueError(SECRET),
        ):
            with self.subTest(type(error).__name__):
                self.assertEqual(retry_wait_s(error), 0)

    def test_the_loop_waits_before_the_one_retry(self):
        for (cls, status), headers, waited in (
            (self.BUSY[0], {"retry-after": "7"}, 7),
            (self.BUSY[1], {"retry-after": "60"}, 20),
            (self.BUSY[1], None, 3),
        ):
            with self.subTest(status=status, waited=waited):
                submit = {"schema_version": 1, "verdict": "insufficient_evidence", "findings": [], "limitations": ["x"]}
                p = provider(
                    status_error(cls, status, headers),
                    response([NS(type="tool_use", id="t", name=SUBMIT_FINDINGS, input=submit)], "tool_use"),
                )
                events = []
                create = p._client.create
                p._client.create = lambda **kw: (events.append("call"), create(**kw))[1]
                result = run_loop(p, "OVERVIEW", None, sleep=lambda seconds: events.append(seconds))
                self.assertEqual(events, ["call", waited, "call"])
                self.assertEqual((result.final_args, result.provider_retries), (submit, 1))

    def test_a_second_429_fails_and_is_not_waited_for(self):
        busy = [status_error(anthropic.RateLimitError, 429, {"retry-after": "2"}) for _ in range(2)]
        slept = []
        result = run_loop(provider(*busy), "OVERVIEW", None, sleep=slept.append)
        self.assertEqual((slept, result.failure_code, result.provider_error_kind), ([2], "provider_error", "rate_limited"))


class LoopTests(unittest.TestCase):
    def test_a_loop_run_sends_thinking_off_and_strict_tools_on_every_call(self):
        from agent_debugger_api.investigator.ledger import Ledger
        from agent_debugger_api.investigator.tools import ToolContext
        from agent_debugger_api.investigator.trace_index import TraceIndex
        from agent_debugger_api.trace_writer.content_hash import content_hash
        from agent_debugger_api.contracts.fakes import InMemoryTraceStore
        from tests.contracts.factories import PROJECT_A, TRACE_1
        from tests.investigator.factories import failed_tool_trace

        store = InMemoryTraceStore(content_hash)
        store.insert_spans(failed_tool_trace())
        ctx = ToolContext(TraceIndex.from_trace(store.get_trace(PROJECT_A, TRACE_1)), Ledger())
        submit = {"schema_version": 1, "verdict": "insufficient_evidence", "findings": [], "limitations": ["x"]}
        p = provider(
            response([NS(type="tool_use", id="t1", name="list_spans", input={"operation_type": None, "status": "ERROR", "name_contains": None, "cursor": None})], "tool_use"),
            response([NS(type="text", text="done")], "end_turn"),
            response([NS(type="text", text="still")], "end_turn"),
            response([NS(type="tool_use", id="t2", name=SUBMIT_FINDINGS, input=submit)], "tool_use"),
        )
        result = run_loop(p, "OVERVIEW", ctx)
        calls = p._client.calls
        self.assertGreaterEqual(len(calls), 3)
        for call in calls:
            self.assertEqual(call["thinking"], {"type": "disabled"})
            self.assertTrue(all(t["strict"] for t in call["tools"]))
        self.assertEqual(calls[-1]["tool_choice"], {"type": "tool", "name": SUBMIT_FINDINGS})
        for call in calls:  # roles always alternate after merging
            roles = [m["role"] for m in call["messages"]]
            self.assertTrue(all(a != b for a, b in zip(roles, roles[1:])), roles)
        self.assertEqual(result.final_args, submit)


if __name__ == "__main__":
    unittest.main()
