"""init(): one call that traces LangChain, LangGraph, OpenAI and Anthropic.

The spans come from the OpenInference instrumentation packages (extras of this
package, imported only when init() turns one on) and are read by semconv.py.
Everything runs on a provider of our own; the global one is never touched.
"""

import atexit
import logging
import os
import threading
import time
from importlib import import_module
from importlib.util import find_spec

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, SpanLimits, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ALWAYS_ON

from .capture import CaptureConfig
from .client import Debugger
from .durable import MAX_SPANS_PER_BODY, DurableSpanExporter

# name -> (the library, its instrumentation module, the instrumentor class)
LIBRARIES = {
    "langchain": ("langchain_core", "openinference.instrumentation.langchain", "LangChainInstrumentor"),
    "openai": ("openai", "openinference.instrumentation.openai", "OpenAIInstrumentor"),
    "anthropic": ("anthropic", "openinference.instrumentation.anthropic", "AnthropicInstrumentor"),
}
# Automatic payloads are whole conversations, larger than what callers record by hand.
DEFAULT_CAPTURE = CaptureConfig(max_payload_bytes=65_536, max_nodes=5_000, max_depth=16)
# Instrumentors write several attributes per message and OpenTelemetry drops the
# oldest above its default of 128: a long chat lost its output and token counts.
MAX_SPAN_ATTRIBUTES = 10_000
EXIT_TIMEOUT = 5.0  # seconds

_logger = logging.getLogger(__name__)
_lock = threading.RLock()
_active = None
_exit_registered = False


def init(service_name, *, endpoint=None, api_key=None, capture=None, instrument=None):
    """Trace the supported libraries of this process; returns a Debugger.

    `endpoint` and `api_key` default to AGENT_DEBUGGER_ENDPOINT and
    AGENT_DEBUGGER_API_KEY. Without an endpoint nothing is exported or patched.
    `instrument` limits the libraries to a tuple of names from LIBRARIES; None
    means every one that is installed. Prompts, answers and tool data are sent
    unless `capture` turns them off.

    One per process: a second call returns the first Debugger until its
    shutdown().
    """
    global _active, _exit_registered
    names = _names(instrument)
    with _lock:
        if _active is not None:
            _logger.warning("Agent Debugger: init() was already called; the first Debugger is returned unchanged.")
            return _active
        capture = capture if capture is not None else DEFAULT_CAPTURE
        endpoint = (endpoint if endpoint is not None else os.environ.get("AGENT_DEBUGGER_ENDPOINT", "")).strip()
        if not endpoint:
            debugger = Debugger(service_name, capture=capture, tracer_provider=trace.NoOpTracerProvider())
            debugger._pipeline = _Disabled(debugger)
            _logger.warning("Agent Debugger: AGENT_DEBUGGER_ENDPOINT is not set; nothing is traced.")
        else:
            exporter = DurableSpanExporter(endpoint, capture, api_key)
            turned_on = _available(names) if instrument is None else _required(names)
            debugger = _start(service_name, capture, exporter)
            debugger._pipeline.instrument(turned_on)
        _active = debugger
        if not _exit_registered:
            atexit.register(_flush_at_exit)
            _exit_registered = True
        return debugger


def _start(service_name, capture, exporter):
    provider = TracerProvider(
        resource=Resource.create({"service.name": service_name}),
        # The default sampler follows the parent, which may be an unsampled span of the application.
        sampler=ALWAYS_ON,
        span_limits=SpanLimits(
            max_span_attributes=MAX_SPAN_ATTRIBUTES,
            # Not from OTEL_*_VALUE_LENGTH_LIMIT: JSON cut there could not be redacted by field name.
            max_attribute_length=SpanLimits.UNSET,
            max_span_attribute_length=SpanLimits.UNSET,
        ),
        shutdown_on_exit=False,  # it has no time limit; see _flush_at_exit
    )
    processor = _Processor(provider.resource, exporter)
    provider.add_span_processor(processor)
    debugger = Debugger(service_name, capture=capture, tracer_provider=provider)
    debugger._pipeline = _Pipeline(debugger, provider, processor, exporter)
    return debugger


def _flush_at_exit():
    debugger = _active
    if debugger is not None and not debugger.flush(EXIT_TIMEOUT):
        _logger.warning("Agent Debugger: some spans were not delivered before the process ended.")


# --- libraries ------------------------------------------------------------


def _names(instrument):
    if instrument is None:
        return tuple(LIBRARIES)
    if type(instrument) not in (tuple, list):
        raise TypeError('instrument must be a tuple of names, for example ("openai",)')
    unknown = [name for name in instrument if name not in LIBRARIES]
    if unknown:
        raise ValueError(f"instrument: unknown {unknown}; supported: {', '.join(LIBRARIES)}")
    return tuple(dict.fromkeys(instrument))


def _installed(module):
    try:
        return find_spec(module) is not None
    except (ImportError, ValueError):  # a parent package is missing, or a stub without a spec
        return False


def _pip(*names):
    return f'pip install "ai-agent-debugger-sdk[{",".join(names)}]"'


