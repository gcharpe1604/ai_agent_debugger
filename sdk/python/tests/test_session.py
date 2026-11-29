import asyncio
import json

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from ai_agent_debugger_sdk import TraceSession


class RecordingExporter(InMemorySpanExporter):
    failures = 0
    exported_spans = 0

    def export(self, spans):
        self.exported_spans += len(spans)
        return super().export(spans)


@pytest.fixture
def captured(monkeypatch):
    exporter = RecordingExporter()
    monkeypatch.setattr("ai_agent_debugger_sdk.session.HttpSpanExporter", lambda endpoint: exporter)
    return exporter


def test_disabled_session_keeps_calls_and_global_provider_unchanged(monkeypatch):
    monkeypatch.delenv("AGENT_DEBUGGER_ENDPOINT", raising=False)
    provider = trace.get_tracer_provider()
    operation = lambda value: value + 1
    with TraceSession("unit") as session:
        assert session.wrap_callable(operation, "tool", "operation") is operation
        assert operation(4) == 5
    assert trace.get_tracer_provider() is provider


def test_local_session_defaults_to_loopback_and_records_controlled_mode(captured, monkeypatch):
    monkeypatch.delenv("AGENT_DEBUGGER_ENDPOINT", raising=False)
    with TraceSession.local("example", execution_mode="controlled") as session:
        assert session.endpoint == "http://127.0.0.1:8008/api/v1/local/traces"
    root = captured.get_finished_spans()[0]
    assert root.attributes["debugger.execution.mode"] == "controlled"


def test_local_session_respects_endpoint_override_and_explicit_disable(captured, monkeypatch):
    monkeypatch.setenv("AGENT_DEBUGGER_ENDPOINT", "http://localhost:8008/api/v1/local/traces")
    assert TraceSession.local("example").endpoint.startswith("http://localhost:")
    monkeypatch.setenv("AGENT_DEBUGGER_ENDPOINT", "")
    with TraceSession.local("example") as session:
        assert session.tracer is None
    assert not captured.get_finished_spans()


def test_actual_nested_call_parentage_and_sanitized_failures(captured):
    provider = trace.get_tracer_provider()
    with pytest.raises(ValueError, match="private-value"):
        with TraceSession("unit", endpoint="local", local_dependencies=True) as session:
            def failing():
                raise ValueError("private-value")
            with session.operation("agent", "agent.run"):
                session.wrap_callable(failing, "model", "model.plan")()
    spans = {span.name: span for span in captured.get_finished_spans()}
    assert spans["model.plan"].parent.span_id == spans["agent.run"].context.span_id
    assert spans["agent.run"].parent.span_id == spans["unit"].context.span_id
    assert len({span.context.trace_id for span in spans.values()}) == 1
    assert all(span.status.status_code.name == "ERROR" for span in spans.values())
    assert "private-value" not in json.dumps([dict(event.attributes) for span in spans.values() for event in span.events])
    assert trace.get_tracer_provider() is provider


def test_async_calls_and_http_error_status_are_recorded(captured):
    class Response:
        status_code = 429
    async def post():
        return Response()
    with TraceSession("async-unit", endpoint="local") as session:
        response = asyncio.run(session.wrap_callable(post, "api", "POST chat/completions")())
        assert response.status_code == 429
    span = next(span for span in captured.get_finished_spans() if span.name.startswith("POST"))
    assert span.attributes["http.response.status_code"] == 429
    assert span.status.status_code.name == "ERROR"


def test_retry_links_use_explicit_application_step_and_attempt(captured):
    def invoke(*, step_id, attempt):
        if attempt == 1:
            raise TimeoutError("not exported")
        return 42
    with TraceSession("retry-unit", endpoint="local") as session:
        wrapped = session.wrap_callable(invoke, "tool", "invoke")
        with pytest.raises(TimeoutError):
            wrapped(step_id="pay", attempt=1)
        assert wrapped(step_id="pay", attempt=2) == 42
    spans = [span for span in captured.get_finished_spans() if span.attributes["debugger.operation.type"] == "tool"]
    assert spans[1].attributes["debugger.retry_of"] == f"{spans[0].context.span_id:016x}"
    assert spans[0].status.status_code.name == "ERROR"
    assert spans[1].status.status_code.name == "OK"


