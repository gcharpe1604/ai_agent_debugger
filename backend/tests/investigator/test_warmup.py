"""Schema warm-up (`investigator-agent.md` §10.4): the call it makes, what it reports, and the gate investigations wait at."""

import logging
import threading
import unittest

from agent_debugger_api.investigator.bedrock_converse import BedrockToolLoopProvider
from agent_debugger_api.investigator.loop import LOOP_TOOLS
from agent_debugger_api.investigator.prompts import INSTRUCTIONS_V4
from agent_debugger_api.investigator.provider import (
    Message,
    ProviderError,
    ScriptedToolLoopProvider,
    StepResponse,
    Text,
    ToolCall,
    ToolChoice,
)
from agent_debugger_api.investigator.schema import SUBMIT_FINDINGS
from agent_debugger_api.investigator.warmup import (
    COLD_MS,
    INTERVAL_S,
    WAIT_S,
    WARM_UP_MAX_TOKENS,
    WARM_UP_TEXT,
    WarmUpGate,
    WarmUpResult,
    warm_up,
)
from tests.investigator.test_bedrock_converse import FakeClient, answer, client_error, use

LOGGER = "agent_debugger_api.investigator.warmup"
SECRET = "ABSKsynthetic-bedrock-key-0123456789"
CUT = StepResponse((), "max_tokens")


class Clock:
    """Each read moves the time on by the next step."""

    def __init__(self, *steps):
        self.now = 100.0
        self.steps = list(steps)

    def __call__(self):
        value = self.now
        if self.steps:
            self.now += self.steps.pop(0)
        return value


class Blocking:
    """A provider whose call waits until the test lets it go."""

    name, model_id = "blocking", "m"

    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls = 0

    def step(self, *args):
        self.calls += 1
        self.entered.set()
        assert self.release.wait(10), "the test never released the warm-up"
        return CUT


class WarmUpCallTests(unittest.TestCase):
    def test_it_is_one_tiny_call_with_the_full_tool_set_and_a_forced_submit(self):
        provider = ScriptedToolLoopProvider([CUT])
        warm_up(provider)
        (request,) = provider.requests
        self.assertEqual(request.system, INSTRUCTIONS_V4)
        self.assertEqual(request.messages, (Message("user", (Text(WARM_UP_TEXT),)),))
        self.assertIs(request.tools, LOOP_TOOLS)  # the same objects a real turn sends
        self.assertEqual(len(request.tools), 6)
        self.assertEqual(request.tool_choice, ToolChoice(SUBMIT_FINDINGS))
        self.assertEqual((request.max_tokens, WARM_UP_MAX_TOKENS), (16, 16))

    def test_through_the_bedrock_adapter_the_request_matches_a_real_turns_tool_config(self):
        client = FakeClient(answer(use("s", SUBMIT_FINDINGS, {}), stop="max_tokens"))
        result = warm_up(BedrockToolLoopProvider("m", "us-east-1", client=client))
        (call,) = client.calls
        self.assertEqual([tool["toolSpec"]["name"] for tool in call["toolConfig"]["tools"]], [tool.name for tool in LOOP_TOOLS])
        self.assertTrue(all(tool["toolSpec"]["strict"] is True for tool in call["toolConfig"]["tools"]))
        self.assertEqual(call["toolConfig"]["toolChoice"], {"tool": {"name": SUBMIT_FINDINGS}})
        self.assertEqual(call["system"][0], {"text": INSTRUCTIONS_V4})
        self.assertEqual(call["inferenceConfig"]["maxTokens"], 16)
        self.assertEqual(call["additionalModelRequestFields"], {"thinking": {"type": "disabled"}})
        self.assertEqual((result.ok, result.stop_reason), (True, "max_tokens"))

    def test_a_fast_answer_is_warm_and_a_slow_one_is_cold(self):
        self.assertEqual(COLD_MS, 10_000)
        for seconds, cold in ((1.2, False), (9.999, False), (10.0, True), (87.5, True)):
            with self.subTest(seconds=seconds):
                result = warm_up(ScriptedToolLoopProvider([CUT]), Clock(seconds))
                self.assertEqual(result, WarmUpResult(True, round(seconds * 1000), cold, "max_tokens", None))

    def test_any_answer_counts_whatever_the_model_said(self):
        for response in (StepResponse((ToolCall("s", SUBMIT_FINDINGS, {}),), "tool_use"), StepResponse((), "refused")):
            result = warm_up(ScriptedToolLoopProvider([response]), Clock(1.0))
            self.assertEqual((result.ok, result.stop_reason, result.error_kind), (True, response.stop_reason, None))

    def test_a_provider_error_is_reported_by_kind_and_is_not_retried(self):
        provider = ScriptedToolLoopProvider([ProviderError("rate_limited", f"text {SECRET}")])
        result = warm_up(provider, Clock(0.4))
        self.assertEqual(result, WarmUpResult(False, 400, False, None, "rate_limited"))
        self.assertEqual(len(provider.requests), 1)
        self.assertNotIn(SECRET, repr(result))

    def test_a_timed_out_warm_up_is_cold(self):
        result = warm_up(ScriptedToolLoopProvider([ProviderError("timeout")]), Clock(120.0))
        self.assertEqual((result.ok, result.cold, result.error_kind), (False, True, "timeout"))

    def test_it_never_raises(self):
        class Broken:
            name, model_id = "broken", "m"

            def step(self, *args):
                raise RuntimeError(f"boom {SECRET}")

        result = warm_up(Broken(), Clock(0.1))
        self.assertEqual((result.ok, result.error_kind), (False, "internal_error"))


