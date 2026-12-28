"""Retries nothing recorded: the basis `same_input` (`docs/proposals/investigator.md` §4).

`ConditionTests` has one test per condition, each with the trace that groups
and the one that does not. `UseTests` checks that triage, the snapshot,
grounding and the run read agree. `AutomaticRunTests` reads real spans of
`examples/auto_traced_agent`, traced by the SDK's `init()` alone.
"""

import json
import unittest
from pathlib import Path

from agent_debugger_api.contracts import PayloadState
from agent_debugger_api.contracts.fakes import InMemoryTraceStore
from agent_debugger_api.investigator.eval.scenarios import load_fixture
from agent_debugger_api.investigator.grounding import GroundingReportEntry, LedgerEvidence, ground
from agent_debugger_api.investigator.ledger import Ledger
from agent_debugger_api.investigator.snapshot import build_snapshot
from agent_debugger_api.investigator.tools import SPAN_FIELDS, ToolContext, run_tool
from agent_debugger_api.investigator.trace_index import TraceIndex
from agent_debugger_api.investigator.triage import build_overview
from agent_debugger_api.trace_writer.content_hash import content_hash
from agent_debugger_api.traces.read_views import run_from_tree
from agent_debugger_api.traces.reconstruction import reconstruct
from tests.contracts.factories import TRACE_1
from tests.investigator.factories import (
    PAY_1,
    PAY_2,
    captured,
    error_span,
    evidence,
    finding,
    output,
    read,
    retry_trace,
    sid,
    snapshot_of,
    span,
)
from tests.investigator.synthetic import reordered

FIXTURES = Path(__file__).resolve().parents[3] / "scripts" / "fixtures"
RUN, A, B, C, D = 1, 2, 3, 4, 5
ORDER_1, ORDER_2 = '{"order_id":"ORD-1"}', '{"order_id":"ORD-2"}'


def call(number, status="OK", start=0, *, parent=RUN, text=ORDER_1, duration=5, **more):
    """A refund call as init() records one: no attempt, no retry_of."""
    make = error_span if status == "ERROR" else span
    fields = {"span_name": "issue_refund", "status_code": status, **captured(input=text), **more}
    return make(number, parent, start=start, duration=duration, **fields)


def index_of(*calls) -> TraceIndex:
    return TraceIndex.from_trace(read(span(RUN, duration=1000, operation_type="run"), *calls))


def groups(*calls):
    return [(g.span_ids, g.outcome, g.basis) for g in index_of(*calls).retry_groups]


def group(outcome, *numbers):
    return (tuple(sid(n) for n in numbers), outcome, "same_input")


RECOVERED = [group("recovered", A, B)]


