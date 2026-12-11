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
from agent_debugger_api.investigator.prompts import INSTRUCTIONS_V6

SECRET = "ABSKsynthetic-bedrock-key-0123456789"
ENV = {"AWS_REGION": "us-west-2", "AWS_BEARER_TOKEN_BEDROCK": SECRET}
USAGE = {"inputTokens": 1200, "outputTokens": 40, "totalTokens": 5240, "cacheReadInputTokens": 3000, "cacheWriteInputTokens": 1000}
ABSTAIN = {"schema_version": 1, "verdict": "no_issue_found", "findings": [], "limitations": []}
EXPLANATION = "The reserve call recorded an error status."
RESERVE = "245921dc723714b4"  # the failed tool call in scripts/fixtures/tool_03_trace.json
TASK_AGENT = "1c10daa6553ce631"  # parent of both
PLAN = "3d041f47552544ad"  # controlled.plan, OK
QUOTE = "ToolError during LocalTools"  # in RESERVE's error payload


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


    def test_the_tool_07_fixture_is_a_failed_call_and_its_successful_retry(self):
        records = investigator_smoke.load_fixture(investigator_smoke.FIXTURES["TOOL-07"])
        self.assertEqual(len({record.trace_id for record in records}), 1)
        (failed,) = [record for record in records if record.status_code == "ERROR"]
        (retry,) = [record for record in records if record.retry_of_span_id is not None]
        self.assertEqual((retry.retry_of_span_id, retry.status_code.value), (failed.span_id, "OK"))

    def test_the_rag_04_fixture_is_an_answer_that_contradicts_its_document(self):
        records = investigator_smoke.load_fixture(investigator_smoke.FIXTURES["RAG-04"])
        self.assertEqual(len({record.trace_id for record in records}), 1)
        self.assertEqual({record.status_code.value for record in records}, {"OK"})
        (search,) = [record for record in records if record.span_name == "ScenarioAwareRetriever.search"]
        (answer,) = [record for record in records if record.span_name == "controlled.generate_answer"]
        self.assertIn("restored for 14 days", search.output_payload)
        self.assertIn("30 days", answer.output_payload)

    def test_scenario_picks_the_trace(self):
        def submit_the_recovered(kwargs):
            (row,) = [r for r in results(kwargs)["t1"]["rows"]]
            response = submit_the_failure(kwargs)
            self.assertEqual(row["span_name"], "LocalTools.invoke \u00b7 pay \u00b7 attempt 1")
            return response

        code, out, _, _ = run(["--only", "agent", "--scenario", "TOOL-07", "--verbose"], answers=[WARM, LIST_ERRORS, read_the_failure, submit_the_recovered])
        self.assertEqual(code, 0, out)
        self.assertIn("-> kept claim_type=recovered_failure priority=LOW codes=['clamped_recovered_retry(kept)']", out)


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
        for text in (SECRET, "model text", EXPLANATION, "quantity", "reserve", INSTRUCTIONS_V6[:40]):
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

    def test_verbose_prints_each_candidate_and_evidence_reference_by_id_field_and_length(self):
        def two_candidates(kwargs):
            response = submit_the_failure(kwargs)
            args = response["output"]["message"]["content"][0]["toolUse"]["input"]
            finding = args["findings"][0]
            finding["evidence"].append(
                {"span_id": finding["suspicious_span_id"], "field": "error_payload", "content_hash": None, "key": None, "event_index": None, "quote": QUOTE}
            )
            finding["relations"] = [
                {"kind": "parent_of", "from_span_id": TASK_AGENT, "to_span_id": RESERVE},
                {"kind": "parent_of", "from_span_id": PLAN, "to_span_id": RESERVE},  # siblings
            ]
            unseen = dict(finding, relations=[], suspicious_span_id=PLAN, evidence=[dict(finding["evidence"][0], span_id=PLAN)], claim_type="suspected_origin", priority="MEDIUM")
            args["findings"].append(unseen)
            return response

        code, out, _, _ = run(["--only", "agent", "--verbose"], answers=[WARM, LIST_ERRORS, read_the_failure, two_candidates])
        self.assertEqual(code, 0)
        verbose = [line for line in out.splitlines() if not line.startswith(("agent:", "warm-up:", "model_id="))]
        self.assertEqual(verbose[0], "verbose: verdict=findings candidates=2 overview_spans=6 tool_returned_spans=2")
        self.assertEqual(
            verbose[1],
            f"candidate 0: claim_type=observed_failure priority=HIGH suspicious_span_id={RESERVE} overview=yes tool=yes "
            "-> kept claim_type=observed_failure priority=HIGH codes=['relation_dropped(kept)']",
        )
        self.assertEqual(
            verbose[2],
            f"  evidence 0: span_id={RESERVE} field=status_code key=None event_index=None content_hash=None quote_len=None overview=yes tool=yes",
        )
        self.assertEqual(
            verbose[3],
            f"  evidence 1: span_id={RESERVE} field=error_payload key=None event_index=None content_hash=None quote_len={len(QUOTE)} overview=yes tool=yes",
        )
        self.assertEqual(verbose[4], f"  relation 0: type=parent_of from={TASK_AGENT} to={RESERVE} -> kept")
        self.assertEqual(verbose[5], f"  relation 1: type=parent_of from={PLAN} to={RESERVE} -> dropped")
        self.assertEqual(
            verbose[6],
            f"candidate 1: claim_type=suspected_origin priority=MEDIUM suspicious_span_id={PLAN} overview=yes tool=no "
            "-> rejected codes=['unsupported_suspicion(rejected)']",
        )
        self.assertEqual(len(verbose), 8)
        for text in (QUOTE, EXPLANATION, SECRET, "model text"):
            self.assertNotIn(text, out)

    def test_without_verbose_no_candidate_lines(self):
        _, out, _, _ = run(["--only", "agent"], answers=[WARM, LIST_ERRORS, read_the_failure, submit_the_failure])
        self.assertNotIn("verbose:", out)
        self.assertNotIn("candidate 0", out)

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


