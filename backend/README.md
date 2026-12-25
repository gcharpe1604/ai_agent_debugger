# Backend

Use the normal `agent_debugger_api.main:app` entry point. [Startup, both capture paths and integration boundaries](../docs/local-development.md).

- **Durable path** (`POST /api/v1/traces`, API key): spans go to Kafka, and the trace writer (`python -m agent_debugger_api.trace_writer`, a separate process) stores them in ClickHouse. A 202 means Kafka acknowledged every span, not that they are already stored in ClickHouse.
- **Local profile** (`/api/v1/local/*`, loopback only, needs `AGENT_DEBUGGER_LOCAL_MODE=1`): receipts acknowledge bounded process memory only, which is cleared on restart.