class ConditionTests(unittest.TestCase):
    def pair(self, first=None, second=None, **both):
        """A failed call and the same call again, OK, with the given fields changed."""
        return groups(call(A, "ERROR", 0, **{**both, **(first or {})}), call(B, "OK", 10, **{**both, **(second or {})}))

    def test_a_failed_call_and_the_same_call_again(self):
        self.assertEqual(self.pair(), RECOVERED)
        (found,) = index_of(call(A, "ERROR", 0), call(B, "OK", 10)).retry_groups
        self.assertTrue(found.inferred)
        self.assertIsNone(found.step)

    def test_only_tool_model_and_retrieval_calls(self):
        for kind in ("tool", "model", "retrieval"):
            with self.subTest(kind):
                self.assertEqual(self.pair(operation_type=kind), RECOVERED)
        for kind in ("run", "agent", "api", "state", "custom"):
            with self.subTest(kind):
                self.assertEqual(self.pair(operation_type=kind), [])
        self.assertEqual(self.pair(second={"operation_type": "model"}), [])

    def test_same_span_name(self):
        self.assertEqual(self.pair(second={"span_name": "issue_refund_v2"}), [])

    def test_the_same_input_two_orders_are_two_calls(self):
        self.assertEqual(self.pair(second={"text": ORDER_2}), [])
        index = index_of(call(A, "ERROR", 0), call(B, "OK", 10, text=ORDER_2))
        self.assertEqual([row.kind for row in build_overview(index).flagged], ["originating_error"])

    def test_the_input_is_not_empty(self):
        for text in ("", "  "):
            with self.subTest(text):
                self.assertEqual(self.pair(text=text), [])
        self.assertEqual(self.pair(text="{}"), RECOVERED)  # a call without arguments is still that call

    def test_the_input_state_is_captured(self):
        for state in ("redacted", "truncated"):
            with self.subTest(state):
                self.assertEqual(self.pair(input_state=state), [])
                self.assertEqual(self.pair(second={"input_state": state}), [])
        for state in ("disabled", "unavailable"):
            with self.subTest(state):
                self.assertEqual(self.pair(text="", input_state=state), [])

    def test_no_recorded_attempt_number(self):
        self.assertEqual(self.pair(first={"attempt": 1}, second={"attempt": 2}), [])
        self.assertEqual(self.pair(second={"attempt": 2}), [])

    def test_no_recorded_retry_link(self):
        missing = "f" * 16
        self.assertEqual(self.pair(second={"retry_of_span_id": missing}), [])
        # A link inside the trace gives the recorded group, and only that one.
        self.assertEqual(
            self.pair(second={"retry_of_span_id": sid(A)}), [((sid(A), sid(B)), "recovered", "retry_of")]
        )

    def test_a_span_of_a_recorded_group_is_not_grouped_again(self):
        # A (no fields of its own) is the target of B's link; C is the same call once more.
        found = groups(call(A, "ERROR", 0), call(B, "ERROR", 10, retry_of_span_id=sid(A)), call(C, "OK", 20))
        self.assertEqual(found, [((sid(A), sid(B)), "exhausted", "retry_of")])

    def test_no_conflicting_versions(self):
        first, second = call(A, "ERROR", 0), call(B, "OK", 10)
        self.assertEqual(groups(first, second, call(B, "OK", 10, status_description="other version")), [])
        self.assertEqual(groups(first, second, call(A, "ERROR", 0, error_type="Other")), [])

    def test_the_next_attempt_starts_at_or_after_the_end(self):
        self.assertEqual(groups(call(A, "ERROR", 0, duration=5), call(B, "OK", 5)), RECOVERED)
        self.assertEqual(groups(call(A, "ERROR", 0, duration=5), call(B, "OK", 4)), [])

    def test_parallel_identical_calls_are_not_retries(self):
        self.assertEqual(groups(call(A, "ERROR", 0), call(B, "OK", 0)), [])
        self.assertEqual(groups(call(A, "ERROR", 0), call(B, "ERROR", 1)), [])
        # Which of the two did C repeat? Not recorded, so neither failure is called recovered.
        self.assertEqual(groups(call(A, "ERROR", 0), call(B, "ERROR", 1), call(C, "OK", 20)), [])
        # B, C and D follow one another, but all of them run while A does.
        self.assertEqual(
            groups(call(A, "ERROR", 0, duration=100), call(B, "ERROR", 11), call(C, "ERROR", 20), call(D, "OK", 30)), []
        )

    def test_parallel_calls_end_the_group_before_them(self):
        parallel = (call(C, "OK", 20), call(D, "ERROR", 21))
        self.assertEqual(groups(call(A, "ERROR", 0), call(B, "ERROR", 10), *parallel), [group("exhausted", A, B)])
        self.assertEqual(groups(call(A, "ERROR", 0), *parallel, call(B, "OK", 40)), [])

    def test_two_calls_with_the_same_start_and_end_have_no_order(self):
        self.assertEqual(groups(call(A, "ERROR", 3, duration=0), call(B, "OK", 3, duration=0)), [])
        # Zero-length calls at different times do have one.
        self.assertEqual(groups(call(A, "ERROR", 3, duration=0), call(B, "OK", 4, duration=0)), RECOVERED)
        # So do calls that share only the start: A ended when B began, whatever their IDs sort like.
        self.assertEqual(
            groups(call(B, "ERROR", 3, duration=0), call(A, "OK", 3, duration=5)), [group("recovered", B, A)]
        )

    def test_a_retry_below_another_parent(self):
        # LangGraph puts each attempt under its own "tools" node.
        nodes = [span(n, RUN, start=s, duration=8, operation_type="custom", span_name="tools") for n, s in ((20, 0), (21, 10))]
        found = groups(*nodes, call(A, "ERROR", 1, parent=20), call(B, "OK", 11, parent=21))
        self.assertEqual(found, RECOVERED)


