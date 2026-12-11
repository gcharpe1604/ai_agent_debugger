# Acme Store support chat

A small customer-support chat with a live model. Every message you send becomes one trace in Agent Debugger, and one of the two demo orders has a planted bug to find there.

## Set up

Needs [uv](https://docs.astral.sh/uv/). From the repo root:

```powershell
Copy-Item examples/support_chat/.env.example examples/support_chat/.env
```

Fill in `examples/support_chat/.env` (gitignored):

| Variable | What it is |
|---|---|
| `ANTHROPIC_API_KEY` | Key for the chat's model |
| `SUPPORT_MODEL` | Model ID; default `claude-haiku-5-5` |
| `AGENT_DEBUGGER_ENDPOINT` | Where traces go: `https://<host>/api/v1/traces`, or `http://127.0.0.1:8008/api/v1/traces` for a local stack. Empty turns tracing off |
| `AGENT_DEBUGGER_API_KEY` | Your Agent Debugger key (`adbg_sk_…`) |
| `DEBUGGER_UI_URL` | Where "View trace" opens; default `https://ai-agent-debugger.duckdns.org`. Use `http://localhost:5175` for a local stack |

Then start it and open http://127.0.0.1:8100:

```powershell
uv run --directory examples/support_chat python -m support_chat
```

## The demo

1. **Where is my order #1042?** The answer is right: shipped 9 Dec with BlueDart, arriving 13 Dec.
2. **Where is my order #1077?** The answer is wrong. It also says shipped, arriving 13 Dec, but order 1077 is still processing. The order service timed out, and `get_order` quietly returned another order's shipping details ([`orders.py`](src/support_chat/orders.py)).

Nothing in the chat shows that anything failed. Click **View trace** under the second answer: the run completed, but its `get_order` span is marked as an error, with the timeout as its error payload and the wrong details as its output. Click **Investigate** to have the debugger find it.

## Tests

No network and no model calls:

```powershell
uv run --directory examples/support_chat pytest -q
```
