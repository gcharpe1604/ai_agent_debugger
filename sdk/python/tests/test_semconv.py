"""OpenInference and gen_ai spans -> protocol "1" fields (semconv.py).

Spans come from a real provider, as an instrumentation library would make them.
"""

import json
from contextlib import contextmanager
from enum import Enum

import pytest
from ai_agent_debugger_sdk import CaptureConfig, Debugger, TraceSession, durable, semconv
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Status, StatusCode

OI, GEN = "openinference.span.kind", "gen_ai.operation.name"
MARKER = "MARKER-content-that-must-not-leave"
TRACEBACK = 'Traceback (most recent call last):\n  File "/app/agent.py", line 3, in run\n'


@contextmanager
def tracing():
    sink = InMemorySpanExporter()
    provider = TracerProvider(resource=Resource({"service.name": "semconv-tests"}))
    provider.add_span_processor(SimpleSpanProcessor(sink))
    try:
        yield provider.get_tracer("instrumentor"), sink
    finally:
        provider.shutdown()


def encode(attributes, *, root=False, description=None, events=(), **capture_options):
    """One foreign span with these attributes, as it goes on the wire."""
    with tracing() as (tracer, sink):
        def span():
            with tracer.start_as_current_span("step", attributes=attributes) as current:
                for name, values in events:
                    current.add_event(name, values)
                if description is not None:
                    current.set_status(Status(StatusCode.ERROR, description))
        if root:
            span()
        else:
            with tracer.start_as_current_span("parent"):
                span()
        ended = next(item for item in sink.get_finished_spans() if item.name == "step")
    [(body, _)] = durable.encode_bodies([ended], CaptureConfig(**capture_options))
    [record] = json.loads(body)["spans"]
    return record


# --- operation type -------------------------------------------------------


@pytest.mark.parametrize("attributes, expected", [
    ({OI: "LLM"}, "model"),
    ({OI: "EMBEDDING"}, "model"),
    ({OI: "TOOL"}, "tool"),
    ({OI: "RETRIEVER"}, "retrieval"),
    ({OI: "AGENT"}, "agent"),
    ({OI: "CHAIN"}, "custom"),
    ({OI: "RERANKER"}, "custom"),
    ({OI: "something new"}, "custom"),
    ({GEN: "chat"}, "model"),
    ({GEN: "generate_content"}, "model"),
    ({GEN: "text_completion"}, "model"),
    ({GEN: "embeddings"}, "model"),
    ({GEN: "execute_tool"}, "tool"),
    ({GEN: "retrieval"}, "retrieval"),
    ({GEN: "invoke_agent"}, "agent"),
    ({GEN: "create_agent"}, "custom"),
    ({GEN: "something_new"}, "custom"),
    # Both present: OpenInference wins, also with a kind that has no type here.
    ({OI: "TOOL", GEN: "chat"}, "tool"),
    ({OI: "CHAIN", GEN: "chat"}, "custom"),
    # A kind of the wrong type costs that attribute only.
    ({OI: 7}, "custom"),
    ({OI: 7, GEN: "chat"}, "model"),
    ({OI: ("LLM",)}, "custom"),
])
def test_operation_type(attributes, expected):
    assert encode(attributes)["operation_type"] == expected


@pytest.mark.parametrize("attributes, expected", [
    ({OI: "AGENT"}, "run"),
    ({OI: "CHAIN"}, "run"),
    ({GEN: "invoke_agent"}, "run"),
    ({GEN: "something_new"}, "run"),
    ({OI: "LLM"}, "model"),
    ({OI: "TOOL"}, "tool"),
    ({GEN: "retrieval"}, "retrieval"),
])
def test_a_root_agent_or_custom_span_is_the_run(attributes, expected):
    record = encode(attributes, root=True)
    assert record["parent_span_id"] is None
    assert record["operation_type"] == expected


# --- model, provider, tokens ----------------------------------------------

MODEL_KEYS = ["llm.response.model_name", "llm.model_name", "llm.request.model_name",
              "gen_ai.response.model", "gen_ai.request.model"]
PROVIDER_KEYS = ["llm.provider", "llm.system", "gen_ai.provider.name"]
INPUT_KEYS = ["input.value", "gen_ai.input.messages", "gen_ai.tool.call.arguments", "gen_ai.retrieval.query.text"]
OUTPUT_KEYS = ["output.value", "gen_ai.output.messages", "gen_ai.tool.call.result", "gen_ai.retrieval.documents"]


