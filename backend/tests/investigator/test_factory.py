"""Provider and mode selection from the environment, and the default no-model loop provider."""

import unittest
from unittest import mock

from agent_debugger_api.contracts.fakes import InMemoryTraceStore
from agent_debugger_api.investigator import anthropic_messages, bedrock_converse
from agent_debugger_api.investigator.attempts import InMemoryAttemptStore
from agent_debugger_api.investigator.bedrock_converse import BedrockToolLoopProvider
from agent_debugger_api.investigator.engine_agent import AgentInvestigator
from agent_debugger_api.investigator.factory import (
    NO_MODEL,
    ProviderNotConfigured,
    ScriptedReader,
    loop_provider_from_env,
    mode_from_env,
)
from agent_debugger_api.investigator.grounding import PAYLOAD_LIMITATION
from agent_debugger_api.investigator.provider import ToolLoopProvider
from agent_debugger_api.trace_writer.content_hash import content_hash
from tests.contracts.factories import PROJECT_A, TRACE_1
from tests.investigator.factories import RESERVE, failed_tool_trace, retry_trace, sid

class ModeTests(unittest.TestCase):
    def test_agent_is_the_default_and_single_is_chosen_by_name(self):
        self.assertEqual(mode_from_env({}), "agent")
        self.assertEqual(mode_from_env({"INVESTIGATOR_MODE": ""}), "agent")
        self.assertEqual(mode_from_env({"INVESTIGATOR_MODE": " Single "}), "single")
        self.assertEqual(mode_from_env({"INVESTIGATOR_MODE": "AGENT"}), "agent")

    def test_another_mode_is_refused_without_repeating_it(self):
        with self.assertRaises(ProviderNotConfigured) as raised:
            mode_from_env({"INVESTIGATOR_MODE": "secret-value"})
        self.assertNotIn("secret-value", str(raised.exception))

    def test_the_process_environment_is_read_when_none_is_given(self):
        with mock.patch.dict("os.environ", {"INVESTIGATOR_MODE": "single"}, clear=True):
            self.assertEqual(mode_from_env(), "single")


class LoopProviderTests(unittest.TestCase):
    def test_scripted_is_the_default(self):
        for env in ({}, {"INVESTIGATOR_PROVIDER": ""}, {"INVESTIGATOR_PROVIDER": "Scripted"}):
            provider = loop_provider_from_env(env)
            self.assertIsInstance(provider, ScriptedReader)
            self.assertIsInstance(provider, ToolLoopProvider)
        self.assertEqual((provider.name, provider.model_id), ("stub-scripted-loop", "scripted-1"))

    def test_bedrock_builds_the_converse_tool_loop_adapter(self):
        client = object()
        env = {"INVESTIGATOR_PROVIDER": " Bedrock ", "INVESTIGATOR_MODEL_ID": "us.example.model", "AWS_REGION": "us-west-2"}
        with mock.patch.object(bedrock_converse, "make_client", return_value=client) as make_client:
            provider = loop_provider_from_env(env)
        self.assertIsInstance(provider, BedrockToolLoopProvider)
        self.assertIsInstance(provider, ToolLoopProvider)
        self.assertEqual((provider.name, provider.model_id, provider.region), ("bedrock", "us.example.model", "us-west-2"))
        self.assertIs(provider._client, client)
        make_client.assert_called_once_with("us-west-2", bedrock_converse.READ_TIMEOUT_S)

    def test_bedrock_needs_no_setting_but_its_name(self):
        with mock.patch.object(bedrock_converse, "make_client", return_value=object()):
            provider = loop_provider_from_env({"INVESTIGATOR_PROVIDER": "bedrock"})
        self.assertEqual((provider.model_id, provider.region), (bedrock_converse.DEFAULT_MODEL_ID, "us-east-1"))

    def test_a_bedrock_client_that_cannot_be_built_is_not_configured_without_the_reason(self):
        failure = ValueError("bad region secret-value")
        with mock.patch.object(bedrock_converse, "make_client", side_effect=failure), self.assertRaises(ProviderNotConfigured) as raised:
            loop_provider_from_env({"INVESTIGATOR_PROVIDER": "bedrock", "AWS_REGION": "secret-value"})
        self.assertNotIn("secret-value", str(raised.exception))
        self.assertIsNone(raised.exception.__cause__)

    def test_anthropic_builds_the_messages_adapter_with_the_key_from_the_environment(self):
        with mock.patch.object(anthropic_messages, "make_client", return_value=object()):
            provider = loop_provider_from_env({"INVESTIGATOR_PROVIDER": " Anthropic ", "ANTHROPIC_API_KEY": "k"})
        self.assertIsInstance(provider, anthropic_messages.AnthropicToolLoopProvider)
        self.assertIsInstance(provider, ToolLoopProvider)
        self.assertEqual((provider.name, provider.model_id), ("anthropic", "claude-haiku-5-5"))
        with mock.patch.object(anthropic_messages, "make_client", return_value=object()):
            provider = loop_provider_from_env(
                {"INVESTIGATOR_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": "k", "INVESTIGATOR_MODEL_ID": "claude-x"}
            )
        self.assertEqual(provider.model_id, "claude-x")

    def test_anthropic_without_a_key_is_not_configured_and_makes_no_client(self):
        with mock.patch.object(anthropic_messages, "make_client") as make_client, self.assertRaises(ProviderNotConfigured) as raised:
            loop_provider_from_env({"INVESTIGATOR_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": " "})
        make_client.assert_not_called()
        self.assertIsNone(raised.exception.__cause__)

    def test_an_anthropic_client_that_cannot_be_built_is_not_configured_without_the_reason(self):
        failure = ValueError("secret-value")
        with mock.patch.object(anthropic_messages, "make_client", side_effect=failure), self.assertRaises(ProviderNotConfigured) as raised:
            loop_provider_from_env({"INVESTIGATOR_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": "secret-value"})
        self.assertNotIn("secret-value", str(raised.exception))

    def test_another_name_is_refused_without_repeating_it(self):
        for name in ("openai", "secret-value"):
            with self.assertRaises(ProviderNotConfigured) as raised:
                loop_provider_from_env({"INVESTIGATOR_PROVIDER": name})
            self.assertNotIn("secret-value", str(raised.exception))


