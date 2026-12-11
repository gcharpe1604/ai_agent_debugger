# Acme Store refund bot

A small customer-support chat with a live model that issues refunds. Every message you send becomes one trace in Agent Debugger, and one of the two demo orders has a planted bug to find there.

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

1. **I'd like a refund for order #1042.** The refund goes through: ₹1,299, approved.
2. **I'd like a refund for order #1077.** The bot says the ₹2,499 refund is approved. It isn't: the refund service timed out, and `issue_refund` answered "approved" anyway ([`refunds.py`](src/support_chat/refunds.py)).

Nothing in the chat shows that anything failed. Click **View trace** under the second answer: the run completed, but its `issue_refund` span is marked as an error, with the timeout as its error payload and "approved" as its output. Click **Investigate** to have the debugger find it.

## Tests

No network and no model calls:

```powershell
uv run --directory examples/support_chat pytest -q
```