@pytest.mark.parametrize("kind", [{OI: "LLM"}, {GEN: "chat"}])
@pytest.mark.parametrize("field, keys", [("model", MODEL_KEYS), ("provider", PROVIDER_KEYS)])
def test_model_and_provider_take_the_first_name_present(kind, field, keys):
    for position, key in enumerate(keys):
        assert encode({**kind, key: "only"})[field] == "only"
        # Written last to first, so the order of the attributes does not decide.
        later = {name: f"value {name}" for name in reversed(keys[position:])}
        assert encode({**kind, **later})[field] == f"value {key}"
    assert field not in encode(kind)


def test_an_unusable_model_name_falls_through_to_the_next():
    record = encode({OI: "LLM", "llm.model_name": 5, "llm.request.model_name": "", "gen_ai.request.model": "m-1"})
    assert record["model"] == "m-1"


def test_enum_values_are_read_as_their_text():
    class Kind(str, Enum):
        LLM = "LLM"

    record = encode({OI: Kind.LLM})
    assert record["operation_type"] == "model"
    assert record["attributes"][OI] == "LLM"


@pytest.mark.parametrize("attributes, expected", [
    ({OI: "LLM", "llm.token_count.prompt": 11, "llm.token_count.completion": 7, "llm.token_count.total": 18},
     (11, 7, 18)),
    # No total is computed: gen_ai has none.
    ({GEN: "chat", "gen_ai.usage.input_tokens": 3, "gen_ai.usage.output_tokens": 4}, (3, 4, None)),
    ({OI: "LLM", "llm.token_count.prompt": 11, "gen_ai.usage.input_tokens": 3, "gen_ai.usage.output_tokens": 4},
     (11, 4, None)),
    ({OI: "LLM", "llm.token_count.prompt": 0, "llm.token_count.completion": 2**32 - 1}, (0, 2**32 - 1, None)),
    ({OI: "LLM", "llm.token_count.prompt": -1, "llm.token_count.completion": 2**32, "llm.token_count.total": 10**30},
     (None, None, None)),
    ({OI: "LLM", "llm.token_count.prompt": "11", "llm.token_count.completion": 7.0, "llm.token_count.total": True},
     (None, None, None)),
])
def test_tokens(attributes, expected):
    record = encode(attributes)
    assert tuple(record.get(field) for field in ("input_tokens", "output_tokens", "total_tokens")) == expected


# --- payloads -------------------------------------------------------------


@pytest.mark.parametrize("kind", [{OI: "LLM"}, {GEN: "chat"}])
@pytest.mark.parametrize("side, keys", [("input", INPUT_KEYS), ("output", OUTPUT_KEYS)])
def test_payload_takes_the_first_name_present(kind, side, keys):
    for position, key in enumerate(keys):
        later = {name: json.dumps({"from": name}) for name in reversed(keys[position:])}
        record = encode({**kind, **later})
        assert record[f"{side}_state"] == "captured"
        assert json.loads(record[f"{side}_payload"]) == {"from": key}
        assert not set(keys) & set(record["attributes"])
    record = encode(kind)
    assert (record[f"{side}_state"], record[f"{side}_payload"]) == ("unavailable", "")


def test_secret_fields_inside_a_json_value_are_redacted():
    record = encode({
        OI: "TOOL",
        "input.value": json.dumps({"password": "x-secret", "nested": [{"api_key": "x-secret"}], "city": "Pune"}),
        "output.value": json.dumps({"ssn": "x-secret"}),
    }, secret_fields=("ssn",))
    assert record["input_state"] == record["output_state"] == "redacted"
    assert json.loads(record["input_payload"]) == {
        "password": "[redacted]", "nested": [{"api_key": "[redacted]"}], "city": "Pune"}
    assert json.loads(record["output_payload"]) == {"ssn": "[redacted]"}
    assert "x-secret" not in json.dumps(record)


@pytest.mark.parametrize("number", ["NaN", "-Infinity", "1e999", "9" * 5000])
def test_an_odd_number_does_not_turn_the_document_into_unredacted_text(number):
    record = encode({OI: "TOOL", "input.value": f'{{"password": "x-secret", "n": {number}}}'})
    assert record["input_state"] == "redacted"
    assert json.loads(record["input_payload"]) == {"password": "[redacted]", "n": number}


