# AI Agent Debugger

A developer-focused platform for debugging AI agent executions through structured execution traces.

The goal is to help developers understand how an AI agent reached a particular result by capturing and visualizing model calls, tool calls, retrieved context and other execution steps, and by pointing at the steps most worth investigating, with evidence.

## Project status

**Working end to end and deployed.** An agent instrumented with the SDK sends traces over HTTPS with an API key; they go through Kafka into ClickHouse and are read back in the web UI. Production runs on one Vultr VM: https://ai-agent-debugger.duckdns.org.

Install the SDK from PyPI: `pip install ai-agent-debugger-sdk` (contributors: see [`sdk/python/DEVELOPMENT.md`](./sdk/python/DEVELOPMENT.md)).

| Area | Status |
|---|---|
| Python SDK on OpenTelemetry | Implemented. Batched export of ended spans to `POST /api/v1/traces` with a bearer API key; input, output and error payloads are size-limited, and secret-named fields are redacted |
| Ingest API → Kafka → trace writer → ClickHouse | Implemented. The API answers 202 only after Kafka acknowledges every span; the trace writer inserts batches into ClickHouse and commits offsets after the insert; invalid messages go to a dead-letter topic |
| Read API | Implemented. Run list, run tree rebuilt from parent IDs (missing parents, multiple roots, cycles and conflicting versions are flagged), span detail with payloads |
| AI investigator | Implemented and in production. A model reads one run through bounded, read-only tools; code then checks every cited span and quote against what the model read and drops claims that fail. Findings are suspicions with evidence, not proven root causes. One investigation at a time, with daily caps |
| Accounts | Implemented. PostgreSQL `users` table (Alembic) with argon2id password hashes and SHA-256 API key hashes; signed-cookie sessions for the UI; one project per user |
| React UI | Implemented. Landing page, sign-up and sign-in, Dashboard, Tracing list, trace view (tree, timeline, span inspector, Investigation panel), Settings with API key rotation |
| Docs site | Implemented. Astro Starlight, served at [`/docs/`](https://ai-agent-debugger.duckdns.org/docs/) |
| Deployment | Docker Compose (`compose.prod.yaml`) with Caddy for HTTPS on one Vultr VM. See [`docs/deployment.md`](./docs/deployment.md) |

Details and next steps: [`docs/handoff.md`](./docs/handoff.md).

## Run it locally

[`docs/local-development.md`](docs/local-development.md) has both local setups:

- **Durable stack:** `docker compose up -d` starts Kafka, ClickHouse and PostgreSQL (`compose.yaml`); then run the API, the trace writer and the frontend, register in the UI, and point an agent at `http://127.0.0.1:8008/api/v1/traces` with your API key.
- **Local profile:** an in-memory, loopback-only backend (`AGENT_DEBUGGER_LOCAL_MODE=1`, `?source=local` in the UI) for quick checks without Docker. Data is lost on restart.

The four agents in `examples/` (tool task, RAG, research planning, LangGraph workflow) run against either. `examples/auto_traced_agent`, traced by `init()` alone, needs the durable stack. `examples/refund-agent` is legacy and excluded.

## Architecture

SDK (OpenTelemetry) -> FastAPI -> Kafka -> trace writer -> ClickHouse for telemetry, PostgreSQL for accounts, API key hashes and investigation results, a React UI, and one controlled LLM investigator whose findings are checked against recorded trace evidence. Replay and counterfactual debugging are future scope. See [`docs/HLD.md`](./docs/HLD.md) and [`docs/ARCHITECTURE_UPDATE_NOTES.md`](./docs/ARCHITECTURE_UPDATE_NOTES.md).

* **Backend:** Python, FastAPI
* **Instrumentation:** OpenTelemetry Python SDK
* **Telemetry transport and storage:** Kafka, ClickHouse
* **Relational data:** PostgreSQL
* **Frontend:** React, JavaScript
* **Deployment:** Docker

## Documentation

Design documents are in [`docs/`](./docs/): [PRD](./docs/PRD.md), [HLD](./docs/HLD.md), [LLD](./docs/LLD.md), [trace protocol](./docs/trace-protocol.md), [database](./docs/database.md) and [analysis engine](./docs/analysis-engine.md). Current state and plan: [`docs/handoff.md`](./docs/handoff.md).

## License

Licensed under the [Apache License 2.0](./LICENSE).
