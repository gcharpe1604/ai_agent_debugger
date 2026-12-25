"""Loopback stand-ins: the OpenAI and Anthropic HTTP APIs, and the ingest route."""

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ANSWER = "hello back ANSWER-MARKER"
# Every answer reports these, so tests can compare them with the spans.
INPUT_TOKENS, OUTPUT_TOKENS = 11, 7
FAILURE = "model is overloaded ERROR-MARKER"


def chat(model):
    answer = {
        "id": "c1", "object": "chat.completion", "created": 1, "model": model,
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": ANSWER}}],
        "usage": {"prompt_tokens": INPUT_TOKENS, "completion_tokens": OUTPUT_TOKENS, "total_tokens": 18},
    }
    chunk = {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": model}

    def part(delta, reason=None):
        return None, {**chunk, "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}

    return answer, [
        part({"role": "assistant", "content": ANSWER[:5]}), part({"content": ANSWER[5:]}), part({}, "stop"),
        (None, {**chunk, "choices": [], "usage": answer["usage"]}),
    ]


def responses(model):
    text = {"type": "output_text", "text": ANSWER, "annotations": []}
    answer = {
        "id": "r1", "object": "response", "created_at": 1, "status": "completed", "model": model,
        "output": [{"type": "message", "id": "m1", "status": "completed", "role": "assistant", "content": [text]}],
        "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
        "usage": {
            "input_tokens": INPUT_TOKENS, "output_tokens": OUTPUT_TOKENS, "total_tokens": 18,
            "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0},
        },
    }
    started = {**answer, "status": "in_progress", "output": [], "usage": None}
    delta = {"item_id": "m1", "output_index": 0, "content_index": 0, "delta": ANSWER, "logprobs": []}
    events = [{"type": "response.created", "response": started}, {"type": "response.output_text.delta", **delta},
              {"type": "response.completed", "response": answer}]
    return answer, [(event["type"], {**event, "sequence_number": index}) for index, event in enumerate(events)]


def messages(model):
    answer = {
        "id": "a1", "type": "message", "role": "assistant", "model": model,
        "content": [{"type": "text", "text": ANSWER}], "stop_reason": "end_turn", "stop_sequence": None,
        "usage": {"input_tokens": INPUT_TOKENS, "output_tokens": OUTPUT_TOKENS},
    }
    started = {**answer, "content": [], "stop_reason": None, "usage": {"input_tokens": INPUT_TOKENS, "output_tokens": 1}}
    events = [
        {"type": "message_start", "message": started},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": ANSWER}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
         # Cumulative counts; ChatAnthropic takes the input tokens from here.
         "usage": {"input_tokens": INPUT_TOKENS, "output_tokens": OUTPUT_TOKENS}},
        {"type": "message_stop"},
    ]
    return answer, [(event["type"], event) for event in events]


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        body = json.loads(raw)
        if self.path == "/api/v1/traces":
            self.server.bodies.append(raw)
            self.server.spans.extend(body["spans"])
            return self._answer(202, {"spans": len(body["spans"])})
        if self.server.failing:
            error = {"type": "overloaded_error", "message": FAILURE}
            return self._answer(500, {"type": "error", "error": error})
        route = {"completions": chat, "responses": responses, "messages": messages}[self.path.rsplit("/", 1)[-1]]
        answer, events = route(body["model"])
        if not body.get("stream"):
            return self._answer(200, answer)
        lines = [(f"event: {name}\n" if name else "") + f"data: {json.dumps(event)}\n\n" for name, event in events]
        if route is chat:
            lines.append("data: [DONE]\n\n")
        self._send(200, "text/event-stream", "".join(lines).encode())

    def _answer(self, status, value):
        self._send(status, "application/json", json.dumps(value).encode())

    def _send(self, status, kind, data):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@contextmanager
def serve():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.bodies, server.spans, server.failing = [], [], False
    server.url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
