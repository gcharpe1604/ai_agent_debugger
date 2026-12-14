"""Agent investigation lifecycle (`docs/proposals/investigator-agent.md` §3, §9, §15).

A scripted provider plays the model. It calls the real tools through the real
loop, so the ledger holds what the tools returned and grounding is the real
`grounding.ground` on `LedgerEvidence`. A submit that quotes text takes the
quote out of the tool result the loop sent back (`submit_with`), so a test
cannot cite what no tool returned by accident.

The traces are the hand-built shapes of TOOL-03 (`failed_tool_trace`) and
TOOL-07 (`retry_trace("ERROR", "OK")`). The same checks on real controlled
runs (E1 to E4) are `tests/integration/test_investigator_agent_scenarios.py`,
because running the example agents needs the SDK, which this suite does not
install.
"""

import unittest
from unittest import mock

from agent_debugger_api.contracts.fakes import InMemoryTraceStore
from agent_debugger_api.investigator import engine_agent
from agent_debugger_api.investigator.attempts import InMemoryAttemptStore
from agent_debugger_api.investigator.engine_agent import AgentInvestigator
from agent_debugger_api.investigator.grounding import PAYLOAD_LIMITATION, GroundingReportEntry
from agent_debugger_api.investigator.loop import BUDGET_MESSAGE, Budgets
from agent_debugger_api.investigator.prompts import INSTRUCTIONS_V8
from agent_debugger_api.investigator.provider import (
    ProviderError,
    ScriptedToolLoopProvider,
    StepResponse,
    Text,
    ToolResultBlock,
    Usage,
)
from agent_debugger_api.investigator.triage import build_overview
from agent_debugger_api.investigator.trace_index import TraceIndex
from agent_debugger_api.trace_writer.content_hash import content_hash
from tests.contracts.factories import PROJECT_A, PROJECT_B, TRACE_1, TRACE_2
from tests.investigator.factories import (
    AGENT,
    ORDER,
    PAY_1,
    PAY_2,
    PLAN,
    PLAN_OUTPUT,
    RESERVE,
    ROOT,
    evidence,
    failed_tool_trace,
    finding,
    output_dict,
    read,
    retry_trace,
    sid,
    span,
)
from tests.investigator.test_loop import FakeClock, call, said, submit, turn

MISSING = "f" * 16
ALL_FIELDS = ["status", "input", "output", "error", "events", "attributes"]
PROVIDER_TEXT = "upstream said: quota exceeded for key sk-synthetic-secret-value"
MODEL_TEXT = "I am fairly sure the planner is to blame."
ABSTAIN = output_dict(verdict="insufficient_evidence", limitations=["Nothing read supports a finding."])


def fetch(call_id: str, number: int, fields=ALL_FIELDS):
    return call(call_id, "get_span", span_id=sid(number), fields=list(fields), offset=None)


def list_all(call_id: str = "l"):
    return call(call_id, "list_spans", operation_type=None, status=None, name_contains=None, cursor=None)


def results(messages) -> dict[str, dict]:
    """Tool results the loop sent back so far, by call_id."""
    return {
        block.call_id: block.content
        for message in messages
        for block in message.blocks
        if isinstance(block, ToolResultBlock)
    }


def submit_with(build):
    """A submit turn whose arguments are built from the tool results of this run."""
    return lambda messages: submit(build(results(messages)))


def payload(result: dict, field: str) -> str:
    """The text one `get_span` result returned for a payload field of its only version."""
    (version,) = result["versions"]
    return version[field]["untrusted_payload"]


def entry(code: str, *, kept: bool, index: int = 0) -> GroundingReportEntry:
    return GroundingReportEntry(candidate_index=index, code=code, kept=kept)


class RecordingAttemptStore(InMemoryAttemptStore):
    """Keeps the status of every write, in order."""

    def __init__(self):
        super().__init__()
        self.statuses = []

    def create(self, attempt):
        super().create(attempt)
        self.statuses.append(attempt.status)

    def update(self, attempt):
        super().update(attempt)
        self.statuses.append(attempt.status)


class AgentCase(unittest.TestCase):
    records = staticmethod(failed_tool_trace)

    def setUp(self):
        self.traces = InMemoryTraceStore(content_hash)
        self.traces.insert_spans(self.records())
        self.attempts = RecordingAttemptStore()
        self.clock = FakeClock()

    def run_attempt(self, *script, project=PROJECT_A, trace_id=TRACE_1, budgets=Budgets(), traces=None, **options):
        self.provider = ScriptedToolLoopProvider(script)
        engine = AgentInvestigator(traces or self.traces, self.provider, self.attempts, budgets, self.clock, **options)
        attempt = engine.investigate(project, trace_id)
        self.assertEqual(self.attempts.get(attempt.attempt_id), attempt)  # what is returned is what is stored
        return attempt

    def assert_failed(self, attempt, code, detail):
        self.assertEqual((attempt.status, attempt.failure_code, attempt.failure_detail), ("failed", code, detail))
        self.assertEqual((attempt.outcome, attempt.findings, attempt.grounding_report), (None, (), ()))
        self.assertFalse(attempt.has_failure_findings)
        self.assertIsNotNone(attempt.finished_at)


