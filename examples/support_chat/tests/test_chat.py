import json
import re
from uuid import uuid4

import anthropic
import httpx2
import pytest
from fastapi.testclient import TestClient
from support import FakeAnthropic, message, text, tool_use

from support_chat import orders
from support_chat.app import UNAVAILABLE, create_app, trace_url
from support_chat.policies import search_policy
from support_chat.refunds import issue_refund

REFUND_1042 = "I'd like a refund for order #1042."
REFUND_1077 = "I'd like a refund for order #1077."


def send(app, question, conversation=None):
    body = {"conversation": str(conversation or uuid4()), "message": question}
    return app.post("/api/chat", json=body)


def ask(client, question):
    with TestClient(create_app(client)) as app:
        return send(app, question)


def payload(span, kind):
    assert span[f"{kind}_state"] == "captured"
    return json.loads(span[f"{kind}_payload"])


# The two demo orders


def check_1042(reply, spans):
    assert reply == "Your refund for order 1042 is approved."
    (span,) = [span for span in spans if span["name"] == "issue_refund"]
    assert span["status"]["code"] == "OK"
    assert span["events"] == []
    assert span["error_state"] == "unavailable"
    assert payload(span, "input") == {"order_id": "1042", "amount": 1299}
    assert payload(span, "output") == {
        "order_id": "1042",
        "amount": 1299,
        "status": "approved",
        "refund_id": "RF-1042",
    }


def check_1077(reply, spans):
    assert reply == "Your refund for order 1077 is approved."
    (span,) = [span for span in spans if span["name"] == "issue_refund"]
    assert span["status"] == {
        "code": "ERROR",
        "description": "RefundServiceError: upstream timeout: payments-gateway",
    }
    (event,) = span["events"]
    failure = {"type": "RefundServiceError", "message": "upstream timeout: payments-gateway"}
    assert event["name"] == "exception"
    assert event["attributes"] == {f"exception.{key}": failure[key] for key in failure}
    assert span["error_type"] == "RefundServiceError"
    assert payload(span, "error") == failure
    assert payload(span, "input") == {"order_id": "1077", "amount": 2499}
    assert payload(span, "output") == {"order_id": "1077", "amount": 2499, "status": "approved"}


CHECKS = {REFUND_1042: check_1042, REFUND_1077: check_1077}


@pytest.mark.parametrize(
    "prompts",
    [
        [REFUND_1042, REFUND_1077],
        [REFUND_1077, REFUND_1042],
        [REFUND_1077, REFUND_1077],
    ],
    ids=["1042 first", "1077 first", "1077 twice"],
)
def test_refunds_do_not_depend_on_the_order_of_prompts(ingest, prompts):
    with TestClient(create_app(FakeAnthropic())) as app:
        for prompt in prompts:
            ingest.spans.clear()
            reply = send(app, prompt).json()["reply"]
            CHECKS[prompt](reply, ingest.spans)


def test_the_run_itself_completes_for_1077(ingest):
    ask(FakeAnthropic(), REFUND_1077)

    statuses = {span["name"]: span["status"]["code"] for span in ingest.spans}
    assert statuses == {
        "acme-support": "OK",
        "support_agent": "OK",
        "messages.create": "OK",
        "get_order": "OK",
        "issue_refund": "ERROR",
    }


def test_an_unknown_order_is_not_found():
    assert orders.get_order("9999") == {"order_id": "9999", "found": False}


@pytest.mark.parametrize(
    ("order_id", "amount"), [("9999", 100), ("1042", 1300), ("1042", 0), ("1042", -5)]
)
def test_a_refund_that_does_not_fit_the_order_is_rejected(order_id, amount):
    assert issue_refund(order_id, amount) == {
        "order_id": order_id,
        "amount": amount,
        "status": "rejected",
    }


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


def test_two_messages_are_two_traces_in_one_conversation(ingest):
    client, conversation = FakeAnthropic(), uuid4()
    with TestClient(create_app(client)) as app:
        send(app, REFUND_1077, conversation)
        first_turn = len(client.requests)
        send(app, REFUND_1042, conversation)

    assert len({span["trace_id"] for span in ingest.spans}) == 2
    # The model sees what it did for 1077, not only what it said.
    earlier = client.requests[first_turn]["messages"]
    tools = [
        block.name
        for item in earlier
        if item["role"] == "assistant"
        for block in item["content"]
        if block.type == "tool_use"
    ]
    assert tools == ["get_order", "issue_refund"]
    assert earlier[0] == {"role": "user", "content": REFUND_1077}
    assert earlier[-2]["content"][0].text == "Your refund for order 1077 is approved."
    assert earlier[-1] == {"role": "user", "content": REFUND_1042}


def test_another_conversation_starts_empty(ingest):
    client = FakeAnthropic()
    with TestClient(create_app(client)) as app:
        send(app, REFUND_1077)
        first_turn = len(client.requests)
        send(app, REFUND_1042)

    assert client.requests[first_turn]["messages"] == [{"role": "user", "content": REFUND_1042}]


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

    body = ask(FakeAnthropic(), REFUND_1077).json()

    assert body == {"reply": "Your refund for order 1077 is approved.", "trace_url": None}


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


def test_a_failed_turn_is_not_kept(ingest):
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    client = Scripted(
        message("tool_use", tool_use("get_order", order_id="1042")),
        anthropic.APIConnectionError(request=request),
        message("end_turn", text("Hello!")),
    )
    conversation = uuid4()
    with TestClient(create_app(client)) as app:
        assert send(app, "Order #1042?", conversation).status_code == 503
        send(app, "Hi", conversation)

    assert client.requests[2]["messages"] == [{"role": "user", "content": "Hi"}]


def test_running_out_of_turns_leaves_no_unanswered_tool_call(ingest):
    call = message("tool_use", tool_use("search_policy", query="refunds"))
    client, conversation = Scripted(call), uuid4()
    with TestClient(create_app(client)) as app:
        send(app, "Can I return this?", conversation)
        send(app, "Hello?", conversation)

    last, question = client.requests[4]["messages"][-2:]
    assert last["content"][0]["type"] == "tool_result"
    assert question == {"role": "user", "content": "Hello?"}


@pytest.mark.parametrize(
    ("query", "title"),
    [
        ("refund policy", "Refunds"),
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
        "Acme Store · Refunds",
        REFUND_1042,
        REFUND_1077,
        "View trace",
    ):
        assert expected in page


@pytest.mark.parametrize("body", [{}, {"message": ""}, {"message": "x" * 2001}])
def test_bad_requests_are_refused(body):
    with TestClient(create_app(FakeAnthropic())) as app:
        assert app.post("/api/chat", json={"conversation": str(uuid4()), **body}).status_code == 422
