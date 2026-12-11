"""API startup: the schema warm-up starts only for the Bedrock tool loop, and never blocks or stops the app (main.py)."""

import logging
import os
import threading
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent_debugger_api import main
from agent_debugger_api.investigator import anthropic_messages, attempt_store_pg, bedrock_converse
from agent_debugger_api.investigator.bedrock_converse import BedrockToolLoopProvider
from agent_debugger_api.investigator.schema import SUBMIT_FINDINGS

LOGGER = "agent_debugger_api.main"
CUT = {"output": {"message": {"role": "assistant", "content": []}}, "stopReason": "max_tokens", "usage": {}}


def env(**values):
    return mock.patch.dict(os.environ, values, clear=True)


class SlowClient:
    """A Bedrock client whose call waits until the test lets it go."""

    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls = []

    def converse(self, **kwargs):
        self.calls.append(kwargs)
        self.entered.set()
        assert self.release.wait(10)
        return CUT


class StartupWarmUpTests(unittest.TestCase):
    def test_anthropic_starts_a_warm_up_too(self):
        calls = []

        class Messages:
            def create(self, **kwargs):
                calls.append(kwargs)
                raise RuntimeError("no network in tests")

        client = type("Client", (), {"messages": Messages()})()
        app = FastAPI()
        with env(INVESTIGATOR_PROVIDER="anthropic", ANTHROPIC_API_KEY="k"), mock.patch.object(
            anthropic_messages, "make_client", return_value=client
        ):
            gate = main.start_investigator_warm_up(app)
        self.addCleanup(gate.stop)
        self.assertTrue(gate.wait(5))
        _, provider = app.state.investigator_provider
        self.assertIsInstance(provider, anthropic_messages.AnthropicToolLoopProvider)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["tool_choice"], {"type": "tool", "name": SUBMIT_FINDINGS})
        self.assertEqual(calls[0]["thinking"], {"type": "disabled"})

    def test_nothing_starts_for_the_scripted_provider_or_the_single_call_mode(self):
        for values in ({}, {"INVESTIGATOR_PROVIDER": "scripted"}, {"INVESTIGATOR_PROVIDER": "bedrock", "INVESTIGATOR_MODE": "single"}):
            with self.subTest(values), env(**values), mock.patch.object(bedrock_converse, "make_client") as make_client:
                app = FastAPI()
                self.assertIsNone(main.start_investigator_warm_up(app))
                self.assertFalse(hasattr(app.state, "investigator_warm_up"))
                make_client.assert_not_called()

    def test_bedrock_starts_a_warm_up_without_waiting_for_it_and_shares_its_provider_with_the_routes(self):
        client = SlowClient()
        app = FastAPI()
        with env(INVESTIGATOR_PROVIDER="Bedrock", AWS_REGION="us-west-2"), mock.patch.object(
            bedrock_converse, "make_client", return_value=client
        ):
            gate = main.start_investigator_warm_up(app)  # returns while the call is still waiting
        self.addCleanup(lambda: (gate.stop(), client.release.set()))
        self.assertIs(app.state.investigator_warm_up, gate)
        mode, provider = app.state.investigator_provider
        self.assertEqual(mode, "agent")
        self.assertIsInstance(provider, BedrockToolLoopProvider)
        self.assertEqual(provider.region, "us-west-2")
        self.assertFalse(gate.wait(0))  # an investigation started now would wait
        self.assertTrue(client.entered.wait(10))
        (call,) = client.calls
        self.assertEqual(call["toolConfig"]["toolChoice"], {"tool": {"name": SUBMIT_FINDINGS}})
        self.assertEqual(len(call["toolConfig"]["tools"]), 6)
        client.release.set()
        self.assertTrue(gate.wait(10))
        self.assertTrue(gate.last.ok)

    def test_a_provider_that_cannot_be_built_is_logged_by_type_and_the_app_still_starts(self):
        for values, failure in (
            ({"INVESTIGATOR_PROVIDER": "bedrock"}, ValueError("secret-setting-value")),
            ({"INVESTIGATOR_PROVIDER": "bedrock", "INVESTIGATOR_MODE": "secret-setting-value"}, None),
        ):
            with self.subTest(values), env(**values), mock.patch.object(
                bedrock_converse, "make_client", side_effect=failure
            ), self.assertLogs(LOGGER, logging.WARNING) as logs:
                self.assertIsNone(main.start_investigator_warm_up(FastAPI()))
            (record,) = logs.records
            self.assertEqual(record.getMessage(), "investigator warm-up skipped: ProviderNotConfigured")

    def test_the_app_starts_the_warm_up_in_its_lifespan_and_stops_it_on_shutdown(self):
        gate = mock.Mock()
        with mock.patch.object(attempt_store_pg, "fail_interrupted", mock.AsyncMock(return_value=0)), mock.patch.object(
            main, "start_investigator_warm_up", return_value=gate
        ) as start:
            with TestClient(main.app):
                start.assert_called_once_with(main.app)
                gate.stop.assert_not_called()
        gate.stop.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