def test_a_list_of_json_strings_is_parsed_item_by_item():
    record = encode({GEN: "retrieval", "gen_ai.retrieval.documents": ['{"token": "x-secret", "id": 1}', "plain"]})
    assert record["output_state"] == "redacted"
    assert json.loads(record["output_payload"]) == [{"token": "[redacted]", "id": 1}, "plain"]


def test_a_payload_attribute_named_as_secret_is_redacted_whole():
    record = encode({GEN: "execute_tool", "gen_ai.tool.call.arguments": '{"a": "x-secret"}'},
                    secret_fields=("arguments",))
    assert record["input_state"] == "redacted"
    assert json.loads(record["input_payload"]) == {"gen_ai.tool.call.arguments": "[redacted]"}


@pytest.mark.parametrize("text", ["where is my order?", '{"cut": ', "", "é \ud800"])
def test_text_that_is_not_json_is_captured_as_a_string(text):
    record = encode({OI: "CHAIN"})
    # Straight to map_span: OpenTelemetry may refuse a lone surrogate itself.
    mapped = semconv.map_span({OI: "CHAIN", "input.value": text}, False, CaptureConfig())
    state, payload, _ = durable._payload(mapped.payloads["input"], "input")
    assert record["input_state"] == "unavailable"
    assert (state, json.loads(payload)) == ("captured", text)


def test_an_oversized_value_is_truncated_to_valid_json():
    record = encode({OI: "RETRIEVER", "output.value": json.dumps({"doc": "policy " * 5000})}, max_payload_bytes=1024)
    assert record["output_state"] == "truncated"
    assert len(record["output_payload"]) <= 1024
    assert ("policy " * 5000).startswith(json.loads(record["output_payload"])["doc"])


def test_a_value_nested_too_deeply_to_parse_costs_the_payload_only():
    record = encode({OI: "TOOL", "input.value": '{"password": "x-secret", "n": ' + "[" * 200_000,
                     "output.value": '"ok"'})
    # Never the text: the secret field in it could not be found.
    assert (record["input_state"], record["input_payload"]) == ("unavailable", "")
    assert record["output_payload"] == '"ok"'


def test_payloads_recorded_with_this_sdk_win_over_the_foreign_ones():
    own = {"debugger.input": '{"q":1}', "debugger.input.redacted": False}
    assert encode({OI: "TOOL", "input.value": '"foreign"', **own})["input_payload"] == '{"q":1}'
    record = encode({OI: "TOOL", "input.value": '"foreign"', **own}, capture_inputs=False)
    assert (record["input_state"], record["input_payload"]) == ("disabled", "")


# --- JSON text inside a payload -------------------------------------------


def tool_output(value, **options):
    """(record, decoded output payload) of a tool span that returned `value`."""
    record = encode({OI: "TOOL", "output.value": json.dumps(value)}, **options)
    return record, json.loads(record["output_payload"])


@pytest.mark.parametrize("levels", [1, 2, 3])
@pytest.mark.parametrize("wrap, unwrap", [
    (lambda text: {"data": {"content": text}}, lambda value: value["data"]["content"]),
    (lambda text: ["first", [text]], lambda value: value[1][0]),
])
def test_secrets_in_nested_json_text_are_redacted(levels, wrap, unwrap):
    text = {"user": "g", "token": "x-secret"}
    for _ in range(levels - 1):
        text = {"inner": json.dumps(text), "list": [json.dumps(text)]}
    record, payload = tool_output(wrap(json.dumps(text)))
    assert record["output_state"] == "redacted"
    assert "x-secret" not in json.dumps(record)
    value = unwrap(payload)
    for _ in range(levels - 1):
        value = json.loads(value)
        assert value["list"] == [value["inner"]]
        value = value["inner"]
    assert type(value) is str
    assert json.loads(value) == {"user": "g", "token": "[redacted]"}


@pytest.mark.parametrize("value", [
    {"type": "tool_result", "content": '{"token": "x-secret"}'},
    {"tool_calls": [{"function": {"name": "f", "arguments": '{"password": "x-secret"}'}}]},
    {"content": ' \n\t[{"a": 1}, {"api_key": "x-secret"}] '},
    # The earlier value of a repeated name is in the text, not in the parsed object.
    {"content": '{"a": {"token": "x-secret"}, "a": 1}'},
    {"content": '{"token": "x-secret", "n": NaN, "big": 1e999}'},
])
def test_common_shapes_of_nested_json_are_redacted(value):
    record, _ = tool_output(value)
    assert record["output_state"] == "redacted"
    assert "x-secret" not in json.dumps(record)


