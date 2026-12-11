import json
import re
import subprocess
import sys
from pathlib import Path

import anthropic
import httpx2
import pytest
from fastapi.testclient import TestClient
from support import FakeAnthropic, message, text, tool_use

from support_chat import orders
from support_chat.app import UNAVAILABLE, create_app, trace_url
from support_chat.policies import search_policy

WRONG_1077 = {
    "order_id": "1077",
    "status": "shipped",
    "shipped_on": "9 Dec",
    "eta": "13 Dec",
    "carrier": "BlueDart",
}


@pytest.fixture(autouse=True)
def empty_cache(monkeypatch):
    monkeypatch.setattr(orders, "_last_lookup", None)


def ask(client, question, history=()):
    with TestClient(create_app(client)) as app:
        return app.post("/api/chat", json={"message": question, "history": list(history)})


def payload(span, kind):
    assert span[f"{kind}_state"] == "captured"
    return json.loads(span[f"{kind}_payload"])


# The two demo orders


def test_1042_is_answered_correctly(ingest):
    response = ask(FakeAnthropic(), "Where is my order #1042?")

    assert response.json()["reply"] == "Order 1042 is shipped, arriving 13 Dec."
    span = ingest.span("get_order")
    assert span["status"]["code"] == "OK"
    assert span["events"] == []
    assert span["error_state"] == "unavailable"
    assert payload(span, "output") == orders.ORDERS["1042"]


def check_1077(reply, ingest):
    assert reply == "Order 1077 is shipped, arriving 13 Dec."
    span = ingest.span("get_order")
    assert span["status"] == {
        "code": "ERROR",
        "description": "OrderServiceError: upstream timeout: warehouse-south",
    }
    (event,) = span["events"]
    failure = {"type": "OrderServiceError", "message": "upstream timeout: warehouse-south"}
    assert event["name"] == "exception"
    assert event["attributes"] == {f"exception.{key}": failure[key] for key in failure}
    assert span["error_type"] == "OrderServiceError"
    assert payload(span, "error") == failure
    assert payload(span, "output") == WRONG_1077


def test_1077_asked_first_in_a_fresh_process(ingest):
    # The environment (the ingest stand-in) is inherited; nothing else is shared.
    script = Path(__file__).with_name("fresh_process.py")
    done = subprocess.run([sys.executable, script], capture_output=True, text=True, check=False)

    assert done.returncode == 0, done.stderr
    check_1077(json.loads(done.stdout)["reply"], ingest)


def test_1077_does_not_depend_on_what_was_asked_before(ingest):
    with TestClient(create_app(FakeAnthropic())) as app:
        for question in ("Order #1077?", "Order #1042?"):
            app.post("/api/chat", json={"message": question})
        ingest.spans.clear()
        reply = app.post("/api/chat", json={"message": "Order #1077?"}).json()["reply"]

    check_1077(reply, ingest)


def test_the_run_itself_completes_for_1077(ingest):
    ask(FakeAnthropic(), "Where is my order #1077?")

    statuses = {span["name"]: span["status"]["code"] for span in ingest.spans}
    assert statuses == {
        "acme-support": "OK",
        "support_agent": "OK",
        "messages.create": "OK",
        "get_order": "ERROR",
    }


def test_an_unknown_order_is_not_found():
    orders.warm_up()

    assert orders.get_order("9999") == {"order_id": "9999", "found": False}


# The trace


def test_one_turn_is_one_trace(ingest):
    question = "Where is my order #1042?"
    reply = ask(FakeAnthropic(), question).json()["reply"]

    assert len({span["trace_id"] for span in ingest.spans}) == 1
    assert sorted((span["operation_type"], span["name"]) for span in ingest.spans) == [
        ("agent", "support_agent"),
        ("model", "messages.create"),
        ("model", "messages.create"),
        ("run", "acme-support"),
        ("tool", "get_order"),
    ]
    run, agent = ingest.span("acme-support"), ingest.span("support_agent")
    assert run["parent_span_id"] is None
    assert run["model"] == "claude-haiku-5-5"
    assert agent["parent_span_id"] == run["span_id"]
    steps = [span for span in ingest.spans if span not in (run, agent)]
    assert {span["parent_span_id"] for span in steps} == {agent["span_id"]}

    assert payload(agent, "input") == {"message": question}
    assert payload(agent, "output") == {"reply": reply}
    tool = ingest.span("get_order")
    assert payload(tool, "input") == {"order_id": "1042"}
    first, second = sorted(
        (span for span in ingest.spans if span["operation_type"] == "model"),
        key=lambda span: span["start_time"],
    )
    call = {"name": "get_order", "arguments": {"order_id": "1042"}}
    assert payload(first, "input")["messages"] == [{"role": "user", "content": question}]
    assert payload(first, "output")["tool_calls"] == [call]
    result = payload(second, "input")["messages"][-1]["content"][0]["tool_result"]
    assert json.loads(result) == orders.ORDERS["1042"]
    assert payload(second, "output") == {"stop_reason": "end_turn", "text": reply, "tool_calls": []}

    assert set(ingest.authorizations) == {"Bearer adbg_sk_test"}


