# Local development: actual agent traces

The four existing agents use their real live-model clients and export ended OpenTelemetry spans through the SDK, normal FastAPI modules and React API adapter. There is no trace generator, replayed feed or controlled-scenario fallback in this path. `refund-agent` is excluded.

## Start

Use the original repository root in each terminal. If port 8008 or 5175 is already running, reuse that process; do not start a second copy. Check backend readiness at `http://127.0.0.1:8008/api/v1/local/status`.

Backend:

```powershell
$env:AGENT_DEBUGGER_LOCAL_MODE = '1'
uv run --project backend --locked uvicorn agent_debugger_api.main:app --host 127.0.0.1 --port 8008 --workers 1 --no-proxy-headers
```

Frontend:

```powershell
cd frontend
npm.cmd run dev
```

Open [Runs](http://127.0.0.1:5175/?source=local#/projects/local/runs). `?source=local` selects this profile; without it the UI uses the durable source below and asks you to sign in. The frontend uses the normal `/api` proxy and backend adapter.

## Execute an agent

From the repository root, in a third terminal:

```powershell
uv run --directory examples/tool_task_agent --locked python -m tool_task_agent ask 'Please fulfill order ORD-100.'

uv run --directory examples/rag_agent --locked python -m rag_agent ask 'How long are deleted files kept in the trash before permanent deletion?'

uv run --directory examples/research_planning_agent --locked python -m research_planning_agent ask 'Recommend the cheapest eligible field station between Ridge and Vale for 40 people, requiring 10 kW, a daily budget of 1000 credits, open access and an approved permit as of 2026-06-01.'

uv run --directory examples/langgraph_workflow_agent --locked python -m langgraph_workflow_agent ask 'The Beacon service has a stalled worker. Please remediate the incident with ready telemetry.'
```

Run any one command, then **Refresh** Runs. Each execution creates new SDK trace/span IDs. The CLI prints the trace ID and acknowledged span count to stderr; the normal result remains on stdout. Export failures are reported and never silently replaced with fixtures. The SDK is a local editable dependency declared in each agent's uv configuration. `uv run` prepares required dependencies; no separate instrumentation launcher is needed.

Each agent's CLI loads the nearest `.env` (searched from the current directory upwards) as the first thing it does, before any trace session starts, for both `run` and `ask`. With `--directory examples/<agent>` that is the agent's own ignored `.env`. It can hold the provider settings and `AGENT_DEBUGGER_ENDPOINT` / `AGENT_DEBUGGER_API_KEY`. Keep credentials there; do not paste them into commands, telemetry or browser storage. `--directory` is intentional: it selects the correct agent directory and configuration. A variable already set in the shell wins over the `.env` value, including an empty one (`AGENT_DEBUGGER_ENDPOINT=''` turns export off). Live runs incur the configured provider's normal usage.

No telemetry environment variable is required for these four CLIs. Both `ask` and `run SCENARIO` export actual executed operations to the loopback backend by default. `ask` uses the configured live model. The existing scenario commands below execute deterministic controlled agents without a provider call; their root explicitly records `debugger.execution.mode=controlled` and their deterministic planner functions are custom operations, never model/API calls. No spans are reconstructed from saved domain logs.

```powershell
uv run --directory examples/tool_task_agent --locked python -m tool_task_agent run TOOL-01
uv run --directory examples/rag_agent --locked python -m rag_agent run RAG-01
uv run --directory examples/research_planning_agent --locked python -m research_planning_agent run RP-01
uv run --directory examples/langgraph_workflow_agent --locked python -m langgraph_workflow_agent run LG-01
```

Use `ask` when demonstrating real model requests. The agents' original controlled scenario data and business logic are unchanged. `refund-agent` remains excluded. Direct Python calls outside these CLI entry points still require an explicit SDK session; there is no global monkey patch.

To use a different supported loopback port, set `AGENT_DEBUGGER_ENDPOINT` to its `/api/v1/local/traces` URL. To run without telemetry, explicitly set `$env:AGENT_DEBUGGER_ENDPOINT = ''`. A stopped backend reports delivery failure while preserving the workload result. React currently reads on **Refresh**, not a push/streaming connection.

## Captured operations and boundaries

- Tool task: live plan/response model stages, actual HTTP attempts, local tool invocations and explicit step/attempt retry references.
- RAG: live classify/query/assessment/answer stages, actual HTTP attempts and local lexical retrieval.
- Research planning: live semantic stages, actual HTTP attempts, evidence collection and support validation.
- LangGraph: live parsing/decisions/response, actual HTTP attempts, executed graph nodes and dependency calls. Parentage is captured through actual execution context, not reconstructed from saved result logs.

All four models call the configured provider. Their existing inventory/payment/shipping services, research evidence, knowledge documents and service-remediation actions are local domain implementations. They are not real commerce or infrastructure services. The integration records their actual execution; it does not change their business behavior or insert faults.

Input/output capture is disabled for this metadata-only profile. No prompts, model responses, credentials, headers or exception stacks are exported. Attributes include recorded operation type, model/provider identity, HTTP status, step/attempt and explicit retry IDs. Exception types are recorded with sanitized operation context. Global/host-owned OpenTelemetry providers are not replaced.

## Storage and production boundary

The normal backend contains an **explicit loopback-only local profile**, enabled by `AGENT_DEBUGGER_LOCAL_MODE=1`. It uses bounded process memory: 100 traces, 200 spans per trace, 4,000 spans total, 16 MiB serialized records and four-hour trace expiry. Restarting the backend clears it. Do not restart before inspecting a run you need; rerun the agent after restarting.

This profile is not durable persistence or a production deployment. The durable Kafka → ClickHouse path is a separate route, described under "Durable pipeline" below; it needs an API key to write and a login session to read. Its acceptance semantics are unchanged: these local receipts do not claim Kafka delivery. PostgreSQL-backed health remains separate and may be unavailable while local capture works. Production authentication, ownership, payload capture and investigation are not implemented by this change.

The server reports a local capture workspace; it is not a persisted authenticated project. Local access checks loopback peer/Host/Origin and requires the explicit exporter header. Disabling the local profile returns 503; it never silently enables unauthenticated production ingestion.

Local endpoints in the normal application:

- `GET /api/v1/local/status`: runtime profile and local workspace.
- `POST /api/v1/local/traces`: bounded `local-1` batches of ended spans; receipt states temporary memory storage.
- `GET /api/v1/local/runs`: received execution summaries.
- `GET /api/v1/local/runs/{trace_id}`: exact captured spans.
- `GET /api/v1/local/runs/{trace_id}/spans/{span_id}`: exact span and explicitly recorded retry references.

Full capture completeness is not inferred from root arrival. Raw `UNSET`/`OK`/`ERROR`, missing parents and unknown child totals remain distinct. Refresh reads a current bounded snapshot; there is no streaming or backend-wide search claim.

Implementation: SDK `transport.py` / `session.py`; backend `api/routes/{ingestion,runs}.py` and `traces/{schemas,repository,service}.py`; frontend `data/apiRepository.js`; the four agents' existing `cli.py` files. The separate demo app/exporter/launcher/adapter and demo evidence were removed.

Historical agent-integration verification artifacts were removed during repository cleanup.

## Durable pipeline (Kafka → ClickHouse)

The durable path is `POST /api/v1/traces` (protocol "1") → Kafka `agentdbg.traces.v1` → trace writer → ClickHouse `telemetry.telemetry_spans` → `GET /api/v1/projects/default/runs…` → UI (the default source). `scripts/demo_durable.ps1` runs steps 1-4 and posts a sample trace for you.

Accounts: each user has one project and one API key. Writes send `Authorization: Bearer <API key>`; the spans go into the key owner's project. Reads (`/api/v1/projects…`) need a login session (`POST /api/v1/auth/login`, cookie `adbg_session`) and only see the user's own project, called `default` in URLs. The first user ever created gets `DEFAULT_PROJECT_ID`, so traces written before accounts existed stay readable. Only hashes of passwords (argon2) and keys (SHA-256) are stored; a key is shown once, at creation and at `POST /api/v1/auth/key/rotate`.

Each PowerShell window keeps its own `$env:` variables, so set them in the window that needs them.

1. Infrastructure (from the repo root):

   ```powershell
   docker compose up -d --wait        # postgres, kafka, clickhouse healthy; kafka-init creates the topics
   ```

2. Database and a user, once. Add `SESSION_SECRET` (at least 32 characters) to the repo-root `.env` first (the backend does not start without it; see `.env.example`). Then create the `users` table and a user; `create_user.py` prints the API key once on stdout (it reads the password from `CREATE_USER_PASSWORD`, or prompts):

   ```powershell
   uv run --project backend --locked alembic -c backend/alembic.ini upgrade head
   uv run --project backend --locked python -B scripts/create_user.py --email you@example.com --name "Your Name"
   ```

   `POST /api/v1/auth/register` does the same over HTTP unless `ALLOW_SIGNUP=false`; `create_user.py` works either way.

3. Backend, window 1 (`AGENT_DEBUGGER_LOCAL_MODE` is only needed for the local profile above):

   ```powershell
   uv run --project backend --locked uvicorn agent_debugger_api.main:app --host 127.0.0.1 --port 8008 --workers 1 --no-proxy-headers
   ```

4. Trace writer, window 2. On start it creates `telemetry.telemetry_spans` if missing, then consumes the topic:

   ```powershell
   uv run --project backend --locked python -B -m agent_debugger_api.trace_writer
   ```

5. Agent, window 3. The endpoint path selects the durable exporter (input/output payloads are exported only on this path). The SDK sends `AGENT_DEBUGGER_API_KEY` as a bearer token; without a valid key every batch is answered 401, dropped (never retried) and the SDK logs one warning:

   ```powershell
   $env:AGENT_DEBUGGER_ENDPOINT = 'http://127.0.0.1:8008/api/v1/traces'
   $env:AGENT_DEBUGGER_API_KEY = '<key printed by create_user.py>'
   uv run --directory examples/rag_agent --locked python -m rag_agent run RAG-04
   ```

   Or put the same two lines (without `$env:` and quotes) in `examples/<agent>/.env` and leave them unset in the shell; a shell value still wins over the file.

6. UI, window 4: `cd frontend; npm.cmd run dev`, then open `http://127.0.0.1:5175/`. Without a session it shows Sign in; Register creates an account and shows its API key once, with the two `.env` lines for step 5. Settings shows the account and key prefix and rotates the key (the old key stops working at once). The top bar has Sign out. A 401 on any read goes to "Session expired" with a link back. `?source=local` switches to the local profile. Read failures show as errors; there is no fallback to sample or local data.

### Services

```powershell
docker compose ps                  # postgres, kafka, clickhouse: healthy
docker compose logs kafka-init     # lists agentdbg.traces.v1 and agentdbg.traces.v1.dlq
```

| Service | From the host (Windows) | From other containers |
|---|---|---|
| PostgreSQL 17 | `localhost:5433` | `postgres:5432` |
| Kafka 4.3.2 (single-node KRaft) | `localhost:9092` | `kafka:29092` |
| ClickHouse 26.8 | HTTP `localhost:8123`, native `localhost:9000` | `clickhouse:8123` |

- Topics are created only by `kafka-init` (auto-creation is off). It is idempotent and exits after listing topics.
- Dev-only credentials: see `compose.yaml` and `.env.example`. Do not reuse them outside this machine.
- Data persists in named volumes across `docker compose down` / `up`. `docker compose down -v` deletes it.
- Kafka here is one broker with replication factor 1: restarts keep acknowledged data, losing the volume does not.
- Running the demo script from a git worktree starts a second compose project; set `$env:COMPOSE_PROJECT_NAME = 'ai-agent-debugger'` first.

## Investigator provider (Amazon Bedrock)

The investigator defaults to `INVESTIGATOR_MODE=agent` with `INVESTIGATOR_PROVIDER=scripted`: the tool loop runs with a scripted reader that lists the ERROR spans, reads the first one and abstains. No model is called. Attempts, their steps and the evidence ledger are stored in PostgreSQL, so run the migrations first (`uv run --project backend --locked alembic -c backend/alembic.ini upgrade head`, as in the durable setup above). `POST .../investigations` answers 202 with an `attempt_id`; read the result from `GET /api/v1/investigations/{attempt_id}` and the step log from `.../steps`. A request is refused with 429 while another investigation runs, or once `INVESTIGATOR_DAILY_USER_LIMIT` (20) or `INVESTIGATOR_DAILY_GLOBAL_LIMIT` (200) attempts were started in the last 24 hours. An attempt runs inside the API process: when the API starts, attempts still queued or running are marked failed with code `interrupted` (they do not count against the limits), so run one API process per database (`--workers 1`).

### Tool loop on the Anthropic API (production provider)

The backend reads every investigator setting from the environment or the repo-root `.env`; the environment wins, and a change needs a restart. The smoke scripts read the environment only.

`INVESTIGATOR_PROVIDER=anthropic` runs the tool loop on the Anthropic Messages API (`investigator/anthropic_messages.py`). These are real, billed model calls. Settings: `ANTHROPIC_API_KEY`; `INVESTIGATOR_MODEL_ID`, default `claude-haiku-5-5`. Check the key first:

```powershell
$env:ANTHROPIC_API_KEY = '<key>'
```

```powershell
uv run --project backend --locked python scripts/investigator_smoke.py --provider anthropic --only bare --show-error
```

```powershell
uv run --project backend --locked python scripts/investigator_smoke.py --provider anthropic
```

Exit codes: 0 ok, 3 key rejected or missing, 4 permission denied, 5 model not found or request rejected, 6 rate limited, 7 timeout, overloaded or unavailable, 1 other. `--show-error` adds, for a failed bare call only, the error class, HTTP status and the provider's message. With `INVESTIGATOR_PROVIDER=anthropic` the API runs the same warm-up as for Bedrock (below).

### Tool loop on Bedrock (`INVESTIGATOR_MODE=agent`, the default)

`INVESTIGATOR_PROVIDER=bedrock` runs the tool loop on Bedrock Converse (`investigator/bedrock_converse.py`). These are real, billed model calls. Settings:

- `INVESTIGATOR_MODEL_ID`: default `us.anthropic.claude-haiku-5-5`, the US inference profile of Claude Haiku 5.5 ([AWS model card](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-haiku-5-5.html)). `aws bedrock list-inference-profiles --region <region>` lists what your account can call.
- `AWS_REGION`: default `us-east-1`.
- Credentials: `AWS_BEARER_TOKEN_BEDROCK` (a Bedrock API key; steps 2 and 4 below) or any credentials of the default AWS chain.

Check the account before starting the API. The first call compiles the strict tool schemas and can take about 90 s:

```powershell
$env:AWS_REGION = 'us-east-1'; $env:AWS_BEARER_TOKEN_BEDROCK = '<key>'
```

```powershell
uv run --project backend --locked python scripts/investigator_smoke.py
```

It makes one bare forced `submit_findings` call, then a warm-up and a full investigation of a stored TOOL-03 trace (no database), and prints stop reasons, counters, tokens and latency, never prompts or payloads. Exit codes: 0 ok, 3 credentials, 4 no access to the model (model access, the Anthropic use-case form, or the AWS Marketplace subscription), 5 model or region wrong, 6 throttled, 7 timeout or unavailable, 1 other. `--only bare` or `--only agent` runs one part.

With `INVESTIGATOR_PROVIDER=bedrock` the API warms the schemas up when it starts and every 12 hours (log line `investigator warm-up: ok=... latency_ms=... cold=...`); an investigation started meanwhile stays queued until the warm-up ends.

### One-call path on Bedrock (`INVESTIGATOR_MODE=single`)

The older path (attempts in memory) reads `BEDROCK_MODEL_ID` and needs `AWS_REGION`. To use it:

1. In the Bedrock console, pick a region where your model supports the Converse API and structured outputs (the model card lists both). That is `AWS_REGION`.
2. Open the model in the Bedrock model catalog and complete any access step it shows (Anthropic models ask for a one-time use-case form). Without it, calls fail with `AccessDeniedException` (smoke exit 4).
3. Copy the model ID, or the inference profile ID (`us.` / `eu.` prefix) if the model card says it is called through cross-region inference. That is `BEDROCK_MODEL_ID`.
4. Bedrock console → API keys → generate a short-term key (valid up to 12 h, only in the region where it was generated) or a long-term key (exploration only; it creates an IAM user). Copy it once; it cannot be shown again.
5. In one PowerShell window only, never in a committed file:

   ```powershell
   $env:INVESTIGATOR_MODE = 'single'; $env:INVESTIGATOR_PROVIDER = 'bedrock'; $env:AWS_REGION = '<region>'; $env:BEDROCK_MODEL_ID = '<model or profile id>'; $env:AWS_BEARER_TOKEN_BEDROCK = '<key>'
   ```

6. Check, then record the region and model ID (not the key) in `docs/handoff.md` §6:

   ```powershell
   uv run --project backend --locked python scripts/bedrock_smoke.py --dry-run
   uv run --project backend --locked python scripts/bedrock_smoke.py
   ```

   Exit codes: 0 ok, 2 env not set, 3 credentials, 4 no model access, 5 model/region wrong, 6 throttled, 7 timeout or unavailable. The script never prints the key or the provider's message.