def test_nested_json_in_a_list_attribute_and_in_a_json_string_is_redacted():
    listed = encode({GEN: "retrieval", "gen_ai.retrieval.documents": [json.dumps({"c": '{"token": "x-secret"}'})]})
    quoted = encode({OI: "TOOL", "output.value": json.dumps('{"token": "x-secret"}')})
    for record in (listed, quoted):
        assert record["output_state"] == "redacted"
        assert "x-secret" not in json.dumps(record)


def test_custom_secret_fields_apply_inside_nested_json():
    value = {"content": json.dumps({"customer-ssn": "x-secret"})}
    assert tool_output(value)[0]["output_state"] == "captured"
    record, payload = tool_output(value, secret_fields=("customer_ssn",))
    assert record["output_state"] == "redacted"
    assert json.loads(payload["content"]) == {"customer-ssn": "[redacted]"}


def test_nested_json_without_a_secret_is_unchanged():
    clean = ' {"b":1.10,  "a": "\\u00e9 é", "a": [ ], "n": "{\\"k\\": 1}"}\n'
    record, payload = tool_output({"clean": clean, "other": '{"token": "x"}'})
    assert payload["clean"] == clean  # also beside a string that was redacted
    record, payload = tool_output({"clean": clean})
    assert (record["output_state"], payload) == ("captured", {"clean": clean})


@pytest.mark.parametrize("text", [
    "{'token': 'visible'}", '{"token": "visible"', "[INFO] token=visible", 'the token is {"token": "visible"}',
])
def test_nested_text_that_is_not_json_stays_as_it_is(text):
    record, payload = tool_output({"content": text})
    assert (record["output_state"], payload) == ("captured", {"content": text})


def test_too_many_levels_of_nested_text_end_in_a_marker():
    def levels(count):
        value = {"token": "x-secret"}
        for _ in range(count):
            value = [json.dumps(value)]
        return value

    record, payload = tool_output(levels(semconv.MAX_TEXT_LEVELS), max_payload_bytes=131_072)
    assert record["output_state"] == "redacted"
    record, payload = tool_output(levels(semconv.MAX_TEXT_LEVELS + 1), max_payload_bytes=131_072)
    assert record["output_state"] == "truncated"
    for _ in range(semconv.MAX_TEXT_LEVELS):
        payload = json.loads(payload[0])
    assert payload == ["[truncated]"]
    assert "x-secret" not in json.dumps(record)


@pytest.mark.parametrize("depth", [semconv.MAX_TEXT_DEPTH + 1, 200_000])
def test_nested_text_that_is_too_deep_becomes_a_marker(depth):
    deep = "[" * depth + '{"token": "x-secret"}' + "]" * depth
    record, payload = tool_output({"deep": deep, "ok": "kept"})
    assert record["output_state"] == "truncated"
    assert payload == {"deep": "[truncated]", "ok": "kept"}


def test_the_work_limit_replaces_what_was_not_checked(monkeypatch):
    first, second = '{"a": 1}', '{"token": "x-secret"}'
    monkeypatch.setattr(semconv, "MAX_TEXT_CHARS", len(first) + len(second) - 1)
    record, payload = tool_output({"first": first, "second": second, "plain": "text"})
    assert record["output_state"] == "truncated"
    assert payload == {"first": first, "second": "[truncated]", "plain": "text"}


def test_a_secret_after_the_size_limit_does_not_hide_from_the_check():
    # Cut first, this text would no longer be JSON, and `token` not a field.
    text = json.dumps({"token": "x-secret", "rows": "r" * 50_000})
    record, payload = tool_output({"content": text}, max_payload_bytes=1024)
    assert record["output_state"] == "truncated"
    assert payload["content"].startswith('{"token": "[redacted]", "rows": "rrr')
    text = json.dumps({"rows": "r" * 50_000, "token": "x-secret"})
    record, _ = tool_output({"content": text}, max_payload_bytes=1024)
    assert record["output_state"] == "truncated"
    assert record["attributes"]["debugger.output.redacted"] is True
    assert "x-secret" not in json.dumps(record)


# --- privacy --------------------------------------------------------------

