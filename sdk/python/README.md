# ai-agent-debugger-sdk

Capture AI agent runs as OpenTelemetry traces and send them to [Agent Debugger](https://ai-agent-debugger.duckdns.org), where you can inspect each step, its inputs and outputs, and where a run failed.

Requires Python 3.10 or newer.

## Install

```sh
pip install ai-agent-debugger-sdk
```

## Configure

Sign up at [ai-agent-debugger.duckdns.org](https://ai-agent-debugger.duckdns.org/) to get an API key (`adbg_sk_…`; it is shown once). Then set two environment variables:

```ini
AGENT_DEBUGGER_ENDPOINT=https://ai-agent-debugger.duckdns.org/api/v1/traces
AGENT_DEBUGGER_API_KEY=adbg_sk_...
```

That endpoint is the hosted instance. On your own server, use `https://<your-host>/api/v1/traces`. The endpoint must end in `/api/v1/traces` and use `https` (plain `http` is allowed only for `localhost`/`127.0.0.1`). If `AGENT_DEBUGGER_ENDPOINT` is unset or empty, nothing is exported.

## Quickstart

The example reads the variables from a `.env` file with `python-dotenv` (`pip install python-dotenv`); plain environment variables work just as well.

```python
from dotenv import load_dotenv
from ai_agent_debugger_sdk import TraceSession

load_dotenv()  # AGENT_DEBUGGER_ENDPOINT and AGENT_DEBUGGER_API_KEY

class Tools:
    def search(self, query):
        return {"hits": 3}

with TraceSession("my-agent") as tracing:
    tools = tracing.instrument(
        Tools(),
        {"search": ("tool", "Tools.search")},
        payloads={"search": (lambda query: {"query": query}, lambda result: result)},
    )
    with tracing.operation("agent", "MyAgent.run"):
        tools.search("refund policy")
```

`TraceSession` opens one run. `instrument` wraps the methods you name on that one object; `operation` marks a block of your own code. When the session ends, the SDK flushes and prints one line to stderr:

```text
Trace 4f2a9c1e...: exported (3 acknowledged spans)
```

Open **Tracing** in the app and select the run.

## Errors and sensitive data

When a traced call or block raises, the span records the exception's type and its message (`str(error)`, cut to 4,096 characters), and the exception reaches your code unchanged. Stack traces are never sent.

Exception text can contain sensitive data, for example a rejected value or a URL with a token. Redaction goes by field name and does not search inside text. To keep messages out of your traces:

```python
from ai_agent_debugger_sdk import CaptureConfig, TraceSession

with TraceSession("my-agent", capture=CaptureConfig(capture_errors=False)) as tracing:
    ...
```

The exception's type is still recorded.

## Delivery

Spans are sent in batches from a background thread. HTTP 429, 502, 503 and 504 are retried up to 3 times (after 1, 2 and 4 s), then the batch is dropped. Any other error status and a failed connection drop the batch at once. When the session ends it waits up to 10 s for a pending retry. A delivery problem never raises into your code; the line on stderr then says `delivery failed`.

## Documentation

- [Quickstart](https://ai-agent-debugger.duckdns.org/docs/get-started/quickstart/)
- [Instrument an LLM agent](https://ai-agent-debugger.duckdns.org/docs/get-started/instrument-an-agent/)
- [TraceSession](https://ai-agent-debugger.duckdns.org/docs/sdk/trace-session/)
- [Capture and redaction](https://ai-agent-debugger.duckdns.org/docs/sdk/capture-and-redaction/)
- [Using your own OpenTelemetry provider](https://ai-agent-debugger.duckdns.org/docs/sdk/opentelemetry/)
- [Limits and roadmap](https://ai-agent-debugger.duckdns.org/docs/limits/)

Source and issues: [github.com/gcharpe1604/ai_agent_debugger](https://github.com/gcharpe1604/ai_agent_debugger). Licensed under Apache-2.0.