# --- --provider anthropic, with a fake Messages API client ---------------------------------

import json  # noqa: E402
from types import SimpleNamespace as NS  # noqa: E402

import anthropic  # noqa: E402
import httpx2  # noqa: E402

A_SECRET = "sk-ant-synthetic-0123456789"
A_ENV = {"ANTHROPIC_API_KEY": A_SECRET}
A_USAGE = dict(input_tokens=1200, output_tokens=40, cache_read_input_tokens=3000, cache_creation_input_tokens=1000)


def a_answer(*uses, stop="tool_use", text=None):
    content = [NS(type="text", text=text)] if text else []
    content += [NS(type="tool_use", id=i, name=n, input=a) for i, n, a in uses]
    return NS(content=content, stop_reason=stop, usage=NS(**A_USAGE))


def a_results(kwargs):
    return {
        block["tool_use_id"]: json.loads(block["content"])
        for message in kwargs["messages"]
        for block in message["content"]
        if block.get("type") == "tool_result"
    }


def a_failing_tool(kwargs):
    (row,) = [row for row in a_results(kwargs)["t1"]["rows"] if row["operation_type"] == "tool"]
    return row["span_id"]


def a_read(kwargs):
    return a_answer(("t2", "get_span", {"span_id": a_failing_tool(kwargs), "fields": ["status", "input", "error"], "offset": None}))


def a_submit(kwargs):
    converse = submit_the_failure({"messages": [{"content": [{"toolResult": {"toolUseId": "t1", "content": [{"json": a_results(kwargs)["t1"]}]}}]}]})
    use = converse["output"]["message"]["content"][0]["toolUse"]
    return a_answer((use["toolUseId"], use["name"], use["input"]))


def a_error(cls, status):
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls(f"provider text with {A_SECRET}", response=httpx2.Response(status, request=request), body=None)


class AnthropicFake:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []
        self.messages = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        item = self.answers.pop(0)
        if callable(item):
            item = item(kwargs)
        if isinstance(item, BaseException):
            raise item
        return item


def a_run(argv=(), env=A_ENV, answers=()):
    out = io.StringIO()
    client = AnthropicFake(*answers)
    with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
        investigator_smoke, "make_anthropic_client", return_value=client
    ) as make, mock.patch.object(investigator_smoke, "make_client") as make_bedrock, contextlib.redirect_stdout(out):
        code = investigator_smoke.main(list(argv))
    make_bedrock.assert_not_called()
    return code, out.getvalue(), client, make


A_BARE = a_answer(("b", "submit_findings", ABSTAIN), text="model text")
A_WARM = a_answer(stop="max_tokens")
A_LIST = a_answer(("t1", "list_spans", {"operation_type": None, "status": "ERROR", "name_contains": None, "cursor": None}), text="model text")