class SequenceTests(unittest.TestCase):
    def sequence(self, *statuses):
        return groups(*(call(A + i, status, i * 10) for i, status in enumerate(statuses)))

    def test_error_error_ok(self):
        self.assertEqual(self.sequence("ERROR", "ERROR", "OK"), [group("recovered", A, B, C)])

    def test_error_ok_error_leaves_the_last_error_unrecovered(self):
        self.assertEqual(self.sequence("ERROR", "OK", "ERROR"), RECOVERED)
        index = index_of(call(A, "ERROR", 0), call(B, "OK", 10), call(C, "ERROR", 20))
        rows = build_overview(index).flagged
        self.assertEqual([(row.kind, row.span_id) for row in rows], [("originating_error", sid(C)), ("retry_recovered", sid(A))])

    def test_error_ok_error_ok_is_two_groups(self):
        self.assertEqual(self.sequence("ERROR", "OK", "ERROR", "OK"), [*RECOVERED, group("recovered", C, D)])

    def test_the_group_ends_at_the_first_ok(self):
        self.assertEqual(self.sequence("ERROR", "OK", "OK"), RECOVERED)

    def test_all_failed_is_exhausted(self):
        self.assertEqual(self.sequence("ERROR", "ERROR"), [group("exhausted", A, B)])
        self.assertEqual(self.sequence("ERROR", "ERROR", "ERROR"), [group("exhausted", A, B, C)])

    def test_one_failure_alone_is_no_group(self):
        self.assertEqual(self.sequence("ERROR"), [])
        self.assertEqual(self.sequence("OK", "ERROR"), [])

    def test_repeated_successful_calls_are_no_group(self):
        self.assertEqual(self.sequence("OK", "OK", "OK"), [])

    def test_unset_is_neither_a_failure_nor_a_recovery(self):
        self.assertEqual(self.sequence("ERROR", "UNSET"), [])
        self.assertEqual(self.sequence("ERROR", "UNSET", "OK"), [group("recovered", A, C)])

    def test_the_order_spans_arrive_in_does_not_matter(self):
        calls = [call(A, "ERROR", 0), call(B, "ERROR", 10), call(C, "OK", 20), call(D, "ERROR", 30)]
        trace = read(span(RUN, duration=1000, operation_type="run"), *calls)
        expected = TraceIndex.from_trace(trace).retry_groups
        for seed in range(5):
            self.assertEqual(TraceIndex.from_trace(reordered(trace, seed)).retry_groups, expected)


SAID_ERROR = '{"error": "still failing"}'
WRAPPED_ERROR = json.dumps({"type": "tool", "data": {"content": SAID_ERROR, "status": "success"}})
WRAPPED_OK = json.dumps({"type": "tool", "data": {"content": '{"refunded": 75}', "status": "success"}})


def said(number, start, text=SAID_ERROR, **more):
    """The refund call once more: it ended OK, and its output reports an error."""
    return call(number, "OK", start, output_state="captured", output_payload=text, **more)