# Every OpenInference and gen_ai attribute that can hold content.
CONTENT_KEYS = [
    *INPUT_KEYS, *OUTPUT_KEYS,
    "metadata", "tag.tags", "user.id", "exception.message", "exception.stacktrace",
    "llm.input_messages.0.message.content", "llm.input_messages.0.message.contents.0.message_content.text",
    "llm.input_messages.0.message.contents.0.message_content.image.image.url",
    "llm.input_messages.0.message.tool_calls.0.tool_call.function.arguments",
    "llm.input_messages.0.message.function_call_arguments_json",
    "llm.output_messages.0.message.content", "llm.output_messages.0.message.name",
    "llm.output_messages.0.message.tool_calls.0.tool_call.function.arguments",
    "llm.prompts.0.prompt.text", "llm.choices.0.completion.text", "llm.function_call",
    "llm.invocation_parameters", "llm.tools.0.tool.json_schema",
    "llm.prompt_template.template", "llm.prompt_template.variables", "llm.prompt_template.version",
    "prompt.id", "prompt.url", "prompt.vendor",
    "tool.description", "tool.parameters", "tool.json_schema",
    "retrieval.documents.0.document.content", "retrieval.documents.0.document.metadata",
    "reranker.query", "reranker.input_documents.0.document.content",
    "reranker.output_documents.0.document.content",
    "embedding.text", "embedding.embeddings.0.embedding.text", "embedding.invocation_parameters",
    "image.url", "audio.url", "audio.transcript",
    "gen_ai.system_instructions", "gen_ai.tool.definitions", "gen_ai.tool.description",
    "gen_ai.agent.description", "gen_ai.prompt", "gen_ai.completion", "gen_ai.prompt.0.content",
    "gen_ai.completion.0.content", "gen_ai.request.stop_sequences", "gen_ai.evaluation.explanation",
    "gen_ai.data_source.id", "an.attribute.of.tomorrow",
]


@pytest.mark.parametrize("kind", [{OI: "LLM"}, {OI: "RETRIEVER"}, {GEN: "chat"}, {OI: 7}])
def test_with_capture_off_no_content_attribute_leaves_the_process(kind):
    record = encode(
        {**kind, **{key: f"{key} {MARKER}" for key in CONTENT_KEYS}},
        description=f"ValueError({MARKER})",
        events=[
            ("exception", {"exception.type": "ValueError", "exception.message": MARKER,
                           "exception.stacktrace": MARKER, "extra": MARKER}),
            ("gen_ai.content.prompt", {"gen_ai.prompt": MARKER}),
            ("gen_ai.client.inference.operation.details", {"gen_ai.input.messages": MARKER}),
        ],
        capture_inputs=False, capture_outputs=False, capture_errors=False,
    )
    assert MARKER not in json.dumps(record)
    assert (record["input_state"], record["output_state"], record["error_state"]) == ("disabled",) * 3
    assert record["error_type"] == "ValueError"
    assert record["status"] == {"code": "ERROR"}


def test_with_capture_on_content_is_in_the_payloads_only():
    record = encode({OI: "LLM", **{key: f"{key} {MARKER}" for key in CONTENT_KEYS}},
                    events=[("gen_ai.content.prompt", {"gen_ai.prompt": MARKER})])
    assert json.loads(record["input_payload"]) == f"input.value {MARKER}"
    assert json.loads(record["output_payload"]) == f"output.value {MARKER}"
    del record["input_payload"], record["output_payload"]
    assert MARKER not in json.dumps(record)


def test_allowed_attributes_are_kept():
    kept = {
        OI: "LLM", "tool.name": "lookup", "tool.id": "t1", "agent.name": "a", "session.id": "s",
        "graph.node.id": "n", "graph.node.parent_id": "p", "llm.finish_reason": "stop",
        "llm.token_count.prompt": 1, "llm.token_count.prompt_details.cache_read": 2,
        GEN: "chat", "gen_ai.agent.name": "a", "gen_ai.tool.name": "lookup", "gen_ai.tool.call.id": "c",
        "gen_ai.tool.type": "function", "gen_ai.conversation.id": "v",
        "gen_ai.response.finish_reasons": ["stop"], "gen_ai.usage.input_tokens": 1,
        "error.type": "timeout", "http.response.status_code": 504, "debugger.attempt": 2,
    }
    record = encode(kept)
    assert record["attributes"] == kept
    assert record["attempt"] == 2


