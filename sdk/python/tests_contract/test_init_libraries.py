"""init() with the real libraries, against loopback stand-ins. No network, no key.

How to run it is at the top of test_langchain.py.
"""

import asyncio
import json
import socket
import time

import anthropic
import openai
import pytest
from ai_agent_debugger_sdk import CaptureConfig, auto, init
from langchain_anthropic import ChatAnthropic
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import tool
from langgraph.graph import END, START, MessagesState, StateGraph
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from provider_stub import ANSWER, FAILURE, INPUT_TOKENS, OUTPUT_TOKENS, serve

PROMPT = "where is my order PROMPT-MARKER"
SYSTEM = "answer briefly SYSTEM-MARKER"
MESSAGES = [{"role": "user", "content": PROMPT}]


@pytest.fixture
def server(monkeypatch):
    for name in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2"):
        monkeypatch.setenv(name, "false")
    monkeypatch.delenv("AGENT_DEBUGGER_API_KEY", raising=False)
    with serve() as running:
        yield running
        if auto._active is not None:
            auto._active.shutdown(2)


def start(server, **options):
    return init("contract", endpoint=f"{server.url}/api/v1/traces", **options)


def clients(server):
    options = {"api_key": "unused", "max_retries": 0}
    return (
        openai.OpenAI(base_url=f"{server.url}/v1", **options),
        openai.AsyncOpenAI(base_url=f"{server.url}/v1", **options),
        anthropic.Anthropic(base_url=server.url, **options),
        anthropic.AsyncAnthropic(base_url=server.url, **options),
    )


def openai_chat(server):
    clients(server)[0].chat.completions.create(
        model="gpt-test", messages=[{"role": "system", "content": SYSTEM}, *MESSAGES])


def openai_chat_stream(server):
    stream = clients(server)[0].chat.completions.create(
        model="gpt-test", messages=MESSAGES, stream=True, stream_options={"include_usage": True})
    assert "".join(chunk.choices[0].delta.content or "" for chunk in stream if chunk.choices) == ANSWER


def openai_chat_async(server):
    asyncio.run(clients(server)[1].chat.completions.create(model="gpt-test", messages=MESSAGES))


def openai_responses(server):
    clients(server)[0].responses.create(model="gpt-test", instructions=SYSTEM, input=PROMPT)


def openai_responses_stream(server):
    events = list(clients(server)[0].responses.create(model="gpt-test", input=PROMPT, stream=True))
    assert events[-1].response.output_text == ANSWER


def anthropic_messages(server):
    clients(server)[2].messages.create(model="claude-test", max_tokens=50, system=SYSTEM, messages=MESSAGES)


def anthropic_messages_stream(server):
    list(clients(server)[2].messages.create(model="claude-test", max_tokens=50, messages=MESSAGES, stream=True))


def anthropic_stream_helper(server):
    with clients(server)[2].messages.stream(model="claude-test", max_tokens=50, messages=MESSAGES) as stream:
        assert stream.get_final_text() == ANSWER


def anthropic_messages_async(server):
    asyncio.run(clients(server)[3].messages.create(model="claude-test", max_tokens=50, messages=MESSAGES))


CALLS = [
    openai_chat, openai_chat_stream, openai_chat_async, openai_responses, openai_responses_stream,
    anthropic_messages, anthropic_messages_stream, anthropic_stream_helper, anthropic_messages_async,
]


class FakeChatModel(GenericFakeChatModel):
    model_name: str = "fake-chat-1"


def fake_model(count=1):
    return FakeChatModel(messages=iter([AIMessage(
        content=ANSWER,
        usage_metadata={"input_tokens": INPUT_TOKENS, "output_tokens": OUTPUT_TOKENS, "total_tokens": 18},
    ) for _ in range(count)]))


def chat_anthropic(server):
    return ChatAnthropic(model="claude-test", base_url=server.url, api_key="unused", max_retries=0, max_tokens=50)


def graph(node):
    builder = StateGraph(MessagesState)
    builder.add_node("agent", node)
    builder.add_edge(START, "agent")
    builder.add_edge("agent", END)
    return builder.compile()


def by_name(server):
    return {span["name"]: span for span in server.spans}


# --- type, model, tokens, streaming ---------------------------------------


