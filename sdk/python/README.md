# ai-agent-debugger-sdk

Capture AI agent runs as OpenTelemetry traces and send them to [Agent Debugger](https://ai-agent-debugger.duckdns.org), where you can inspect each step, its inputs and outputs, and where a run failed.

`init()` traces LangChain, LangGraph, OpenAI and Anthropic with one call. `TraceSession` records the code those libraries cannot see.

Requires Python 3.10 or newer.

> **Traces hold content.** `init()` sends prompts, model answers, tool arguments and tool results to the server you configure, by default. To turn that off, pass `capture=CaptureConfig(capture_inputs=False, capture_outputs=False)`; see "Content and sensitive data" below.

## Install

Name the library your agent uses:

| Your agent uses | Install |
|---|---|
| LangChain or LangGraph | `pip install "ai-agent-debugger-sdk[langchain]"` |
| OpenAI | `pip install "ai-agent-debugger-sdk[openai]"` |
| Anthropic | `pip install "ai-agent-debugger-sdk[anthropic]"` |
| All of them | `pip install "ai-agent-debugger-sdk[all]"` |

An extra adds what `init()` needs to trace that library, not the library itself. `TraceSession` needs no extra: `pip install ai-agent-debugger-sdk`.

The first example below needs the `openai` package, and `python-dotenv` to read a `.env` file:

```sh
pip install "ai-agent-debugger-sdk[openai]" openai python-dotenv
```

## Configure

Sign up at [ai-agent-debugger.duckdns.org](https://ai-agent-debugger.duckdns.org/) to get an API key (`adbg_sk_…`; it is shown once). Then set two environment variables, here in a `.env` file:

```ini
AGENT_DEBUGGER_ENDPOINT=https://ai-agent-debugger.duckdns.org/api/v1/traces
AGENT_DEBUGGER_API_KEY=adbg_sk_...
```

That endpoint is the hosted instance. On your own server, use `https://<your-host>/api/v1/traces`. The endpoint must end in `/api/v1/traces` and use `https` (plain `http` is allowed only for `localhost`/`127.0.0.1`). If `AGENT_DEBUGGER_ENDPOINT` is unset or empty, nothing is exported.

## Trace your libraries: `init()`

This example also needs your `OPENAI_API_KEY`.

```python
from dotenv import load_dotenv
from openai import OpenAI
from ai_agent_debugger_sdk import init

load_dotenv()  # AGENT_DEBUGGER_ENDPOINT, AGENT_DEBUGGER_API_KEY, OPENAI_API_KEY
debugger = init("my-agent")

client = OpenAI()
with debugger.run("support-question"):
    answer = client.chat.completions.create(
        model="gpt-4.1-mini",
        messages=[{"role": "user", "content": "How long do refunds take?"}],
    )
    print(answer.choices[0].message.content)
```

Call `init()` once, when your program starts. From then on every call through a supported library is recorded: model, tokens, input and output. `run()` groups the calls of one task into one run.

Open **Tracing** in the app and select the run. [Automatic tracing](https://ai-agent-debugger.duckdns.org/docs/sdk/automatic-tracing/) has the details, including what is not seen automatically.

## Trace your own code: `TraceSession`

`TraceSession` records the steps you name: your own functions, your own HTTP calls to a model, clients of other providers.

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

`TraceSession` opens one run. `instrument` wraps the methods you name on that one object, and `payloads` says what to record of their inputs and outputs; without it none is recorded. `operation` marks a block of your own code. When the session ends, the SDK flushes and prints one line to stderr:

```text
Trace 4f2a9c1e...: exported (3 acknowledged spans)
```

To add a step of your own to a run of `init()`, use `debugger.tool(...)`, `debugger.model(...)` or `debugger.retrieval(...)` instead.

## Content and sensitive data

To keep prompts, answers and tool data out of the traces of `init()`:

```python
from ai_agent_debugger_sdk import CaptureConfig, init

debugger = init("my-agent", capture=CaptureConfig(capture_inputs=False, capture_outputs=False))
```

The run keeps its steps, models, token counts, timing and errors.

Fields with secret names (passwords, API keys, tokens) are redacted. That goes by field name and does not search inside text, so a secret in a prompt, an answer or an error message is not found.

When a traced call raises, the span records the exception's type and its message, and the exception reaches your code unchanged. Stack traces are never sent. The message can contain sensitive data, for example a rejected value or a URL with a token. `CaptureConfig(capture_errors=False)` leaves messages out, for `init()` and `TraceSession` alike; the exception's type is still recorded.

## Delivery

Spans are sent in batches from a background thread. HTTP 429, 502, 503 and 504 are retried up to 3 times (after 1, 2 and 4 s), then the batch is dropped. Any other error status and a failed connection drop the batch at once. A delivery problem never raises into your code.

- **`init()`** sends about once a second, and what is left when the process ends (for at most 5 s). It prints nothing on success; if spans could not be delivered by then, it logs a warning. A process that is stopped from outside, such as a serverless function, does not get that far: call `debugger.flush(timeout=5)` at the end of the work. It returns `False` if something was not delivered.
- **`TraceSession`** sends the rest when the session ends, and waits up to 10 s for a pending retry. If something was not delivered, the line on stderr says `delivery failed`.

## Documentation

- [Quickstart](https://ai-agent-debugger.duckdns.org/docs/get-started/quickstart/)
- [Automatic tracing](https://ai-agent-debugger.duckdns.org/docs/sdk/automatic-tracing/)
- [TraceSession](https://ai-agent-debugger.duckdns.org/docs/sdk/trace-session/)
- [Instrument an LLM agent](https://ai-agent-debugger.duckdns.org/docs/get-started/instrument-an-agent/)
- [Capture and redaction](https://ai-agent-debugger.duckdns.org/docs/sdk/capture-and-redaction/)
- [Using your own OpenTelemetry provider](https://ai-agent-debugger.duckdns.org/docs/sdk/opentelemetry/)
- [Limits and roadmap](https://ai-agent-debugger.duckdns.org/docs/limits/)

Source and issues: [github.com/gcharpe1604/ai_agent_debugger](https://github.com/gcharpe1604/ai_agent_debugger). Licensed under Apache-2.0.