def test_the_allowlist_is_applied_before_the_attribute_budget():
    bulk = {f"llm.input_messages.{index}.message.content": "x" * 1000 for index in range(100)}
    record = encode({**bulk, OI: "LLM", "session.id": "s"})
    assert record["attributes"] == {OI: "LLM", "session.id": "s"}


@pytest.mark.parametrize("description, expected", [
    (f"ValueError('no order')Traceback (most recent call last):\n{TRACEBACK}", "ValueError('no order')"),
    (f"no order\n\n{TRACEBACK}ValueError: no order\n{TRACEBACK}", "no order"),
    ("no order", "no order"),
    (TRACEBACK, None),
])
def test_a_traceback_in_the_status_description_is_not_exported(description, expected):
    record = encode({OI: "TOOL"}, description=description)
    assert record["status"].get("description") == expected
    assert "Traceback" not in json.dumps(record) and "agent.py" not in json.dumps(record)


def test_a_traceback_in_the_exception_message_is_not_exported():
    record = encode({OI: "TOOL"}, events=[
        ("exception", {"exception.type": "ValueError", "exception.message": f"no order\n{TRACEBACK}"})])
    assert json.loads(record["error_payload"]) == {"type": "ValueError", "message": "no order"}
    assert record["events"][0]["attributes"] == {"exception.type": "ValueError", "exception.message": "no order"}


# --- one bad attribute costs one field ------------------------------------


def test_wrong_types_everywhere_keep_the_span():
    keys = [*MODEL_KEYS, *PROVIDER_KEYS, *INPUT_KEYS, *OUTPUT_KEYS, "llm.token_count.prompt",
            "llm.token_count.completion", "llm.token_count.total", "session.id", "debugger.attempt"]
    for value in (True, -5, 1.5, b"\xff", ("a", "b"), (1, 2), 10**400, float("nan")):
        with tracing() as (tracer, sink):
            tracer.start_span("good").end()
            tracer.start_span("bad", attributes={OI: value, **dict.fromkeys(keys, value)}).end()
            [(body, count)] = durable.encode_bodies(sink.get_finished_spans())
        assert count == 2
        assert [span["name"] for span in json.loads(body)["spans"]] == ["good", "bad"]


# --- spans of this SDK are untouched --------------------------------------

FOREIGN = {OI: "LLM", GEN: "chat", "llm.model_name": "other", "llm.token_count.prompt": 5,
           "input.value": "raw input", "metadata": "raw metadata"}


def test_a_debugger_span_with_foreign_attributes_encodes_as_before():
    with tracing() as (_, sink):
        capture = CaptureConfig()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(sink))
        with Debugger("mine", capture=capture, tracer_provider=provider).tool("pay") as handle:
            handle.set_input({"order": 1})
            for key, value in FOREIGN.items():
                handle.set_attribute(key, value)
            handle._span.set_status(Status(StatusCode.ERROR, f"bad\n{TRACEBACK}"))
        [span] = sink.get_finished_spans()
        record = durable.encode_span(span, capture)
    assert record["operation_type"] == "tool"
    assert record["input_payload"] == '{"order":1}'
    assert not {"model", "provider", "input_tokens"} & set(record)
    assert {key: record["attributes"][key] for key in FOREIGN} == FOREIGN
    assert record["status"]["description"] == f"bad\n{TRACEBACK}"


def test_a_trace_session_span_with_foreign_attributes_encodes_as_before():
    session = TraceSession("mine", endpoint="http://127.0.0.1:9/api/v1/traces")
    with tracing() as (_, sink):
        with session as active:
            active.provider.add_span_processor(SimpleSpanProcessor(sink))
            with active.operation("agent", "Agent.run") as span:
                for key, value in FOREIGN.items():
                    span.set_attribute(key, value)
        span = next(item for item in sink.get_finished_spans() if item.name == "Agent.run")
        record = durable.encode_span(span, CaptureConfig())
    assert record["operation_type"] == "agent"
    assert record["input_state"] == "unavailable"
    assert {key: record["attributes"][key] for key in FOREIGN} == FOREIGN


def test_a_plain_otel_span_is_not_mapped():
    record = encode({"input.value": "raw", "metadata": "raw", "llm.model_name": "m"}, root=True)
    assert record["operation_type"] == "custom"
    assert record["attributes"] == {"input.value": "raw", "metadata": "raw", "llm.model_name": "m"}
    assert record["input_state"] == "unavailable" and "model" not in record