def _available(names):
    libraries = [name for name in names if _installed(LIBRARIES[name][0])]
    ready = [name for name in libraries if _installed(LIBRARIES[name][1])]
    missing = [name for name in libraries if name not in ready]
    if missing:
        # openai is often there only because langchain needs it, so this matters when nothing is on.
        _logger.log(
            logging.INFO if ready else logging.WARNING,
            "Agent Debugger: %s installed but not traced; to trace: %s", ", ".join(missing), _pip(*missing),
        )
    return ready


def _required(names):
    for name in names:
        library, module, _ = LIBRARIES[name]
        if not _installed(module):
            raise ImportError(f"Tracing {name} needs its instrumentation package: {_pip(name)}")
        if not _installed(library):
            package = library.replace("_", "-")
            raise ImportError(f"Tracing {name} needs the {package} package: {_pip(name)} {package}")
    return names


# --- what a Debugger of init() runs on ------------------------------------


class _Processor(BatchSpanProcessor):
    """Batches spans, and cuts the link to a parent that another provider owns.

    We never receive that parent, so the span would look like part of an
    incomplete run. It is exported without a parent, as the root.
    """

    def __init__(self, resource, exporter):
        super().__init__(
            exporter, max_queue_size=2048, schedule_delay_millis=1000, max_export_batch_size=MAX_SPANS_PER_BODY
        )
        self._resource = resource
        self._open = {}  # (trace_id, span_id) of our open spans -> parent is foreign

    def owns(self, span):
        # The object, also when it has ended. By ID as well: a library without a
        # provider makes a non-recording span that carries the ID of ours.
        return getattr(span, "resource", None) is self._resource or _key(span.get_span_context()) in self._open

    def on_start(self, span, parent_context=None):
        foreign = span.parent is not None and not self.owns(trace.get_current_span(parent_context))
        self._open[_key(span.context)] = foreign
        super().on_start(span, parent_context)

    def on_end(self, span):
        if self._open.pop(_key(span.context), False):
            span = ReadableSpan(
                name=span.name, context=span.context, parent=None, resource=span.resource,
                attributes=span.attributes, events=span.events, links=span.links, kind=span.kind,
                status=span.status, start_time=span.start_time, end_time=span.end_time,
                instrumentation_scope=span.instrumentation_scope,
            )
        super().on_end(span)


def _key(context):
    return context.trace_id, context.span_id


class _Pipeline:
    """Lifecycle of the provider, exporter and instrumentation that init() made."""

    def __init__(self, debugger, provider, processor, exporter):
        self._debugger = debugger
        self._provider = provider
        self._processor = processor
        self._exporter = exporter
        self._instrumentors = []
        self._failures = 0  # of the exporter, as of the last flush
        self._stopped = False

    def instrument(self, names):
        for name in names:
            _, module, kind = LIBRARIES[name]
            try:
                instrumentor = getattr(import_module(module), kind)()
                if instrumentor.is_instrumented_by_opentelemetry:
                    # One instance per process: turning it off later would turn off the application's.
                    _logger.warning("Agent Debugger: %s is already instrumented by the application; left as it is.", name)
                    continue
                instrumentor.instrument(tracer_provider=self._provider)
                if instrumentor.is_instrumented_by_opentelemetry:
                    self._instrumentors.append((name, instrumentor))
                else:  # OpenTelemetry logged why, for example an unsupported version
                    _logger.warning("Agent Debugger: %s could not be instrumented and is not traced.", name)
            except Exception:
                _logger.warning("Agent Debugger: %s could not be instrumented and is not traced.", name, exc_info=True)

    def run_context(self):
        """Context to start a run in: a new trace, or the current one when it is ours."""
        return None if self._processor.owns(trace.get_current_span()) else Context()

    def flush(self, timeout):
        deadline = time.monotonic() + timeout

        def work():
            self._provider.force_flush(_millis(deadline))
            # The exporter may still be retrying a request on its own thread.
            return self._exporter.force_flush(_millis(deadline))

        # BatchSpanProcessor exports on the calling thread and ignores its timeout.
        done = _within(timeout, work)
        failures, self._failures = self._failures, self._exporter.failures
        return bool(done) and self._failures == failures

    def shutdown(self, timeout):
        global _active
        with _lock:
            if self._stopped:
                return
            self._stopped = True
            for name, instrumentor in self._instrumentors:
                try:
                    instrumentor.uninstrument()
                except Exception:
                    _logger.warning("Agent Debugger: could not remove the %s instrumentation.", name, exc_info=True)
            self._debugger._tracer = None
            if _active is self._debugger:
                _active = None
        self.flush(timeout)
        self._exporter.shutdown()  # first: what is left is dropped, not sent slowly
        _within(1.0, self._provider.shutdown)


class _Disabled:
    """The same for a Debugger without an endpoint."""

    def __init__(self, debugger):
        self._debugger = debugger
        debugger._tracer = None

    def flush(self, timeout):
        return True

    def shutdown(self, timeout):
        global _active
        with _lock:
            if _active is self._debugger:
                _active = None


def _millis(deadline):
    return max(0, int((deadline - time.monotonic()) * 1000))


def _within(timeout, work):
    """work()'s result, or None when it takes longer; it then goes on in the background."""
    result = []
    thread = threading.Thread(target=lambda: result.append(work()), name="AgentDebuggerFlush", daemon=True)
    try:
        thread.start()
    except RuntimeError:  # the interpreter no longer starts threads
        return work()
    thread.join(timeout)
    return result[0] if result else None
