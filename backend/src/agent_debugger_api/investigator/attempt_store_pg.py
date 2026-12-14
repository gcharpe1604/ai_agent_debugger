"""Attempt store on PostgreSQL (`docs/proposals/investigator-agent.md` §11).

Tables: `investigation_attempts`, `investigation_steps`, `investigation_ledger`,
`investigation_findings`, `investigation_rejections` (db/models.py, migration 0002).

A store is bound to one user and that user's project. Every statement on
`investigation_attempts` carries `user_id = ... AND project_id = ...`, and the
child tables are reached only through an attempt that passed it, so another
user's attempt is not found: the same answer as for one that does not exist.
Two statements run without that filter and return a number and nothing else:
the global count for the daily cap, and the startup sweep (`fail_interrupted`).

Synchronous, like the port: the engine runs in a worker thread and the routes
call it through the thread pool. Each call opens its own connection (NullPool)
on its own event loop, because an asyncpg connection cannot move between loops.

What a row does not keep of an `AnalysisAttempt`, because §11 has no column for
it: `provider_calls` (reads back 0; `turns` is stored), `provider_region` (None)
and the snapshot fields of the single-call path (this store is for the agent
loop: `mode` reads back "bounded_read_only"). The status "pending" is stored as
"queued", the word §11 uses.

PostgreSQL text and jsonb cannot hold U+0000. It is written as U+FFFD, so a NUL
in a span name or in model output cannot fail the last write of an attempt.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from functools import lru_cache
from typing import Any, TypeVar
from uuid import UUID

from sqlalchemy import and_, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from ..db.models import (
    investigation_attempts,
    investigation_findings,
    investigation_ledger,
    investigation_rejections,
    investigation_steps,
)
from .attempts import INTERRUPTED, AnalysisAttempt, IllegalTransition, check_new, check_update
from .grounding import REPORT_CODES, GroundedFinding, GroundingReportEntry, keeps_candidate
from .ledger import OVERVIEW_CALL_NO, OVERVIEW_TOOL, LedgerText
from .loop import StepRecord
from .schema import SUBMIT_FINDINGS, EvidenceRef, Relation

T = TypeVar("T")

MODE = "bounded_read_only"
_TO_ROW_STATUS = {"pending": "queued"}
_FROM_ROW_STATUS = {"queued": "pending"}
# §11 names two kinds of step; the submit call is a tool call whose tool is submit_findings.
_TO_ROW_KIND = {"model": "model_turn", "tool": "tool_call", "submit": "tool_call"}

A = investigation_attempts


@lru_cache(maxsize=1)
def default_sessions() -> async_sessionmaker[AsyncSession]:
    """Sessions on DATABASE_URL without a pool: safe to use from any thread and event loop."""
    from ..config import get_settings

    return async_sessionmaker(create_async_engine(get_settings().database_url, poolclass=NullPool), expire_on_commit=False)


async def fail_interrupted(
    sessions: async_sessionmaker[AsyncSession] | None = None, now_ns: int | None = None
) -> int:
    """Mark every queued or running attempt failed with code `interrupted`; returns how many.

    For API startup. An attempt runs in a worker thread of the API process, so one that is
    still open when a process starts was cut off by the stop of the process before it and
    will never finish. One UPDATE, every user's rows.

    Correct only with a single API process: a second one starting would fail the attempts
    the first is still running. The one-at-a-time semaphore has the same limit.
    """
    sessions = sessions or default_sessions()
    async with sessions() as session:
        async with session.begin():
            result = await session.execute(
                update(A)
                .where(A.c.status.in_(("queued", "running")))
                .values(status="failed", failure_code=INTERRUPTED, finished_at=now_ns or time.time_ns())
            )
            return result.rowcount


def _clean(value: Any) -> Any:
    """`value` with U+0000 replaced in every string: PostgreSQL stores none."""
    if isinstance(value, str):
        return value.replace("\x00", "\ufffd")
    if isinstance(value, dict):
        return {_clean(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    return value


def _attempt_values(attempt: AnalysisAttempt) -> dict[str, Any]:
    """The columns a write may change. Identity (id, user, project, trace, created_at) is set once, on insert."""
    return {
        "status": _TO_ROW_STATUS.get(attempt.status, attempt.status),
        "outcome": attempt.outcome,
        "failure_code": attempt.failure_code,
        "failure_detail": _clean(attempt.failure_detail) or None,
        "turns": attempt.turns,
        "tool_calls": attempt.tool_calls,
        "input_tokens": attempt.input_tokens,
        "output_tokens": attempt.output_tokens,
        "cache_read_tokens": attempt.cache_read_tokens,
        "cache_write_tokens": attempt.cache_write_tokens,
        "latency_ms": attempt.latency_ms,
        "forced_submit": attempt.forced_submit,
        "forced_reason": attempt.forced_reason,
        "limitations": _clean(list(attempt.limitations)),
        "trimmed_fields": list(attempt.trimmed_fields),
        "started_at": attempt.started_at,
        "finished_at": attempt.finished_at,
    }


def _finding_rows(attempt: AnalysisAttempt) -> list[dict[str, Any]]:
    names = attempt.span_names
    rows = []
    for finding in attempt.findings:
        evidence = [{**ref.model_dump(), "span_name": names.get(ref.span_id)} for ref in finding.evidence]
        relations = [
            {
                **relation.model_dump(),
                "from_span_name": names.get(relation.from_span_id),
                "to_span_name": names.get(relation.to_span_id),
            }
            for relation in finding.relations
        ]
        rows.append(
            {
                "attempt_id": attempt.attempt_id,
                "idx": finding.candidate_index,
                "category": finding.category,
                "claim_type": finding.claim_type,
                "priority": finding.priority,
                "suspicious_span_id": finding.suspicious_span_id,
                "explanation": _clean(finding.explanation),
                "evidence": _clean(evidence),
                "reference_evidence": [],
                "relations": _clean(relations),
                "limitations": _clean(list(finding.limitations)),
            }
        )
    return rows


def _step_rows(attempt_id: UUID, steps: Sequence[StepRecord]) -> list[dict[str, Any]]:
    return [
        {
            "attempt_id": attempt_id,
            "step_no": number,
            "kind": _TO_ROW_KIND[step.kind],
            "tool": _clean(step.tool),
            "args_json": _clean(step.args),
            "stop_reason": step.stop_reason,
            "result_chars": step.result_chars,
            "is_error": step.is_error,
            "latency_ms": step.latency_ms,
        }
        for number, step in enumerate(steps, 1)
    ]


def _ledger_rows(attempt_id: UUID, steps: Sequence[StepRecord], ledger: Sequence[LedgerText]) -> list[dict[str, Any]]:
    # A ledger text names its tool call by number; the step log has the same number on that call's row.
    by_call = {step.call_no: (number, step) for number, step in enumerate(steps, 1) if step.call_no is not None}
    rows = []
    for text in ledger:
        if text.call_no == OVERVIEW_CALL_NO:  # the triage overview: before step 1, no step row of its own
            step_no, call_id = 0, OVERVIEW_TOOL
        elif text.call_no in by_call:
            step_no, step = by_call[text.call_no]
            call_id = step.call_id or ""
        else:
            raise ValueError("a ledger text belongs to a tool call that is not in the step log")
        rows.append(
            {
                "attempt_id": attempt_id,
                "step_no": step_no,
                "call_id": _clean(call_id),
                "span_id": text.span_id,
                "field": text.field,
                "offset_start": text.offset_start,
                "offset_end": text.offset_end,
                "text": _clean(text.text),
                "sha256": text.sha256,
                "content_hash": text.content_hash,
                "key": _clean(text.key),
                "event_index": text.event_index,
            }
        )
    return rows


def _step_record(row) -> StepRecord:
    if row.kind == "model_turn":
        return StepRecord("model", stop_reason=row.stop_reason, latency_ms=row.latency_ms)
    kind = "submit" if row.tool == SUBMIT_FINDINGS else "tool"
    return StepRecord(
        kind,
        tool=row.tool,
        args=row.args_json,
        result_chars=row.result_chars,
        is_error=row.is_error,
        latency_ms=row.latency_ms,
    )


def _attempt(row, findings: list, report: list) -> AnalysisAttempt:
    span_names: dict[str, str] = {}
    grounded = []
    for finding in findings:
        evidence = []
        for item in finding.evidence:
            item = dict(item)
            name = item.pop("span_name", None)
            if name is not None:
                span_names[item["span_id"]] = name
            evidence.append(EvidenceRef(**item))
        relations = []
        for item in finding.relations:
            item = dict(item)
            for end in ("from", "to"):
                name = item.pop(f"{end}_span_name", None)
                if name is not None:
                    span_names[item[f"{end}_span_id"]] = name
            relations.append(Relation(**item))
        grounded.append(
            GroundedFinding(
                candidate_index=finding.idx,
                category=finding.category,
                claim_type=finding.claim_type,
                suspicious_span_id=finding.suspicious_span_id,
                priority=finding.priority,
                explanation=finding.explanation,
                evidence=tuple(evidence),
                relations=tuple(relations),
                limitations=tuple(finding.limitations),
            )
        )
    # The order `ground` reports in: by candidate, then by the fixed order of the codes.
    report = sorted(report, key=lambda entry: (entry.candidate_idx, REPORT_CODES.index(entry.code)))
    entries = tuple(
        GroundingReportEntry(candidate_index=entry.candidate_idx, code=entry.code, kept=keeps_candidate(entry.code))
        for entry in report
    )
    return AnalysisAttempt(
        attempt_id=row.id,
        project_id=row.project_id,
        trace_id=row.trace_id,
        mode=MODE,
        status=_FROM_ROW_STATUS.get(row.status, row.status),
        outcome=row.outcome,
        failure_code=row.failure_code,
        failure_detail=row.failure_detail or "",
        provider_name=row.provider,
        model_id=row.model_id,
        prompt_version=row.prompt_version,
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
        cache_read_tokens=row.cache_read_tokens,
        cache_write_tokens=row.cache_write_tokens,
        latency_ms=row.latency_ms,
        turns=row.turns,
        tool_calls=row.tool_calls,
        forced_submit=row.forced_submit,
        forced_reason=row.forced_reason,
        # Every candidate is either kept (a finding) or dropped by exactly one entry that does not keep it.
        candidate_count=len(grounded) + sum(1 for entry in entries if not entry.kept),
        findings=tuple(grounded),
        grounding_report=entries,
        limitations=tuple(row.limitations),
        trimmed_fields=tuple(row.trimmed_fields),
        has_failure_findings=any(finding.claim_type != "recovered_failure" for finding in grounded),
        span_names=span_names,
        created_at=row.created_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )


class PostgresAttemptStore:
    def __init__(
        self, user_id: UUID, project_id: UUID, sessions: async_sessionmaker[AsyncSession] | None = None
    ) -> None:
        self._user_id = user_id
        self._project_id = project_id
        self._sessions = sessions

    def _run(self, work: Callable[[AsyncSession], Awaitable[T]]) -> T:
        sessions = self._sessions or default_sessions()

        async def go() -> T:
            async with sessions() as session:
                async with session.begin():  # one transaction; rolled back if `work` raises
                    return await work(session)

        return asyncio.run(go())

    def _mine(self):
        """The filter every statement on investigation_attempts carries."""
        return and_(A.c.user_id == self._user_id, A.c.project_id == self._project_id)

    def _check_project(self, project_id: UUID) -> None:
        if project_id != self._project_id:
            raise ValueError("this store is bound to another project")

    def create(self, attempt: AnalysisAttempt) -> None:
        self._check_project(attempt.project_id)
        check_new(attempt)
        row = {
            "id": attempt.attempt_id,
            "user_id": self._user_id,
            "project_id": attempt.project_id,
            "trace_id": attempt.trace_id,
            "provider": attempt.provider_name,
            "model_id": attempt.model_id,
            "prompt_version": attempt.prompt_version,
            "created_at": attempt.created_at,
            **_attempt_values(attempt),
        }

        async def work(session: AsyncSession) -> None:
            if await session.scalar(select(A.c.id).where(A.c.id == attempt.attempt_id)) is not None:
                raise IllegalTransition("attempt already exists")
            await session.execute(insert(A).values(row))

        self._run(work)

    def update(self, attempt: AnalysisAttempt) -> None:
        self._write(attempt, (), ())

    def finish(self, attempt: AnalysisAttempt, steps: Sequence[StepRecord], ledger: Sequence[LedgerText]) -> None:
        self._write(attempt, steps, ledger)

    def _write(self, attempt: AnalysisAttempt, steps: Sequence[StepRecord], ledger: Sequence[LedgerText]) -> None:
        self._check_project(attempt.project_id)
        attempt_id = attempt.attempt_id
        children = [
            (investigation_steps, _step_rows(attempt_id, steps)),
            (investigation_ledger, _ledger_rows(attempt_id, steps, ledger)),
            (investigation_findings, _finding_rows(attempt)),
            (
                investigation_rejections,
                [
                    {"attempt_id": attempt_id, "candidate_idx": entry.candidate_index, "code": entry.code}
                    for entry in attempt.grounding_report
                ],
            ),
        ]

        async def work(session: AsyncSession) -> None:
            mine = and_(A.c.id == attempt_id, self._mine())
            current = await session.scalar(select(A.c.status).where(mine).with_for_update())
            if current is None:
                raise IllegalTransition("unknown attempt")
            check_update(_FROM_ROW_STATUS.get(current, current), attempt)
            await session.execute(update(A).where(mine).values(_attempt_values(attempt)))
            for table, rows in children:
                if rows:
                    await session.execute(insert(table), rows)

        self._run(work)

    async def _load(self, session: AsyncSession, rows: Sequence) -> list[AnalysisAttempt]:
        """Attempts for rows that already passed the user and project filter."""
        if not rows:
            return []
        ids = [row.id for row in rows]
        findings: dict[UUID, list] = {}
        for finding in await session.execute(
            select(investigation_findings)
            .where(investigation_findings.c.attempt_id.in_(ids))
            .order_by(investigation_findings.c.idx)
        ):
            findings.setdefault(finding.attempt_id, []).append(finding)
        report: dict[UUID, list] = {}
        for entry in await session.execute(
            select(investigation_rejections).where(investigation_rejections.c.attempt_id.in_(ids))
        ):
            report.setdefault(entry.attempt_id, []).append(entry)
        return [_attempt(row, findings.get(row.id, []), report.get(row.id, [])) for row in rows]

    def get(self, attempt_id: UUID) -> AnalysisAttempt | None:
        async def work(session: AsyncSession) -> AnalysisAttempt | None:
            rows = (await session.execute(select(A).where(A.c.id == attempt_id, self._mine()))).all()
            found = await self._load(session, rows)
            return found[0] if found else None

        return self._run(work)

    def list_for_trace(self, project_id: UUID, trace_id: str) -> list[AnalysisAttempt]:
        if project_id != self._project_id:
            return []

        async def work(session: AsyncSession) -> list[AnalysisAttempt]:
            rows = (
                await session.execute(
                    select(A).where(A.c.trace_id == trace_id, self._mine()).order_by(A.c.created_at, A.c.id)
                )
            ).all()
            return await self._load(session, rows)

        return self._run(work)

    def steps(self, attempt_id: UUID) -> list[StepRecord] | None:
        async def work(session: AsyncSession) -> list[StepRecord] | None:
            if await session.scalar(select(A.c.id).where(A.c.id == attempt_id, self._mine())) is None:
                return None
            rows = await session.execute(
                select(investigation_steps)
                .where(investigation_steps.c.attempt_id == attempt_id)
                .order_by(investigation_steps.c.step_no)
            )
            return [_step_record(row) for row in rows]

        return self._run(work)

    def count_created_since(self, since_ns: int, project_id: UUID | None = None) -> int:
        """`project_id` None counts every user's attempts: the global daily cap. A number only.

        Interrupted attempts are left out (NULL-safe: most rows have no failure code).
        """
        if project_id is not None and project_id != self._project_id:
            return 0
        counted = and_(A.c.created_at >= since_ns, A.c.failure_code.is_distinct_from(INTERRUPTED))
        scope = counted if project_id is None else and_(counted, self._mine())

        async def work(session: AsyncSession) -> int:
            return await session.scalar(select(func.count()).select_from(A).where(scope)) or 0

        return self._run(work)