class LifecycleTests(AgentCase):
    def test_a_run_goes_pending_running_completed_and_records_what_ran(self):
        attempt = self.run_attempt(
            turn(fetch("g", RESERVE), usage=Usage(input=900, output=40, cache_read=700)),
            submit_with(lambda r: output_dict(finding())),
        )
        self.assertEqual(self.attempts.statuses, ["pending", "running", "completed"])
        self.assertEqual((attempt.status, attempt.outcome, attempt.failure_code), ("completed", "findings", None))
        self.assertEqual((attempt.mode, attempt.prompt_version), ("bounded_read_only", "agent-v8"))
        self.assertEqual((attempt.provider_name, attempt.model_id), ("stub-scripted-loop", "scripted-1"))
        self.assertEqual((attempt.turns, attempt.tool_calls, attempt.provider_calls), (2, 1, 2))
        self.assertEqual((attempt.forced_submit, attempt.forced_reason), (False, None))
        self.assertEqual((attempt.input_tokens, attempt.output_tokens), (900, 40))
        self.assertEqual(attempt.latency_ms, 14)  # two turns of 7 ms
        self.assertEqual(attempt.candidate_count, 1)
        self.assertLessEqual(attempt.created_at, attempt.started_at)
        self.assertLessEqual(attempt.started_at, attempt.finished_at)

    def test_the_model_gets_the_instructions_and_the_triage_overview_and_nothing_else_first(self):
        self.run_attempt(submit(ABSTAIN))
        (request,) = self.provider.requests
        overview = build_overview(TraceIndex.from_trace(read(*failed_tool_trace()))).to_text()
        self.assertEqual(request.system, INSTRUCTIONS_V8)
        self.assertEqual([message.blocks for message in request.messages], [(Text(overview),)])

    def test_a_submit_with_no_findings_completes_with_the_models_verdict(self):
        for verdict in ("no_issue_found", "insufficient_evidence"):
            with self.subTest(verdict):
                attempt = self.run_attempt(turn(fetch("g", RESERVE)), submit(output_dict(verdict=verdict)))
                self.assertEqual((attempt.status, attempt.outcome, attempt.findings), ("completed", verdict, ()))
                self.assertEqual((attempt.candidate_count, attempt.has_failure_findings), (0, False))

    def test_a_forced_submit_is_recorded_with_its_reason(self):
        attempt = self.run_attempt(
            turn(fetch("g", RESERVE)),
            submit_with(lambda r: output_dict(finding())),
            budgets=Budgets(max_turns=2),  # one exploring turn, then the forced submit
        )
        self.assertEqual((attempt.status, attempt.outcome), ("completed", "findings"))
        self.assertEqual((attempt.forced_submit, attempt.forced_reason, attempt.turns), (True, "turns", 2))
        self.assertEqual(self.provider.requests[-1].messages[-1].blocks[-1], Text(BUDGET_MESSAGE))

    def test_a_transient_provider_error_is_retried_and_counted_as_a_call_not_a_turn(self):
        attempt = self.run_attempt(ProviderError("timeout", PROVIDER_TEXT), turn(fetch("g", RESERVE)), submit(ABSTAIN))
        self.assertEqual((attempt.status, attempt.turns, attempt.provider_calls), ("completed", 2, 3))

    def test_model_text_is_not_stored(self):
        attempt = self.run_attempt(
            turn(fetch("g", RESERVE), text=MODEL_TEXT), said(MODEL_TEXT), submit_with(lambda r: output_dict(finding()))
        )
        self.assertEqual(attempt.status, "completed")
        self.assertNotIn("planner is to blame", attempt.model_dump_json())

    def test_two_attempts_on_one_trace_are_separate_records(self):
        first = self.run_attempt(submit(ABSTAIN))
        second = self.run_attempt(turn(fetch("g", RESERVE)), submit_with(lambda r: output_dict(finding())))
        self.assertNotEqual(first.attempt_id, second.attempt_id)
        self.assertEqual(self.attempts.list_for_trace(PROJECT_A, TRACE_1), [first, second])
        self.assertEqual((first.outcome, second.outcome), ("insufficient_evidence", "findings"))


CACHE = (10, 11, 12)  # OK siblings of the reserve call; the overview shows them as one "×3" line, without IDs
RESERVE_DESCRIPTION = "reserve_inventory rejected quantity 0"


def overview_trace() -> list:
    records = [
        record.model_copy(update={"status_description": RESERVE_DESCRIPTION}) if record.span_id == sid(RESERVE) else record
        for record in failed_tool_trace()
    ]
    return records + [span(number, AGENT, start=7 + n, span_name=f"cache.get {n}") for n, number in enumerate(CACHE, 1)]


