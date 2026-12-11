"""Analysis attempt record and its store port (`docs/proposals/investigator.md` §2, §6.1, §6.4).

Two stores implement the port: `InMemoryAttemptStore` here (tests, and the
single-call path) and `PostgresAttemptStore` in `attempt_store_pg.py` (the agent
loop behind the API, `investigator-agent.md` §11).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal, Protocol, runtime_checkable
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ..config import get_investigator_settings
from .grounding import GroundedFinding, GroundingReportEntry, Outcome
from .ledger import LedgerText
from .loop import StepRecord

AttemptStatus = Literal["pending", "running", "completed", "failed"]
FailureCode = Literal[
    "trace_not_found",  # unknown trace or zero spans; no provider call
    "input_too_large",  # over a snapshot limit after every reduction; no provider call
    "provider_error",  # the investigator's provider failed; never a finding
    "invalid_output",  # not JSON, wrong shape, or verdict and findings disagree
    "internal_error",  # snapshot build or grounding raised; nothing ungrounded is kept
    # Agent loop only (`investigator-agent.md` §6):
    "provider_refused",  # the model refused a turn
    "context_exceeded",  # the provider rejected the request as too long; no forced submit follows
    # Set by the API's startup sweep, never by an engine (`attempt_store_pg.fail_interrupted`):
    "interrupted",  # still queued or running when the API process started again
]
INTERRUPTED = "interrupted"
AttemptMode = Literal["direct", "bounded_read_only"]  # `analysis-engine.md` §4: one call, or the tool loop

# pending -> running -> completed | failed; pending -> failed when no snapshot or index can be built.
_NEXT: dict[str, frozenset[str]] = {
    "pending": frozenset({"running", "failed"}),
    "running": frozenset({"completed", "failed"}),
    "completed": frozenset(),
    "failed": frozenset(),
}
_IDENTITY = ("attempt_id", "project_id", "trace_id", "mode", "created_at")
_SNAPSHOT = ("snapshot_json", "snapshot_hash")


class AnalysisAttempt(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    attempt_id: UUID
    project_id: UUID
    trace_id: str
    mode: AttemptMode = "direct"  # "bounded_read_only" is the agent loop (`engine_agent.py`)
    status: AttemptStatus = "pending"
    outcome: Outcome | None = None  # set when completed
    failure_code: FailureCode | None = None  # set when failed
    # A code-like detail: the provider error kind, the reductions tried, or the
    # step that raised. Never provider text and never model output.
    failure_detail: str = ""

    # The exact evidence sent to the provider. Fixed once the attempt is running.
    # Direct mode only: the agent loop has no snapshot, its evidence is the ledger.
    snapshot_json: str | None = None
    snapshot_hash: str | None = None

    # Investigator configuration identity (database.md §4.3).
    provider_name: str
    model_id: str
    provider_region: str | None = None  # e.g. the AWS region; None for a stub. Never a credential.
    prompt_version: str
    provider_calls: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None  # agent loop only
    cache_write_tokens: int | None = None
    latency_ms: int | None = None

    # Agent loop counters (`loop.LoopResult`); left at their defaults in direct mode.
    turns: int = 0  # model calls that returned, the forced submit included
    tool_calls: int = 0  # reader tool calls that ran, errors and duplicates included
    forced_submit: bool = False
    forced_reason: str | None = None  # a `loop.ForcedReason`

    candidate_count: int = 0  # findings the model proposed, before grounding
    findings: tuple[GroundedFinding, ...] = ()
    grounding_report: tuple[GroundingReportEntry, ...] = ()
    limitations: tuple[str, ...] = ()
    has_failure_findings: bool = False
    # Agent loop: the name of every span a kept finding cites (evidence, suspect,
    # relation ends), as the trace index had it. Lets the API name a span without reading the trace again.
    span_names: dict[str, str] = {}

    created_at: int  # ns
    started_at: int | None = None
    finished_at: int | None = None


class IllegalTransition(Exception):
    pass


def check_new(attempt: AnalysisAttempt) -> None:
    if attempt.status != "pending":
        raise IllegalTransition("a new attempt must be pending")


def check_update(current_status: str, attempt: AnalysisAttempt) -> None:
    """The lifecycle rules every store applies to a write over an attempt in `current_status`."""
    if attempt.status not in _NEXT[current_status]:
        raise IllegalTransition(f"{current_status} -> {attempt.status}")
    if attempt.status == "running" and attempt.mode == "direct" and attempt.snapshot_json is None:
        raise IllegalTransition("a running attempt needs its snapshot")
    if attempt.status == "failed" and (attempt.findings or attempt.failure_code is None):
        raise IllegalTransition("a failed attempt has a failure code and no findings")
    if attempt.status == "completed" and attempt.outcome is None:
        raise IllegalTransition("a completed attempt has an outcome")


@runtime_checkable
class AttemptStore(Protocol):
    def create(self, attempt: AnalysisAttempt) -> None:
        """Store a new pending attempt."""
        ...

    def update(self, attempt: AnalysisAttempt) -> None:
        """Replace an attempt. Raises IllegalTransition for a status change the lifecycle does not allow."""
        ...

    def finish(self, attempt: AnalysisAttempt, steps: Sequence[StepRecord], ledger: Sequence[LedgerText]) -> None:
        """The agent loop's last write: `update` plus the loop's step log and the texts its tools returned.

        One transaction: the attempt is never completed or failed without its steps.
        """
        ...

    def get(self, attempt_id: UUID) -> AnalysisAttempt | None: ...

    def list_for_trace(self, project_id: UUID, trace_id: str) -> list[AnalysisAttempt]:
        """Attempts of one trace, oldest first."""
        ...

    def steps(self, attempt_id: UUID) -> list[StepRecord] | None:
        """The step log `finish` stored, in order. None for an unknown attempt; [] before `finish`."""
        ...

    def count_created_since(self, since_ns: int, project_id: UUID | None = None) -> int:
        """Attempts with created_at >= since_ns, of one project or (None) of every project. For the daily caps.

        An attempt that failed `interrupted` is not counted: a server restart stopped it, not its user.
        """
        ...


class InMemoryAttemptStore:
    """Enforces the lifecycle so a test fails where a real store would reject the write."""

    def __init__(self, max_attempts: int | None = None) -> None:
        # Bounded: the oldest attempt (by created_at) is evicted on create past the cap.
        self.max_attempts = max_attempts if max_attempts is not None else get_investigator_settings().investigator_max_attempts
        self._attempts: dict[UUID, AnalysisAttempt] = {}
        self._steps: dict[UUID, tuple[StepRecord, ...]] = {}
        self.ledgers: dict[UUID, tuple[LedgerText, ...]] = {}  # what `finish` was given; for tests
        self.history: list[tuple[UUID, str]] = []  # (attempt_id, status) per write

    def create(self, attempt: AnalysisAttempt) -> None:
        if attempt.attempt_id in self._attempts:
            raise IllegalTransition("attempt already exists")
        check_new(attempt)
        while len(self._attempts) >= max(self.max_attempts, 1):
            oldest = min(self._attempts.values(), key=lambda stored: stored.created_at)
            del self._attempts[oldest.attempt_id]
            self._steps.pop(oldest.attempt_id, None)
            self.ledgers.pop(oldest.attempt_id, None)
        self._write(attempt)

    def update(self, attempt: AnalysisAttempt) -> None:
        current = self._attempts.get(attempt.attempt_id)
        if current is None:
            raise IllegalTransition("unknown attempt")
        check_update(current.status, attempt)
        if any(getattr(attempt, name) != getattr(current, name) for name in _IDENTITY):
            raise IllegalTransition("identity fields cannot change")
        if current.status == "running" and any(getattr(attempt, name) != getattr(current, name) for name in _SNAPSHOT):
            raise IllegalTransition("the snapshot is fixed once the attempt is running")
        self._write(attempt)

    def finish(self, attempt: AnalysisAttempt, steps: Sequence[StepRecord], ledger: Sequence[LedgerText]) -> None:
        self.update(attempt)
        self._steps[attempt.attempt_id] = tuple(steps)
        self.ledgers[attempt.attempt_id] = tuple(ledger)

    def _write(self, attempt: AnalysisAttempt) -> None:
        self._attempts[attempt.attempt_id] = attempt  # frozen, so safe to share
        self.history.append((attempt.attempt_id, attempt.status))

    def get(self, attempt_id: UUID) -> AnalysisAttempt | None:
        return self._attempts.get(attempt_id)

    def steps(self, attempt_id: UUID) -> list[StepRecord] | None:
        if attempt_id not in self._attempts:
            return None
        return list(self._steps.get(attempt_id, ()))

    def count_created_since(self, since_ns: int, project_id: UUID | None = None) -> int:
        return sum(
            1
            for attempt in self._attempts.values()
            if attempt.created_at >= since_ns
            and attempt.failure_code != INTERRUPTED
            and (project_id is None or attempt.project_id == project_id)
        )

    def list_for_trace(self, project_id: UUID, trace_id: str) -> list[AnalysisAttempt]:
        return sorted(
            (a for a in self._attempts.values() if a.project_id == project_id and a.trace_id == trace_id),
            # Stable sort: attempts created in the same clock tick keep their creation order
            # (a random attempt_id is no tie-break for "latest").
            key=lambda attempt: attempt.created_at,
        )