class ReportedErrorTests(unittest.TestCase):
    """An OK attempt whose output reports an error did not succeed."""

    def rows(self, *calls):
        return [(row.kind, row.span_id) for row in build_overview(index_of(*calls)).flagged]

    def test_it_does_not_recover_the_group_and_both_spans_are_flagged(self):
        for text in (SAID_ERROR, WRAPPED_ERROR, '{"success": false}', '{"status": "failed"}'):
            with self.subTest(text):
                calls = (call(A, "ERROR", 0), said(B, 10, text))
                self.assertEqual(groups(*calls), [group("exhausted", A, B)])
                self.assertEqual(self.rows(*calls), [("retry_exhausted", sid(A)), ("silent", sid(B))])
                self.assertFalse(view(*calls)["recorded_recovered_retry"])

    def test_the_rows_say_what_happened(self):
        error, silent = build_overview(index_of(call(A, "ERROR", 0), said(B, 10))).flagged
        line = error.to_line()
        self.assertIn("last attempt OK but its output reports an error", line)
        self.assertIn(f"attempts 2: [{sid(A)}] ERROR, [{sid(B)}] OK but its output reports an error;", line)
        self.assertIn(f"originating error at [{sid(A)}]", line)
        self.assertEqual(silent.reasons, ("output reports error",))
        self.assertNotIn("still failing", line + silent.to_line())  # payload text

    def test_a_later_clean_ok_recovers_it(self):
        for text in (SAID_ERROR, WRAPPED_ERROR):
            calls = (call(A, "ERROR", 0), said(B, 10, text), said(C, 20, WRAPPED_OK))
            with self.subTest(text):
                self.assertEqual(groups(*calls), [group("recovered", A, B, C)])
                self.assertEqual(self.rows(*calls), [("retry_recovered", sid(A))])
                self.assertTrue(view(*calls)["recorded_recovered_retry"])
        (row,) = build_overview(index_of(*calls)).flagged
        self.assertIn(f"[{sid(B)}] OK but its output reports an error, [{sid(C)}] OK;", row.to_line())

    def test_an_error_after_it_is_the_last_attempt(self):
        calls = (call(A, "ERROR", 0), said(B, 10), call(C, "ERROR", 20))
        self.assertEqual(groups(*calls), [group("exhausted", A, B, C)])
        self.assertEqual(self.rows(*calls), [("retry_exhausted", sid(C)), ("silent", sid(B))])
        self.assertIn("last attempt ERROR", build_overview(index_of(*calls)).flagged[0].to_line())

    def test_it_does_not_start_a_group(self):
        self.assertEqual(groups(said(A, 0), call(B, "OK", 10)), [])
        self.assertEqual(self.rows(said(A, 0), call(B, "OK", 10)), [("silent", sid(A))])
        self.assertEqual(groups(said(A, 0), call(B, "ERROR", 10), call(C, "OK", 20)), [group("recovered", B, C)])
        self.assertEqual(groups(said(A, 0), said(B, 10)), [])

    def test_an_output_that_cannot_be_read_says_nothing(self):
        calls = (call(A, "ERROR", 0), call(B, "OK", 10, output_state="unavailable"))
        self.assertEqual(groups(*calls), RECOVERED)

    def test_a1_no_longer_lowers_the_failure(self):
        calls = (call(A, "ERROR", 0), said(B, 10))
        claims = (
            (finding(suspicious_span_id=sid(A), evidence=[evidence(A)]), ("observed_failure", "HIGH")),
            (
                finding(
                    claim_type="reported_error", priority="MEDIUM", suspicious_span_id=sid(B),
                    evidence=[evidence(B, "output_payload", quote="still failing")],
                ),
                ("reported_error", "MEDIUM"),
            ),
        )
        for name, source in UseTests.sources(self, *calls):
            for raw, expected in claims:
                with self.subTest(name, claim=expected):
                    result = ground(source, output(raw))
                    self.assertEqual([(f.claim_type, f.priority) for f in result.findings], [expected])

    def test_a_recorded_group_keeps_its_one_row(self):
        for text in (None, SAID_ERROR):  # the second attempt of three: OK, with or without an error in its output
            records = [
                r.model_copy(update={"output_state": PayloadState.CAPTURED, "output_payload": text})
                if text and r.span_id == sid(PAY_2) else r
                for r in retry_trace("ERROR", "OK", "ERROR")
            ]
            rows = build_overview(TraceIndex.from_trace(read(*records))).flagged
            with self.subTest(text):
                self.assertNotIn(sid(PAY_2), [row.span_id for row in rows])
                (group_row,) = [row for row in rows if row.kind == "retry_exhausted"]
                self.assertIn(sid(PAY_2), group_row.span_ids)
                self.assertNotIn("reports an error", group_row.to_line())

    def test_recorded_groups_still_read_the_status_only(self):
        # Known: a recorded group is decided by status alone, so this one counts as recovered.
        for more in ({"retry_of_span_id": sid(A)}, {"attempt": 2, "attributes": {"debugger.step": "refund"}}):
            first = {"attempt": 1, "attributes": {"debugger.step": "refund"}} if "attempt" in more else {}
            calls = (call(A, "ERROR", 0, **first), said(B, 10, **more))
            (found,) = index_of(*calls).retry_groups
            with self.subTest(found.basis):
                self.assertEqual((found.inferred, found.outcome), (False, "recovered"))
                self.assertEqual(self.rows(*calls), [("retry_recovered", sid(A))])


