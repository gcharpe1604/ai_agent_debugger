"""The four controlled runs, as a separate process sends them."""

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


class _Collector(BaseHTTPRequestHandler):
    def do_POST(self):
        spans = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["spans"]
        self.server.spans.extend(spans)
        answer = json.dumps({"spans": len(spans)}).encode()
        self.send_response(202)
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    def log_message(self, *args):
        pass


@pytest.fixture
def run(tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Collector)
    server.spans = []
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()

    def start(*arguments, traced=True):
        endpoint = f"http://127.0.0.1:{server.server_port}/api/v1/traces" if traced else ""
        # Set in the shell, so no .env of the developer changes these runs.
        environment = {
            **os.environ,
            "AGENT_DEBUGGER_ENDPOINT": endpoint,
            "AGENT_DEBUGGER_API_KEY": "",
            "ANTHROPIC_API_KEY": "",
            "LANGSMITH_TRACING": "false",
        }
        result = subprocess.run(  # noqa: PLW1510 - the exit code is asserted
            [sys.executable, "-B", "-m", "auto_traced_agent", *arguments],
            capture_output=True,
            text=True,
            timeout=60,
            env=environment,
            cwd=tmp_path,
        )
        return result, sorted(server.spans, key=lambda span: span["start_time"])

    yield start
    server.shutdown()
    server.server_close()


def of_type(spans, kind):
    return [span for span in spans if span["operation_type"] == kind]


def check_tree(spans):
    ids = {span["span_id"] for span in spans}
    assert len({span["trace_id"] for span in spans}) == 1
    assert [span["name"] for span in spans if span["parent_span_id"] not in ids] == ["refund-agent"]


def test_success(run):
    result, spans = run("run", "success")
    assert (result.returncode, result.stderr) == (0, "")
    assert "40 credits" in result.stdout
    check_tree(spans)
    assert [span["name"] for span in of_type(spans, "tool")] == ["get_order", "issue_refund"]
    assert len(of_type(spans, "model")) == 3
    assert not [span for span in spans if span["status"]["code"] == "ERROR"]


def test_failure(run):
    result, spans = run("run", "failure")
    assert result.returncode == 1
    assert "RefundRejected" in result.stderr
    check_tree(spans)
    [root] = of_type(spans, "run")
    assert root["status"]["code"] == "ERROR"
    refund = of_type(spans, "tool")[-1]
    assert refund["status"]["code"] == "ERROR"
    assert json.loads(refund["error_payload"]) == {
        "type": "auto_traced_agent.agent.RefundRejected",
        "message": "ORD-200 was delivered more than 30 days ago",
    }


def test_recovered(run):
    result, spans = run("run", "recovered")
    assert (result.returncode, result.stderr) == (0, "")
    check_tree(spans)
    first, second = of_type(spans, "tool")
    assert (first["name"], second["name"]) == ("issue_refund", "issue_refund")
    assert (first["status"]["code"], second["status"]["code"]) == ("ERROR", "OK")
    assert json.loads(first["error_payload"])["type"].endswith(".PaymentTimeout")
    [root] = of_type(spans, "run")
    assert root["status"]["code"] == "OK"


def test_swallowed(run):
    result, spans = run("run", "swallowed")
    assert (result.returncode, result.stderr) == (0, "")
    assert "approved" in result.stdout
    check_tree(spans)
    # Nothing failed as far as the statuses say; only the refund's output does.
    assert {span["status"]["code"] for span in spans} == {"OK"}
    [refund] = of_type(spans, "tool")
    message = json.loads(refund["output_payload"])
    assert message["type"] == "tool"
    assert json.loads(message["data"]["content"]) == {
        "error": "the payment service did not answer in time"
    }


def test_without_an_endpoint_the_agent_runs_the_same(run):
    result, spans = run("run", "success", traced=False)
    assert result.returncode == 0 and "40 credits" in result.stdout
    assert spans == []
    assert len(result.stderr.strip().splitlines()) == 1


def test_ask_without_a_key_says_so(run):
    result, spans = run("ask", "Refund ORD-100")
    assert result.returncode == 1 and "ANTHROPIC_API_KEY" in result.stderr
    assert spans == []
