"""Bedrock tool-loop adapter with a fake boto3 client: request shape, stop reasons, errors, usage. No network."""

import unittest
from unittest import mock

import botocore.session
from botocore.exceptions import (
    ClientError,
    ConnectionClosedError,
    ConnectTimeoutError,
    EndpointConnectionError,
    NoCredentialsError,
    ReadTimeoutError,
)
from botocore.validate import ParamValidator

from agent_debugger_api.contracts.fakes import InMemoryTraceStore
from agent_debugger_api.investigator import bedrock_converse
from agent_debugger_api.investigator.attempts import InMemoryAttemptStore
from agent_debugger_api.investigator.bedrock_converse import (
    DEFAULT_MODEL_ID,
    DEFAULT_REGION,
    READ_TIMEOUT_S,
    BedrockToolLoopProvider,
    converse_messages,
    stop_reason,
)
from agent_debugger_api.investigator.engine_agent import AgentInvestigator
from agent_debugger_api.investigator.ledger import Ledger
from agent_debugger_api.investigator.loop import BUDGET_MESSAGE, LOOP_TOOLS, SUBMIT_REMINDER, Budgets, run_loop
from agent_debugger_api.investigator.prompts import INSTRUCTIONS_V6
from agent_debugger_api.investigator.provider import (
    AUTO,
    Message,
    ProviderError,
    Text,
    ToolCall,
    ToolChoice,
    ToolLoopProvider,
    ToolResultBlock,
    Usage,
)
from agent_debugger_api.investigator.schema import SUBMIT_FINDINGS
from agent_debugger_api.investigator.tools import ToolContext
from agent_debugger_api.investigator.trace_index import TraceIndex
from agent_debugger_api.trace_writer.content_hash import content_hash
from tests.contracts.factories import PROJECT_A, TRACE_1
from tests.investigator.factories import RESERVE, failed_tool_trace, finding, output_dict, read, sid

