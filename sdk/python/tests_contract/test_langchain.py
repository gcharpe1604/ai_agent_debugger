"""What the real LangChain instrumentor sends, through the durable encoder.

Not part of the normal suite: the packages are in the `contract` extra. From the
repository root (one CI step runs this on Python 3.12):

    uv run --python 3.12 --project sdk/python --locked --extra contract \
        python -B -m pytest -q -p no:cacheprovider sdk/python/tests_contract

A fake chat model; no network.
"""

import asyncio
import json
import operator
from typing import Annotated, TypedDict

import pytest
from ai_agent_debugger_sdk import CaptureConfig, durable
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import tool
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode
from openinference.instrumentation.langchain import LangChainInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

QUESTION = "where is my order QUESTION-MARKER"
ANSWER = "on its way ANSWER-MARKER"
ERROR = "order 4711 not found ERROR-MARKER"
SECRET = "SECRET-MARKER"


class State(TypedDict):
    question: str
    notes: Annotated[list, operator.add]


class FakeChatModel(GenericFakeChatModel):
    model_name: str = "fake-chat-1"


@tool
async def find_order(order: str, password: str) -> str:
    """Find an order."""
    raise LookupError(ERROR)


async def run_graph():
    # Each node waits for the other, so both spans are open at the same time.
    answering, looking = asyncio.Event(), asyncio.Event()

    async def answer(state):
        answering.set()
        await asyncio.wait_for(looking.wait(), 10)
        model = FakeChatModel(messages=iter([AIMessage(
            content=ANSWER,
            usage_metadata={"input_tokens": 11, "output_tokens": 7, "total_tokens": 18},
        )]))
        return {"notes": [(await model.ainvoke(state["question"])).content]}

    async def lookup(state):
        looking.set()
        await asyncio.wait_for(answering.wait(), 10)
        try:
            await find_order.ainvoke({"order": "4711", "password": SECRET})
        except LookupError:
            return {"notes": ["not found"]}

    graph = StateGraph(State)
    graph.add_node("answer", answer)
    graph.add_node("lookup", lookup)
    for node in ("answer", "lookup"):
        graph.add_edge(START, node)
        graph.add_edge(node, END)
    return await graph.compile().ainvoke({"question": QUESTION, "notes": []})


@tool
def open_session(user: str) -> dict:
    """Open a session."""
    return {"user": user, "token": SECRET}


async def run_tool_node():
    graph = StateGraph(MessagesState)
    graph.add_node("tools", ToolNode([open_session]))
    graph.add_edge(START, "tools")
    graph.add_edge("tools", END)
    call = AIMessage(content="", tool_calls=[{"name": "open_session", "args": {"user": "g"}, "id": "call-1"}])
    return await graph.compile().ainvoke({"messages": [call]})


def record(monkeypatch, work):
    """The spans that the instrumentor ends while `work` runs, and its result."""
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    sink = InMemorySpanExporter()
    provider = TracerProvider(resource=Resource({"service.name": "contract"}))
    provider.add_span_processor(SimpleSpanProcessor(sink))
    instrumentor = LangChainInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    try:
        result = asyncio.run(work())
    finally:
        instrumentor.uninstrument()
        provider.shutdown()
    return sink.get_finished_spans(), result


@pytest.fixture
def ended(monkeypatch):
    spans, result = record(monkeypatch, run_graph)
    assert sorted(result["notes"]) == ["not found", ANSWER]
    return spans


def encode(ended, **capture_options):
    [(body, count)] = durable.encode_bodies(ended, CaptureConfig(**capture_options))
    spans = {span["name"]: span for span in json.loads(body)["spans"]}
    assert len(spans) == count
    return body, spans


def test_a_graph_with_parallel_nodes_a_failing_tool_and_a_model_call(ended):
    body, spans = encode(ended)

    assert {name: span["operation_type"] for name, span in spans.items()} == {
        "LangGraph": "run", "answer": "custom", "lookup": "custom",
        "FakeChatModel": "model", "find_order": "tool",
    }
    assert len({span["trace_id"] for span in spans.values()}) == 1
    names = {span["span_id"]: name for name, span in spans.items()}
    assert {name: names.get(span["parent_span_id"]) for name, span in spans.items()} == {
        "LangGraph": None, "answer": "LangGraph", "lookup": "LangGraph",
        "FakeChatModel": "answer", "find_order": "lookup",
    }
    answer, lookup = spans["answer"], spans["lookup"]
    assert max(answer["start_time"], lookup["start_time"]) <= min(answer["end_time"], lookup["end_time"])

    model = spans["FakeChatModel"]
    assert model["model"] == "fake-chat-1"
    assert model["provider"]
    assert (model["input_tokens"], model["output_tokens"], model["total_tokens"]) == (11, 7, 18)
    assert QUESTION in model["input_payload"] and ANSWER in model["output_payload"]

    failed = spans["find_order"]
    assert failed["status"]["code"] == "ERROR"
    assert ERROR in failed["status"]["description"]
    assert json.loads(failed["error_payload"]) == {"type": "LookupError", "message": ERROR}
    assert failed["input_state"] == "redacted"
    assert json.loads(failed["input_payload"]) == {"order": "4711", "password": "[redacted]"}
    assert SECRET.encode() not in body
    assert b"Traceback" not in body

    # The instrumentor really put a traceback there: the check above has something to catch.
    raw = next(span for span in ended if span.name == "find_order")
    assert "Traceback" in raw.status.description


def test_no_content_leaves_with_capture_off(ended):
    body, spans = encode(ended, capture_inputs=False, capture_outputs=False, capture_errors=False)
    assert b"MARKER" not in body and b"Traceback" not in body
    assert spans["FakeChatModel"]["input_tokens"] == 11
    assert spans["find_order"]["error_type"] == "LookupError"
    assert {span["input_state"] for span in spans.values()} == {"disabled"}


def test_a_secret_in_a_tool_node_result_is_redacted_on_every_span(monkeypatch):
    ended, result = record(monkeypatch, run_tool_node)
    assert SECRET in result["messages"][-1].content
    # The secret is in JSON text on the tool, node and root span.
    holders = {span.name for span in ended if SECRET in span.attributes.get("output.value", "")}
    assert holders == {"LangGraph", "tools", "open_session"}

    body, spans = encode(ended)
    assert SECRET.encode() not in body
    assert set(spans) == holders
    for span in spans.values():
        assert span["output_state"] == "redacted"
        assert "[redacted]" in span["output_payload"]
