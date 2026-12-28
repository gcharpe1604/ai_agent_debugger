from collections.abc import Iterator
from contextlib import contextmanager

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor
from opentelemetry.trace import StatusCode, Tracer

from ai_agent_debugger_sdk.capture import CaptureConfig
from ai_agent_debugger_sdk.span import SpanHandle


class Debugger:
    def __init__(
        self,
        service_name: str,
        *,
        capture: CaptureConfig | None = None,
        tracer_provider: trace.TracerProvider | None = None,
    ) -> None:
        self._capture = capture if capture is not None else CaptureConfig()
        if type(self._capture) is not CaptureConfig:
            raise TypeError("capture must be a CaptureConfig")
        provider = (
            tracer_provider
            if tracer_provider is not None
            else trace.get_tracer_provider()
        )
        if tracer_provider is None and isinstance(provider, trace.ProxyTracerProvider):
            resource = Resource.create({"service.name": service_name})
            provider = TracerProvider(resource=resource)
            provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
        # Host-owned providers retain their resource, processors and lifecycle.
        # Never register/replace the global provider or shut down a supplied one.
        self._provider = provider
        self._owns_provider = tracer_provider is None and provider is not trace.get_tracer_provider()
        self._pipeline = None  # set by init(): what this debugger exports through
        self._tracer: Tracer | None = self._provider.get_tracer("ai_agent_debugger_sdk")

    @contextmanager
    def _operation(
        self,
        name: str,
        operation_type: str,
    ) -> Iterator[SpanHandle]:
        if self._tracer is None:  # init() without an endpoint, or after shutdown()
            # Not a no-op tracer: it would replace the application's current span.
            yield SpanHandle(trace.INVALID_SPAN, self._capture)
            return
        context = self._pipeline.run_context() if self._pipeline and operation_type == "run" else None
        with self._tracer.start_as_current_span(name, context=context) as span:
            span.set_attribute(
                "debugger.operation.type",
                operation_type,
            )
            yield SpanHandle(span, self._capture)
            if self._pipeline and span.status.status_code is StatusCode.UNSET:
                span.set_status(StatusCode.OK)  # without one the app shows "Unknown"

    def flush(self, timeout: float = 10.0) -> bool:
        """Send ended spans now; waits at most `timeout` seconds after init().

        False when time ran out or, after init(), when spans were given up since
        the last flush. On a provider of the application, asks it to flush.
        """
        if self._pipeline:
            return self._pipeline.flush(timeout)
        force_flush = getattr(self._provider, "force_flush", None)
        return bool(force_flush(int(timeout * 1000))) if force_flush else True

    def shutdown(self, timeout: float = 10.0) -> None:
        """Flush, then stop. After init(): also removes its instrumentation, and
        init() may be called again. Does nothing on a provider of the application.
        """
        if self._pipeline:
            self._pipeline.shutdown(timeout)
        elif self._owns_provider:
            self._provider.shutdown()

    @contextmanager
    def run(self, name: str) -> Iterator[SpanHandle]:
        with self._operation(name, "run") as span:
            yield span

    @contextmanager
    def agent(self, name: str) -> Iterator[SpanHandle]:
        with self._operation(name, "agent") as span:
            yield span

    @contextmanager
    def model(self, name: str) -> Iterator[SpanHandle]:
        with self._operation(name, "model") as span:
            yield span

    @contextmanager
    def tool(self, name: str) -> Iterator[SpanHandle]:
        with self._operation(name, "tool") as span:
            yield span

    @contextmanager
    def retrieval(self, name: str) -> Iterator[SpanHandle]:
        with self._operation(name, "retrieval") as span:
            yield span
