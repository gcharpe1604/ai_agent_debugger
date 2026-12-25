"""init(): lifecycle, libraries, defaults, and runs inside an application's own tracing.

The libraries here are stand-ins; tests_contract/ uses the real ones.
"""

import asyncio
import json
import logging
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from ai_agent_debugger_sdk import CaptureConfig, Debugger, auto, init
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_OFF

SOURCE = Path(__file__).resolve().parents[1] / "src"

INSTRUMENTOR = '''
from opentelemetry import trace


class Instrumentor:
    """Like BaseInstrumentor: one per process, silent when it cannot instrument."""
    _instance = None
    is_instrumented_by_opentelemetry = False
    broken = conflict = False
    calls = []
    tracer = None

    def __new__(cls):
        cls._instance = cls._instance or object.__new__(cls)
        return cls._instance

    def instrument(self, tracer_provider):
        self.calls.append("instrument")
        if self.broken:
            raise RuntimeError("cannot patch")
        if not self.conflict:
            type(self).tracer = tracer_provider.get_tracer(__name__)
            self.is_instrumented_by_opentelemetry = True

    def uninstrument(self):
        self.calls.append("uninstrument")
        self.is_instrumented_by_opentelemetry = False
'''


class _Server(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        time.sleep(self.server.delay)
        spans = json.loads(body)["spans"]
        self.server.keys.append(self.headers.get("Authorization"))
        self.server.spans.extend(spans)  # before the answer: flush() returns on it
        answer = json.dumps({"spans": len(spans)}).encode()
        self.send_response(self.server.status)
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    server.spans, server.keys, server.status, server.delay = [], [], 202, 0
    server.url = f"http://127.0.0.1:{server.server_port}/api/v1/traces"
    server.named = lambda: {span["name"]: span for span in server.spans}
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for name in ("AGENT_DEBUGGER_ENDPOINT", "AGENT_DEBUGGER_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert auto._active is None
    yield
    if auto._active is not None:
        auto._active.shutdown(1)


@pytest.fixture
def libraries(monkeypatch, tmp_path):
    """langchain and openai installed, anthropic not. Returns their Instrumentor classes."""
    monkeypatch.syspath_prepend(str(tmp_path))
    table = {}
    for name in ("langchain", "openai", "anthropic"):
        table[name] = (f"fake_{name}", f"fake_{name}_tracing", "Instrumentor")
        if name != "anthropic":
            (tmp_path / f"fake_{name}.py").write_text("")
            (tmp_path / f"fake_{name}_tracing.py").write_text(INSTRUMENTOR)
    monkeypatch.setattr(auto, "LIBRARIES", table)
    yield {
        name: __import__(f"fake_{name}_tracing").Instrumentor for name in ("langchain", "openai")
    }
    for name in list(sys.modules):
        if name.startswith("fake_"):
            del sys.modules[name]


@pytest.fixture
def host():
    """The application's own provider, and the spans it received."""
    sink = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(sink))
    provider.sink = sink
    yield provider
    provider.shutdown()


def warnings(caplog):
    return [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING]


# --- 1. API ---------------------------------------------------------------


def test_endpoint_and_key_come_from_the_environment(monkeypatch, server):
    monkeypatch.setenv("AGENT_DEBUGGER_ENDPOINT", server.url)
    monkeypatch.setenv("AGENT_DEBUGGER_API_KEY", "adbg_sk_env")
    debugger = init("svc", instrument=())
    with debugger.run("run"):
        pass
    assert debugger.flush()
    assert server.keys == ["Bearer adbg_sk_env"]
    assert server.spans[0]["service_name"] == "svc"


def test_arguments_win_over_the_environment(monkeypatch, server):
    monkeypatch.setenv("AGENT_DEBUGGER_ENDPOINT", "https://other.example/api/v1/traces")
    monkeypatch.setenv("AGENT_DEBUGGER_API_KEY", "adbg_sk_env")
    debugger = init("svc", endpoint=server.url, api_key="adbg_sk_arg", instrument=())
    with debugger.run("run"):
        pass
    assert debugger.flush()
    assert server.keys == ["Bearer adbg_sk_arg"]


def test_the_global_provider_is_not_touched(server):
    before = trace.get_tracer_provider()
    debugger = init("svc", endpoint=server.url, instrument=())
    assert trace.get_tracer_provider() is before
    assert debugger._provider is not before


def test_every_installed_library_is_turned_on_by_default(server, libraries, caplog):
    init("svc", endpoint=server.url)
    assert [libraries[name].calls for name in libraries] == [["instrument"], ["instrument"]]
    assert warnings(caplog) == []


def test_a_tuple_limits_the_libraries_and_an_empty_one_turns_none_on(server, libraries):
    init("svc", endpoint=server.url, instrument=("openai",)).shutdown()
    assert (libraries["langchain"].calls, libraries["openai"].calls) == ([], ["instrument", "uninstrument"])
    init("svc", endpoint=server.url, instrument=())
    assert (libraries["langchain"].calls, libraries["openai"].calls) == ([], ["instrument", "uninstrument"])


def test_a_named_library_without_its_package_raises_the_pip_command(server, libraries, tmp_path):
    with pytest.raises(ImportError, match=r'pip install "ai-agent-debugger-sdk\[anthropic\]"'):
        init("svc", endpoint=server.url, instrument=("openai", "anthropic"))
    # Nothing was started: no half-made debugger, no patched library.
    assert auto._active is None and libraries["openai"].calls == []
    (tmp_path / "fake_anthropic_tracing.py").write_text(INSTRUMENTOR)
    with pytest.raises(ImportError, match=r'ai-agent-debugger-sdk\[anthropic\]" fake-anthropic'):
        init("svc", endpoint=server.url, instrument=("anthropic",))


@pytest.mark.parametrize("value, error", [(("opnai",), ValueError), ("openai", TypeError)])
def test_a_wrong_instrument_argument_raises(value, error):
    with pytest.raises(error, match="openai"):
        init("svc", instrument=value)


def test_an_installed_library_without_its_extra_is_named_when_nothing_is_traced(server, libraries, tmp_path, caplog):
    for name in ("langchain", "openai"):
        (tmp_path / f"fake_{name}_tracing.py").unlink()
        del sys.modules[f"fake_{name}_tracing"]
    init("svc", endpoint=server.url)
    [message] = warnings(caplog)
    assert 'pip install "ai-agent-debugger-sdk[langchain,openai]"' in message


@pytest.mark.parametrize("endpoint", [None, "", "  "])
def test_without_an_endpoint_nothing_happens(monkeypatch, libraries, caplog, endpoint):
    if endpoint is not None:
        monkeypatch.setenv("AGENT_DEBUGGER_ENDPOINT", endpoint)
    threads = threading.active_count()
    # anthropic is not installed: no error either, as if the SDK were absent.
    debugger = init("svc", instrument=("openai", "anthropic"))
    assert len(caplog.records) == 1
    assert threading.active_count() == threads
    assert libraries["openai"].calls == []
    with pytest.raises(KeyError):
        with debugger.run("run") as run:
            run.set_input({"a": 1})
            with debugger.tool("tool") as tool:
                tool.set_output("b")
            assert not trace.get_current_span().get_span_context().is_valid
            raise KeyError("mine")
    assert debugger.flush() is True
    debugger.shutdown()
    assert init("svc") is not debugger


def test_without_an_endpoint_the_application_span_stays_current(host):
    debugger = init("svc")
    with host.get_tracer("app").start_as_current_span("request") as request:
        with debugger.run("run"):
            assert trace.get_current_span() is request
    debugger.shutdown()


def test_after_shutdown_the_application_span_stays_current(server, host):
    debugger = init("svc", endpoint=server.url, instrument=())
    debugger.shutdown()
    with host.get_tracer("app").start_as_current_span("request") as request:
        with debugger.run("run"), debugger.tool("tool"):
            assert trace.get_current_span() is request


@pytest.mark.parametrize("endpoint", ["http://example.com/api/v1/traces", "https://example.com/other"])
def test_a_wrong_endpoint_raises_and_leaves_nothing_behind(libraries, endpoint):
    with pytest.raises(ValueError):
        init("svc", endpoint=endpoint)
    assert auto._active is None and libraries["openai"].calls == []


def test_a_second_call_returns_the_first_debugger_with_one_warning(server, libraries, caplog):
    first = init("svc", endpoint=server.url)
    assert init("other", instrument=()) is first
    assert len(warnings(caplog)) == 1
    assert libraries["openai"].calls == ["instrument"]


def test_concurrent_calls_make_one_debugger(server, libraries):
    barrier, made = threading.Barrier(16), []

    def call():
        barrier.wait()
        made.append(init("svc", endpoint=server.url))

    threads = [threading.Thread(target=call) for _ in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(made) == 16 and len(set(map(id, made))) == 1
    assert libraries["openai"].calls == ["instrument"]


@pytest.mark.parametrize("problem", ["broken", "conflict"])
def test_one_library_that_fails_does_not_stop_the_others(server, libraries, caplog, problem):
    setattr(libraries["langchain"], problem, True)
    debugger = init("svc", endpoint=server.url)
    [message] = warnings(caplog)
    assert "langchain" in message
    assert libraries["openai"].is_instrumented_by_opentelemetry is False  # on the class
    assert libraries["openai"]().is_instrumented_by_opentelemetry is True
    debugger.shutdown()
    assert "uninstrument" not in libraries["langchain"].calls


def test_a_library_the_application_instrumented_is_left_alone(server, libraries, host, caplog):
    libraries["openai"]().instrument(tracer_provider=host)
    tracer = libraries["openai"].tracer
    init("svc", endpoint=server.url).shutdown()
    assert libraries["openai"].calls == ["instrument"]
    assert libraries["openai"].tracer is tracer
    assert any("openai is already instrumented" in message for message in warnings(caplog))


def test_shutdown_sends_what_is_left_removes_the_instrumentation_and_allows_init_again(server, libraries):
    first = init("svc", endpoint=server.url)
    with first.run("one"):
        pass
    first.shutdown()
    assert set(server.named()) == {"one"}
    assert libraries["openai"].calls == ["instrument", "uninstrument"]
    with first.run("after") as span:  # still works, records nothing
        span.set_input("x")
    first.shutdown()  # a second time: nothing to do

    second = init("svc", endpoint=server.url)
    assert second is not first
    first.shutdown()  # must not stop the new one
    assert auto._active is second
    with second.run("two"):
        pass
    assert second.flush()
    assert set(server.named()) == {"one", "two"}
    assert libraries["openai"].calls == ["instrument", "uninstrument", "instrument"]


def test_flush_reports_spans_that_were_given_up(server):
    debugger = init("svc", endpoint=server.url, instrument=())
    server.status = 422
    with debugger.run("lost"):
        pass
    assert debugger.flush() is False
    server.status = 202
    with debugger.run("kept"):
        pass
    assert debugger.flush() is True


def test_flush_and_shutdown_keep_their_time_limit(server):
    server.delay = 3
    debugger = init("svc", endpoint=server.url, instrument=())
    with debugger.run("slow"):
        pass
    started = time.monotonic()
    assert debugger.flush(0.3) is False
    assert time.monotonic() - started < 1
    debugger.shutdown(0.3)
    assert time.monotonic() - started < 3.5


def test_neither_method_stops_a_provider_of_the_application(host):
    debugger = Debugger("svc", tracer_provider=host)
    with debugger.run("one"):
        pass
    assert debugger.flush() is True
    debugger.shutdown()
    with debugger.run("two"):
        pass
    assert [span.name for span in host.sink.get_finished_spans()] == ["one", "two"]


EXIT_SCRIPT = """
import sys
sys.path.insert(0, sys.argv[1])
from ai_agent_debugger_sdk import init
debugger = init("svc", endpoint=sys.argv[2], instrument=())
with debugger.run("last"):
    pass
"""


def run_to_exit(server):
    started = time.monotonic()
    result = subprocess.run(
        [sys.executable, "-B", "-c", EXIT_SCRIPT, str(SOURCE), server.url], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    return time.monotonic() - started, result.stderr


def test_spans_are_flushed_when_the_process_ends(server):
    _, stderr = run_to_exit(server)
    assert set(server.named()) == {"last"}
    assert stderr == ""


@pytest.mark.parametrize("problem", [{"delay": 30}, {"status": 503}])
def test_a_server_that_does_not_answer_holds_the_exit_for_a_limited_time(server, problem):
    for name, value in problem.items():
        setattr(server, name, value)
    elapsed, stderr = run_to_exit(server)
    assert elapsed < auto.EXIT_TIMEOUT + 5
    assert "not delivered" in stderr


# --- 2. defaults ----------------------------------------------------------


def test_default_capture_is_for_init_only(server):
    debugger = init("svc", endpoint=server.url, instrument=())
    assert debugger._capture == CaptureConfig(max_payload_bytes=65_536, max_nodes=5_000, max_depth=16)
    assert debugger._pipeline._exporter.capture is debugger._capture
    assert CaptureConfig() == Debugger("svc", tracer_provider=TracerProvider())._capture


def test_a_given_capture_is_used_as_it_is(server):
    capture = CaptureConfig(capture_inputs=False)
    debugger = init("svc", endpoint=server.url, instrument=(), capture=capture)
    assert debugger._capture is capture and debugger._pipeline._exporter.capture is capture


def test_a_long_conversation_keeps_its_output_and_tokens(server, monkeypatch):
    # Neither the default limit nor one the application sets for itself applies.
    monkeypatch.setenv("OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT", "10")
    monkeypatch.setenv("OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT", "10")
    debugger = init("svc", endpoint=server.url, instrument=())
    with debugger._tracer.start_as_current_span("llm") as span:
        span.set_attribute("openinference.span.kind", "LLM")
        span.set_attribute("output.value", '{"token": "x-secret", "text": "the answer"}')
        span.set_attribute("llm.token_count.prompt", 11)
        for index in range(81):
            span.set_attribute(f"llm.input_messages.{index}.message.role", "user")
            span.set_attribute(f"llm.input_messages.{index}.message.content", "hello")
    assert debugger.flush()
    [record] = server.spans
    assert json.loads(record["output_payload"]) == {"token": "[redacted]", "text": "the answer"}
    assert record["input_tokens"] == 11


# --- 3. inside an application that uses OpenTelemetry ---------------------


def test_a_run_inside_a_request_of_the_application_is_a_new_trace(server, host):
    debugger = init("svc", endpoint=server.url, instrument=())
    with host.get_tracer("app").start_as_current_span("request") as request:
        with debugger.run("run"):
            with debugger.tool("tool"):
                pass
        assert trace.get_current_span() is request
    assert debugger.flush()
    run, tool = server.named()["run"], server.named()["tool"]
    assert run["parent_span_id"] is None
    assert tool["parent_span_id"] == run["span_id"] and tool["trace_id"] == run["trace_id"]
    [span] = host.sink.get_finished_spans()
    assert format(span.context.trace_id, "032x") != run["trace_id"]
    assert (span.parent, dict(span.attributes), span.events) == (None, {}, ())


def test_a_run_that_ends_well_is_ok_and_one_that_raises_is_an_error(server):
    debugger = init("svc", endpoint=server.url, instrument=())
    with debugger.run("good"):
        pass
    error = ValueError("no order")
    with pytest.raises(ValueError) as raised:
        with debugger.run("bad"):
            raise error
    assert raised.value is error
    assert debugger.flush()
    assert server.named()["good"]["status"] == {"code": "OK"}
    assert server.named()["bad"]["status"]["code"] == "ERROR"
    assert json.loads(server.named()["bad"]["error_payload"]) == {"type": "ValueError", "message": "no order"}


def test_a_run_inside_our_own_run_is_a_child(server):
    debugger = init("svc", endpoint=server.url, instrument=())
    with debugger.run("outer"), debugger.agent("agent"), debugger.run("inner"):
        pass
    assert debugger.flush()
    spans = server.named()
    assert spans["inner"]["parent_span_id"] == spans["agent"]["span_id"]
    assert len({span["trace_id"] for span in spans.values()}) == 1


@pytest.mark.parametrize("sampled", [True, False])
def test_another_span_below_an_application_span_is_exported_as_the_root(server, sampled):
    application = TracerProvider() if sampled else TracerProvider(sampler=ALWAYS_OFF)
    debugger = init("svc", endpoint=server.url, instrument=())
    with application.get_tracer("app").start_as_current_span("request"):
        # As an instrumentation library starts it, for a bare graph.invoke().
        with debugger._tracer.start_as_current_span("graph", attributes={"openinference.span.kind": "CHAIN"}):
            with debugger.tool("tool"):
                pass
    assert debugger.flush()
    graph, tool = server.named()["graph"], server.named()["tool"]
    assert (graph["parent_span_id"], graph["operation_type"]) == (None, "run")
    assert tool["parent_span_id"] == graph["span_id"]
    assert graph["attributes"] == {"openinference.span.kind": "CHAIN"}  # no marker
    assert debugger._pipeline._processor._open == {}


def test_our_parent_is_kept_when_it_ended_or_a_library_without_a_provider_wraps_it(server):
    debugger = init("svc", endpoint=server.url, instrument=())
    with debugger.run("run"):
        with debugger.tool("ended"):
            context = trace.set_span_in_context(trace.get_current_span())
        debugger._tracer.start_span("late", context=context).end()
        # What the API gives a library while no provider is configured.
        with trace.use_span(trace.NonRecordingSpan(trace.get_current_span().get_span_context())):
            with debugger.tool("below"), debugger.run("nested"):
                pass
    assert debugger.flush()
    spans = server.named()
    assert spans["late"]["parent_span_id"] == spans["ended"]["span_id"]
    assert spans["below"]["parent_span_id"] == spans["run"]["span_id"]
    assert spans["nested"]["parent_span_id"] == spans["below"]["span_id"]


def test_concurrent_runs_are_separate_traces(server, host):
    debugger = init("svc", endpoint=server.url, instrument=())

    async def one(index):
        with debugger.run(f"run {index}"):
            await asyncio.sleep(0.01)
            with debugger.tool(f"tool {index}"):
                await asyncio.sleep(0.01)

    async def everything():
        with host.get_tracer("app").start_as_current_span("request"):
            await asyncio.gather(*(one(index) for index in range(20)))

    asyncio.run(everything())
    assert debugger.flush()
    spans = server.named()
    assert len({spans[f"run {index}"]["trace_id"] for index in range(20)}) == 20
    for index in range(20):
        assert spans[f"tool {index}"]["parent_span_id"] == spans[f"run {index}"]["span_id"]


# --- 4. packaging ---------------------------------------------------------


def test_importing_the_sdk_imports_no_library():
    script = (
        "import sys; sys.path.insert(0, sys.argv[1]); import ai_agent_debugger_sdk; "
        "print([m for m in sys.modules if m.split('.')[0] in "
        "('langchain_core', 'langgraph', 'openai', 'anthropic', 'openinference')])"
    )
    result = subprocess.run([sys.executable, "-B", "-c", script, str(SOURCE)], capture_output=True, text=True)
    assert (result.stdout.strip(), result.stderr) == ("[]", "")
