"""scripts/investigator_smoke.py with a fake Bedrock client: what it prints, exit codes, no secret, prompt or payload text."""

import contextlib
import io
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import investigator_smoke
from botocore.exceptions import ClientError, NoCredentialsError, ReadTimeoutError

from agent_debugger_api.investigator.bedrock_converse import DEFAULT_MODEL_ID
from agent_debugger_api.investigator.prompts import INSTRUCTIONS_V3

SECRET = "ABSKsynthetic-bedrock-key-0123456789"
ENV = {"AWS_REGION": "us-west-2", "AWS_BEARER_TOKEN_BEDROCK": SECRET}
USAGE = {"inputTokens": 1200, "outputTokens": 40, "totalTokens": 5240, "cacheReadInputTokens": 3000, "cacheWriteInputTokens": 1000}
ABSTAIN = {"schema_version": 1, "verdict": "no_issue_found", "findings": [], "limitations": []}
EXPLANATION = "The reserve call recorded an error status."


def client_error(code):
    return ClientError({"Error": {"Code": code, "Message": f"provider text with {SECRET}"}}, "Converse")


def answer(*uses, stop="tool_use", text=None):
    content = [{"text": text}] if text else []
    content += [{"toolUse": {"toolUseId": call_id, "name": name, "input": args}} for call_id, name, args in uses]
    return {"output": {"message": {"role": "assistant", "content": content}}, "stopReason": stop, "usage": dict(USAGE)}


def results(kwargs):
    """Tool results the loop sent back so far, by toolUseId."""
    return {
        block["toolResult"]["toolUseId"]: block["toolResult"]["content"][0]["json"]
        for message in kwargs["messages"]
        for block in message["content"]
        if "toolResult" in block
    }


def failing_tool(kwargs):
    (row,) = [row for row in results(kwargs)["t1"]["rows"] if row["operation_type"] == "tool"]
    return row["span_id"]


def read_the_failure(kwargs):
    return answer(("t2", "get_span", {"span_id": failing_tool(kwargs), "fields": ["status", "input", "error"], "offset": None}))


def submit_the_failure(kwargs):
    span_id = failing_tool(kwargs)
    finding = {
        "category": "tool_failure",
        "claim_type": "observed_failure",
        "suspicious_span_id": span_id,
        "priority": "HIGH",
        "explanation": EXPLANATION,
        "evidence": [{"span_id": span_id, "field": "status_code", "content_hash": None, "key": None, "event_index": None, "quote": None}],
        "relations": [],
        "limitations": [],
    }
    return answer(("t3", "submit_findings", {"schema_version": 1, "verdict": "findings", "findings": [finding], "limitations": []}))


LIST_ERRORS = answer(("t1", "list_spans", {"operation_type": None, "status": "ERROR", "name_contains": None, "cursor": None}), text="model text")
WARM = answer(stop="max_tokens")
BARE = answer(("b", "submit_findings", ABSTAIN), text="model text")


class FakeClient:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def converse(self, **kwargs):
        self.calls.append(kwargs)
        item = self.answers.pop(0)
        if callable(item):
            item = item(kwargs)
        if isinstance(item, BaseException):
            raise item
        return item


def run(argv=(), env=ENV, answers=()):
    out = io.StringIO()
    client = FakeClient(*answers)
    with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
        investigator_smoke, "make_client", return_value=client
    ) as make_client, contextlib.redirect_stdout(out):
        code = investigator_smoke.main(list(argv))
    return code, out.getvalue(), client, make_client


class FixtureTests(unittest.TestCase):
    def test_the_fixture_is_the_tool_03_shape(self):
        records = investigator_smoke.load_fixture()
        self.assertEqual(len(records), 6)
        self.assertEqual(len({record.trace_id for record in records}), 1)
        failed = [record for record in records if record.status_code == "ERROR" and record.operation_type == "tool"]
        self.assertEqual(len(failed), 1)
        self.assertIn('"quantity":0', failed[0].input_payload)