@pytest.mark.parametrize("call", CALLS, ids=lambda call: call.__name__)
def test_a_client_call_is_one_model_span_of_the_run(server, call):
    debugger = start(server)
    with debugger.run("run"):
        call(server)
    assert debugger.flush()
    assert len(server.spans) == 2
    run = by_name(server)["run"]
    [model] = [span for span in server.spans if span is not run]
    assert model["parent_span_id"] == run["span_id"]
    assert model["operation_type"] == "model"
    assert (model["model"], model["provider"]) == (
        ("gpt-test", "openai") if "openai" in call.__name__ else ("claude-test", "anthropic"))
    assert (model["input_tokens"], model["output_tokens"]) == (INPUT_TOKENS, OUTPUT_TOKENS)
    assert model["status"]["code"] == "OK"
    assert PROMPT in model["input_payload"] and ANSWER in model["output_payload"]
    json.loads(model["input_payload"]), json.loads(model["output_payload"])


def test_langchain_streaming_keeps_the_answer_and_tokens(server):
    debugger = start(server, instrument=("langchain",))
    with debugger.run("run"):
        assert "".join(chunk.text for chunk in chat_anthropic(server).stream(PROMPT)) == ANSWER
    assert debugger.flush()
    assert len(server.spans) == 2
    span = by_name(server)["ChatAnthropic"]
    assert (span["operation_type"], span["model"]) == ("model", "claude-test")
    assert (span["input_tokens"], span["output_tokens"]) == (INPUT_TOKENS, OUTPUT_TOKENS)
    assert ANSWER in span["output_payload"]


def test_an_81_message_chat_keeps_its_output_and_tokens(server):
    chat = [{"role": "user" if index % 2 == 0 else "assistant", "content": f"message {index}"} for index in range(81)]
    debugger = start(server)
    clients(server)[0].chat.completions.create(model="gpt-test", messages=chat)
    clients(server)[2].messages.create(model="claude-test", max_tokens=50, messages=chat)
    fake_model().invoke([(message["role"], message["content"]) for message in chat])
    assert debugger.flush()
    assert len(server.spans) == 3
    for span in server.spans:
        assert (span["input_tokens"], span["output_tokens"]) == (INPUT_TOKENS, OUTPUT_TOKENS)
        assert span["output_state"] == "captured" and ANSWER in span["output_payload"]
        assert span["input_state"] == "captured"
        assert "message 0" in span["input_payload"] and "message 80" in span["input_payload"]


# --- structure ------------------------------------------------------------


def test_your_own_span_inside_a_node_or_tool_is_below_it(server):
    debugger = start(server)

    @tool
    def lookup(order: str) -> str:
        """Find an order."""
        with debugger.tool("my_query") as span:
            span.set_output({"rows": 1})
        return "found"

    def node(state):
        lookup.invoke({"order": "4711"})
        return {"messages": [fake_model().invoke(state["messages"])]}

    with debugger.run("run"):
        graph(node).invoke({"messages": [("user", PROMPT)]})
    assert debugger.flush()
    spans = by_name(server)
    names = {span["span_id"]: name for name, span in spans.items()}
    assert {name: names.get(span["parent_span_id"]) for name, span in spans.items()} == {
        "run": None, "LangGraph": "run", "agent": "LangGraph", "lookup": "agent", "my_query": "lookup",
        "FakeChatModel": "agent",
    }


def test_20_concurrent_async_runs_are_20_traces(server):
    debugger = start(server)
    client = clients(server)[1]

    async def node(state):
        await asyncio.sleep(0.01)
        await client.chat.completions.create(model="gpt-test", messages=MESSAGES)
        return {"messages": [await fake_model().ainvoke(state["messages"])]}

    compiled = graph(node)

    async def one(index):
        with debugger.run(f"run {index}"):
            await compiled.ainvoke({"messages": [("user", PROMPT)]})

    async def everything():
        await asyncio.gather(*(one(index) for index in range(20)))

    asyncio.run(everything())
    assert debugger.flush()
    traces = {}
    for span in server.spans:
        traces.setdefault(span["trace_id"], []).append(span)
    assert len(traces) == 20
    for spans in traces.values():
        ids = {span["span_id"] for span in spans}
        assert len(spans) == 5
        [root] = [span for span in spans if span["parent_span_id"] not in ids]
        assert root["parent_span_id"] is None and root["name"].startswith("run ")


@pytest.mark.parametrize("asynchronous", [False, True])
def test_a_bare_graph_in_a_traced_request_is_a_complete_run(server, asynchronous):
    debugger = start(server)

    def node(state):
        return {"messages": [fake_model().invoke(state["messages"])]}

    application = TracerProvider()
    with application.get_tracer("app").start_as_current_span("request") as request:
        compiled, state = graph(node), {"messages": [("user", PROMPT)]}
        asyncio.run(compiled.ainvoke(state)) if asynchronous else compiled.invoke(state)
        assert trace.get_current_span() is request
    application.shutdown()
    assert debugger.flush()
    spans = by_name(server)
    assert (spans["LangGraph"]["parent_span_id"], spans["LangGraph"]["operation_type"]) == (None, "run")
    assert spans["agent"]["parent_span_id"] == spans["LangGraph"]["span_id"]
    assert spans["FakeChatModel"]["parent_span_id"] == spans["agent"]["span_id"]