class RecordedGroupTests(unittest.TestCase):
    """Attempts that recorded what they are keep their basis, also with identical captured inputs."""

    def test_retry_of(self):
        same_input = {"input_state": PayloadState.CAPTURED, "input_payload": ORDER_1}
        records = [r.model_copy(update=same_input) if r.operation_type == "tool" else r for r in retry_trace("ERROR", "OK")]
        (found,) = TraceIndex.from_trace(read(*records)).retry_groups
        self.assertEqual((found.basis, found.outcome, found.step, found.inferred), ("retry_of", "recovered", "pay", False))
        self.assertEqual(found.span_ids, (sid(PAY_1), sid(PAY_2)))

    def test_step_attempt(self):
        step = {"debugger.step": "refund"}
        found = groups(call(A, "ERROR", 0, attempt=1, attributes=step), call(B, "OK", 10, attempt=2, attributes=step))
        self.assertEqual(found, [((sid(A), sid(B)), "recovered", "step_attempt")])


def view(*calls):
    trace = read(span(RUN, duration=1000, operation_type="run"), *calls)
    return run_from_tree(TRACE_1, reconstruct(trace))


class UseTests(unittest.TestCase):
    """Triage, snapshot, grounding and the run read agree, and none calls it a recorded link."""

    calls = (call(A, "ERROR", 0), call(B, "OK", 10))

    def sources(self, *calls):
        """The same trace as snapshot evidence and as ledger evidence with every span read."""
        index = index_of(*calls)
        ledger = Ledger()
        context = ToolContext(index, ledger)
        for span_id in index.order:
            run_tool(context, "get_span", {"span_id": span_id, "fields": list(SPAN_FIELDS), "offset": None})
        yield "snapshot", snapshot_of(span(RUN, duration=1000, operation_type="run"), *calls)
        yield "ledger", LedgerEvidence(index, ledger)

    def test_every_reader_gives_the_same_groups(self):
        index = index_of(*self.calls)
        snapshot = snapshot_of(span(RUN, duration=1000, operation_type="run"), *self.calls)
        run = view(*self.calls)
        self.assertEqual(snapshot.facts.retry_groups, index.retry_groups)
        self.assertEqual(
            run["retry_groups"],
            [{"span_ids": [sid(A), sid(B)], "outcome": "recovered", "basis": "same_input", "inferred": True}],
        )
        self.assertTrue(run["recorded_recovered_retry"])

    def test_the_run_read_says_recorded_groups_are_not_inferred(self):
        run = run_from_tree(TRACE_1, reconstruct(read(*retry_trace("ERROR", "OK"))))
        self.assertEqual([(g["basis"], g["inferred"]) for g in run["retry_groups"]], [("retry_of", False)])
        self.assertTrue(run["recorded_recovered_retry"])

    def test_the_run_read_flag_follows_the_outcome_of_the_group(self):
        self.assertFalse(view(call(A, "ERROR", 0), call(B, "ERROR", 10))["recorded_recovered_retry"])
        self.assertFalse(view(call(A, "ERROR", 0), call(B, "OK", 10, text=ORDER_2))["recorded_recovered_retry"])
        # Attempts 1 to 3 linked by retry_of, the last one failed: exhausted, although attempt 2 was OK.
        run = run_from_tree(TRACE_1, reconstruct(read(*retry_trace("ERROR", "OK", "ERROR"))))
        self.assertEqual(run["retry_groups"][0]["outcome"], "exhausted")
        self.assertFalse(run["recorded_recovered_retry"])

    def test_the_overview_tells_the_model_the_group_is_inferred(self):
        (row,) = build_overview(index_of(*self.calls)).flagged
        self.assertEqual((row.kind, row.span_ids), ("retry_recovered", (sid(A), sid(B))))
        self.assertIn(
            "grouped by same_input (inferred: same call and input made again, no retry link was recorded)", row.to_line()
        )
        self.assertNotIn("ORD-1", row.to_line())  # the shared input is payload text: not shown
        (recorded,) = build_overview(TraceIndex.from_trace(read(*retry_trace("ERROR", "OK")))).flagged
        self.assertIn("grouped by retry_of", recorded.to_line())
        self.assertNotIn("inferred", recorded.to_line())

    def test_an_exhausted_group_is_one_row(self):
        (row,) = build_overview(index_of(call(A, "ERROR", 0), call(B, "ERROR", 10))).flagged
        self.assertEqual((row.kind, row.span_ids), ("retry_exhausted", (sid(A), sid(B))))

    def test_a1_lowers_a_failure_claimed_on_the_first_attempt(self):
        claimed = output(finding(suspicious_span_id=sid(A), evidence=[evidence(A)]))
        for name, source in self.sources(*self.calls):
            with self.subTest(name):
                result = ground(source, claimed)
                (kept,) = result.findings
                self.assertEqual((kept.claim_type, kept.category, kept.priority), ("recovered_failure", "recovered_retry", "LOW"))
                self.assertEqual(result.report, (GroundingReportEntry(candidate_index=0, code="clamped_recovered_retry", kept=True),))
                self.assertFalse(result.has_failure_findings)

    def test_a1_does_not_fire_for_another_input_or_an_exhausted_group(self):
        claimed = output(finding(suspicious_span_id=sid(A), evidence=[evidence(A)]))
        for calls in (
            (call(A, "ERROR", 0), call(B, "OK", 10, text=ORDER_2)),
            (call(A, "ERROR", 0), call(B, "ERROR", 10)),
        ):
            for name, source in self.sources(*calls):
                with self.subTest(name):
                    result = ground(source, claimed)
                    self.assertEqual([(f.claim_type, f.priority) for f in result.findings], [("observed_failure", "HIGH")])
                    self.assertEqual(result.report, ())

    def test_a_claimed_retry_of_relation_is_still_dropped(self):
        relation = {"kind": "retry_of", "from_span_id": sid(B), "to_span_id": sid(A)}
        candidate = finding(
            claim_type="recovered_failure", category="recovered_retry", priority="LOW",
            suspicious_span_id=sid(A), evidence=[evidence(A)], relations=[relation],
        )
        for name, source in self.sources(*self.calls):
            with self.subTest(name):
                result = ground(source, output(candidate))
                self.assertEqual([f.relations for f in result.findings], [()])
                self.assertEqual([(e.code, e.kept) for e in result.report], [("relation_dropped", True)])


