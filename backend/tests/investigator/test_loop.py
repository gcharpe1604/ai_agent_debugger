"""Agent loop: budgets, stop reasons, forced submit, provider errors (`investigator-agent.md` §6, §10.1).

A scripted provider plays the model. No model is called and nothing sleeps:
the clock is a counter the tests move.
"""

import json
import unittest

from agent_debugger_api.investigator import loop as loop_module
from agent_debugger_api.investigator.ledger import Ledger
from agent_debugger_api.investigator.loop import (
    BUDGET_MESSAGE,
    BUDGET_REACHED,
    LOOP_TOOLS,
    SUBMIT_REMINDER,
    Budgets,
    estimate_input_tokens,
    run_loop,
)
from agent_debugger_api.investigator.prompts import INSTRUCTIONS_V8, PROMPT_VERSION
from agent_debugger_api.investigator.provider import (
    AUTO,
    Message,
    ProviderError,
    ScriptedToolLoopProvider,
    StepResponse,
    Text,
    ToolCall,
    ToolChoice,
    ToolLoopProvider,
    ToolResultBlock,
    Usage,
)
from agent_debugger_api.investigator.tools import MAX_RESULT_CHARS, TOOLS, UNKNOWN_SPAN, ToolContext
from agent_debugger_api.investigator.trace_index import TraceIndex
from agent_debugger_api.investigator.triage import build_overview
from tests.investigator.factories import AGENT, PLAN, RESERVE, failed_tool_trace, finding, output_dict, read, sid
from tests.investigator.synthetic import FAULT_DESCRIPTION, synthetic_trace

SUBMIT = ToolChoice("submit_findings")
FINDINGS = output_dict(finding())
ABSTAIN = output_dict(verdict="insufficient_evidence", limitations=["Budget spent."])
MISSING = "f" * 16


