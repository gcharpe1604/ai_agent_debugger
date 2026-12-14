"""Agent investigation lifecycle (`docs/proposals/investigator-agent.md` §3).

    TraceStore.get_trace -> TraceIndex -> build_overview -> attempt running
      -> run_loop (model turns and read-only tools; the ledger records every result)
      -> parse_output on the submit_findings arguments
      -> ground with LedgerEvidence -> attempt completed | failed

It owns no HTTP route and no database client, and it
is synchronous. The attempt is the same `AnalysisAttempt` in the same
`AttemptStore`, with mode "bounded_read_only" and no snapshot.

    failure code        when                                              provider calls
    trace_not_found     unknown trace, or one with no spans               0
    input_too_large     more stored spans than the index accepts          0
    provider_error      a provider call failed (detail: the error kind)   >= 1
    provider_refused    the model refused a turn                          >= 1
    context_exceeded    the provider rejected the request as too long     >= 1
    invalid_output      no usable submit_findings call, or its arguments
                        are not an InvestigatorOutput                     >= 1
    internal_error      anything unexpected (detail: the step that raised)

Nothing ungrounded is stored: a finding reaches the attempt only through
`grounding.ground`. Provider text and model text are never stored.

Once the loop has run, the attempt's last write is `AttemptStore.finish`: the
attempt with the loop's step log, and for a completed attempt the texts the
tools returned (the ledger), in one store transaction (spec §11). A failed
attempt keeps its steps and no ledger text: without findings there is nothing
for that text to justify. If that write itself fails, the attempt is failed
`internal_error` / `persist_failed` with a plain update.

`investigate` is `create` then `run`. The API calls them apart: `create`
before it answers, `run` in a worker thread.

Not here: the API route and daily caps (spec §12), and a real provider adapter (§10.3).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID, uuid4

from ..contracts import TraceStore
from . import grounding
from .attempts import AnalysisAttempt, AttemptStore, FailureCode
from .grounding import GroundingResult, LedgerEvidence
from .ledger import Ledger
from .loop import Budgets, LoopResult, StepRecord, run_loop
from .prompts import PROMPT_VERSION
from .provider import ToolLoopProvider
from .schema import InvalidOutput, InvestigatorOutput, parse_output_trimmed
from .tools import ToolContext
from .trace_index import MAX_INDEX_SPANS, TraceIndex, TraceTooLarge
from .triage import Overview, build_overview

MODE = "bounded_read_only"


@dataclass(frozen=True)
class GroundingTrace:
    """What one grounded run saw, for diagnostics (`scripts/investigator_smoke.py --verbose`). Never stored."""

    index: TraceIndex
    overview: Overview
    ledger: Ledger
    output: InvestigatorOutput
    grounded: GroundingResult


class AgentInvestigator:
    def __init__(
        self,
        store: TraceStore,
        provider: ToolLoopProvider,
        attempts: AttemptStore,
        budgets: Budgets = Budgets(),
        clock: Callable[[], float] = time.monotonic,  # seconds; the loop's budget clock
        *,
        now_ns: Callable[[], int] = time.time_ns,  # the attempt's timestamps
        max_spans: int = MAX_INDEX_SPANS,
        on_grounded: Callable[[GroundingTrace], None] | None = None,
    ) -> None:
        self._store = store
        self._provider = provider
        self._attempts = attempts
        self._budgets = budgets
        self._clock = clock
        self._now_ns = now_ns
        self._max_spans = max_spans
        self._on_grounded = on_grounded

    def investigate(self, project_id: UUID, trace_id: str) -> AnalysisAttempt:
        """Run one attempt to its end and return it as stored. Never raises for a trace, provider or output problem."""
        return self.run(self.create(project_id, trace_id))

    def create(self, project_id: UUID, trace_id: str) -> AnalysisAttempt:
        """Store a new pending attempt and return it. Reads nothing and calls no provider."""
        attempt = AnalysisAttempt(
            attempt_id=uuid4(),
            project_id=project_id,
            trace_id=trace_id,
            mode=MODE,
            provider_name=self._provider.name,
            model_id=self._provider.model_id,
            provider_region=getattr(self._provider, "region", None),
            prompt_version=PROMPT_VERSION,
            created_at=self._now_ns(),
        )
        self._attempts.create(attempt)
        return attempt

    def run(self, attempt: AnalysisAttempt) -> AnalysisAttempt:
        """Take a pending attempt to completed or failed and return it as stored."""
        project_id, trace_id = attempt.project_id, attempt.trace_id
        counters: dict = {}
        steps: tuple[StepRecord, ...] = ()
        step = "load_failed"
        try:
            trace = self._store.get_trace(project_id, trace_id)
            if trace is None or not trace.spans:
                return self._fail(attempt, "trace_not_found")

            step = "index_failed"
            try:
                index = TraceIndex.from_trace(trace, self._max_spans)
            except TraceTooLarge as error:
                return self._fail(attempt, "input_too_large", f"spans={error.span_count},max={error.max_spans}")

            step = "triage_failed"
            overview = build_overview(index)
            ledger = Ledger()
            # The overview is text the model reads: its span IDs and status descriptions count as seen.
            ledger.record_overview(overview.shown_span_ids, overview.ledger_descriptions)
            attempt = self._save(attempt, status="running", started_at=self._now_ns())

            step = "loop_failed"
            result = run_loop(self._provider, overview.to_text(), ToolContext(index, ledger), self._budgets, self._clock)
            counters, steps = _counters(result), result.steps
            if result.failure_code is not None:
                detail = result.provider_error_kind or ("no_submit_call" if result.failure_code == "invalid_output" else "")
                return self._fail(attempt, result.failure_code, detail, steps, **counters)

            try:
                output, trimmed = parse_output_trimmed(result.final_args)
            except InvalidOutput as error:
                return self._fail(attempt, "invalid_output", str(error), steps, **counters)
            counters["candidate_count"] = len(output.findings)

            step = "grounding_failed"
            grounded = grounding.ground(LedgerEvidence(index, ledger), output)
            if self._on_grounded is not None:
                self._on_grounded(GroundingTrace(index, overview, ledger, output, grounded))
            completed = attempt.model_copy(
                update={
                    "status": "completed",
                    "outcome": grounded.outcome,
                    "findings": grounded.findings,
                    "grounding_report": grounded.report,
                    "limitations": grounded.limitations,
                    "trimmed_fields": trimmed,
                    "has_failure_findings": grounded.has_failure_findings,
                    "span_names": _span_names(index, grounded.findings),
                    "finished_at": self._now_ns(),
                    **counters,
                }
            )
            step = "persist_failed"
            self._attempts.finish(completed, steps, ledger.entries)
            return completed
        except Exception:
            # A bug here or in a port, not an answer. The exception's text is never stored.
            return self._fail(attempt, "internal_error", step, steps, **counters)

    def _save(self, attempt: AnalysisAttempt, **changes) -> AnalysisAttempt:
        updated = attempt.model_copy(update=changes)
        self._attempts.update(updated)
        return updated

    def _fail(
        self, attempt: AnalysisAttempt, code: FailureCode, detail: str = "", steps: tuple[StepRecord, ...] = (), **changes
    ) -> AnalysisAttempt:
        failed = attempt.model_copy(
            update={"status": "failed", "failure_code": code, "failure_detail": detail, "finished_at": self._now_ns(), **changes}
        )
        if steps and detail != "persist_failed":
            try:
                self._attempts.finish(failed, steps, ())
                return failed
            except Exception:
                # The step log could not be written; the plain update below still records the failure.
                failed = failed.model_copy(update={"failure_code": "internal_error", "failure_detail": "persist_failed"})
        self._attempts.update(failed)
        return failed


def _span_names(index: TraceIndex, findings) -> dict[str, str]:
    """The name of every span the kept findings cite. Each passed R1, so each is in the index."""
    span_ids: dict[str, None] = {}
    for finding in findings:
        for ref in finding.evidence:
            span_ids[ref.span_id] = None
        if finding.suspicious_span_id is not None:
            span_ids[finding.suspicious_span_id] = None
        for relation in finding.relations:
            span_ids[relation.from_span_id] = None
            span_ids[relation.to_span_id] = None
    return {span_id: index.span(span_id).span_name for span_id in span_ids}


def _counters(result: LoopResult) -> dict:
    """What the attempt keeps of a loop run."""
    return {
        "turns": result.turns,
        "tool_calls": result.tool_calls,
        "forced_submit": result.forced_submit,
        "forced_reason": result.forced_reason,
        # A turn is a call that returned; a retry and a final failure are calls that did not.
        "provider_calls": result.turns + result.provider_retries + (result.failure_code == "provider_error"),
        "input_tokens": result.usage.input,
        "output_tokens": result.usage.output,
        "cache_read_tokens": result.usage.cache_read,
        "cache_write_tokens": result.usage.cache_write,
        "latency_ms": sum(step.latency_ms for step in result.steps if step.kind == "model"),
    }