class BareCallTests(unittest.TestCase):
    def test_it_forces_a_strict_submit_findings_call_and_prints_stop_reason_usage_and_latency(self):
        code, out, client, make_client = run(["--only", "bare"], answers=[BARE])
        self.assertEqual(code, 0)
        make_client.assert_called_once_with("us-west-2", 120.0)
        (call,) = client.calls
        (tool,) = call["toolConfig"]["tools"]
        self.assertEqual((tool["toolSpec"]["name"], tool["toolSpec"]["strict"]), ("submit_findings", True))
        self.assertEqual(call["toolConfig"]["toolChoice"], {"tool": {"name": "submit_findings"}})
        self.assertEqual(call["modelId"], DEFAULT_MODEL_ID)
        self.assertEqual(call["additionalModelRequestFields"], {"thinking": {"type": "disabled"}})
        lines = out.splitlines()
        self.assertEqual(lines[0], f"model_id={DEFAULT_MODEL_ID} region=us-west-2 auth=bearer token (AWS_BEARER_TOKEN_BEDROCK)")
        self.assertRegex(lines[1], r"^bare: ok stopReason=tool_use tool_called=True latency_ms=\d+$")
        self.assertEqual(lines[2], "bare: inputTokens=1200 outputTokens=40 cacheReadInputTokens=3000 cacheWriteInputTokens=1000")
        self.assertEqual(len(lines), 3)
        self.assertNotIn("model text", out)
        self.assertNotIn(SECRET, out)

    def test_the_model_region_and_auth_come_from_the_environment(self):
        code, out, client, make_client = run(["--only", "bare"], env={"INVESTIGATOR_MODEL_ID": "eu.example.model"}, answers=[BARE])
        self.assertEqual(code, 0)
        make_client.assert_called_once_with("us-east-1", 120.0)
        self.assertEqual(out.splitlines()[0], "model_id=eu.example.model region=us-east-1 auth=default AWS credential chain")
        self.assertEqual(client.calls[0]["modelId"], "eu.example.model")

    def test_each_failure_is_one_clear_line_with_its_exit_code_and_no_provider_text(self):
        cases = [
            (client_error("AccessDeniedException"), 4, "Marketplace"),
            (client_error("UnrecognizedClientException"), 3, "credentials rejected or missing"),
            (NoCredentialsError(), 3, "credentials rejected or missing"),
            (client_error("ResourceNotFoundException"), 5, "model not found"),
            (client_error("ValidationException"), 5, "request rejected"),
            (client_error("ThrottlingException"), 6, "throttled"),
            (ReadTimeoutError(endpoint_url="https://bedrock"), 7, "timed out"),
            (client_error("ServiceUnavailableException"), 7, "unavailable"),
            (client_error("ModelNotReadyException"), 7, "model not ready"),
            (RuntimeError(f"boom {SECRET}"), 1, "failed"),
        ]
        for error, exit_code, text in cases:
            with self.subTest(type(error).__name__, text=text):
                code, out, client, _ = run(answers=[error])
                self.assertEqual(code, exit_code)
                self.assertEqual(len(client.calls), 1)  # the agent part is not run after a failed bare call
                line = out.splitlines()[-1]
                self.assertTrue(line.startswith("error: "), line)
                self.assertIn(text, line)
                self.assertNotIn(SECRET, out)
                self.assertNotIn("provider text", out)

    def test_access_denied_names_model_access_the_use_case_form_and_marketplace(self):
        _, out, _, _ = run(answers=[client_error("AccessDeniedException")])
        for text in ("model access", "use-case form", "aws-marketplace:Subscribe", "payment method", "credits", "[kind=auth code=AccessDeniedException]"):
            self.assertIn(text, out)


class AgentRunTests(unittest.TestCase):
    def test_a_full_run_on_the_fixture_prints_outcome_codes_counters_tokens_and_latency(self):
        code, out, client, _ = run(answers=[BARE, WARM, LIST_ERRORS, read_the_failure, submit_the_failure])
        self.assertEqual(code, 0)
        self.assertEqual(len(client.calls), 5)
        self.assertEqual(client.calls[1]["toolConfig"]["toolChoice"], {"tool": {"name": "submit_findings"}})  # the warm-up
        self.assertEqual(len(client.calls[1]["toolConfig"]["tools"]), 6)
        for call in client.calls:  # bare call, warm-up and every turn
            self.assertEqual(call["additionalModelRequestFields"], {"thinking": {"type": "disabled"}})
        lines = out.splitlines()
        self.assertRegex(lines[3], r"^warm-up: ok=True latency_ms=\d+ cold=False stop_reason=max_tokens error_kind=None$")
        self.assertEqual(lines[4], "agent: status=completed outcome=findings failure_code=None failure_detail=None")
        self.assertEqual(lines[5], "agent: candidates=1 findings=1 adjusted=[] rejected=[]")
        self.assertEqual(lines[6], "agent: kept=[('observed_failure', 'HIGH')]")
        self.assertEqual(lines[7], "agent: turns=3 tool_calls=2 forced_submit=False forced_reason=None")
        self.assertEqual(lines[8], "agent: input_tokens=3600 output_tokens=120 cache_read_tokens=9000 cache_write_tokens=3000")
        self.assertRegex(lines[9], r"^agent: model_latency_ms=\d+ wall_ms=\d+$")
        self.assertEqual(len(lines), 10)

    def test_no_prompt_payload_finding_text_or_key_is_printed(self):
        _, out, _, _ = run(answers=[BARE, WARM, LIST_ERRORS, read_the_failure, submit_the_failure])
        for text in (SECRET, "model text", EXPLANATION, "quantity", "reserve", INSTRUCTIONS_V3[:40]):
            self.assertNotIn(text, out)

    def test_a_rejected_candidate_is_printed_by_its_code(self):
        def fabricated(kwargs):
            response = submit_the_failure(kwargs)
            finding = response["output"]["message"]["content"][0]["toolUse"]["input"]["findings"][0]
            finding["suspicious_span_id"] = finding["evidence"][0]["span_id"] = "0123456789abcdef"
            return response

        code, out, _, _ = run(["--only", "agent"], answers=[WARM, LIST_ERRORS, read_the_failure, fabricated])
        self.assertEqual(code, 0)
        self.assertIn("agent: status=completed outcome=insufficient_evidence", out)
        self.assertIn("agent: candidates=1 findings=0 adjusted=[] rejected=['unknown_span']", out)

    def test_a_provider_failure_in_the_run_exits_with_its_code(self):
        code, out, _, _ = run(["--only", "agent"], answers=[WARM, client_error("AccessDeniedException")])
        self.assertEqual(code, 3)
        self.assertIn("agent: status=failed outcome=None failure_code=provider_error failure_detail=auth", out)
        self.assertNotIn(SECRET, out)
        self.assertNotIn("provider text", out)

    def test_a_failed_warm_up_is_printed_and_the_run_still_happens(self):
        answers = [client_error("ThrottlingException"), LIST_ERRORS, read_the_failure, submit_the_failure]
        code, out, _, _ = run(["--only", "agent"], answers=answers)
        self.assertEqual(code, 0)
        self.assertRegex(out, r"warm-up: ok=False latency_ms=\d+ cold=False stop_reason=None error_kind=rate_limited")


if __name__ == "__main__":
    unittest.main()