class OverviewSeenTests(AgentCase):
    """The overview is text the model read: the spans it shows are seen, its status descriptions quotable."""

    records = staticmethod(overview_trace)

    def run_traced(self, *script):
        traced = []
        attempt = self.run_attempt(*script, on_grounded=traced.append)
        return attempt, traced[0]

    def test_the_overview_is_ledger_call_0_with_every_span_it_shows(self):
        _, traced = self.run_traced(submit(ABSTAIN))
        (overview_call,) = traced.ledger.calls
        self.assertEqual((overview_call.call_no, overview_call.tool), (0, "overview"))
        self.assertEqual(set(overview_call.span_ids), {sid(n) for n in (ROOT, AGENT, PLAN, RESERVE)})
        for number in (ORDER, *CACHE):  # "tool span-# ×2" and "tool cache.get # ×3" lines show no ID
            self.assertFalse(traced.ledger.seen(sid(number)))
        (text,) = traced.ledger.entries
        self.assertEqual((text.call_no, text.span_id, text.field, text.text), (0, sid(RESERVE), "status_description", RESERVE_DESCRIPTION))

    def test_a_flagged_spans_status_description_quoted_from_the_overview_is_kept(self):
        quotes = output_dict(finding(evidence=[evidence(RESERVE), evidence(RESERVE, "status_description", quote="rejected quantity 0")]))
        attempt = self.run_attempt(submit(quotes))  # no tool call at all
        self.assertEqual((attempt.outcome, attempt.grounding_report), ("findings", ()))
        self.assertEqual([(f.claim_type, f.priority) for f in attempt.findings], [("observed_failure", "HIGH")])

    def test_a_quote_the_overview_did_not_show_is_quote_mismatch(self):
        quotes = output_dict(finding(evidence=[evidence(RESERVE, "status_description", quote="rejected quantity 5")]))
        attempt = self.run_attempt(submit(quotes))
        self.assertEqual(attempt.grounding_report, (entry("quote_mismatch", kept=False),))

    def test_an_overview_spans_payload_without_get_span_is_quote_mismatch(self):
        quotes = output_dict(finding(evidence=[evidence(RESERVE), evidence(RESERVE, "input_payload", quote='"quantity":0')]))
        attempt = self.run_attempt(submit(quotes))
        self.assertEqual((attempt.outcome, attempt.grounding_report), ("insufficient_evidence", (entry("quote_mismatch", kept=False),)))
        # The same quote once get_span returned the payload is kept.
        attempt = self.run_attempt(turn(fetch("g", RESERVE)), submit(quotes))
        self.assertEqual((attempt.outcome, attempt.grounding_report), ("findings", ()))

    def test_a_span_neither_the_overview_nor_a_tool_showed_is_unseen_span(self):
        cases = {
            "suspect": finding(suspicious_span_id=sid(CACHE[0])),
            "evidence": finding(evidence=[evidence(RESERVE), evidence(CACHE[1])]),
        }
        for name, candidate in cases.items():
            with self.subTest(name):
                attempt = self.run_attempt(turn(fetch("g", RESERVE)), submit(output_dict(candidate)))
                self.assertEqual((attempt.outcome, attempt.findings), ("insufficient_evidence", ()))
                self.assertEqual(attempt.grounding_report, (entry("unseen_span", kept=False),))

    def test_a_relation_to_an_unseen_span_is_dropped_and_the_finding_kept(self):
        edge = {"kind": "parent_of", "from_span_id": sid(AGENT), "to_span_id": sid(CACHE[2])}
        attempt = self.run_attempt(turn(fetch("g", RESERVE)), submit(output_dict(finding(relations=[edge]))))
        self.assertEqual((attempt.outcome, attempt.findings[0].relations), ("findings", ()))
        self.assertEqual(attempt.grounding_report, (entry("relation_dropped", kept=True),))

    def test_a_failed_tool_call_shows_the_model_nothing(self):
        # get_span on a span that does not exist is an error result; the ledger has only the overview.
        attempt, traced = self.run_traced(
            turn(call("x", "get_span", span_id=MISSING, fields=["status"], offset=None)),
            submit(output_dict(finding(suspicious_span_id=sid(CACHE[0])))),
        )
        self.assertEqual(attempt.tool_calls, 1)
        self.assertEqual([c.tool for c in traced.ledger.calls], ["overview"])
        self.assertEqual(attempt.grounding_report, (entry("unseen_span", kept=False),))