def test_langchain_and_anthropic_together_give_two_nested_model_spans(server):
    debugger = start(server)
    with debugger.run("run"):
        assert chat_anthropic(server).invoke(PROMPT).content == ANSWER
    assert debugger.flush()
    spans = by_name(server)
    outer, inner = spans["ChatAnthropic"], spans["messages.create"]
    assert outer["parent_span_id"] == spans["run"]["span_id"]
    assert inner["parent_span_id"] == outer["span_id"]
    for span in (outer, inner):
        # One call to the provider, recorded twice: adding tokens over spans counts it twice.
        assert (span["operation_type"], span["model"]) == ("model", "claude-test")
        assert (span["input_tokens"], span["output_tokens"]) == (INPUT_TOKENS, OUTPUT_TOKENS)


# --- the application is not affected --------------------------------------


@pytest.mark.parametrize("call", CALLS[:4] + CALLS[5:6] + CALLS[8:], ids=lambda call: call.__name__)
def test_an_error_of_the_client_reaches_the_application_unchanged(server, call):
    server.failing = True
    expected = openai.InternalServerError if "openai" in call.__name__ else anthropic.InternalServerError
    with pytest.raises(expected) as plain:
        call(server)
    debugger = start(server)
    with pytest.raises(expected) as traced:
        with debugger.run("run"):
            call(server)
    assert type(traced.value) is type(plain.value) and str(traced.value) == str(plain.value)
    assert debugger.flush()
    [model] = [span for span in server.spans if span["name"] != "run"]
    assert model["status"]["code"] == "ERROR"
    assert FAILURE in json.loads(model["error_payload"])["message"]


def test_an_error_of_a_langchain_model_reaches_the_application_unchanged(server):
    error = RuntimeError(FAILURE)

    class Broken(FakeChatModel):
        def _generate(self, *args, **kwargs):
            raise error

    debugger = start(server)
    with pytest.raises(RuntimeError) as raised:
        Broken(messages=iter([])).invoke(PROMPT)
    assert raised.value is error
    assert debugger.flush()
    assert json.loads(server.spans[0]["error_payload"])["message"] == FAILURE


def test_an_unreachable_server_does_not_slow_the_calls(server):
    # Accepts connections and never answers: each delivery waits for its full timeout.
    silent = socket.create_server(("127.0.0.1", 0))
    debugger = init("contract", endpoint=f"http://127.0.0.1:{silent.getsockname()[1]}/api/v1/traces")
    client, slowest = clients(server)[0], 0
    client.chat.completions.create(model="gpt-test", messages=MESSAGES)  # first-call imports
    for _ in range(30):
        started = time.monotonic()
        client.chat.completions.create(model="gpt-test", messages=MESSAGES)
        slowest = max(slowest, time.monotonic() - started)
        time.sleep(0.05)
    assert slowest < 1
    assert debugger.flush(0.1) is False  # the delivery was indeed still waiting
    debugger.shutdown(0.1)
    silent.close()


def test_shutdown_removes_the_instrumentation(server):
    before = openai.OpenAI.request, anthropic.Anthropic.request, anthropic.resources.Messages.create
    debugger = start(server)
    assert openai.OpenAI.request is not before[0]
    debugger.shutdown()
    assert (openai.OpenAI.request, anthropic.Anthropic.request, anthropic.resources.Messages.create) == before
    openai_chat(server), anthropic_messages(server), fake_model().invoke(PROMPT)
    assert server.spans == []
    again = start(server)
    openai_chat(server), anthropic_messages(server), fake_model().invoke(PROMPT)
    assert again.flush()
    assert len(server.spans) == 3


# --- privacy --------------------------------------------------------------


def test_with_inputs_and_outputs_off_no_content_is_sent(server):
    debugger = start(server, capture=CaptureConfig(capture_inputs=False, capture_outputs=False))
    with debugger.run("run"):
        for call in CALLS:
            call(server)
        list(fake_model().stream([("system", SYSTEM), ("user", PROMPT)]))
        graph(lambda state: {"messages": [fake_model().invoke(state["messages"])]}).invoke(
            {"messages": [("user", PROMPT)]})
    assert debugger.flush()
    assert len([span for span in server.spans if span["operation_type"] == "model"]) == len(CALLS) + 2
    assert b"MARKER" not in b"".join(server.bodies)
