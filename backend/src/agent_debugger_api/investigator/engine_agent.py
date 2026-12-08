"""Agent investigation lifecycle (`docs/proposals/investigator-agent.md` §3).

    TraceStore.get_trace -> TraceIndex -> build_overview -> attempt running
      -> run_loop (model turns and read-only tools; the ledger records every result)
      -> parse_output on the submit_findings arguments
      -> ground with LedgerEvidence -> attempt completed | failed

Like `engine.Investigator` it owns no HTTP route and no database client, and it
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

Not here: persistence of steps and ledger rows, the API route, daily caps
(spec §11, §12), and a real provider adapter (§10.3).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from uuid import UUID, uuid4

from ..contracts import TraceStore
from . import grounding
from .attempts import AnalysisAttempt, AttemptStore, FailureCode
from .grounding import LedgerEvidence
from .ledger import Ledger
from .loop import Budgets, LoopResult, run_loop
from .prompts import PROMPT_VERSION
from .provider import ToolLoopProvider
from .schema import InvalidOutput, parse_output
from .tools import ToolContext
from .trace_index import MAX_INDEX_SPANS, TraceIndex, TraceTooLarge
from .triage import build_overview

MODE = "bounded_read_only"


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
    ) -> None:
        self._store = store
        self._provider = provider
        self._attempts = attempts
        self._budgets = budgets
        self._clock = clock
        self._now_ns = now_ns
        self._max_spans = max_spans

    def investigate(self, project_id: UUID, trace_id: str) -> AnalysisAttempt:
        """Run one attempt to its end and return it as stored. Never raises for a trace, provider or output problem."""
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

        counters: dict = {}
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
            overview = build_overview(index).to_text()
            ledger = Ledger()
            attempt = self._save(attempt, status="running", started_at=self._now_ns())

            step = "loop_failed"
            result = run_loop(self._provider, overview, ToolContext(index, ledger), self._budgets, self._clock)
            counters = _counters(result)
            if result.failure_code is not None:
                detail = result.provider_error_kind or ("no_submit_call" if result.failure_code == "invalid_output" else "")
                return self._fail(attempt, result.failure_code, detail, **counters)

            try:
                output = parse_output(result.final_args)
            except InvalidOutput as error:
                return self._fail(attempt, "invalid_output", str(error), **counters)
            counters["candidate_count"] = len(output.findings)

            step = "grounding_failed"
            grounded = grounding.ground(LedgerEvidence(index, ledger), output)
            return self._save(
                attempt,
                status="completed",
                outcome=grounded.outcome,
                findings=grounded.findings,
                grounding_report=grounded.report,
                limitations=grounded.limitations,
                has_failure_findings=grounded.has_failure_findings,
                finished_at=self._now_ns(),
                **counters,
            )
        except Exception:
            # A bug here or in a port, not an answer. The exception's text is never stored.
            return self._fail(attempt, "internal_error", step, **counters)

    def _save(self, attempt: AnalysisAttempt, **changes) -> AnalysisAttempt:
        updated = attempt.model_copy(update=changes)
        self._attempts.update(updated)
        return updated

    def _fail(self, attempt: AnalysisAttempt, code: FailureCode, detail: str = "", **changes) -> AnalysisAttempt:
        return self._save(
            attempt,
            status="failed",
            failure_code=code,
            failure_detail=detail,
            finished_at=self._now_ns(),
            **changes,
        )


def _counters(result: LoopResult) -> dict:
    """What the attempt keeps of a loop run. Cache token counts have no attempt field yet (spec §11)."""
    return {
        "turns": result.turns,
        "tool_calls": result.tool_calls,
        "forced_submit": result.forced_submit,
        "forced_reason": result.forced_reason,
        # A turn is a call that returned; a retry and a final failure are calls that did not.
        "provider_calls": result.turns + result.provider_retries + (result.failure_code == "provider_error"),
        "input_tokens": result.usage.input,
        "output_tokens": result.usage.output,
        "latency_ms": sum(step.latency_ms for step in result.steps if step.kind == "model"),
    }
