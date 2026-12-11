"""Test doubles: the trace ingest and the Anthropic client."""

import http.server
import json
import re
import threading

from anthropic.types import Message


class Ingest:
    """Accepts protocol "1" batches like the real route and keeps the spans."""

    def __enter__(self):
        self.spans, self.authorizations = [], []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(handler):
                body = json.loads(handler.rfile.read(int(handler.headers["Content-Length"])))
                self.spans += body["spans"]
                self.authorizations.append(handler.headers.get("Authorization"))
                answer = json.dumps({"spans": len(body["spans"])}).encode()
                handler.send_response(202)
                handler.send_header("Content-Length", str(len(answer)))
                handler.end_headers()
                handler.wfile.write(answer)

            def log_message(handler, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.endpoint = f"http://127.0.0.1:{self.server.server_port}/api/v1/traces"
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()

    def span(self, name):
        (found,) = [span for span in self.spans if span["name"] == name]
        return found


def message(stop_reason, *content):
    return Message.model_validate(
        {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": "fake",
            "content": list(content),
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }
    )


def text(value):
    return {"type": "text", "text": value}


def tool_use(name, call_id="toolu_1", **arguments):
    return {"type": "tool_use", "id": call_id, "name": name, "input": arguments}


class FakeAnthropic:
    """Looks up the order in the question, refunds it if asked to, and reports the status."""

    def __init__(self):
        self.messages = self
        self.requests = []

    def create(self, **request):
        self.requests.append(request)
        messages = request["messages"]
        question = [item["content"] for item in messages if isinstance(item["content"], str)][-1]
        last = messages[-1]["content"]
        if last == question:
            order_id = re.search(r"\d+", question).group()
            return message("tool_use", tool_use("get_order", order_id=order_id))
        result = json.loads(last[0]["content"])
        order_id = result["order_id"]
        if "refund" in question and result["status"] == "delivered":
            call = tool_use("issue_refund", "toolu_2", order_id=order_id, amount=result["amount"])
            return message("tool_use", call)
        subject = (
            f"Your refund for order {order_id}" if "refund" in question else f"Order {order_id}"
        )
        return message("end_turn", text(f"{subject} is {result['status']}."))