class FailedToolTraceTests(AgentCase):
    """TOOL-03's shape: the plan asks for quantity 0, the reserve call fails, the run fails."""

    def observed_failure(self, tool_results):
        """An observed failure on the reserve span, quoting what `get_span` returned for it."""
        result = tool_results["g"]
        (version,) = result["versions"]
        self.assertEqual(version["status"]["error_type"], "ToolError")
        self.assertIn('"quantity":0', payload(result, "input_payload"))
        self.assertIn("ToolError during span-5", payload(result, "error_payload"))
        return output_dict(
            finding(
                evidence=[
                    evidence(RESERVE),
                    evidence(RESERVE, "error_type", quote="ToolError"),
                    evidence(RESERVE, "input_payload", quote='"quantity":0'),
                    evidence(RESERVE, "error_payload", quote="ToolError during span-5"),
                    evidence(RESERVE, "event", event_index=0, quote="exception"),
                    evidence(RESERVE, "attribute", key="debugger.step", quote="reserve"),
                ]
            )
        )

    def test_e1_shape_the_failing_tool_span_is_kept_as_a_high_observed_failure(self):
        attempt = self.run_attempt(turn(list_all()), turn(fetch("g", RESERVE)), submit_with(self.observed_failure))
        self.assertEqual((attempt.status, attempt.outcome, attempt.has_failure_findings), ("completed", "findings", True))
        (kept,) = attempt.findings
        self.assertEqual((kept.suspicious_span_id, kept.claim_type, kept.priority), (sid(RESERVE), "observed_failure", "HIGH"))
        self.assertEqual(len(kept.evidence), 6)
        self.assertEqual(attempt.grounding_report, ())
        self.assertEqual(attempt.limitations, ())
        self.assertEqual((attempt.turns, attempt.tool_calls), (3, 2))

    def test_over_long_prose_is_trimmed_and_the_grounded_finding_kept(self):
        def long_notes(tool_results):
            out = self.observed_failure(tool_results)
            out["findings"][0]["limitations"] = ["n" * 400, "ok", "third", "fourth"]
            out["findings"][0]["explanation"] = "e" * 700
            out["limitations"] = ["top " * 100]
            return out

        attempt = self.run_attempt(turn(list_all()), turn(fetch("g", RESERVE)), submit_with(long_notes))
        self.assertEqual((attempt.status, attempt.outcome), ("completed", "findings"))
        (kept,) = attempt.findings
        self.assertEqual((kept.claim_type, kept.priority, len(kept.evidence)), ("observed_failure", "HIGH", 6))
        self.assertEqual(len(kept.explanation), 600)
        self.assertEqual(kept.limitations, ("n" * 299 + "…", "ok", "third"))
        self.assertEqual(
            attempt.trimmed_fields,
            ("limitations.0", "findings.0.explanation", "findings.0.limitations", "findings.0.limitations.0"),
        )
        self.assertEqual(attempt.grounding_report, ())  # trimmed_text is attempt-level, not per claim

    def test_nothing_trimmed_records_no_paths(self):
        attempt = self.run_attempt(turn(list_all()), turn(fetch("g", RESERVE)), submit_with(self.observed_failure))
        self.assertEqual(attempt.trimmed_fields, ())

    def test_a_true_claim_quoting_the_payload_of_a_span_only_the_overview_showed_is_quote_mismatch(self):
        # The plan's output really holds "quantity":0, and the overview names the plan span, so it is
        # seen; but no tool returned its output. The model only fetched the reserve span.
        self.assertIn('"quantity":0', PLAN_OUTPUT)
        cites_the_plan = output_dict(
            finding(
                category="other",
                claim_type="inconsistency",
                suspicious_span_id=sid(RESERVE),
                evidence=[
                    evidence(PLAN, "output_payload", quote='"quantity":0'),
                    evidence(RESERVE, "input_payload", quote='"quantity":0'),
                ],
            )
        )
        attempt = self.run_attempt(turn(fetch("g", RESERVE)), submit(cites_the_plan))
        self.assertEqual((attempt.status, attempt.outcome, attempt.findings), ("completed", "insufficient_evidence", ()))
        self.assertEqual(attempt.grounding_report, (entry("quote_mismatch", kept=False),))
        self.assertEqual((attempt.candidate_count, attempt.has_failure_findings), (1, False))

        # The same submit after the plan span was fetched too is kept.
        attempt = self.run_attempt(turn(fetch("g", RESERVE), fetch("p", PLAN)), submit(cites_the_plan))
        self.assertEqual((attempt.outcome, attempt.grounding_report), ("findings", ()))
        self.assertEqual([f.priority for f in attempt.findings], ["HIGH"])

    def test_a_span_that_is_not_in_the_trace_is_unknown_span(self):
        attempt = self.run_attempt(turn(fetch("g", RESERVE)), submit(output_dict(finding(evidence=[evidence(15)]))))
        self.assertEqual((attempt.outcome, attempt.findings), ("insufficient_evidence", ()))
        self.assertEqual(attempt.grounding_report, (entry("unknown_span", kept=False),))

    def test_a_span_seen_only_in_a_list_cannot_be_quoted_from_its_payload(self):
        # list_spans returned the plan row, so it is seen; its output was never fetched.
        quotes_the_plan = output_dict(
            finding(
                category="other",
                claim_type="inconsistency",
                evidence=[
                    evidence(PLAN, "output_payload", quote='"quantity":0'),
                    evidence(RESERVE, "input_payload", quote='"quantity":0'),
                ],
            )
        )
        attempt = self.run_attempt(turn(list_all(), fetch("g", RESERVE)), submit(quotes_the_plan))
        self.assertEqual((attempt.outcome, attempt.findings), ("insufficient_evidence", ()))
        self.assertEqual(attempt.grounding_report, (entry("quote_mismatch", kept=False),))

    def test_kept_and_rejected_candidates_are_reported_by_index(self):
        attempt = self.run_attempt(
            turn(fetch("g", RESERVE), fetch("r", ROOT)),
            submit(
                output_dict(
                    finding(evidence=[evidence(PLAN)], suspicious_span_id=sid(PLAN)),  # 0: seen in the overview, status OK
                    finding(),  # 1: kept
                    finding(  # 2: kept, capped
                        category="telemetry_incomplete",
                        claim_type="completeness",
                        suspicious_span_id=None,
                        priority="MEDIUM",
                        evidence=[evidence(ROOT)],
                    ),
                    finding(evidence=[evidence(RESERVE, "error_type", quote="TimeoutError")]),  # 3: not what was returned
                )
            ),
        )
        self.assertEqual((attempt.outcome, attempt.candidate_count), ("findings", 4))
        self.assertEqual(
            [(f.candidate_index, f.claim_type, f.priority) for f in attempt.findings],
            [(1, "observed_failure", "HIGH"), (2, "completeness", "LOW")],
        )
        self.assertEqual(
            attempt.grounding_report,
            (
                entry("no_failure_evidence", kept=False, index=0),
                entry("clamped_claim_priority", kept=True, index=2),
                entry("quote_mismatch", kept=False, index=3),
            ),
        )

    def test_a_metadata_only_trace_gets_the_payload_limitation_when_no_finding_is_kept(self):
        self.traces = InMemoryTraceStore(content_hash)
        self.traces.insert_spans(failed_tool_trace(payloads=False))
        attempt = self.run_attempt(turn(fetch("g", RESERVE, ["status"])), submit(output_dict()))
        self.assertEqual((attempt.outcome, attempt.limitations), ("no_issue_found", (PAYLOAD_LIMITATION,)))
        attempt = self.run_attempt(turn(fetch("g", RESERVE, ["status"])), submit(ABSTAIN))
        self.assertEqual(
            (attempt.outcome, attempt.limitations),
            ("insufficient_evidence", ("Nothing read supports a finding.", PAYLOAD_LIMITATION)),
        )

        # With payloads recorded the same verdict carries no such limitation.
        self.traces = InMemoryTraceStore(content_hash)
        self.traces.insert_spans(failed_tool_trace())
        attempt = self.run_attempt(turn(fetch("g", RESERVE, ["status"])), submit(output_dict()))
        self.assertEqual((attempt.outcome, attempt.limitations), ("no_issue_found", ()))