# Async methods behind a sync wrapper (the openai package's AsyncOpenAI does this):
# the span must cover the awaited call, not just the creation of the coroutine.
def _async_behind_sync_wrapper(delay, *, fail=False, keep_wrapped=True):
    async def create(**kwargs):
        await asyncio.sleep(delay)
        if fail:
            raise RuntimeError("provider down")
        return {"answer": kwargs["prompt"].upper()}

    def wrapper(*args, **kwargs):  # a plain def that returns a coroutine
        return create(*args, **kwargs)
    if keep_wrapped:
        wrapper.__wrapped__ = create  # what functools.wraps sets
    return wrapper


@pytest.mark.parametrize("keep_wrapped", [True, False], ids=["functools-wraps", "no-wrapped-attribute"])
def test_async_function_behind_a_sync_wrapper_is_timed_until_awaited(captured, keep_wrapped):
    with TraceSession("async-wrapper", endpoint="local") as session:
        traced = session.wrap_callable(_async_behind_sync_wrapper(0.05, keep_wrapped=keep_wrapped), "model", "create")
        with session.operation("agent", "agent.run"):
            result = asyncio.run(traced(prompt="hi"))
    assert result == {"answer": "HI"}
    spans = {span.name: span for span in captured.get_finished_spans()}
    span = spans["create"]
    assert (span.end_time - span.start_time) / 1e9 >= 0.045
    assert span.status.status_code.name == "OK"
    assert span.parent.span_id == spans["agent.run"].context.span_id


@pytest.mark.parametrize("keep_wrapped", [True, False], ids=["functools-wraps", "no-wrapped-attribute"])
def test_async_failure_behind_a_sync_wrapper_marks_the_span_error(captured, keep_wrapped):
    with TraceSession("async-wrapper", endpoint="local") as session:
        traced = session.wrap_callable(_async_behind_sync_wrapper(0.01, fail=True, keep_wrapped=keep_wrapped), "model", "create")
        with pytest.raises(RuntimeError, match="provider down"):
            asyncio.run(traced(prompt="hi"))
    span = next(span for span in captured.get_finished_spans() if span.name == "create")
    assert span.status.status_code.name == "ERROR"
    assert [event.attributes["exception.type"] for event in span.events] == ["RuntimeError"]


def test_instrument_wraps_an_async_method_behind_a_sync_wrapper(captured):
    class Completions:
        pass
    completions = Completions()
    completions.create = _async_behind_sync_wrapper(0.05)
    with TraceSession("async-wrapper", endpoint="local") as session:
        session.instrument(completions, {"create": ("model", "chat.completions.create")})
        assert asyncio.run(completions.create(prompt="ok")) == {"answer": "OK"}
    span = next(span for span in captured.get_finished_spans() if span.name == "chat.completions.create")
    assert (span.end_time - span.start_time) / 1e9 >= 0.045


def test_span_made_between_call_and_await_keeps_the_callers_parent(captured):
    # No __wrapped__: the SDK learns the call is async only from its result.
    with TraceSession("async-wrapper", endpoint="local") as session:
        traced = session.wrap_callable(_async_behind_sync_wrapper(0.01, keep_wrapped=False), "model", "create")

        async def agent():
            with session.operation("agent", "agent.run"):
                pending = traced(prompt="hi")
                with session.operation("custom", "between"):  # before the await
                    pass
                return await pending
        assert asyncio.run(agent()) == {"answer": "HI"}
    spans = {span.name: span for span in captured.get_finished_spans()}
    assert spans["between"].parent.span_id == spans["agent.run"].context.span_id
    assert spans["create"].parent.span_id == spans["agent.run"].context.span_id


def test_awaiting_in_another_task_does_not_fail_to_detach_context(captured, caplog):
    with TraceSession("async-wrapper", endpoint="local") as session:
        traced = session.wrap_callable(_async_behind_sync_wrapper(0.01, keep_wrapped=False), "model", "create")

        async def agent():
            with session.operation("agent", "agent.run"):
                return await asyncio.gather(traced(prompt="a"), traced(prompt="b"))
        assert asyncio.run(agent()) == [{"answer": "A"}, {"answer": "B"}]
    assert "Failed to detach context" not in caplog.text
    spans = [span for span in captured.get_finished_spans() if span.name == "create"]
    assert len(spans) == 2 and all((span.end_time - span.start_time) / 1e9 >= 0.009 for span in spans)