class GateTests(unittest.TestCase):
    def test_an_idle_gate_does_not_hold_anything(self):
        gate = WarmUpGate(ScriptedToolLoopProvider([]))
        self.assertTrue(gate.wait(0))
        self.assertIsNone(gate.last)

    def test_wait_blocks_while_a_warm_up_runs_and_returns_when_it_ends(self):
        provider = Blocking()
        gate = WarmUpGate(provider)
        runner = threading.Thread(target=gate.run, daemon=True)
        runner.start()
        self.assertTrue(provider.entered.wait(10))
        self.assertFalse(gate.wait(0.05))  # still running
        waited = []
        waiter = threading.Thread(target=lambda: waited.append(gate.wait(10)), daemon=True)
        waiter.start()
        waiter.join(0.1)
        self.assertTrue(waiter.is_alive())
        provider.release.set()
        waiter.join(10)
        runner.join(10)
        self.assertEqual(waited, [True])
        self.assertTrue(gate.wait(0))
        self.assertEqual((gate.last.ok, gate.last.stop_reason), (True, "max_tokens"))

    def test_begin_holds_investigations_before_the_thread_has_made_its_call(self):
        gate = WarmUpGate(ScriptedToolLoopProvider([CUT]))
        gate.begin()
        self.assertFalse(gate.wait(0))
        gate.run()
        self.assertTrue(gate.wait(0))

    def test_a_failed_warm_up_frees_the_gate_and_is_logged_by_kind_only(self):
        client = FakeClient(client_error("AccessDeniedException"))
        gate = WarmUpGate(BedrockToolLoopProvider("m", "us-east-1", client=client), Clock(0.3))
        with self.assertLogs(LOGGER, logging.INFO) as logs:
            result = gate.run()
        self.assertEqual((result.ok, result.error_kind), (False, "auth"))
        self.assertTrue(gate.wait(0))
        (record,) = logs.records
        self.assertEqual(record.levelno, logging.WARNING)
        self.assertEqual(
            record.getMessage(), "investigator warm-up: ok=false latency_ms=300 cold=false stop_reason=None error_kind=auth"
        )
        self.assertNotIn(SECRET, record.getMessage())

    def test_a_good_warm_up_logs_latency_and_cold_at_info(self):
        gate = WarmUpGate(ScriptedToolLoopProvider([CUT]), Clock(42.0))
        with self.assertLogs(LOGGER, logging.INFO) as logs:
            gate.run()
        (record,) = logs.records
        self.assertEqual(record.levelno, logging.INFO)
        self.assertEqual(
            record.getMessage(), "investigator warm-up: ok=true latency_ms=42000 cold=true stop_reason=max_tokens error_kind=None"
        )

    def test_the_wait_is_bounded_and_longer_than_one_provider_call(self):
        from agent_debugger_api.investigator.bedrock_converse import READ_TIMEOUT_S

        self.assertGreater(WAIT_S, READ_TIMEOUT_S)
        self.assertEqual(INTERVAL_S, 12 * 60 * 60)

    def test_start_holds_the_gate_itself_not_only_once_its_thread_runs(self):
        from unittest import mock

        from agent_debugger_api.investigator import warmup

        gate = WarmUpGate(ScriptedToolLoopProvider([CUT]))
        with mock.patch.object(warmup.threading, "Thread") as thread:  # a thread that never gets to run
            gate.start()
        thread.return_value.start.assert_called_once_with()
        self.assertFalse(gate.wait(0))

    def test_start_returns_at_once_warms_up_now_and_again_after_each_interval(self):
        provider = Blocking()
        gate = WarmUpGate(provider)
        thread = gate.start(interval_s=0.01)
        self.addCleanup(lambda: (gate.stop(), provider.release.set(), thread.join(10)))
        self.assertTrue(thread.daemon)
        self.assertFalse(gate.wait(0))  # held from the moment start returned
        self.assertTrue(provider.entered.wait(10))
        provider.release.set()
        deadline = threading.Event()
        for _ in range(500):
            if provider.calls >= 3:
                break
            deadline.wait(0.01)
        self.assertGreaterEqual(provider.calls, 3)
        gate.stop()
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertTrue(gate.wait(1))


if __name__ == "__main__":
    unittest.main()