class RecoveredRetryTests(AgentCase):
    """TOOL-07's shape: pay attempt 1 fails, attempt 2 succeeds, the run succeeds."""

    records = staticmethod(lambda: retry_trace("ERROR", "OK"))

    def assert_recovered_low(self, attempt):
        self.assertEqual((attempt.status, attempt.outcome), ("completed", "findings"))
        (kept,) = attempt.findings
        self.assertEqual(
            (kept.suspicious_span_id, kept.claim_type, kept.category, kept.priority),
            (sid(PAY_1), "recovered_failure", "recovered_retry", "LOW"),
        )
        self.assertEqual(attempt.grounding_report, (entry("clamped_recovered_retry", kept=True),))
        self.assertFalse(attempt.has_failure_findings)  # a recovered retry is not a failure
        self.assertNotIn("HIGH", [f.priority for f in attempt.findings])

    def test_e2_shape_a_high_failure_on_the_recovered_attempt_becomes_low(self):
        high = output_dict(finding(suspicious_span_id=sid(PAY_1), evidence=[evidence(PAY_1)]))
        attempt = self.run_attempt(turn(fetch("a", PAY_1), fetch("b", PAY_2)), submit(high))
        self.assert_recovered_low(attempt)

    def test_the_clamp_does_not_depend_on_the_model_reading_the_retry(self):
        high = output_dict(finding(suspicious_span_id=sid(PAY_1), evidence=[evidence(PAY_1)]))
        attempt = self.run_attempt(turn(fetch("a", PAY_1)), submit(high))  # attempt 2 never fetched
        self.assert_recovered_low(attempt)

    def test_a_recovered_failure_the_model_proposes_as_medium_is_capped_low(self):
        proposed = output_dict(
            finding(
                category="recovered_retry",
                claim_type="recovered_failure",
                suspicious_span_id=sid(PAY_1),
                priority="MEDIUM",
                evidence=[evidence(PAY_1)],
                relations=[{"kind": "retry_of", "from_span_id": sid(PAY_2), "to_span_id": sid(PAY_1)}],
            )
        )
        attempt = self.run_attempt(turn(fetch("a", PAY_1), fetch("b", PAY_2)), submit(proposed))
        (kept,) = attempt.findings
        self.assertEqual((kept.claim_type, kept.priority), ("recovered_failure", "LOW"))
        self.assertEqual({item.kept for item in attempt.grounding_report}, {True})
        self.assertFalse(attempt.has_failure_findings)