class AutomaticRunTests(unittest.TestCase):
    """Real spans of `examples/auto_traced_agent run success|failure|recovered|swallowed` (`scripts/fixtures/auto_*`)."""

    def load(self, name, change=lambda records: records):
        records = change(load_fixture(FIXTURES / f"auto_{name}_trace.json"))
        store = InMemoryTraceStore(content_hash)
        store.insert_spans(list(records))
        trace = store.get_trace(records[0].project_id, records[0].trace_id)
        refunds = sorted((r for r in records if r.span_name == "issue_refund"), key=lambda r: r.started_at)
        index = TraceIndex.from_trace(trace)
        snapshot = build_snapshot(trace, records[0].project_id, records[0].trace_id)
        run = run_from_tree(records[0].trace_id, reconstruct(trace))
        self.assertEqual(snapshot.facts.retry_groups, index.retry_groups)
        self.assertEqual([g["span_ids"] for g in run["retry_groups"]], [list(g.span_ids) for g in index.retry_groups])
        return refunds, index, run

    def test_no_span_carries_a_retry_field(self):
        for name in ("success", "failure", "recovered", "two_orders", "swallowed"):
            for record in load_fixture(FIXTURES / f"auto_{name}_trace.json"):
                self.assertEqual((record.attempt, record.retry_of_span_id), (None, None))
                self.assertNotIn("debugger.step", record.attributes)

    def test_success(self):
        _, index, run = self.load("success")
        self.assertEqual((index.retry_groups, build_overview(index).flagged), ((), ()))
        self.assertFalse(run["recorded_recovered_retry"])

    def test_recovered_has_no_originating_error(self):
        (first, second), index, run = self.load("recovered")
        self.assertNotEqual(first.parent_span_id, second.parent_span_id)
        (found,) = index.retry_groups
        self.assertEqual((found.span_ids, found.outcome, found.basis), ((first.span_id, second.span_id), "recovered", "same_input"))
        self.assertEqual([row.kind for row in build_overview(index).flagged], ["retry_recovered"])
        self.assertTrue(run["recorded_recovered_retry"])

    def test_a_second_call_that_returned_an_error_did_not_recover(self):
        for text in (SAID_ERROR, WRAPPED_ERROR):
            def change(records, text=text):
                last = max((r for r in records if r.span_name == "issue_refund"), key=lambda r: r.started_at)
                return [r.model_copy(update={"output_payload": text}) if r is last else r for r in records]

            with self.subTest(text):
                (first, second), index, run = self.load("recovered", change)
                (found,) = index.retry_groups
                self.assertEqual((found.span_ids, found.outcome), ((first.span_id, second.span_id), "exhausted"))
                self.assertEqual(
                    [(row.kind, row.span_id) for row in build_overview(index).flagged],
                    [("retry_exhausted", first.span_id), ("silent", second.span_id)],
                )
                self.assertFalse(run["recorded_recovered_retry"])

    def test_swallowed_every_span_is_ok_and_the_refund_is_flagged(self):
        (refund,), index, run = self.load("swallowed")
        self.assertEqual({index.status(span_id).value for span_id in index.order}, {"OK"})
        self.assertEqual(index.retry_groups, ())
        (row,) = build_overview(index).flagged
        self.assertEqual((row.kind, row.span_id, row.reasons), ("silent", refund.span_id, ("output reports error",)))

    def test_failure_still_has_one(self):
        (refund,), index, run = self.load("failure")
        self.assertEqual(index.retry_groups, ())
        first = build_overview(index).flagged[0]
        self.assertEqual((first.kind, first.span_id), ("originating_error", refund.span_id))
        self.assertFalse(run["recorded_recovered_retry"])

    def test_two_orders_the_failed_refund_is_not_recovered(self):
        (failed, done), index, run = self.load("two_orders")
        self.assertEqual([json.loads(r.input_payload) for r in (failed, done)], ["ORD-300", "ORD-100"])
        self.assertEqual(index.retry_groups, ())
        self.assertEqual([(row.kind, row.span_id) for row in build_overview(index).flagged], [("originating_error", failed.span_id)])
        self.assertFalse(run["recorded_recovered_retry"])


if __name__ == "__main__":
    unittest.main()
