"""Investigation API (`docs/proposals/investigator-agent.md` §12).

    POST /api/v1/projects/{project}/runs/{trace_id}/investigations         start one attempt: 202 {attempt_id}
    GET  /api/v1/projects/{project}/runs/{trace_id}/investigations/latest  the newest attempt of a trace
    GET  /api/v1/investigations/{attempt_id}                               one attempt (poll this)
    GET  /api/v1/investigations/{attempt_id}/steps                         what the loop did, step by step
    GET  /api/v1/projects/{project}/investigator                           the configured provider

POST reads the trace, stores a pending attempt and answers; the attempt then
runs in a worker thread (`AgentInvestigator.run`). A failed attempt is still a
stored attempt: read its `failure_code` from the GET.

POST is refused with 429 and `detail.reason`:
    busy                an investigation is already running in this process
                        (INVESTIGATOR_MAX_CONCURRENT, default 1)
    user_daily_limit    the user started INVESTIGATOR_DAILY_USER_LIMIT (default 20)
                        attempts in the last 24 hours
    global_daily_limit  INVESTIGATOR_DAILY_GLOBAL_LIMIT (default 200) attempts were
                        started by everyone in the last 24 hours
A refused request creates no attempt. Failed attempts count: they may have cost a model call.
The exception is an attempt that failed `interrupted` (a server restart stopped it; set at
API startup, see main.py): it does not count.

INVESTIGATOR_MODE=agent (default) runs the tool loop and keeps attempts in
PostgreSQL. `single` runs the one-call path (`engine.Investigator`) before it
answers and keeps attempts in memory, as before; it stays until the loop has
passed its evaluation. The provider comes from INVESTIGATOR_PROVIDER
(`investigator/factory.py`), created on first use.

Never returned: text a tool read from the trace beyond the quotes of a kept
finding (the ledger stays in the database), provider error text, model free
text, credentials. Step arguments are returned: they are what the model asked for.

Every route needs a session (auth/deps.py current_user): 401 without one. The
project routes are 404 for any project but `default`. Attempts are read under
the user's own user_id and project_id, so another user's trace or attempt is
404, the same answer as for one that does not exist.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.exc import SQLAlchemyError

from agent_debugger_api.api.routes.durable_runs import (
    PROJECT,
    _read,
    get_trace_store,
    project_id,
)
from agent_debugger_api.auth.deps import current_user
from agent_debugger_api.contracts import TraceRead, TraceStore
from agent_debugger_api.contracts.span_record import TraceId
from agent_debugger_api.db.models import User
from agent_debugger_api.investigator import grounding
from agent_debugger_api.investigator.attempt_store_pg import PostgresAttemptStore
from agent_debugger_api.investigator.attempts import (
    AnalysisAttempt,
    AttemptStore,
    InMemoryAttemptStore,
)
from agent_debugger_api.investigator.engine import Investigator
from agent_debugger_api.investigator.engine_agent import AgentInvestigator
from agent_debugger_api.investigator.factory import (
    ProviderNotConfigured,
    loop_provider_from_env,
    mode_from_env,
    provider_from_env,
)
from agent_debugger_api.investigator.loop import StepRecord
from agent_debugger_api.investigator.snapshot import Snapshot

router = APIRouter(tags=["investigations"])
logger = logging.getLogger(__name__)

PROVIDER_KINDS = {"stub-scripted": "scripted", "stub-scripted-loop": "scripted", "bedrock": "bedrock"}
STEP_KINDS = {"model": "model_turn", "tool": "tool_call", "submit": "tool_call"}  # the names of spec §11
DAY_NS = 24 * 60 * 60 * 1_000_000_000
REFUSALS = {
    "busy": "An investigation is already running; retry shortly.",
    "user_daily_limit": "This account has reached its daily number of investigations.",
    "global_daily_limit": "The service has reached its daily number of investigations.",
}

# Investigations running at once in this process (INVESTIGATOR_MAX_CONCURRENT, default 1).
RUNNING = threading.BoundedSemaphore(max(int(os.environ.get("INVESTIGATOR_MAX_CONCURRENT", "1")), 1))


def _not_configured() -> HTTPException:
    # The setting's value is not echoed: it could be anything an operator typed.
    return HTTPException(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "Investigator provider not configured. Check INVESTIGATOR_MODE and INVESTIGATOR_PROVIDER.",
    )


def get_mode() -> str:
    """`agent` or `single`, read from INVESTIGATOR_MODE on every request."""
    try:
        return mode_from_env()
    except ProviderNotConfigured:
        raise _not_configured() from None


def get_attempt_store(
    request: Request, user: User = Depends(current_user), mode: str = Depends(get_mode)
) -> AttemptStore:
    if mode == "agent":
        return PostgresAttemptStore(user.id, user.project_id)
    state = request.app.state
    if not hasattr(state, "attempt_store"):
        state.attempt_store = InMemoryAttemptStore()
    return state.attempt_store


def get_investigator_provider(request: Request, mode: str = Depends(get_mode)):
    """The provider of the mode: a `ToolLoopProvider` (agent) or an `InvestigatorProvider` (single)."""
    state = request.app.state
    cached = getattr(state, "investigator_provider", None)
    if cached is None or cached[0] != mode:
        try:
            provider = loop_provider_from_env() if mode == "agent" else provider_from_env()
        except (ProviderNotConfigured, ValueError):
            raise _not_configured() from None
        cached = state.investigator_provider = (mode, provider)
    return cached[1]


class _OneTrace:
    """Hands the engine the trace this request already read, so the store is read once
    and a store failure is a 503 before any attempt exists."""

    def __init__(self, trace: TraceRead) -> None:
        self._trace = trace

    def get_trace(self, project_id, trace_id):
        return self._trace


async def _stored(call, *args):
    """An attempt-store call. A database failure is 503, never an empty answer."""
    try:
        return await run_in_threadpool(call, *args)
    except (SQLAlchemyError, OSError):
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Investigation store unavailable; retry later.",
            headers={"Retry-After": "1"},
        ) from None


def _limit(name: str, default: int) -> int:
    try:
        return max(int(os.environ.get(name, default)), 0)
    except ValueError:
        return default


def _refused(reason: str, limit: int | None = None) -> HTTPException:
    detail: dict[str, Any] = {"reason": reason, "message": REFUSALS[reason]}
    if limit is not None:
        detail["limit"] = limit
    return HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, detail)


def _ns(value: int | None) -> str | None:
    return None if value is None else str(value)


def provider_view(name: str, model_id: str, region: str | None) -> dict[str, Any]:
    return {"kind": PROVIDER_KINDS.get(name, name), "name": name, "model_id": model_id, "region": region}


def _evidence(attempt: AnalysisAttempt, snapshot: Snapshot | None, ref) -> dict[str, Any]:
    item = ref.model_dump()
    if attempt.mode == "direct":
        # The single-call path: the cited value as it was in the analyzed snapshot.
        cited = None
        if snapshot is not None:
            span = grounding.version_for(snapshot, ref)
            cited = grounding.cited_value(span, ref) if span is not None else None
        item["cited_value"] = cited
    else:
        # The agent loop: the quote is all the trace text an attempt returns.
        item["span_name"] = attempt.span_names.get(ref.span_id)
    return item


def attempt_view(attempt: AnalysisAttempt) -> dict[str, Any]:
    snapshot = Snapshot.model_validate_json(attempt.snapshot_json) if attempt.snapshot_json else None
    view = {
        "attempt_id": str(attempt.attempt_id),
        "project": PROJECT,
        "trace_id": attempt.trace_id,
        "mode": attempt.mode,
        "status": attempt.status,
        "outcome": attempt.outcome,
        "failure_code": attempt.failure_code,
        "failure_detail": attempt.failure_detail,
        "provider": provider_view(attempt.provider_name, attempt.model_id, attempt.provider_region),
        "model_id": attempt.model_id,
        "prompt_version": attempt.prompt_version,
        "turns": attempt.turns,
        "tool_calls": attempt.tool_calls,
        "forced_submit": attempt.forced_submit,
        "forced_reason": attempt.forced_reason,
        "candidate_count": attempt.candidate_count,
        "findings": [
            {
                **finding.model_dump(exclude={"evidence"}),
                "suspicious_span_name": attempt.span_names.get(finding.suspicious_span_id),
                "evidence": [_evidence(attempt, snapshot, ref) for ref in finding.evidence],
            }
            for finding in attempt.findings
        ],
        "rejected": [
            {"candidate_index": entry.candidate_index, "code": entry.code} for entry in attempt.grounding_report if not entry.kept
        ],
        "adjustments": [
            {"candidate_index": entry.candidate_index, "code": entry.code} for entry in attempt.grounding_report if entry.kept
        ],
        "limitations": list(attempt.limitations),
        "has_failure_findings": attempt.has_failure_findings,
        "input_tokens": attempt.input_tokens,
        "output_tokens": attempt.output_tokens,
        "cache_read_tokens": attempt.cache_read_tokens,
        "cache_write_tokens": attempt.cache_write_tokens,
        "latency_ms": attempt.latency_ms,
        "created_at": _ns(attempt.created_at),
        "started_at": _ns(attempt.started_at),
        "finished_at": _ns(attempt.finished_at),
    }
    if attempt.mode == "direct":
        view["snapshot_hash"] = attempt.snapshot_hash
        view["provider_calls"] = attempt.provider_calls
    return view


def step_view(number: int, step: StepRecord) -> dict[str, Any]:
    return {
        "step_no": number,
        "kind": STEP_KINDS[step.kind],
        "tool": step.tool,
        "args": step.args,
        "stop_reason": step.stop_reason,
        "result_chars": step.result_chars,
        "is_error": step.is_error,
        "latency_ms": step.latency_ms,
    }


def _work(engine: AgentInvestigator, attempt: AnalysisAttempt, warm_up=None) -> None:
    """The worker thread: run the attempt, then free the slot whatever happened.

    A schema warm-up in progress is waited for first (spec §10.4). The loop's 90 s start
    inside `engine.run`, so the wait is not part of them.
    """
    try:
        if warm_up is not None:
            warm_up.wait()
        engine.run(attempt)
    except Exception as error:
        # Only the type: a database error's text can repeat the rows it was writing.
        logger.error("investigation %s stopped: %s", attempt.attempt_id, type(error).__name__)
    finally:
        RUNNING.release()


@router.post("/projects/{project}/runs/{trace_id}/investigations", status_code=status.HTTP_202_ACCEPTED)
async def create_investigation(
    trace_id: TraceId,
    request: Request,
    pid: UUID = Depends(project_id),
    mode: str = Depends(get_mode),
    store: TraceStore = Depends(get_trace_store),
    attempts: AttemptStore = Depends(get_attempt_store),
    provider=Depends(get_investigator_provider),
):
    trace = await _read(store.get_trace, pid, trace_id)
    if trace is None or not trace.spans:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Trace not found")
    if not RUNNING.acquire(blocking=False):
        raise _refused("busy")
    handed_over = False  # True once the worker thread owns the slot
    try:
        # Counted while holding the slot, so two requests cannot both pass under the cap.
        since = time.time_ns() - DAY_NS
        user_limit = _limit("INVESTIGATOR_DAILY_USER_LIMIT", 20)
        global_limit = _limit("INVESTIGATOR_DAILY_GLOBAL_LIMIT", 200)
        if await _stored(attempts.count_created_since, since, pid) >= user_limit:
            raise _refused("user_daily_limit", user_limit)
        if await _stored(attempts.count_created_since, since) >= global_limit:
            raise _refused("global_daily_limit", global_limit)
        if mode == "single":
            engine = Investigator(_OneTrace(trace), provider, attempts)
            attempt = await run_in_threadpool(engine.investigate, pid, trace_id)
            return {"attempt_id": str(attempt.attempt_id)}
        agent = AgentInvestigator(_OneTrace(trace), provider, attempts)
        attempt = await _stored(agent.create, pid, trace_id)
        warm_up = getattr(request.app.state, "investigator_warm_up", None)
        threading.Thread(target=_work, args=(agent, attempt, warm_up), name=f"investigation-{attempt.attempt_id}", daemon=True).start()
        handed_over = True
        return {"attempt_id": str(attempt.attempt_id)}
    finally:
        if not handed_over:
            RUNNING.release()


@router.get("/projects/{project}/runs/{trace_id}/investigations/latest")
async def latest_investigation(
    trace_id: TraceId,
    pid: UUID = Depends(project_id),
    attempts: AttemptStore = Depends(get_attempt_store),
):
    found = await _stored(attempts.list_for_trace, pid, trace_id)
    if not found:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No investigation for this trace")
    return attempt_view(found[-1])


async def _own_attempt(attempts: AttemptStore, user: User, attempt_id: UUID) -> AnalysisAttempt:
    attempt = await _stored(attempts.get, attempt_id)
    # The in-memory store is not bound to a user, so the project is checked here as well.
    if attempt is None or attempt.project_id != user.project_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Investigation not found")
    return attempt


@router.get("/investigations/{attempt_id}")
async def get_investigation(
    attempt_id: UUID,
    user: User = Depends(current_user),
    attempts: AttemptStore = Depends(get_attempt_store),
):
    return attempt_view(await _own_attempt(attempts, user, attempt_id))


@router.get("/investigations/{attempt_id}/steps")
async def investigation_steps(
    attempt_id: UUID,
    user: User = Depends(current_user),
    attempts: AttemptStore = Depends(get_attempt_store),
):
    await _own_attempt(attempts, user, attempt_id)
    steps = await _stored(attempts.steps, attempt_id) or []
    return {"attempt_id": str(attempt_id), "steps": [step_view(number, step) for number, step in enumerate(steps, 1)]}


@router.get("/projects/{project}/investigator")
def investigator(
    pid: UUID = Depends(project_id),
    provider=Depends(get_investigator_provider),
):
    return provider_view(provider.name, provider.model_id, getattr(provider, "region", None))