class NoProviderCallTests(AgentCase):
    def assert_never_ran(self, attempt):
        self.assertEqual(self.provider.requests, [])
        self.assertEqual(self.attempts.statuses, ["pending", "failed"])  # never running
        self.assertEqual((attempt.provider_calls, attempt.turns, attempt.tool_calls), (0, 0, 0))
        self.assertIsNone(attempt.started_at)

    def test_an_unknown_trace_and_another_projects_trace_are_trace_not_found(self):
        for project, trace_id in ((PROJECT_A, TRACE_2), (PROJECT_B, TRACE_1)):
            with self.subTest(project=project, trace_id=trace_id):
                self.attempts = RecordingAttemptStore()
                attempt = self.run_attempt(project=project, trace_id=trace_id)
                self.assert_failed(attempt, "trace_not_found", "")
                self.assert_never_ran(attempt)

    def test_more_spans_than_the_index_accepts_is_input_too_large(self):
        attempt = self.run_attempt(max_spans=4)  # the trace has 5
        self.assert_failed(attempt, "input_too_large", "spans=5,max=4")
        self.assert_never_ran(attempt)

    def test_a_trace_at_the_limit_runs(self):
        attempt = self.run_attempt(submit(ABSTAIN), max_spans=5)
        self.assertEqual(attempt.status, "completed")


class LoopFailureTests(AgentCase):
    def test_submit_arguments_of_the_wrong_shape_are_invalid_output(self):
        cases = {
            "wrong shape": ({"answer": "no issue"}, "schema_mismatch:schema_version:missing,verdict:missing,*:extra_forbidden"),
            "verdict and findings disagree": (output_dict(finding(), verdict="no_issue_found"), "schema_mismatch:$:value_error"),
            "a quote over the limit": (
                output_dict(finding(evidence=[{"span_id": sid(RESERVE), "field": "input_payload", "quote": "q" * 201}])),
                "schema_mismatch:findings.0.evidence.0.quote:string_too_long,findings.0.evidence:too_short",
            ),
            "a span id that is not 16 hex characters": (
                output_dict(finding(evidence=[{"span_id": "reserve", "field": "status_code"}])),
                "schema_mismatch:findings.0.evidence.0.span_id:string_pattern_mismatch,findings.0.evidence:too_short",
            ),
            "a list": ([], "not_an_object"),
        }  # fmt: skip
        for name, (args, detail) in cases.items():
            with self.subTest(name):
                attempt = self.run_attempt(turn(fetch("g", RESERVE), usage=Usage(input=900, output=40)), submit(args))
                self.assert_failed(attempt, "invalid_output", detail)
                self.assertEqual(len(self.provider.requests), 2)  # no repair call
                self.assertEqual((attempt.turns, attempt.tool_calls, attempt.input_tokens), (2, 1, 900))  # it still cost this

    def test_a_forced_submit_without_a_submit_call_is_invalid_output(self):
        attempt = self.run_attempt(said(MODEL_TEXT), said(MODEL_TEXT), said(MODEL_TEXT))
        self.assert_failed(attempt, "invalid_output", "no_submit_call")
        self.assertEqual((attempt.forced_submit, attempt.forced_reason, attempt.turns), (True, "end_turn", 3))
        self.assertNotIn("planner is to blame", attempt.model_dump_json())

    def test_context_exceeded_fails_the_attempt_with_no_forced_submit(self):
        too_long = StepResponse((), "context_exceeded")
        for name, script, turns, tool_calls in (
            ("first turn", [too_long], 1, 0),
            ("after a tool turn", [turn(fetch("g", RESERVE)), too_long], 2, 1),
        ):
            with self.subTest(name):
                attempt = self.run_attempt(*script)
                self.assert_failed(attempt, "context_exceeded", "")
                self.assertEqual((attempt.turns, attempt.tool_calls), (turns, tool_calls))
                self.assertEqual((attempt.forced_submit, attempt.forced_reason), (False, None))
                self.assertEqual(len(self.provider.requests), turns)  # nothing was sent after it

    def test_context_exceeded_on_the_forced_submit_is_context_exceeded(self):
        attempt = self.run_attempt(
            turn(fetch("g", RESERVE)), StepResponse((), "context_exceeded"), budgets=Budgets(max_turns=2)
        )
        self.assert_failed(attempt, "context_exceeded", "")
        self.assertEqual((attempt.forced_submit, attempt.forced_reason), (True, "turns"))

    def test_every_provider_error_kind_fails_with_the_kind_and_no_provider_text(self):
        for kind, calls in (("timeout", 2), ("rate_limited", 2), ("unavailable", 2), ("auth", 1), ("bad_response", 1)):
            with self.subTest(kind):
                error = ProviderError(kind, PROVIDER_TEXT)
                attempt = self.run_attempt(error, error)
                self.assert_failed(attempt, "provider_error", kind)
                self.assertEqual((attempt.provider_calls, attempt.turns), (calls, 0))  # transient kinds are retried once
                self.assertEqual(len(self.provider.requests), calls)
                stored = attempt.model_dump_json()
                self.assertNotIn("quota exceeded", stored)
                self.assertNotIn("sk-synthetic-secret-value", stored)

    def test_a_provider_error_after_evidence_was_read_stores_no_finding(self):
        attempt = self.run_attempt(turn(fetch("g", RESERVE)), ProviderError("auth", PROVIDER_TEXT))
        self.assert_failed(attempt, "provider_error", "auth")
        self.assertEqual((attempt.turns, attempt.tool_calls, attempt.provider_calls), (1, 1, 2))
        self.assertEqual(self.attempts.statuses, ["pending", "running", "failed"])

    def test_a_refusal_is_provider_refused(self):
        attempt = self.run_attempt(turn(fetch("g", RESERVE)), StepResponse((Text(MODEL_TEXT),), "refused"))
        self.assert_failed(attempt, "provider_refused", "")
        self.assertEqual((attempt.turns, attempt.tool_calls), (2, 1))
        self.assertNotIn("planner is to blame", attempt.model_dump_json())