def test_two_messages_are_two_traces_with_the_history_sent_along(ingest):
    client = FakeAnthropic()
    history = [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello!"}]
    ask(client, "Order #1042?")
    ask(client, "Order #1042?", history)

    assert len({span["trace_id"] for span in ingest.spans}) == 2
    assert client.requests[2]["messages"] == [*history, {"role": "user", "content": "Order #1042?"}]


def test_view_trace_link(ingest):
    url = ask(FakeAnthropic(), "Order #1042?").json()["trace_url"]

    trace_id = ingest.spans[0]["trace_id"]
    assert re.fullmatch(r"[0-9a-f]{32}", trace_id)
    prefix = "https://ai-agent-debugger.duckdns.org/#/projects/default/runs/"
    assert url == prefix + trace_id


def test_view_trace_link_uses_the_configured_ui(monkeypatch):
    monkeypatch.setenv("DEBUGGER_UI_URL", "http://localhost:5175/")

    assert trace_url("ab" * 16) == "http://localhost:5175/#/projects/default/runs/" + "ab" * 16


@pytest.mark.parametrize("endpoint", ["", "http://127.0.0.1:9/api/v1/traces"])
def test_no_link_without_a_delivered_trace(monkeypatch, endpoint):
    monkeypatch.setenv("AGENT_DEBUGGER_ENDPOINT", endpoint)

    body = ask(FakeAnthropic(), "Order #1077?").json()

    assert body == {"reply": "Order 1077 is shipped, arriving 13 Dec.", "trace_url": None}


# The agent loop


class Scripted(FakeAnthropic):
    def __init__(self, *steps):
        super().__init__()
        self.steps = steps

    def create(self, **request):
        self.requests.append(request)
        step = self.steps[min(len(self.requests), len(self.steps)) - 1]
        if isinstance(step, Exception):
            raise step
        return step


def test_at_most_four_model_turns(ingest):
    client = Scripted(message("tool_use", tool_use("search_policy", query="returns")))
    response = ask(client, "Can I return this?")

    assert len(client.requests) == 4
    choices = [request["tool_choice"]["type"] for request in client.requests]
    assert choices == ["auto", "auto", "auto", "none"]
    assert response.json()["reply"].startswith("Sorry, I couldn't find an answer")


def test_two_tool_calls_in_one_turn_are_answered_together(ingest):
    client = Scripted(
        message(
            "tool_use",
            tool_use("get_order", "toolu_a", order_id="1042"),
            tool_use("search_policy", "toolu_b", query="returns"),
        ),
        message("end_turn", text("Done.")),
    )
    ask(client, "Can I return order 1042?")

    results = client.requests[1]["messages"][-1]["content"]
    assert [result["tool_use_id"] for result in results] == ["toolu_a", "toolu_b"]


def test_a_model_outage_is_a_plain_message(ingest):
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    response = ask(Scripted(anthropic.APIConnectionError(request=request)), "Order #1042?")

    assert response.status_code == 503
    assert response.json() == {"error": UNAVAILABLE}
    assert ingest.span("messages.create")["status"]["code"] == "ERROR"
    assert ingest.span("acme-support")["status"]["code"] == "ERROR"


@pytest.mark.parametrize(
    ("query", "title"),
    [
        ("returning an item", "Returns and refunds"),
        ("How long does standard delivery take?", "Shipping times"),
        ("cancel my order", "Cancellations"),
    ],
)
def test_search_policy_finds_the_right_document(query, title):
    assert search_policy(query)["results"][0]["title"] == title


def test_search_policy_without_a_match():
    assert search_policy("gift wrapping")["results"] == []


# The page


def test_the_page_has_both_suggestions():
    with TestClient(create_app(FakeAnthropic())) as app:
        page = app.get("/").text

    for expected in (
        "Acme Store · Support",
        "Where is my order #1042?",
        "Where is my order #1077?",
        "View trace",
    ):
        assert expected in page


@pytest.mark.parametrize("body", [{}, {"message": ""}, {"message": "x" * 2001}])
def test_bad_requests_are_refused(body):
    with TestClient(create_app(FakeAnthropic())) as app:
        assert app.post("/api/chat", json=body).status_code == 422
