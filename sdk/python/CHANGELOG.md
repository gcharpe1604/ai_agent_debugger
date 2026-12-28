# Changelog

Versions of [`ai-agent-debugger-sdk`](https://pypi.org/project/ai-agent-debugger-sdk/).

## 0.2.0

**Know this before you use `init()`: it sends prompts, model answers, tool arguments and tool results by default.** Redaction goes by field name and does not search inside text. To send the steps, models, token counts, timing and errors without that content:

```python
from ai_agent_debugger_sdk import CaptureConfig, init

debugger = init("my-agent", capture=CaptureConfig(capture_inputs=False, capture_outputs=False))
```

Error messages are text too; add `capture_errors=False` to leave them out. `TraceSession` still records only the inputs and outputs you name.

### Added

- `init()`: traces LangChain, LangGraph, OpenAI and Anthropic with one call. Install the matching extra: `langchain`, `openai`, `anthropic` or `all`. An extra does not install the library itself.
- `Debugger.flush(timeout)` and `Debugger.shutdown()`. Neither stops a provider that belongs to your application.
- `DurableSpanExporter` reads OpenInference and OpenTelemetry `gen_ai.*` spans: step type, model, provider, tokens, input and output.

### Changed

- **Raw attributes of OpenInference and `gen_ai.*` spans are now filtered.** 0.1.1 sent all of them. Now only identifiers, names and counts on a fixed list are sent, and content goes into the input and output payloads, under `CaptureConfig`. This affects you if you already sent such spans through `DurableSpanExporter`. Other spans are unchanged.

## 0.1.1

**Check before you upgrade: exception text is now sent by default.** When a traced call or block raises, `TraceSession` sends the exception's own message, which can contain sensitive data (a rejected value, a URL with a token). Redaction goes by field name and does not search inside that text. To turn it off:

```python
from ai_agent_debugger_sdk import CaptureConfig, TraceSession

with TraceSession("my-agent", capture=CaptureConfig(capture_errors=False)) as tracing:
    ...
```

The exception's type is still sent.

### Changed

- With an endpoint ending in `/api/v1/traces`, the recorded message is `str(error)`, cut to 4,096 characters. 0.1.0 sent `<Type> during <span name>`; that text is still used when `str(error)` fails or is blank. With `capture_errors=False` no message is sent at all, only the exception's type. A message that was cut is marked `truncated`. The loopback-only local route never receives the message. Stack traces are still never sent, and the exception still reaches your code unchanged.
- HTTP 429, 502 and 504 are retried like 503: up to 3 times, after 1, 2 and 4 s. Before, those batches were dropped at once. A failed connection is still dropped at once.

## 0.1.0

Released 2026-12-07. First release on PyPI.

- `TraceSession`: one run per session, with `instrument`, `wrap_callable` and `operation` for sync and async code.
- `DurableSpanExporter`: sends spans to `/api/v1/traces` with an API key; retries HTTP 503.
- `CaptureConfig`: size limits, redaction by field name, and switches for inputs, outputs and errors.
- `Debugger`: capture on an OpenTelemetry provider you already have.