class AnthropicSmokeTests(unittest.TestCase):
    def test_the_provider_comes_from_the_flag_or_the_environment_default_bedrock(self):
        code, out, client, _ = a_run(["--provider", "anthropic", "--only", "bare"], answers=[A_BARE])
        self.assertEqual(code, 0)
        code, out, client, _ = a_run(["--only", "bare"], env={**A_ENV, "INVESTIGATOR_PROVIDER": "anthropic"}, answers=[A_BARE])
        self.assertEqual((code, len(client.calls)), (0, 1))
        code, _, bedrock, _ = run(["--only", "bare"], env={**ENV, "INVESTIGATOR_PROVIDER": "scripted"}, answers=[BARE])
        self.assertEqual((code, len(bedrock.calls)), (0, 1))

    def test_bare_call_is_forced_strict_and_thinking_off_and_prints_usage(self):
        code, out, client, _ = a_run(["--provider", "anthropic", "--only", "bare"], answers=[A_BARE])
        self.assertEqual(code, 0)
        (call,) = client.calls
        self.assertEqual(call["model"], "claude-haiku-5-5")
        self.assertEqual(call["tool_choice"], {"type": "tool", "name": "submit_findings"})
        self.assertEqual(call["thinking"], {"type": "disabled"})
        self.assertEqual([(t["name"], t["strict"]) for t in call["tools"]], [("submit_findings", True)])
        lines = out.splitlines()
        self.assertEqual(lines[0], "provider=anthropic model_id=claude-haiku-5-5 auth=ANTHROPIC_API_KEY")
        self.assertRegex(lines[1], r"^bare: ok stop_reason=tool_use tool_called=True latency_ms=\d+$")
        self.assertEqual(lines[2], "bare: input_tokens=1200 output_tokens=40 cache_read_input_tokens=3000 cache_creation_input_tokens=1000")
        self.assertEqual(len(lines), 3)
        self.assertNotIn(A_SECRET, out)
        self.assertNotIn("model text", out)

    def test_no_key_exits_3_without_a_call(self):
        code, out, client, make = a_run(["--provider", "anthropic"], env={})
        self.assertEqual((code, out.strip()), (3, "error: ANTHROPIC_API_KEY is not set"))
        make.assert_not_called()

    def test_each_failure_is_one_line_with_its_exit_code_and_no_provider_text(self):
        cases = [
            (a_error(anthropic.AuthenticationError, 401), 3, "key rejected"),
            (a_error(anthropic.PermissionDeniedError, 403), 4, "permission denied"),
            (a_error(anthropic.NotFoundError, 404), 5, "model not found"),
            (a_error(anthropic.BadRequestError, 400), 5, "request rejected"),
            (a_error(anthropic.RateLimitError, 429), 6, "rate limited"),
            (a_error(anthropic.OverloadedError, 529), 7, "overloaded"),
            (a_error(anthropic.InternalServerError, 500), 7, "unavailable"),
            (anthropic.APITimeoutError(request=httpx2.Request("POST", "https://x")), 7, "timed out"),
        ]
        for error, exit_code, text in cases:
            with self.subTest(type(error).__name__):
                code, out, client, _ = a_run(["--provider", "anthropic"], answers=[error])
                self.assertEqual((code, len(client.calls)), (exit_code, 1))
                (line,) = out.splitlines()[1:]
                self.assertIn(text, line)
                self.assertNotIn("provider text", out)

    def test_show_error_adds_class_status_and_the_provider_message_only(self):
        code, out, _, _ = a_run(["--provider", "anthropic", "--show-error"], answers=[a_error(anthropic.BadRequestError, 400)])
        self.assertEqual(code, 5)
        last = out.splitlines()[-1]
        self.assertEqual(last, f"provider error: class=BadRequestError status=400 message=provider text with {A_SECRET}")
        self.assertNotIn(investigator_smoke.SMOKE_PROMPT, out)

    def test_show_error_on_bedrock_reads_the_aws_error(self):
        code, out, _, _ = run(["--show-error"], answers=[client_error("ValidationException")])
        self.assertEqual(code, 5)
        self.assertIn("provider error: class=ClientError status=None message=provider text with", out.splitlines()[-1])

    def test_a_full_anthropic_run_on_the_fixture(self):
        code, out, client, _ = a_run(["--provider", "anthropic"], answers=[A_BARE, A_WARM, A_LIST, a_read, a_submit])
        self.assertEqual(code, 0, out)
        self.assertEqual(len(client.calls), 5)
        for call in client.calls:
            self.assertEqual(call["thinking"], {"type": "disabled"})
        self.assertEqual(client.calls[1]["tool_choice"], {"type": "tool", "name": "submit_findings"})
        self.assertIn("agent: status=completed outcome=findings failure_code=None failure_detail=None", out)
        self.assertIn("agent: kept=[('observed_failure', 'HIGH')]", out)
        for text in (A_SECRET, "model text", EXPLANATION, INSTRUCTIONS_V6[:40]):
            self.assertNotIn(text, out)

    def test_a_provider_failure_in_the_anthropic_run_exits_with_its_code(self):
        code, out, _, _ = a_run(["--provider", "anthropic", "--only", "agent"], answers=[A_WARM, a_error(anthropic.AuthenticationError, 401)])
        self.assertEqual(code, 3)
        self.assertIn("failure_detail=auth", out)
        self.assertIn("key rejected", out)  # the run keeps only the kind


if __name__ == "__main__":
    unittest.main()