class InternalErrorTests(AgentCase):
    SECRET = "boom: password=hunter2"

    def assert_internal(self, attempt, step):
        self.assert_failed(attempt, "internal_error", step)
        self.assertNotIn("hunter2", attempt.model_dump_json())

    def test_a_trace_store_that_raises(self):
        class BrokenStore:
            def get_trace(inner, project_id, trace_id):
                raise RuntimeError(self.SECRET)

        attempt = self.run_attempt(traces=BrokenStore())
        self.assert_internal(attempt, "load_failed")
        self.assertEqual(self.provider.requests, [])

    def test_an_index_or_overview_that_raises(self):
        for name, step in (("TraceIndex", "index_failed"), ("build_overview", "triage_failed")):
            with self.subTest(name), mock.patch.object(engine_agent, name, side_effect=RuntimeError(self.SECRET)):
                if name == "TraceIndex":
                    engine_agent.TraceIndex.from_trace.side_effect = RuntimeError(self.SECRET)
                attempt = self.run_attempt()
                self.assert_internal(attempt, step)
                self.assertEqual(self.provider.requests, [])

    def test_a_provider_that_raises_something_else(self):
        def crash(messages):
            raise RuntimeError(self.SECRET)

        attempt = self.run_attempt(turn(fetch("g", RESERVE)), crash)
        self.assert_internal(attempt, "loop_failed")
        self.assertEqual(self.attempts.statuses, ["pending", "running", "failed"])

    def test_grounding_that_raises_stores_no_finding(self):
        with mock.patch.object(engine_agent.grounding, "ground", side_effect=RuntimeError(self.SECRET)):
            attempt = self.run_attempt(turn(fetch("g", RESERVE)), submit(output_dict(finding())))
        self.assert_internal(attempt, "grounding_failed")
        self.assertEqual((attempt.turns, attempt.tool_calls, attempt.candidate_count), (2, 1, 1))


