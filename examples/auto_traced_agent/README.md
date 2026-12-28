# auto_traced_agent

A LangGraph refund agent (a LangChain chat model and a `ToolNode`), traced with two SDK calls: `init()` and `run()`. They are in [`__main__.py`](src/auto_traced_agent/__main__.py); `agent.py` knows nothing about tracing.

Copy `.env.example` to `.env` and set the endpoint and API key. From the repository root:

```powershell
uv run --directory examples/auto_traced_agent --locked python -m auto_traced_agent run success
uv run --directory examples/auto_traced_agent --locked python -m auto_traced_agent run failure
uv run --directory examples/auto_traced_agent --locked python -m auto_traced_agent run recovered
uv run --directory examples/auto_traced_agent --locked python -m auto_traced_agent run swallowed
```

| Run | What happens |
|---|---|
| `success` | Order lookup, refund, answer. |
| `failure` | The refund is rejected. The error ends the run (exit code 1). |
| `recovered` | The refund times out, the model is told and calls the tool again, which works. |
| `swallowed` | The refund tool catches the timeout and returns `{"error": ...}`. The model still says the refund is approved. Every step is `OK`. |

These use a scripted model: no network besides the trace export, and no model key. `ask '<question>'` calls the real model instead and needs `ANTHROPIC_API_KEY`.

Automatic spans do not say that one tool call repeats another, so the second call of `recovered` is not linked to the first. The backend infers the retry from their identical input.

Tests: `uv run --directory examples/auto_traced_agent --locked --extra test python -m pytest -q`.