class ScriptedReaderTests(unittest.TestCase):
    def run_on(self, records, provider=None):
        traces = InMemoryTraceStore(content_hash)
        traces.insert_spans(records)
        attempts = InMemoryAttemptStore()
        attempt = AgentInvestigator(traces, provider or ScriptedReader(), attempts).investigate(PROJECT_A, TRACE_1)
        return attempt, attempts.steps(attempt.attempt_id), attempts.ledgers.get(attempt.attempt_id, ())

    def test_it_lists_the_error_spans_reads_the_first_and_abstains(self):
        attempt, steps, ledger = self.run_on(failed_tool_trace())
        self.assertEqual((attempt.status, attempt.outcome, attempt.findings), ("completed", "insufficient_evidence", ()))
        self.assertEqual((attempt.limitations, attempt.candidate_count), ((NO_MODEL,), 0))
        self.assertEqual((attempt.turns, attempt.tool_calls, attempt.forced_submit), (3, 2, False))
        tools = [(step.tool, step.args, step.is_error) for step in steps if step.kind == "tool"]
        self.assertEqual(tools[0], ("list_spans", {"operation_type": None, "status": "ERROR", "name_contains": None, "cursor": None}, False))
        self.assertEqual((tools[1][0], tools[1][2]), ("get_span", False))
        self.assertIn(sid(RESERVE), {entry.span_id for entry in ledger})  # the failed call was read
        self.assertEqual(steps[-1].kind, "submit")

    def test_a_trace_without_an_error_span_is_one_tool_call_and_the_same_answer(self):
        attempt, steps, _ = self.run_on(retry_trace("OK", "OK"))  # no payloads recorded either
        self.assertEqual((attempt.outcome, attempt.limitations), ("insufficient_evidence", (NO_MODEL, PAYLOAD_LIMITATION)))
        self.assertEqual((attempt.turns, attempt.tool_calls), (2, 1))
        self.assertEqual([step.tool for step in steps if step.kind == "tool"], ["list_spans"])

    def test_one_instance_serves_every_attempt(self):
        provider = ScriptedReader()
        first, first_steps, _ = self.run_on(failed_tool_trace(), provider)
        second, second_steps, _ = self.run_on(failed_tool_trace(), provider)
        self.assertEqual((first.outcome, first.turns, first.tool_calls), (second.outcome, second.turns, second.tool_calls))
        self.assertEqual([step.tool for step in first_steps], [step.tool for step in second_steps])

    def test_it_makes_no_claim_about_the_trace(self):
        # Not a rule engine: whatever it reads, it never returns a finding.
        for records in (failed_tool_trace(), failed_tool_trace(payloads=False), retry_trace("ERROR", "OK"), retry_trace("ERROR", "ERROR")):
            attempt, _, _ = self.run_on(records)
            self.assertEqual((attempt.status, attempt.findings, attempt.grounding_report), ("completed", (), ()))


if __name__ == "__main__":
    unittest.main()