class PersistenceTests(AgentCase):
    """What the engine hands the attempt store: the pending attempt first, then one final write
    with the attempt, the step log and the evidence ledger (`investigator-agent.md` §11)."""

    def engine(self, *script, **options):
        self.provider = ScriptedToolLoopProvider(script)
        return AgentInvestigator(self.traces, self.provider, self.attempts, Budgets(), self.clock, **options)

    def grounded_run(self):
        quoted = finding(evidence=[evidence(RESERVE), evidence(RESERVE, "input_payload", quote='"quantity":0')])
        return self.run_attempt(turn(fetch("g", RESERVE), list_all()), submit(output_dict(quoted)))

    def test_create_stores_a_pending_attempt_and_calls_nothing(self):
        engine = self.engine(submit(ABSTAIN))
        pending = engine.create(PROJECT_A, TRACE_1)
        self.assertEqual((pending.status, pending.mode, pending.started_at), ("pending", "bounded_read_only", None))
        self.assertEqual((pending.provider_name, pending.prompt_version), ("stub-scripted-loop", "agent-v8"))
        self.assertEqual(self.attempts.get(pending.attempt_id), pending)
        self.assertEqual((self.provider.requests, self.attempts.statuses), ([], ["pending"]))

    def test_run_takes_the_pending_attempt_to_its_end_under_the_same_id(self):
        engine = self.engine(submit(ABSTAIN))
        pending = engine.create(PROJECT_A, TRACE_1)
        done = engine.run(pending)
        self.assertEqual((done.attempt_id, done.created_at), (pending.attempt_id, pending.created_at))
        self.assertEqual((done.status, done.outcome), ("completed", "insufficient_evidence"))
        self.assertEqual(self.attempts.get(pending.attempt_id), done)
        self.assertEqual(self.attempts.statuses, ["pending", "running", "completed"])

    def test_a_trace_that_is_gone_when_the_attempt_runs_is_trace_not_found(self):
        engine = self.engine(submit(ABSTAIN))
        pending = engine.create(PROJECT_A, TRACE_2)
        self.assert_failed(engine.run(pending), "trace_not_found", "")
        self.assertEqual(self.provider.requests, [])

    def test_a_completed_attempt_is_stored_with_its_steps_and_its_ledger(self):
        attempt = self.grounded_run()
        steps = self.attempts.steps(attempt.attempt_id)
        self.assertEqual(
            [(step.kind, step.tool, step.call_id, step.call_no) for step in steps],
            [("model", None, None, None), ("tool", "get_span", "g", 1), ("tool", "list_spans", "l", 2),
             ("model", None, None, None), ("submit", "submit_findings", "s", None)],
        )
        ledger = self.attempts.ledgers[attempt.attempt_id]
        self.assertTrue(ledger)
        self.assertLessEqual({entry.call_no for entry in ledger}, {1, 2})  # every text belongs to a stored step
        self.assertTrue(any('"quantity":0' in entry.text for entry in ledger))

    def test_the_names_of_cited_spans_are_kept_with_the_attempt(self):
        cited = finding(
            evidence=[evidence(RESERVE), evidence(PLAN, "output_payload", quote='"quantity":0')],
            relations=[{"kind": "parent_of", "from_span_id": sid(AGENT), "to_span_id": sid(RESERVE)}],
        )
        attempt = self.run_attempt(turn(fetch("g", RESERVE), fetch("p", PLAN), fetch("a", AGENT)), submit(output_dict(cited)))
        self.assertEqual(attempt.outcome, "findings", attempt.grounding_report)
        self.assertEqual(attempt.span_names, {sid(RESERVE): "span-5", sid(PLAN): "controlled.plan", sid(AGENT): "span-2"})

    def test_a_rejected_candidate_adds_no_span_name(self):
        attempt = self.run_attempt(turn(fetch("g", RESERVE)), submit(output_dict(finding(suspicious_span_id=MISSING, evidence=[evidence(99)]))))
        self.assertEqual((attempt.outcome, attempt.span_names), ("insufficient_evidence", {}))

    def test_a_failed_attempt_keeps_its_steps_and_no_ledger(self):
        attempt = self.run_attempt(turn(fetch("g", RESERVE)), ProviderError("auth", PROVIDER_TEXT))
        self.assert_failed(attempt, "provider_error", "auth")
        steps = self.attempts.steps(attempt.attempt_id)
        self.assertEqual([(step.kind, step.tool) for step in steps], [("model", None), ("tool", "get_span")])
        self.assertEqual(self.attempts.ledgers[attempt.attempt_id], ())

    def test_an_attempt_that_never_reached_the_loop_has_no_steps(self):
        attempt = self.run_attempt(trace_id=TRACE_2)
        self.assertEqual((self.attempts.steps(attempt.attempt_id), self.attempts.ledgers), ([], {}))

    def test_cache_token_counts_are_summed_over_the_turns(self):
        attempt = self.run_attempt(
            turn(fetch("g", RESERVE), usage=Usage(100, 10, 40, 60)),
            submit(ABSTAIN).__class__(submit(ABSTAIN).blocks, "tool_use", Usage(200, 20, 160, 5)),
        )
        self.assertEqual(
            (attempt.input_tokens, attempt.output_tokens, attempt.cache_read_tokens, attempt.cache_write_tokens),
            (300, 30, 200, 65),
        )

    def test_a_final_write_that_fails_is_internal_error_persist_failed_with_no_finding(self):
        with mock.patch.object(self.attempts, "finish", side_effect=OSError(InternalErrorTests.SECRET)):
            attempt = self.run_attempt(turn(fetch("g", RESERVE)), submit(output_dict(finding())))
        self.assertEqual((attempt.status, attempt.failure_code, attempt.failure_detail), ("failed", "internal_error", "persist_failed"))
        self.assertEqual((attempt.outcome, attempt.findings), (None, ()))
        self.assertNotIn("hunter2", attempt.model_dump_json())
        self.assertEqual(self.attempts.statuses, ["pending", "running", "failed"])

    def test_a_step_log_that_cannot_be_written_still_records_the_failure(self):
        with mock.patch.object(self.attempts, "finish", side_effect=OSError(InternalErrorTests.SECRET)):
            attempt = self.run_attempt(turn(fetch("g", RESERVE)), ProviderError("auth", PROVIDER_TEXT))
        self.assertEqual((attempt.status, attempt.failure_code, attempt.failure_detail), ("failed", "internal_error", "persist_failed"))
        self.assertEqual(self.attempts.get(attempt.attempt_id).status, "failed")


if __name__ == "__main__":
    unittest.main()