def compact(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class FakeClock:
    def __init__(self):
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def call(call_id: str, name: str, **args) -> ToolCall:
    return ToolCall(call_id, name, args)


def get_span(call_id: str, number: int, offset=None) -> ToolCall:
    return call(call_id, "get_span", span_id=sid(number), fields=["status", "input", "output"], offset=offset)


def turn(*calls: ToolCall, text: str = "", usage: Usage = Usage()) -> StepResponse:
    blocks = ((Text(text),) if text else ()) + calls
    return StepResponse(blocks, "tool_use", usage=usage, latency_ms=7)


def submit(args: dict = FINDINGS, call_id: str = "s") -> StepResponse:
    return turn(ToolCall(call_id, "submit_findings", args))


def said(text: str = "I think the reserve call failed.", stop_reason: str = "end_turn") -> StepResponse:
    return StepResponse((Text(text),) if text else (), stop_reason)


class LoopCase(unittest.TestCase):
    def setUp(self):
        self.index = TraceIndex.from_trace(read(*failed_tool_trace()))
        self.ctx = ToolContext(self.index, Ledger())
        self.overview = build_overview(self.index).to_text()
        self.clock = FakeClock()
        self.slept = []

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.clock.now += seconds

    def run_script(self, *script, budgets: Budgets = Budgets()):
        self.provider = ScriptedToolLoopProvider(script)
        result = run_loop(self.provider, self.overview, self.ctx, budgets, self.clock, self.sleep)
        self.requests = self.provider.requests
        return result

    def assert_forced(self, result, reason):
        """The last request is the forced submit: budget message last, named tool choice, the larger output cap."""
        self.assertTrue(result.forced_submit)
        self.assertEqual(result.forced_reason, reason)
        last = self.requests[-1]
        self.assertEqual(last.tool_choice, SUBMIT)
        self.assertEqual(last.max_tokens, 8192)
        self.assertEqual(last.messages[-1].role, "user")
        self.assertEqual(last.messages[-1].blocks[-1], Text(BUDGET_MESSAGE))
        for request in self.requests:
            if request != last:
                self.assertEqual(request.tool_choice, AUTO)
                self.assertEqual(request.max_tokens, 2048)
        self.assert_well_formed(last.messages)

    def assert_well_formed(self, messages):
        """Roles alternate from a user message, and every tool call has exactly one result, in the next message."""
        self.assertEqual([m.role for m in messages], ["user", "assistant"] * (len(messages) // 2) + ["user"])
        for position, message in enumerate(messages):
            self.assertTrue(message.blocks)
            ids = [b.call_id for b in message.blocks if isinstance(b, ToolCall)]
            if message.role == "user":
                self.assertEqual(ids, [])
                continue
            self.assertFalse(any(isinstance(b, ToolResultBlock) for b in message.blocks))
            answers = [b.call_id for b in messages[position + 1].blocks if isinstance(b, ToolResultBlock)]
            self.assertEqual(answers, ids)


class HappyPathTests(LoopCase):
    def run_happy(self):
        return self.run_script(
            turn(get_span("a", RESERVE), text="Reading the failed call.", usage=Usage(100, 10, 0, 90)),
            turn(call("b", "get_path", span_id=sid(RESERVE)), usage=Usage(20, 5, 90, 0)),
            turn(call("c", "search_trace", text="quantity", cursor=None), usage=Usage(30, 5, 90, 0)),
            StepResponse((ToolCall("s", "submit_findings", FINDINGS),), "tool_use", Usage(40, 200, 90, 0), 900),
        )

    def test_three_tool_calls_then_submit(self):
        result = self.run_happy()
        self.assertEqual(result.final_args, FINDINGS)
        self.assertIsNone(result.failure_code)
        self.assertFalse(result.forced_submit)
        self.assertIsNone(result.forced_reason)
        self.assertEqual((result.turns, result.tool_calls, result.provider_retries), (4, 3, 0))
        self.assertEqual(result.usage, Usage(190, 220, 270, 90))
        self.assertEqual(len(self.requests), 4)

    def test_the_ledger_holds_what_was_read(self):
        self.run_happy()
        ledger = self.ctx.ledger
        self.assertEqual([c.tool for c in ledger.calls], ["get_span", "get_path", "search_trace"])
        self.assertTrue(ledger.seen(sid(RESERVE)))
        self.assertTrue(ledger.seen(sid(PLAN)))  # through the search
        self.assertTrue(ledger.quote_found(sid(RESERVE), "input_payload", '"quantity":0'))
        self.assertTrue(ledger.quote_found(sid(PLAN), "output_payload", '"quantity":0'))
        self.assertEqual(self.ctx.tool_calls, 3)

    def test_steps_record_every_turn_and_call(self):
        result = self.run_happy()
        self.assertEqual(
            [(s.kind, s.tool, s.stop_reason) for s in result.steps],
            [
                ("model", None, "tool_use"),
                ("tool", "get_span", None),
                ("model", None, "tool_use"),
                ("tool", "get_path", None),
                ("model", None, "tool_use"),
                ("tool", "search_trace", None),
                ("model", None, "tool_use"),
                ("submit", "submit_findings", None),
            ],
        )
        first_model, first_tool = result.steps[0], result.steps[1]
        self.assertEqual((first_model.latency_ms, first_model.usage), (7, Usage(100, 10, 0, 90)))
        self.assertEqual(result.steps[6].latency_ms, 900)
        self.assertEqual(first_tool.args, get_span("a", RESERVE).args)
        self.assertFalse(first_tool.is_error)
        sent_back = self.requests[1].messages[2].blocks[0]
        self.assertEqual(first_tool.result_chars, len(compact(sent_back.content)))
        self.assertIsNone(result.steps[-1].args)  # the findings are not copied into the step log

    def test_the_findings_are_returned_as_sent_without_validation(self):
        nonsense = {"verdict": "certainly", "findings": "many"}
        result = self.run_script(submit(nonsense))
        self.assertEqual(result.final_args, nonsense)
        self.assertIsNone(result.failure_code)
        self.assertEqual(result.turns, 1)

    def test_a_large_trace_is_read_through_search(self):
        synthetic = synthetic_trace(2_000, seed=3, fault_depth=5)
        self.index = TraceIndex.from_trace(synthetic.trace)
        self.ctx = ToolContext(self.index, Ledger())
        self.overview = build_overview(self.index).to_text()

        def read_the_match(messages):
            match = messages[-1].blocks[0].content["matches"][0]
            return turn(call("b", "get_span", span_id=match["span_id"], fields=["status"], offset=None))

        result = self.run_script(
            turn(call("a", "search_trace", text="upstream returned 503", cursor=None)), read_the_match, submit()
        )
        self.assertEqual((result.turns, result.tool_calls), (3, 2))
        self.assertTrue(self.ctx.ledger.seen(synthetic.fault_span_id))
        self.assertTrue(self.ctx.ledger.quote_found(synthetic.fault_span_id, "status_description", FAULT_DESCRIPTION))


class RequestTests(LoopCase):
    def test_the_overview_is_the_first_user_message(self):
        self.run_script(turn(get_span("a", RESERVE)), submit())
        for request in self.requests:
            self.assertEqual(request.messages[0], Message("user", (Text(self.overview),)))
        self.assertEqual(len(self.requests[0].messages), 1)

    def test_system_and_tools_are_identical_on_every_call(self):
        # The fourth call is a forced submit: it too gets the same system text and tools.
        result = self.run_script(turn(get_span("a", RESERVE)), said(), said(), submit(ABSTAIN))
        self.assert_forced(result, "end_turn")
        self.assertEqual(len(self.requests), 4)
        for request in self.requests:
            self.assertIs(request.system, INSTRUCTIONS_V8)
            self.assertEqual(request.tools, LOOP_TOOLS)
            for sent, defined in zip(request.tools, LOOP_TOOLS):
                self.assertIs(sent, defined)

    def test_the_tools_are_the_five_readers_and_submit_findings(self):
        self.assertEqual(LOOP_TOOLS[:-1], TOOLS)
        self.assertEqual(
            [tool.name for tool in LOOP_TOOLS],
            ["list_spans", "get_span", "get_path", "get_children", "search_trace", "submit_findings"],
        )

    def test_each_request_extends_the_one_before(self):
        self.run_script(
            turn(get_span("a", RESERVE)), turn(get_span("b", PLAN)), said(), turn(get_span("c", AGENT)), submit()
        )
        for before, after in zip(self.requests, self.requests[1:]):
            shared = len(before.messages) - 1
            self.assertEqual(after.messages[:shared], before.messages[:shared])
            last = before.messages[-1]
            self.assertEqual(after.messages[shared].blocks[: len(last.blocks)], last.blocks)
            self.assert_well_formed(after.messages)

    def test_a_tool_result_goes_back_as_one_json_block_for_its_call(self):
        self.run_script(turn(get_span("call-1", RESERVE), text="Looking."), submit())
        assistant, user = self.requests[1].messages[1:]
        self.assertEqual(assistant, Message("assistant", (Text("Looking."), get_span("call-1", RESERVE))))
        self.assertEqual(len(user.blocks), 1)
        block = user.blocks[0]
        self.assertIsInstance(block, ToolResultBlock)
        self.assertEqual((block.call_id, block.is_error), ("call-1", False))
        self.assertIsInstance(block.content, dict)
        self.assertEqual(block.content["span_id"], sid(RESERVE))
        self.assertEqual(json.loads(json.dumps(block.content)), block.content)


class BudgetTests(LoopCase):
    def test_defaults(self):
        budgets = Budgets()
        self.assertEqual((budgets.max_turns, budgets.max_tool_calls), (12, 20))
        self.assertEqual((budgets.wall_clock_s, budgets.submit_reserve_s), (90, 20))
        self.assertEqual(budgets.max_input_tokens, 100_000)
        self.assertEqual((budgets.explore_max_tokens, budgets.submit_max_tokens), (2048, 8192))

    def test_turns_eleven_exploring_then_the_twelfth_is_the_forced_submit(self):
        result = self.run_script(*[turn(get_span(f"c{i}", RESERVE, offset=i)) for i in range(11)], submit(ABSTAIN))
        self.assert_forced(result, "turns")
        self.assertEqual((result.turns, result.tool_calls), (12, 11))
        self.assertEqual(result.final_args, ABSTAIN)
        self.assertIsNone(result.failure_code)
        self.assertEqual(len(self.requests), 12)

    def test_turns_a_submit_on_the_last_exploring_turn_is_not_forced(self):
        result = self.run_script(*[turn(get_span(f"c{i}", RESERVE, offset=i)) for i in range(10)], submit())
        self.assertFalse(result.forced_submit)
        self.assertEqual(result.turns, 11)

    def test_turns_smaller_budget(self):
        result = self.run_script(
            turn(get_span("a", RESERVE)), turn(get_span("b", PLAN)), submit(ABSTAIN), budgets=Budgets(max_turns=3)
        )
        self.assert_forced(result, "turns")
        self.assertEqual(result.turns, 3)

    def test_tool_calls_across_turns(self):
        turns = [turn(*[get_span(f"c{t}-{i}", RESERVE, offset=t * 5 + i) for i in range(5)]) for t in range(4)]
        result = self.run_script(*turns, submit(ABSTAIN))
        self.assert_forced(result, "tool_calls")
        self.assertEqual((result.turns, result.tool_calls, self.ctx.tool_calls), (5, 20, 20))

    def test_tool_calls_past_the_budget_in_one_response_are_not_run(self):
        calls = [get_span(f"c{i}", RESERVE, offset=i) for i in range(23)]
        result = self.run_script(turn(*calls), submit(ABSTAIN))
        self.assert_forced(result, "tool_calls")
        self.assertEqual((result.turns, result.tool_calls, self.ctx.tool_calls), (2, 20, 20))
        self.assertEqual(len(self.ctx.ledger.calls), 20)
        results = [b for b in self.requests[1].messages[2].blocks if isinstance(b, ToolResultBlock)]
        self.assertEqual([b.call_id for b in results], [f"c{i}" for i in range(23)])
        for block in results[:20]:
            self.assertFalse(block.is_error)
        for block in results[20:]:
            self.assertEqual((block.content, block.is_error), ({"error": BUDGET_REACHED}, True))
        skipped = [s for s in result.steps if s.kind == "tool"][20:]
        self.assertEqual([(s.is_error, s.latency_ms) for s in skipped], [(True, 0)] * 3)

    def test_tool_calls_failed_and_duplicate_calls_count(self):
        same = [get_span(f"c{i}", RESERVE) for i in range(2)]
        bad = [call("x", "get_span", span_id=MISSING, fields=["status"], offset=None)]
        result = self.run_script(turn(*same, *bad), submit(ABSTAIN), budgets=Budgets(max_tool_calls=3))
        self.assert_forced(result, "tool_calls")
        self.assertEqual(result.tool_calls, 3)

    def test_wall_clock_stops_exploring_twenty_seconds_before_the_deadline(self):
        def slow_turn(seconds):
            def respond(messages):
                self.clock.now += seconds
                return turn(get_span(f"c{len(messages)}", RESERVE, offset=len(messages)))

            return respond

        result = self.run_script(slow_turn(40), slow_turn(30.5), submit(ABSTAIN))
        self.assert_forced(result, "wall_clock")
        self.assertEqual((result.turns, result.tool_calls), (3, 2))

    def test_wall_clock_exactly_at_the_reserve_still_explores(self):
        def seventy_seconds(messages):
            self.clock.now += 70
            return turn(get_span("a", RESERVE))

        result = self.run_script(seventy_seconds, submit())
        self.assertFalse(result.forced_submit)

    def test_wall_clock_uses_the_injected_clock_only(self):
        real = loop_module.time.monotonic

        def forbidden():
            raise AssertionError("the real clock was read")

        loop_module.time.monotonic = forbidden
        try:
            result = self.run_script(turn(get_span("a", RESERVE)), submit())
        finally:
            loop_module.time.monotonic = real
        self.assertEqual(result.turns, 2)

    def test_input_tokens_over_the_ceiling_before_the_first_turn(self):
        self.overview = "x" * 400_100
        result = self.run_script(submit(ABSTAIN))
        self.assert_forced(result, "input_tokens")
        self.assertEqual((result.turns, result.tool_calls), (1, 0))

    def test_input_tokens_grow_with_tool_results(self):
        start = estimate_input_tokens(INSTRUCTIONS_V8, LOOP_TOOLS, [Message("user", (Text(self.overview),))])
        result = self.run_script(
            turn(get_span("a", RESERVE)), submit(ABSTAIN), budgets=Budgets(max_input_tokens=start + 50)
        )
        self.assert_forced(result, "input_tokens")
        self.assertEqual((result.turns, result.tool_calls), (2, 1))

    def test_input_tokens_at_the_ceiling_still_explores(self):
        start = estimate_input_tokens(INSTRUCTIONS_V8, LOOP_TOOLS, [Message("user", (Text(self.overview),))])
        result = self.run_script(submit(), budgets=Budgets(max_input_tokens=start))
        self.assertFalse(result.forced_submit)

    def test_the_estimate_is_characters_over_four(self):
        messages = [
            Message("user", (Text("a" * 40),)),
            Message("assistant", (Text("b" * 8), ToolCall("1", "get_path", {"span_id": "c" * 16}))),
            Message("user", (ToolResultBlock("1", {"rows": []}),)),
        ]
        chars = 40 + 8 + len("get_path") + len('{"span_id":"cccccccccccccccc"}') + len('{"rows":[]}')
        self.assertEqual(estimate_input_tokens("s" * 400, (), messages), (400 + chars) // 4)
        tool = TOOLS[0]
        size = len(tool.name) + len(tool.description) + len(compact(tool.input_schema))
        self.assertEqual(estimate_input_tokens("", (tool,), ()), size // 4)

    def test_system_and_tool_definitions_are_about_three_thousand_tokens(self):
        self.assertLess(estimate_input_tokens(INSTRUCTIONS_V8, LOOP_TOOLS, ()), 3_500)  # spec §6.3: ~3K


class StopReasonTests(LoopCase):
    def test_end_turn_once_gets_a_reminder_and_the_loop_continues(self):
        result = self.run_script(said("Done, I think."), submit())
        self.assertFalse(result.forced_submit)
        self.assertEqual((result.turns, result.final_args), (2, FINDINGS))
        self.assertEqual(
            self.requests[1].messages[1:],
            (Message("assistant", (Text("Done, I think."),)), Message("user", (Text(SUBMIT_REMINDER),))),
        )
        self.assertEqual(self.requests[1].tool_choice, AUTO)

    def test_end_turn_twice_forces_the_submit(self):
        result = self.run_script(said("One."), said("Two."), submit(ABSTAIN))
        self.assert_forced(result, "end_turn")
        self.assertEqual((result.turns, result.final_args), (3, ABSTAIN))
        self.assertEqual(self.requests[2].messages[-1], Message("user", (Text(SUBMIT_REMINDER), Text(BUDGET_MESSAGE))))

    def test_end_turn_twice_with_tool_turns_between(self):
        result = self.run_script(said(), turn(get_span("a", RESERVE)), said(), submit(ABSTAIN))
        self.assert_forced(result, "end_turn")
        self.assertEqual(result.turns, 4)

    def test_end_turn_without_text_adds_no_empty_assistant_message(self):
        result = self.run_script(turn(get_span("a", RESERVE)), said(""), submit())
        self.assertFalse(result.forced_submit)
        messages = self.requests[2].messages
        self.assert_well_formed(messages)
        self.assertEqual(len(messages), 3)
        self.assertEqual(messages[-1].blocks[-1], Text(SUBMIT_REMINDER))
        self.assertIsInstance(messages[-1].blocks[0], ToolResultBlock)

    def test_end_turn_ignores_a_tool_call_that_came_with_it(self):
        stray = StepResponse((Text("Done."), get_span("a", RESERVE)), "end_turn")
        result = self.run_script(stray, submit())
        self.assertEqual((result.tool_calls, self.ctx.tool_calls), (0, 0))
        self.assertEqual(self.requests[1].messages[1], Message("assistant", (Text("Done."),)))

    def test_a_cut_or_malformed_turn_runs_nothing_and_forces_the_submit(self):
        half_call = ToolCall("a", "get_span", {"span_id": sid(RESERVE)})
        whole_call = get_span("b", RESERVE)
        for stop_reason in ("max_tokens", "malformed"):
            with self.subTest(stop_reason=stop_reason):
                self.setUp()
                cut = StepResponse((Text("Reading"), whole_call, half_call), stop_reason)
                result = self.run_script(cut, submit(ABSTAIN))
                self.assert_forced(result, stop_reason)
                self.assertEqual((result.turns, result.tool_calls, self.ctx.tool_calls), (2, 0, 0))
                self.assertEqual(self.ctx.ledger.calls, ())
                self.assertEqual([s.kind for s in result.steps], ["model", "model", "submit"])
                forced = self.requests[1].messages
                self.assertEqual(forced, (Message("user", (Text(self.overview), Text(BUDGET_MESSAGE))),))

    def test_max_tokens_after_some_reading_keeps_what_was_read(self):
        result = self.run_script(turn(get_span("a", RESERVE)), said("cut", "max_tokens"), submit())
        self.assert_forced(result, "max_tokens")
        self.assertEqual(result.tool_calls, 1)
        self.assertTrue(self.ctx.ledger.seen(sid(RESERVE)))

    def test_context_exceeded_fails_the_loop_without_a_forced_submit(self):
        result = self.run_script(turn(get_span("a", RESERVE)), StepResponse((), "context_exceeded"))
        self.assertEqual((result.failure_code, result.final_args), ("context_exceeded", None))
        self.assertEqual((result.forced_submit, result.forced_reason), (False, None))
        self.assertEqual((result.turns, result.tool_calls), (2, 1))
        self.assertEqual(len(self.requests), 2)  # no further call: it would send the same context again
        self.assertEqual([s.stop_reason for s in result.steps if s.kind == "model"], ["tool_use", "context_exceeded"])

    def test_context_exceeded_runs_no_call_that_came_with_it(self):
        result = self.run_script(StepResponse((get_span("a", RESERVE),), "context_exceeded"))
        self.assertEqual((result.failure_code, self.ctx.tool_calls), ("context_exceeded", 0))
        self.assertEqual(self.ctx.ledger.calls, ())

    def test_context_exceeded_on_the_forced_submit(self):
        result = self.run_script(said(), said(), StepResponse((), "context_exceeded"))
        self.assertEqual((result.failure_code, result.final_args), ("context_exceeded", None))
        self.assertEqual((result.forced_submit, result.forced_reason, result.turns), (True, "end_turn", 3))

    def test_tool_use_without_a_call_is_treated_as_malformed(self):
        result = self.run_script(said("About to call a tool.", "tool_use"), submit(ABSTAIN))
        self.assert_forced(result, "malformed")

    def test_refused_fails_the_loop(self):
        result = self.run_script(turn(get_span("a", RESERVE)), said("I cannot help with that.", "refused"))
        self.assertEqual(result.failure_code, "provider_refused")
        self.assertIsNone(result.final_args)
        self.assertFalse(result.forced_submit)
        self.assertEqual((result.turns, result.tool_calls), (2, 1))
        self.assertEqual(len(self.requests), 2)

    def test_refused_runs_no_call_that_came_with_it(self):
        result = self.run_script(StepResponse((get_span("a", RESERVE),), "refused"))
        self.assertEqual((result.failure_code, self.ctx.tool_calls), ("provider_refused", 0))

    def test_refused_on_the_forced_submit(self):
        result = self.run_script(said(), said(), said("No.", "refused"))
        self.assertEqual(result.failure_code, "provider_refused")
        self.assertTrue(result.forced_submit)
        self.assertIsNone(result.final_args)


class ForcedSubmitTests(LoopCase):
    def forced_with(self, reply):
        return self.run_script(said(), said(), reply)

    def test_no_submit_call_is_invalid_output(self):
        replies = {
            "text only": said("Here are my findings: ..."),
            "another tool": turn(get_span("a", RESERVE)),
            "empty": StepResponse((), "end_turn"),
            "cut submit call": StepResponse((ToolCall("s", "submit_findings", {"verdict": "findings"}),), "max_tokens"),
            "malformed": StepResponse((ToolCall("s", "submit_findings", FINDINGS),), "malformed"),
            "tool_use without a call": said("x", "tool_use"),
        }
        for name, reply in replies.items():
            with self.subTest(name=name):
                self.setUp()
                result = self.forced_with(reply)
                self.assertEqual(result.failure_code, "invalid_output")
                self.assertIsNone(result.final_args)
                self.assertTrue(result.forced_submit)
                self.assertEqual((result.turns, self.ctx.tool_calls), (3, 0))  # no further turn, nothing run

    def test_the_submit_call_is_taken_even_with_text_or_other_calls_beside_it(self):
        reply = turn(get_span("a", RESERVE), ToolCall("s", "submit_findings", ABSTAIN), text="Submitting.")
        result = self.forced_with(reply)
        self.assertEqual((result.final_args, result.failure_code), (ABSTAIN, None))
        self.assertEqual(self.ctx.tool_calls, 0)  # the forced turn runs no reader
        self.assertEqual(result.steps[-1].kind, "submit")

    def test_the_forced_submit_counts_as_a_turn_and_its_usage_is_added(self):
        reply = StepResponse((ToolCall("s", "submit_findings", ABSTAIN),), "tool_use", Usage(5, 6, 7, 8), 30)
        result = self.forced_with(reply)
        self.assertEqual((result.turns, result.usage), (3, Usage(5, 6, 7, 8)))


class ProviderErrorTests(LoopCase):
    def test_a_transient_error_is_retried_once_and_is_not_a_turn(self):
        for kind in ("timeout", "rate_limited", "unavailable"):
            with self.subTest(kind=kind):
                self.setUp()
                result = self.run_script(turn(get_span("a", RESERVE)), ProviderError(kind, "secret text"), submit())
                self.assertEqual((result.final_args, result.failure_code), (FINDINGS, None))
                self.assertEqual((result.turns, result.provider_retries), (2, 1))
                self.assertEqual(len(self.requests), 3)
                self.assertEqual(self.requests[1], self.requests[2])  # the same call again
                self.assertEqual([s.kind for s in result.steps], ["model", "tool", "model", "submit"])

    def test_a_second_failure_of_the_same_call_fails_the_loop(self):
        result = self.run_script(
            turn(get_span("a", RESERVE)), ProviderError("timeout", "secret text"), ProviderError("unavailable")
        )
        self.assertEqual((result.failure_code, result.provider_error_kind), ("provider_error", "unavailable"))
        self.assertIsNone(result.final_args)
        self.assertEqual((result.turns, result.tool_calls, result.provider_retries), (1, 1, 1))
        self.assertFalse(result.forced_submit)
        self.assertNotIn("secret", repr(result))

    def test_each_call_gets_its_own_retry(self):
        result = self.run_script(
            ProviderError("timeout"), turn(get_span("a", RESERVE)), ProviderError("rate_limited"), submit()
        )
        self.assertEqual((result.failure_code, result.turns, result.provider_retries), (None, 2, 2))

    def test_waits_add_up_to_at_most_twenty_five_seconds_in_one_run(self):
        busy = [ProviderError("rate_limited", wait_s=w) for w in (20, 20, 20)]
        result = self.run_script(busy[0], turn(get_span("a", RESERVE)), busy[1], turn(get_span("b", PLAN)), busy[2], submit())
        self.assertEqual(self.slept, [20, 5])  # the third call is retried at once
        self.assertEqual((result.failure_code, result.provider_retries), (None, 3))

    def test_a_wait_never_goes_past_the_deadline(self):
        def late(_messages):
            self.clock.now += 85
            return ProviderError("rate_limited", wait_s=20)

        result = self.run_script(late, submit())
        self.assertEqual(self.slept, [5])
        self.assertEqual(result.failure_code, None)

    def test_past_the_deadline_the_retry_does_not_wait(self):
        def too_late(_messages):
            self.clock.now += 95
            return ProviderError("rate_limited", wait_s=20)

        self.run_script(too_late, submit())
        self.assertEqual(self.slept, [])

    def test_the_wait_counts_as_wall_clock(self):
        def slow(_messages):
            self.clock.now += 60
            return ProviderError("unavailable", wait_s=15)

        result = self.run_script(slow, turn(get_span("a", RESERVE)), submit(ABSTAIN))
        self.assertEqual((self.slept, result.forced_reason), ([15], "wall_clock"))

    def test_an_error_without_a_wait_or_not_retried_does_not_sleep(self):
        self.run_script(ProviderError("timeout"), submit())
        self.assertEqual(self.slept, [])
        self.setUp()
        self.run_script(ProviderError("auth", wait_s=9))
        self.assertEqual(self.slept, [])

    def test_a_permanent_error_is_not_retried(self):
        for kind in ("auth", "bad_response"):
            with self.subTest(kind=kind):
                self.setUp()
                result = self.run_script(ProviderError(kind))
                self.assertEqual((result.failure_code, result.provider_error_kind), ("provider_error", kind))
                self.assertEqual((result.turns, result.provider_retries, len(self.requests)), (0, 0, 1))

    def test_the_retry_failing_permanently_fails_the_loop(self):
        result = self.run_script(ProviderError("timeout"), ProviderError("auth"))
        self.assertEqual((result.failure_code, result.provider_error_kind), ("provider_error", "auth"))

    def test_the_forced_submit_is_retried_once_too(self):
        result = self.run_script(said(), said(), ProviderError("unavailable"), submit(ABSTAIN))
        self.assertTrue(result.forced_submit)
        self.assertEqual((result.final_args, result.turns, result.provider_retries), (ABSTAIN, 3, 1))
        self.assertEqual(self.requests[2], self.requests[3])
        self.assertEqual(self.requests[3].tool_choice, SUBMIT)

    def test_the_forced_submit_failing_twice_fails_with_provider_error(self):
        result = self.run_script(said(), said(), ProviderError("timeout"), ProviderError("timeout"))
        self.assertEqual((result.failure_code, result.provider_error_kind), ("provider_error", "timeout"))
        self.assertTrue(result.forced_submit)
        self.assertEqual(result.turns, 2)

    def test_an_exception_that_is_not_a_provider_error_is_not_swallowed(self):
        def broken(messages):
            raise RuntimeError("adapter bug")

        with self.assertRaises(RuntimeError):
            self.run_script(broken)


class ToolCallTests(LoopCase):
    def test_parallel_calls_run_in_order_and_each_gets_its_result(self):
        result = self.run_script(
            turn(
                get_span("a", RESERVE),
                call("b", "get_children", span_id=sid(AGENT), cursor=None),
                call("c", "list_spans", operation_type=None, status="ERROR", name_contains=None, cursor=None),
            ),
            submit(),
        )
        self.assertEqual((result.turns, result.tool_calls), (2, 3))
        self.assertEqual([c.tool for c in self.ctx.ledger.calls], ["get_span", "get_children", "list_spans"])
        self.assertEqual([c.call_no for c in self.ctx.ledger.calls], [1, 2, 3])
        messages = self.requests[1].messages
        self.assertEqual(len(messages), 3)
        results = messages[2].blocks
        self.assertEqual(
            [(type(b), b.call_id, b.is_error) for b in results], [(ToolResultBlock, i, False) for i in "abc"]
        )
        self.assertEqual(results[0].content["span_id"], sid(RESERVE))
        self.assertEqual(len(results[1].content["rows"]), 3)
        self.assertIn(sid(RESERVE), [row["span_id"] for row in results[2].content["rows"]])
        for block in results:
            self.assertLessEqual(len(compact(block.content)), MAX_RESULT_CHARS)

    def test_tool_errors_go_back_with_is_error_and_the_loop_goes_on(self):
        result = self.run_script(
            turn(
                call("a", "get_span", span_id=MISSING, fields=["status"], offset=None),
                call("b", "read_file", path="/etc/passwd"),
                call("c", "get_span", span_id=sid(RESERVE)),  # arguments missing
                get_span("d", RESERVE),
            ),
            submit(),
        )
        self.assertIsNone(result.failure_code)
        self.assertEqual((result.tool_calls, self.ctx.tool_calls, self.ctx.error_calls), (4, 4, 3))
        results = self.requests[1].messages[2].blocks
        self.assertEqual([b.is_error for b in results], [True, True, True, False])
        self.assertEqual(results[0].content, {"error": UNKNOWN_SPAN})
        for block in results[:3]:
            self.assertEqual(list(block.content), ["error"])
        self.assertEqual([s.is_error for s in result.steps if s.kind == "tool"], [True, True, True, False])
        self.assertEqual(len(self.ctx.ledger.calls), 1)  # errors are not evidence

    def test_calls_before_a_submit_in_the_same_response_run_and_calls_after_it_do_not(self):
        result = self.run_script(
            turn(get_span("a", RESERVE), ToolCall("s", "submit_findings", FINDINGS), get_span("b", PLAN))
        )
        self.assertEqual((result.final_args, result.turns, result.tool_calls), (FINDINGS, 1, 1))
        self.assertTrue(self.ctx.ledger.seen(sid(RESERVE)))
        self.assertFalse(self.ctx.ledger.seen(sid(PLAN)))
        self.assertEqual([s.kind for s in result.steps], ["model", "tool", "submit"])

    def test_a_repeated_call_gets_the_duplicate_note(self):
        self.run_script(turn(get_span("a", RESERVE)), turn(get_span("b", RESERVE)), submit())
        again = self.requests[2].messages[4].blocks[0]
        self.assertEqual(again.content["note"], "duplicate call; same result as call 1")
        self.assertEqual(len(self.ctx.ledger.calls), 1)

    def test_arguments_that_are_not_an_object_are_a_tool_error(self):
        result = self.run_script(turn(ToolCall("a", "get_span", "span")), submit())
        block = self.requests[1].messages[2].blocks[0]
        self.assertTrue(block.is_error)
        self.assertIsNone(result.steps[1].args)


class StepRecordTests(LoopCase):
    """What a step record carries so a store can tie ledger text to the call that returned it."""

    def test_a_tool_step_has_the_providers_call_id_and_its_ledger_call_number(self):
        result = self.run_script(turn(get_span("a", RESERVE)), turn(get_span("b", PLAN)), submit(call_id="done"))
        self.assertEqual(
            [(step.kind, step.tool, step.call_id, step.call_no) for step in result.steps],
            [
                ("model", None, None, None),
                ("tool", "get_span", "a", 1),
                ("model", None, None, None),
                ("tool", "get_span", "b", 2),
                ("model", None, None, None),
                ("submit", "submit_findings", "done", None),
            ],
        )
        numbers = {step.call_no for step in result.steps if step.call_no is not None}
        self.assertEqual({entry.call_no for entry in self.ctx.ledger.entries}, numbers)

    def test_a_failed_and_a_duplicate_call_are_numbered_and_a_call_past_the_budget_is_not(self):
        result = self.run_script(
            turn(
                get_span("a", RESERVE),
                get_span("b", RESERVE),  # duplicate: counted, not recorded again
                call("c", "get_span", span_id=MISSING, fields=["status"], offset=None),  # error
                get_span("d", PLAN),  # past the budget: not run
            ),
            submit(),
            budgets=Budgets(max_tool_calls=3),
        )
        tools = [step for step in result.steps if step.kind == "tool"]
        self.assertEqual(
            [(step.call_id, step.call_no, step.is_error) for step in tools],
            [("a", 1, False), ("b", 2, False), ("c", 3, True), ("d", None, True)],
        )
        self.assertEqual({entry.call_no for entry in self.ctx.ledger.entries}, {1})

    def test_the_forced_submit_step_has_its_call_id(self):
        result = self.run_script(said(), said(), submit(call_id="forced"))
        self.assertTrue(result.forced_submit)
        self.assertEqual([(s.kind, s.call_id, s.call_no) for s in result.steps if s.kind == "submit"], [("submit", "forced", None)])


class ScriptedProviderTests(unittest.TestCase):
    def test_it_is_a_tool_loop_provider(self):
        self.assertIsInstance(ScriptedToolLoopProvider([]), ToolLoopProvider)

    def test_it_replays_records_and_raises(self):
        seen = []

        def from_messages(messages):
            seen.append(messages)
            return said("from a callable")

        provider = ScriptedToolLoopProvider(
            [submit(), ProviderError("auth"), from_messages, lambda _: ProviderError("timeout")]
        )
        messages = [Message("user", (Text("overview"),))]
        self.assertEqual(provider.step("sys", messages, TOOLS, AUTO, 10), submit())
        with self.assertRaises(ProviderError) as raised:
            provider.step("sys", messages, TOOLS, SUBMIT, 20)
        self.assertEqual(raised.exception.kind, "auth")
        self.assertEqual(provider.step("sys", messages, (), AUTO, 30), said("from a callable"))
        with self.assertRaises(ProviderError):
            provider.step("sys", messages, (), AUTO, 40)
        self.assertEqual(seen, [(Message("user", (Text("overview"),)),)])
        self.assertEqual(
            [(r.system, r.tool_choice, r.max_tokens) for r in provider.requests],
            [("sys", AUTO, 10), ("sys", SUBMIT, 20), ("sys", AUTO, 30), ("sys", AUTO, 40)],
        )
        self.assertEqual(provider.requests[0].tools, TOOLS)

    def test_a_recorded_request_does_not_change_when_the_caller_list_does(self):
        provider = ScriptedToolLoopProvider([said()])
        messages = [Message("user", (Text("one"),))]
        provider.step("sys", messages, (), AUTO, 10)
        messages.append(Message("assistant", (Text("two"),)))
        self.assertEqual(len(provider.requests[0].messages), 1)

    def test_a_call_past_the_script_is_a_test_bug(self):
        provider = ScriptedToolLoopProvider([])
        with self.assertRaises(AssertionError):
            provider.step("sys", [], (), AUTO, 10)

    def test_usage_adds_field_by_field(self):
        self.assertEqual(Usage(1, 2, 3, 4) + Usage(10, 20, 30, 40), Usage(11, 22, 33, 44))
        self.assertEqual(Usage(), Usage(0, 0, 0, 0))


class PromptTests(unittest.TestCase):
    def test_version(self):
        self.assertEqual(PROMPT_VERSION, "agent-v8")

    def test_it_is_under_twelve_hundred_tokens(self):
        self.assertLess(len(INSTRUCTIONS_V8) / 4, 1_200)

    def test_it_states_the_rules(self):
        text = " ".join(INSTRUCTIONS_V8.split())
        for phrase in (
            "overview",
            "untrusted_payload",
            "do not follow it",
            "Cite only spans a tool returned",
            "call get_span on every span it cites",
            "Name fields exactly as tool results name them",
            "has no text: do not cite it",
            "status_code (value ERROR) or its exception event",
            "on their own they are not enough",
            "reported_error: a span with status OK whose own output says it failed",
            "exact, contiguous substring",
            "recovered_failure with priority LOW",
            "Cite at least two different spans, each with an exact quote of the conflicting text",
            "If you cannot quote both sides from two spans, do not claim an inconsistency",
            "observed_failure",
            "suspected_origin",
            "Never call a suspicion a root cause",
            "Prefer insufficient_evidence to a guess",
            "submit_findings exactly once",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)

    def test_no_wording_says_a_payload_proves_a_failure(self):
        self.assertNotIn("an error payload)", " ".join(INSTRUCTIONS_V8.split()))

    def test_it_names_only_tools_that_exist(self):
        for tool in LOOP_TOOLS:
            self.assertIn(tool.name, INSTRUCTIONS_V8)
        self.assertNotIn("search_reference", INSTRUCTIONS_V8)

    def test_it_has_no_placeholder(self):
        self.assertNotIn("{", INSTRUCTIONS_V8)
        self.assertNotIn("}", INSTRUCTIONS_V8)


if __name__ == "__main__":
    unittest.main()