SECRET = "ABSKsynthetic-bedrock-key-0123456789"
MODEL = "us.example.model-v1:0"
CACHE_POINT = {"cachePoint": {"type": "default"}}
LIST_ARGS = {"operation_type": None, "status": "ERROR", "name_contains": None, "cursor": None}
SPAN_ARGS = {"span_id": sid(RESERVE), "fields": ["status", "input"], "offset": None}
# Every stopReason of the Converse API in botocore 1.44, and what the loop is told.
STOP_REASONS = {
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


def use(call_id, name, args):
    return {"toolUse": {"toolUseId": call_id, "name": name, "input": args}}


def answer(*content, stop="tool_use", usage=None, latency=700):
    response = {
        "output": {"message": {"role": "assistant", "content": list(content)}},
        "stopReason": stop,
        "usage": {"inputTokens": 1000, "outputTokens": 50, "totalTokens": 1050} if usage is None else usage,
    }
    if latency is not None:
        response["metrics"] = {"latencyMs": latency}
    return response


def client_error(code):
    # The message carries the key, as a worst case: it must never reach a stored field.
    return ClientError({"Error": {"Code": code, "Message": f"denied for token {SECRET}"}}, "Converse")


class FakeClient:
    """Answers `converse` with the next item: a response, an exception (raised), or a callable given the request."""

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


def provider(*answers):
    client = FakeClient(*answers)
    return BedrockToolLoopProvider(MODEL, "us-west-2", client=client), client


def step(bedrock, messages=None, choice=AUTO, max_tokens=2048):
    return bedrock.step(INSTRUCTIONS_V6, messages or [Message("user", (Text("overview"),))], LOOP_TOOLS, choice, max_tokens)


def explored():
    """A three-turn exploration of the failed-tool trace, played through the real loop."""
    bedrock, client = provider(
        answer({"text": "Looking at the errors."}, use("t1", "list_spans", LIST_ARGS)),
        answer(use("t2", "get_span", SPAN_ARGS), use("t3", "get_span", {"span_id": "f" * 16, "fields": ["status"], "offset": None})),
        answer(use("t4", SUBMIT_FINDINGS, output_dict(finding()))),
    )
    ledger = Ledger()
    result = run_loop(bedrock, "OVERVIEW TEXT", ToolContext(TraceIndex.from_trace(read(*failed_tool_trace())), ledger))
    return result, client


class RequestShapeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result, cls.client = explored()
        cls.calls = cls.client.calls

    def test_the_loop_ran_to_the_submit(self):
        self.assertEqual((self.result.failure_code, self.result.turns, self.result.tool_calls), (None, 3, 3))
        self.assertEqual(self.result.final_args, output_dict(finding()))

    def test_tool_config_goes_with_every_call_and_every_tool_is_strict(self):
        self.assertEqual(len(self.calls), 3)
        for call in self.calls:
            specs = [tool["toolSpec"] for tool in call["toolConfig"]["tools"]]
            self.assertEqual([spec["name"] for spec in specs], [tool.name for tool in LOOP_TOOLS])
            self.assertEqual(len(specs), 6)
            for spec, tool in zip(specs, LOOP_TOOLS, strict=True):
                self.assertEqual(set(spec), {"name", "description", "inputSchema", "strict"})
                self.assertIs(spec["strict"], True)
                self.assertEqual(spec["description"], tool.description)
                self.assertEqual(spec["inputSchema"], {"json": tool.input_schema})
            self.assertEqual(call["toolConfig"]["toolChoice"], {"auto": {}})

    def test_model_system_and_inference_settings(self):
        for call in self.calls:
            self.assertEqual(
                set(call), {"modelId", "system", "messages", "toolConfig", "inferenceConfig", "additionalModelRequestFields"}
            )
            self.assertEqual(call["modelId"], MODEL)
            self.assertEqual(call["inferenceConfig"], {"maxTokens": Budgets().explore_max_tokens, "temperature": 0})

    def test_thinking_is_disabled_on_every_call_through_additional_model_request_fields(self):
        self.assertEqual(len(self.calls), 3)
        for call in self.calls:
            self.assertEqual(call["additionalModelRequestFields"], {"thinking": {"type": "disabled"}})
            # Nothing else model-specific: no effort (the default, medium, is allowed with thinking off), no budget.
            self.assertNotIn("output_config", call["additionalModelRequestFields"])
            self.assertNotIn("thinking", call["inferenceConfig"])

    def test_a_cache_point_follows_the_system_text_and_the_overview_and_nothing_else(self):
        for call in self.calls:
            self.assertEqual(call["system"], [{"text": INSTRUCTIONS_V6}, CACHE_POINT])
            first = call["messages"][0]
            self.assertEqual((first["role"], first["content"]), ("user", [{"text": "OVERVIEW TEXT"}, CACHE_POINT]))
            later = [block for message in call["messages"][1:] for block in message["content"]]
            self.assertFalse([block for block in later if "cachePoint" in block])
            self.assertFalse([tool for tool in call["toolConfig"]["tools"] if "cachePoint" in tool])

    def test_the_models_calls_go_back_as_tool_use_blocks(self):
        history = self.calls[2]["messages"]
        self.assertEqual([message["role"] for message in history], ["user", "assistant", "user", "assistant", "user"])
        self.assertEqual(history[1]["content"], [{"text": "Looking at the errors."}, use("t1", "list_spans", LIST_ARGS)])
        self.assertEqual([block["toolUse"]["toolUseId"] for block in history[3]["content"]], ["t2", "t3"])

    def test_a_tool_result_is_one_json_block_with_a_status_and_never_text(self):
        history = self.calls[2]["messages"]
        results = [block["toolResult"] for message in (history[2], history[4]) for block in message["content"]]
        self.assertEqual([result["toolUseId"] for result in results], ["t1", "t2", "t3"])
        self.assertEqual([result["status"] for result in results], ["success", "success", "error"])
        for result in results:
            self.assertEqual(set(result), {"toolUseId", "content", "status"})
            (block,) = result["content"]
            self.assertEqual(set(block), {"json"})
            self.assertIsInstance(block["json"], dict)
        self.assertIn(sid(RESERVE), [row["span_id"] for row in results[0]["content"][0]["json"]["rows"]])
        self.assertIn("error", results[2]["content"][0]["json"])
        for message in (history[2], history[4]):  # a result message holds results only
            self.assertEqual([set(block) for block in message["content"]], [{"toolResult"}] * len(message["content"]))

    def test_every_request_passes_botocores_own_validation_of_the_converse_input(self):
        shape = botocore.session.get_session().get_service_model("bedrock-runtime").operation_model("Converse").input_shape
        for call in self.calls:
            report = ParamValidator().validate(call, shape)
            self.assertFalse(report.has_errors(), report.generate_report())


class RequestDetailTests(unittest.TestCase):
    def test_a_forced_tool_is_named_in_tool_choice_and_max_tokens_is_passed_on(self):
        bedrock, client = provider(answer(use("s", SUBMIT_FINDINGS, output_dict())))
        step(bedrock, choice=ToolChoice(SUBMIT_FINDINGS), max_tokens=8192)
        (call,) = client.calls
        self.assertEqual(call["toolConfig"]["toolChoice"], {"tool": {"name": SUBMIT_FINDINGS}})
        self.assertEqual(len(call["toolConfig"]["tools"]), 6)
        self.assertEqual(call["inferenceConfig"]["maxTokens"], 8192)
        # The forced submit is the call that needs it most.
        self.assertEqual(call["additionalModelRequestFields"], {"thinking": {"type": "disabled"}})

    def test_text_the_loop_adds_after_results_follows_them_in_the_same_message(self):
        messages = [
            Message("user", (Text("overview"),)),
            Message("assistant", (ToolCall("t1", "list_spans", LIST_ARGS),)),
            Message("user", (ToolResultBlock("t1", {"rows": []}), Text(BUDGET_MESSAGE))),
        ]
        last = converse_messages(messages)[2]["content"]
        self.assertEqual([set(block) for block in last], [{"toolResult"}, {"text"}])
        self.assertEqual(last[0]["toolResult"]["content"], [{"json": {"rows": []}}])
        self.assertEqual(last[1], {"text": BUDGET_MESSAGE})

    def test_the_cache_point_stays_right_after_the_overview_when_the_first_message_grows(self):
        messages = [Message("user", (Text("overview"), Text(SUBMIT_REMINDER)))]
        self.assertEqual(
            converse_messages(messages)[0]["content"], [{"text": "overview"}, CACHE_POINT, {"text": SUBMIT_REMINDER}]
        )

    def test_an_empty_text_block_is_not_sent(self):
        messages = [Message("user", (Text("overview"),)), Message("assistant", (Text(""), ToolCall("t1", "list_spans", LIST_ARGS)))]
        self.assertEqual(converse_messages(messages)[1]["content"], [use("t1", "list_spans", LIST_ARGS)])

    def test_the_neutral_messages_and_tools_are_not_changed(self):
        messages = [Message("user", (Text("overview"),))]
        before = [tool.input_schema for tool in LOOP_TOOLS]
        bedrock, client = provider(answer(stop="end_turn"))
        step(bedrock, messages)
        client.calls[0]["system"].append("x")
        client.calls[0]["messages"][0]["content"].clear()
        client.calls[0]["additionalModelRequestFields"]["thinking"]["type"] = "adaptive"
        self.assertEqual(messages, [Message("user", (Text("overview"),))])
        self.assertEqual([tool.input_schema for tool in LOOP_TOOLS], before)
        self.assertEqual(bedrock_converse.CACHE_POINT, CACHE_POINT)
        self.assertEqual(bedrock_converse.THINKING_OFF, {"thinking": {"type": "disabled"}})


class ResponseTests(unittest.TestCase):
    def test_every_converse_stop_reason_is_mapped(self):
        model = botocore.session.get_session().get_service_model("bedrock-runtime")
        self.assertEqual(sorted(model.shape_for("StopReason").enum), sorted(STOP_REASONS))  # none left out
        for raw, neutral in STOP_REASONS.items():
            with self.subTest(raw):
                bedrock, _ = provider(answer({"text": "x"}, stop=raw))
                self.assertEqual(step(bedrock).stop_reason, neutral)

    def test_an_unknown_or_missing_stop_reason_is_malformed(self):
        for raw in ("something_new", "", None, 7, ["tool_use"]):
            with self.subTest(raw=raw):
                self.assertEqual(stop_reason(raw), "malformed")
        response = answer({"text": "x"})
        del response["stopReason"]
        bedrock, _ = provider(response)
        self.assertEqual(step(bedrock).stop_reason, "malformed")

    def test_text_and_tool_calls_come_back_in_order_and_other_blocks_are_dropped(self):
        bedrock, _ = provider(
            answer(
                {"reasoningContent": {"reasoningText": {"text": "thinking"}}},
                {"text": "First the errors."},
                use("t1", "list_spans", LIST_ARGS),
                use("t2", "get_span", SPAN_ARGS),
            )
        )
        response = step(bedrock)
        self.assertEqual(
            response.blocks,
            (Text("First the errors."), ToolCall("t1", "list_spans", LIST_ARGS), ToolCall("t2", "get_span", SPAN_ARGS)),
        )
        self.assertEqual(response.stop_reason, "tool_use")

    def test_a_tool_call_that_is_not_well_formed_is_dropped(self):
        bad = [
            {"toolUse": {"toolUseId": "t1", "name": "list_spans", "input": "not an object"}},
            {"toolUse": {"toolUseId": "t2", "name": "list_spans"}},
            {"toolUse": {"name": "list_spans", "input": {}}},
            {"toolUse": "x"},
            "x",
        ]
        bedrock, _ = provider(answer(*bad))
        self.assertEqual(step(bedrock).blocks, ())

    def test_an_answer_without_a_message_is_an_empty_turn(self):
        for output in ({}, {"message": None}, {"message": {"content": None}}, None):
            with self.subTest(output=output):
                bedrock, _ = provider({"output": output, "stopReason": "content_filtered", "usage": {}})
                response = step(bedrock)
                self.assertEqual((response.blocks, response.stop_reason, response.usage), ((), "refused", Usage()))

    def test_an_answer_that_is_not_an_object_is_a_bad_response(self):
        bedrock, _ = provider(None)
        with self.assertRaises(ProviderError) as raised:
            step(bedrock)
        self.assertEqual(raised.exception.kind, "bad_response")

    def test_usage_carries_the_cache_counts(self):
        usage = {"inputTokens": 120, "outputTokens": 30, "totalTokens": 4150, "cacheReadInputTokens": 3000, "cacheWriteInputTokens": 1000}
        bedrock, _ = provider(answer(stop="end_turn", usage=usage))
        self.assertEqual(step(bedrock).usage, Usage(input=120, output=30, cache_read=3000, cache_write=1000))

    def test_missing_or_odd_usage_counts_are_zero(self):
        for usage in ({}, None, {"inputTokens": None, "outputTokens": "9", "cacheReadInputTokens": True}):
            with self.subTest(usage=usage):
                response = answer(stop="end_turn", usage={})
                response["usage"] = usage
                bedrock, _ = provider(response)
                self.assertEqual(step(bedrock).usage, Usage())

    def test_latency_is_bedrocks_own_and_falls_back_to_the_measured_time(self):
        bedrock, _ = provider(answer(stop="end_turn", latency=812))
        self.assertEqual(step(bedrock).latency_ms, 812)
        bedrock, _ = provider(answer(stop="end_turn", latency=None))
        with mock.patch.object(bedrock_converse.time, "monotonic", side_effect=[10.0, 12.5]):
            self.assertEqual(step(bedrock).latency_ms, 2500)


class ErrorTests(unittest.TestCase):
    CASES = [
        (client_error("ThrottlingException"), "rate_limited", True),
        (client_error("TooManyRequestsException"), "rate_limited", True),
        (client_error("ModelTimeoutException"), "timeout", True),
        (ReadTimeoutError(endpoint_url=f"https://bedrock/{SECRET}"), "timeout", True),
        (ConnectTimeoutError(endpoint_url=f"https://bedrock/{SECRET}"), "timeout", True),
        (client_error("ServiceUnavailableException"), "unavailable", True),
        (client_error("InternalServerException"), "unavailable", True),
        (EndpointConnectionError(endpoint_url=f"https://bedrock/{SECRET}"), "unavailable", True),
        (ConnectionClosedError(endpoint_url=f"https://bedrock/{SECRET}"), "unavailable", True),
        (client_error("AccessDeniedException"), "auth", False),
        (client_error("UnrecognizedClientException"), "auth", False),
        (client_error("ExpiredTokenException"), "auth", False),
        (NoCredentialsError(), "auth", False),
        (client_error("ValidationException"), "bad_response", False),
        (client_error("ModelNotReadyException"), "bad_response", False),
        (client_error("ResourceNotFoundException"), "bad_response", False),
        (client_error("ModelErrorException"), "bad_response", False),
        (RuntimeError(f"boom {SECRET}"), "bad_response", False),
    ]

    def test_each_failure_becomes_its_kind_and_carries_no_provider_text(self):
        from agent_debugger_api.investigator.provider import TRANSIENT_KINDS

        for error, kind, transient in self.CASES:
            with self.subTest(type(error).__name__, kind=kind):
                bedrock, _ = provider(error)
                with self.assertRaises(ProviderError) as raised:
                    step(bedrock)
                self.assertEqual(raised.exception.kind, kind)
                self.assertEqual(kind in TRANSIENT_KINDS, transient)
                self.assertNotIn(SECRET, str(raised.exception))
                self.assertNotIn("denied", str(raised.exception))
                self.assertIsNone(raised.exception.__cause__)
                self.assertTrue(raised.exception.__suppress_context__)

    def test_the_single_call_adapter_still_retries_a_model_that_is_not_ready(self):
        from agent_debugger_api.investigator.bedrock_provider import error_kind

        self.assertEqual(error_kind(client_error("ModelNotReadyException"))[0], "unavailable")

    def test_the_loop_retries_a_throttled_call_once_and_does_not_retry_access_denied(self):
        def run(*answers):
            bedrock, client = provider(*answers)
            index = TraceIndex.from_trace(read(*failed_tool_trace()))
            return run_loop(bedrock, "overview", ToolContext(index, Ledger())), client

        submit = answer(use("s", SUBMIT_FINDINGS, output_dict()))
        result, client = run(client_error("ThrottlingException"), submit)
        self.assertEqual((result.failure_code, result.provider_retries, len(client.calls)), (None, 1, 2))
        self.assertEqual(client.calls[0], client.calls[1])
        result, client = run(client_error("AccessDeniedException"), submit)
        self.assertEqual((result.failure_code, result.provider_error_kind, len(client.calls)), ("provider_error", "auth", 1))


class ConfigTests(unittest.TestCase):
    def test_it_is_a_tool_loop_provider_named_bedrock(self):
        bedrock, _ = provider()
        self.assertIsInstance(bedrock, ToolLoopProvider)
        self.assertEqual((bedrock.name, bedrock.model_id, bedrock.region), ("bedrock", MODEL, "us-west-2"))

    def test_the_defaults_are_the_haiku_us_profile_in_us_east_1(self):
        self.assertEqual(DEFAULT_MODEL_ID, "us.anthropic.claude-haiku-5-5")
        self.assertEqual(DEFAULT_REGION, "us-east-1")
        for env in ({}, {"INVESTIGATOR_MODEL_ID": "", "AWS_REGION": " "}):
            bedrock = BedrockToolLoopProvider.from_env(env, client=FakeClient())
            self.assertEqual((bedrock.model_id, bedrock.region), (DEFAULT_MODEL_ID, DEFAULT_REGION))

    def test_the_model_and_region_come_from_the_environment(self):
        env = {"INVESTIGATOR_MODEL_ID": " eu.example.model ", "AWS_REGION": "eu-west-1", "BEDROCK_MODEL_ID": "the-single-call-model"}
        bedrock = BedrockToolLoopProvider.from_env(env, client=FakeClient())
        self.assertEqual((bedrock.model_id, bedrock.region), ("eu.example.model", "eu-west-1"))

    def test_the_client_is_built_for_the_region_with_a_120_s_read_timeout_and_no_sdk_retries(self):
        with mock.patch.dict("os.environ", {"AWS_BEARER_TOKEN_BEDROCK": SECRET, "AWS_EC2_METADATA_DISABLED": "true"}):
            bedrock = bedrock_converse.provider_from_env({"AWS_REGION": "us-west-2"})  # builds a client; makes no call
        config = bedrock._client.meta.config
        self.assertEqual(READ_TIMEOUT_S, 120.0)
        self.assertEqual((bedrock._client.meta.region_name, config.read_timeout), ("us-west-2", 120.0))
        self.assertEqual(config.retries["total_max_attempts"], 1)
        self.assertNotIn(SECRET, repr(vars(bedrock)))


class EngineTests(unittest.TestCase):
    def test_an_investigation_through_the_adapter_completes_and_keeps_tokens_and_region(self):
        usage = {"inputTokens": 100, "outputTokens": 20, "cacheReadInputTokens": 3000, "cacheWriteInputTokens": 500}
        bedrock, client = provider(
            answer(use("t1", "list_spans", LIST_ARGS), usage=usage, latency=400),
            answer(use("t2", "get_span", SPAN_ARGS), usage=usage, latency=300),
            answer(use("t3", SUBMIT_FINDINGS, output_dict(finding())), usage=usage, latency=200),
        )
        traces = InMemoryTraceStore(content_hash)
        traces.insert_spans(failed_tool_trace())
        attempts = InMemoryAttemptStore()
        attempt = AgentInvestigator(traces, bedrock, attempts).investigate(PROJECT_A, TRACE_1)
        self.assertEqual((attempt.status, attempt.outcome, len(attempt.findings)), ("completed", "findings", 1))
        self.assertEqual((attempt.provider_name, attempt.model_id, attempt.provider_region), ("bedrock", MODEL, "us-west-2"))
        self.assertEqual((attempt.turns, attempt.tool_calls, attempt.forced_submit), (3, 2, False))
        self.assertEqual(
            (attempt.input_tokens, attempt.output_tokens, attempt.cache_read_tokens, attempt.cache_write_tokens),
            (300, 60, 9000, 1500),
        )
        self.assertEqual(attempt.latency_ms, 900)
        self.assertEqual(len(client.calls), 3)

    def test_a_failed_call_stores_the_kind_and_never_the_providers_text(self):
        bedrock, _ = provider(client_error("AccessDeniedException"))
        traces = InMemoryTraceStore(content_hash)
        traces.insert_spans(failed_tool_trace())
        attempt = AgentInvestigator(traces, bedrock, InMemoryAttemptStore()).investigate(PROJECT_A, TRACE_1)
        self.assertEqual((attempt.status, attempt.failure_code, attempt.failure_detail), ("failed", "provider_error", "auth"))
        self.assertNotIn(SECRET, attempt.model_dump_json())


if __name__ == "__main__":
    unittest.main()
