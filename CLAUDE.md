# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

AI Agent Debugger: a platform for debugging AI agent executions through structured OpenTelemetry traces. It is a monorepo of independent packages, and each has its own `pyproject.toml`/`uv.lock` or `package.json`:

- `sdk/python` — `ai_agent_debugger_sdk`, a thin OTel-based capture SDK (`init`, `Debugger`, `TraceSession`, `HttpSpanExporter`).
- `backend` — `agent_debugger_api`, a FastAPI app (`agent_debugger_api.main:app`).
- `frontend` — a React 19 + Vite UI (JavaScript, no TypeScript).
- `docs-site` — the public docs, an Astro Starlight site served at `/docs/` (`base: '/docs'`, output `dist/docs/`). Its theme imports `frontend/src/styles/tokens.css` and `chrome.css` (the wordmark, theme pill and header shared with the landing page and the auth pages; the column footer is the docs site's own), and it reads the app's theme key `agent-debugger.frontend.v1.theme`. Built into the web image by `frontend/Dockerfile` and served by Caddy before the SPA fallback. Production is a Vultr VM (https://ai-agent-debugger.duckdns.org) using that Caddy route. The Vite dev server (5175) does not serve `/docs/`: run `docs-site` on 4321 or preview a combined build. UI text uses Inter only; JetBrains Mono is for code, identifiers and the wordmark (user decision 2026-11-29: no mono uppercase labels). Exception, the landing page only: monospace section labels are allowed there (user decision 2026-12-17).
- `examples/{tool_task_agent,rag_agent,research_planning_agent,langgraph_workflow_agent}` — four standalone agent workloads. Each depends on the SDK as an editable path dependency (`[tool.uv.sources]`), and so does `examples/auto_traced_agent`, a small LangGraph agent traced by `init()` alone (`run success|failure|recovered|swallowed`, `ask`). `examples/refund-agent` is legacy and **excluded** from the integration.

The development shell is Windows PowerShell. The docs use `npm.cmd` and `.\.venv\Scripts\python.exe`.

## Commands

Run the local integration from the repo root (full details in `docs/local-development.md`):

```powershell
# Backend (port 8008). Local capture only works with this env var set.
$env:AGENT_DEBUGGER_LOCAL_MODE = '1'
uv run --project backend --locked uvicorn agent_debugger_api.main:app --host 127.0.0.1 --port 8008 --workers 1 --no-proxy-headers

# Frontend (port 5175, strictPort; proxies /api -> 127.0.0.1:8008)
cd frontend; npm.cmd run dev

# Docs site (port 4321, http://localhost:4321/docs/). The build fails on a broken internal link.
cd docs-site; npm.cmd run dev
cd docs-site; npm.cmd run build

# Run an agent. `ask` calls the live model; `run <SCENARIO>` is deterministic and makes no provider call.
uv run --directory examples/rag_agent --locked python -m rag_agent ask '<question>'
uv run --directory examples/rag_agent --locked python -m rag_agent run RAG-01
```

If port 8008 or 5175 is already in use, reuse the running process; do not start a second copy. Backend readiness: `GET http://127.0.0.1:8008/api/v1/local/status`. `--directory` is intentional, because it selects the agent's own `.env` and config. Set `AGENT_DEBUGGER_ENDPOINT=''` to disable export.

Tests and lint:

```powershell
# Frontend (Vitest + jsdom + Testing Library; setup in src/test/setup.js)
cd frontend; npm.cmd test; npm.cmd run lint; npm.cmd run build
npx vitest run src/features/trace/treeModel.test.js        # single file
npx vitest run -t "name of test"                            # single test

# SDK (from sdk/python)
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider

# SDK contract tests with the real libraries (own extra; no network)
uv run --python 3.12 --project sdk/python --locked --extra contract python -B -m pytest -q -p no:cacheprovider sdk/python/tests_contract

# Each example agent (from examples/<agent>; install with pip install -e '.[test]')
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pytest tests/test_retrieval.py::test_name -q
.\.venv\Scripts\python.exe -m ruff check src tests
.\.venv\Scripts\python.exe -m ruff format --check src tests

# Cross-package telemetry regressions (unittest; puts backend/src and sdk/python/src on sys.path)
python -m unittest tests/integration/test_telemetry.py
```

If pytest can't use its default temp dir on Windows, add `--basetemp=.venv/test-temp`. `.github/workflows/ci.yml` runs on every pull request and on pushes to `main`: SDK tests (Python 3.10 and 3.12), backend + SDK integration and the backend unit tests against real PostgreSQL, ClickHouse and Kafka services, frontend lint/test/build, the docs-site build, and a build of both Docker images. `main` has no branch protection, so a red run does not block a merge.

## Architecture

**Data flow, durable path (implemented, in production):** agent → `TraceSession(...)` with an endpoint ending in `/api/v1/traces` → `DurableSpanExporter` POSTs protocol `"1"` batches with a bearer API key → `POST /api/v1/traces` → Kafka `agentdbg.traces.v1` (202 only after every span is acknowledged) → `trace_writer` consumer → ClickHouse `telemetry.telemetry_spans` → `GET /api/v1/projects/default/runs…` (session cookie; tree rebuilt from parent IDs) → frontend `data/durableRepository.js` → UI. PostgreSQL holds accounts, API key hashes and investigation attempts. An investigation (`POST …/runs/{trace_id}/investigations`) reads the same trace.

Key files along this path: SDK `durable.py`/`session.py`; backend `api/routes/{traces,durable_runs,investigations,auth}.py`, `ingest/`, `trace_writer/`, `traces/{reconstruction,read_store,read_views}.py`, `contracts/`, `investigator/`, `auth/`; frontend `src/data/{durableRepository,durableInvestigations}.js`.

**Data flow, local profile (in memory, `?source=local`):** agent CLI → `TraceSession.local(...)` (SDK, private OTel provider + BatchSpanProcessor) → `HttpSpanExporter` POSTs `local-1` JSON batches of *ended* spans → `POST /api/v1/local/traces` → `LocalMemoryRepository` (in-process memory) → `GET /api/v1/local/runs[/{trace_id}[/spans/{span_id}]]` → frontend `data/apiRepository.js` → UI.

On both paths the UI reads on **Refresh**; there is no streaming.

Key files along the local path: SDK `transport.py`/`session.py`; backend `api/routes/{ingestion,runs}.py` and `traces/{schemas,repository,service}.py`; frontend `src/data/apiRepository.js`; each agent's `cli.py`.

**The local profile is deliberately bounded and gated.** If you change it, preserve these invariants:
- Ingestion returns 503 unless `AGENT_DEBUGGER_LOCAL_MODE=1`. It never silently falls back to unauthenticated production ingestion.
- It accepts loopback clients and Host only, Origin only from the local frontend ports (5175/4173), and requires the header `x-agent-debugger-local: 1`.
- Storage is limited to 100 traces, 200 spans/trace, 4,000 spans total, 16 MiB and a 4h TTL. It is cleared on restart, and identical redelivery is idempotent.
- The export is metadata-only. No prompts, model outputs, credentials, headers or stack traces are exported.
- Receipts must not claim Kafka/durable acceptance.

**Architecture (implemented):** FastAPI → Kafka → Trace Writer → ClickHouse for telemetry. PostgreSQL holds only control-plane and analysis data; the knowledge base (pgvector) in the design docs is deferred and has no code. A single controlled LLM "investigator" with deterministic grounding (`investigator/`) replaces the older rule engine. See `docs/ARCHITECTURE_UPDATE_NOTES.md` (it supersedes parts of `HLD.md`/`LLD.md`), `docs/trace-protocol.md` (the SDK↔backend contract: one Run = one OTel trace, `trace_id` is the Run ID, arrival order is not execution order, partial traces are preserved) and `docs/analysis-engine.md`.

Leftovers from the older design are empty (0-byte) files: backend `analysis/` (rule engine) and `api/routes/analysis.py`, which is **not registered** in `api/router.py`; frontend `src/api/{analysis,http,runs}.js`; SDK `context.py`, `errors.py`, `models.py` and `trace.py`.

`db/` (SQLAlchemy/asyncpg; `config.py` reads `DATABASE_URL` from the root `.env`) and `alembic.ini`/`migrations/` are in use: users and investigation tables, revisions `0001`–`0003`. The API container runs `alembic upgrade head` on start; locally run it yourself. PostgreSQL is reached through `compose.yaml` on host port 5433.

**SDK semantics worth knowing** (`sdk/python/DEVELOPMENT.md` has the full spec; `README.md` is the PyPI page):
- `Debugger` never replaces a global/host OTel provider. It reuses one if present, otherwise it creates a private console-exporting provider.
- `run()` follows normal OTel parentage, so a nested run is a child span, not a new trace. Exception: on a debugger of `init()`, a run below a span of another provider starts a new trace.
- Capture accepts only exact built-in JSON-like types. It does not call `str()`/`repr()` on application objects (one exception: on the durable path `TraceSession` records `str(error)` of an escaping exception, unless `capture_errors=False`), redacts secret field names recursively, and is bounded by bytes, depth and node count.
- Instrumentation is fail-open: capture errors are swallowed, and user exceptions propagate unchanged.
- `init()` (`auto.py`) is the only global patching: it turns on the OpenInference instrumentors of LangChain, OpenAI and Anthropic (optional extras) on a private provider, and `Debugger.shutdown()` removes them. `TraceSession` wraps explicitly named methods on caller-owned instances. The core package keeps two dependencies and must import without any extra.

**Example agents:** each has a controlled (deterministic) mode and a live mode (one OpenAI-compatible HTTP endpoint, configured by the agent's ignored `.env`). Controlled runs mark the root span `debugger.execution.mode=controlled`, and their planner functions are recorded as custom operations, not model calls. `data/scenarios/*` are runtime inputs. `ground_truth/*` are evaluation-only expected outcomes, validated by `tests/ground_truth_schema.py` and never read at runtime or packaged.

**Frontend:** `src/main.jsx` wires `createApiAdapters()` into `App`. `App`'s defaults are "disconnected" adapters, and tests inject fixture repositories (`src/test/fixtureRepository.js`, `src/data/*Fixtures.js`). Routing is hash-based (`app/routes.jsx`). The durable source is the default: an empty hash opens the public landing page `#/` (`src/features/public`, a lazy chunk), which neither waits for nor needs a session. Docs links go to the docs site at `/docs/` (same origin), not to an app route. The landing page embeds the real `RunWorkbench` over a recorded run (`recorded/refund-run.json`, never edited by hand) in a lazy chunk and makes no request of its own besides the session check; it is always dark without writing the saved theme, and its in-page links never change the hash. Rules: `docs/frontend/landing-spec.md`. `frontend/public/landing/` holds only the auth page's screenshots (`docs/frontend/screenshots.md`). The workspace (`#/projects/default`) needs a session. `?source=local` selects the local profile, which opens `#/projects/local`. Features live in `src/features/{runs,trace,evidence,access,public}`, with pure model logic (`treeModel.js`, `timelineModel.js`, `*State.js`) kept separate from components and unit-tested. The API adapter must surface read failures and never substitute sample data. UI design references are in `docs/frontend/design-spec.md`.

## Project handoff and working rules (OJT)

@docs/handoff.md

`docs/handoff.md` is the current-state doc and the single shared plan. Read it at session start, then run `git status` and check recent commits before trusting its status matrix. Evidence for the matrix is in `docs/claude/audit-2026-11-07.md`; the OJT rubric is in `docs/claude/ojt-evaluation-rubric.md`.

**Role.** Act as a senior engineering mentor, backend architect and reviewer. The user is learning, so explain unfamiliar concepts simply first, then internals, then how they map to this project. The user writes the core pieces (ClickHouse writer, Kafka consumer, investigator grounding validation). You explain, review and draft routine parts. Challenge weak designs; do not agree by default.

**Sources of truth, in order:** (1) repo code and tests actually run, (2) the design docs in `docs/`, (3) confirmed user decisions, (4) `docs/handoff.md`. Earlier assistant replies are not sources of truth. When sources conflict, report the conflict with dates; do not silently reconcile.

**Rules**
- Never report tests as passing unless you ran them. Label status with the handoff vocabulary (IMPLEMENTED + TESTED, LOCAL-DEMO-ONLY, SCAFFOLD, PLANNED, DEPLOYED, UNKNOWN).
- A separate AI-generated reference implementation exists (location unknown). Its results are not progress in this repo. Study it; do not paste it.
- Architecture is fixed: SDK/OTel -> FastAPI -> Kafka -> trace-writer -> ClickHouse, with PostgreSQL for control-plane and analysis data. Kafka and ClickHouse are required. Replay and counterfactual debugging are out of scope. Do not revert to Postgres-only or rule-engine designs.
- The local profile (`/api/v1/local/*`, protocol `local-1`) and the durable contract (`/api/v1/traces`, protocol `"1"`) are different. Do not reuse local loopback gating or payload rejection in the durable path.
- Investigator: findings must cite real span/event IDs validated server-side; abstain when evidence is insufficient; suspicion is not a proven root cause; a recovered retry is not a failure; provider errors never become findings; inputs bounded, outputs structured.
- Small, testable increments on feature branches. No unrelated refactors. Do not edit the design docs without an explicit decision. No secrets in code, docs or logs.
- After a change is verified, update the status matrix and next-actions table in `docs/handoff.md` with the date and evidence, and add a changelog line.
- Prompts for other coding agents: exact scope and files, acceptance criteria, verification steps.

**Style.** Direct and terse. Lead with the answer. No praise or recap. Prefer code over documentation.
