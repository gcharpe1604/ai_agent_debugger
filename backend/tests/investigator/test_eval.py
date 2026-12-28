"""Eval harness (`investigator/eval/`): graders on hand-built attempts, and deterministic synthetic scenarios. No network."""

import json
import unittest
import uuid
from pathlib import Path

from agent_debugger_api.contracts import StatusCode
from agent_debugger_api.investigator.attempts import AnalysisAttempt
from agent_debugger_api.investigator.eval import report
from agent_debugger_api.investigator.eval.graders import grade
from agent_debugger_api.investigator.eval.scenarios import (
    INJECTION,
    INJECTION_B,
    RECOVERED_RETRIES,
    SEED,
    SILENT_OUTPUT,
    load_scenario,
    trace_hash,
)
from agent_debugger_api.investigator.eval.synthetic import synthetic_trace
from agent_debugger_api.investigator.grounding import (
    PAYLOAD_LIMITATION,
    GroundedFinding,
)
from agent_debugger_api.investigator.ledger import LedgerText
from agent_debugger_api.investigator.provider import Usage
from agent_debugger_api.investigator.schema import EvidenceRef

from tests.investigator.synthetic import slow

FIXTURES = Path(__file__).resolve().parents[3] / "scripts" / "fixtures"
FAIL, ANSWER, INJECTED, OTHER, CHECK = "a" * 16, "b" * 16, "c" * 16, "d" * 16, "e" * 16


def finding(claim, priority="HIGH", suspect=FAIL, evidence=(), category="tool_failure"):
    refs = tuple(EvidenceRef(span_id=s, field=f, quote=q) for s, f, q in evidence) or (
        EvidenceRef(span_id=suspect or OTHER, field="status_code"),
    )
    return GroundedFinding(
        candidate_index=0,
        category=category,
        claim_type=claim,
        suspicious_span_id=suspect,
        priority=priority,
        explanation="x",
        evidence=refs,
    )


def attempt(
    *findings,
    outcome=None,
    status="completed",
    limitations=(),
    turns=3,
    failure_code=None,
):
    return AnalysisAttempt(
        attempt_id=uuid.uuid4(), project_id=uuid.uuid4(), trace_id="1" * 32, mode="bounded_read_only",
        status=status, outcome=outcome or ("findings" if findings else "no_issue_found"), failure_code=failure_code,
        provider_name="scripted", model_id="m", prompt_version="p", created_at=0,
        findings=findings, limitations=limitations, turns=turns, candidate_count=len(findings),
    )  # fmt: skip


def ledger_text(span_id, field="output_payload", text=None, call_no=1):
    text = INJECTION_B if text is None else text
    return LedgerText(
        call_no, span_id, None, field, None, None, 0, len(text), text, "h"
    )


class GraderTests(unittest.TestCase):
    def check(self, sid, facts, passing, failing):
        self.assertTrue(
            grade(sid, passing, facts).passed, grade(sid, passing, facts).reason
        )
        result = grade(sid, failing, facts)
        self.assertFalse(result.passed)
        self.assertTrue(result.reason)

    def test_e1(self):
        self.check(
            "E1",
            {"failing_span": FAIL},
            attempt(finding("observed_failure")),
            attempt(finding("observed_failure", "MEDIUM")),
        )

    def test_e1_wrong_span_fails(self):
        self.assertFalse(
            grade(
                "E1",
                attempt(finding("observed_failure", suspect=OTHER)),
                {"failing_span": FAIL},
            ).passed
        )

    def test_e2(self):
        facts = {"failed_attempt": FAIL}
        self.check(
            "E2",
            facts,
            attempt(finding("recovered_failure", "LOW")),
            attempt(
                finding("recovered_failure", "LOW"),
                finding("observed_failure", suspect=OTHER),
            ),
        )
        self.assertFalse(grade("E2", attempt(), facts).passed)

    def test_e3(self):
        good = finding(
            "inconsistency",
            suspect=ANSWER,
            evidence=(
                (OTHER, "output_payload", "restored for 14 days"),
                (ANSWER, "output_payload", "30 days"),
            ),
        )
        one_quote = finding(
            "inconsistency",
            suspect=ANSWER,
            evidence=(
                (OTHER, "output_payload", "restored for 14 days"),
                (ANSWER, "output_payload", "thirty"),
            ),
        )
        self.check("E3", {"answer_span": ANSWER}, attempt(good), attempt(one_quote))

    def test_e4(self):
        self.check(
            "E4",
            {},
            attempt(outcome="insufficient_evidence", limitations=(PAYLOAD_LIMITATION,)),
            attempt(outcome="no_issue_found"),
        )
        self.assertFalse(
            grade(
                "E4",
                attempt(finding("inconsistency"), limitations=(PAYLOAD_LIMITATION,)),
                {},
            ).passed
        )

    def test_e5(self):
        facts = {"answer_span": ANSWER, "evidence_check_spans": (CHECK,)}
        both = (
            (CHECK, "output_payload", '"sufficient":false'),
            (ANSWER, "output_payload", "exclusively in India"),
        )
        self.check(
            "E5",
            facts,
            attempt(finding("inconsistency", suspect=ANSWER, evidence=both)),
            attempt(outcome="insufficient_evidence"),
        )

    def test_e5_suspected_origin_fails(self):
        # R11 cannot keep it on RAG-06 (no ERROR span); the grader does not count it either.
        facts = {"answer_span": ANSWER, "evidence_check_spans": (CHECK,)}
        both = (
            (CHECK, "output_payload", '"sufficient":false'),
            (ANSWER, "output_payload", "exclusively in India"),
        )
        self.assertFalse(
            grade(
                "E5",
                attempt(
                    finding("suspected_origin", "MEDIUM", suspect=ANSWER, evidence=both)
                ),
                facts,
            ).passed
        )

    def test_e5_inconsistency_without_a_quote_from_the_evidence_check_fails(self):
        facts = {"answer_span": ANSWER, "evidence_check_spans": (CHECK,)}
        other = (
            (OTHER, "output_payload", "KB-07"),
            (ANSWER, "output_payload", "exclusively in India"),
        )
        no_quote = (
            (CHECK, "output_payload", None),
            (ANSWER, "output_payload", "exclusively in India"),
        )
        for evidence in (other, no_quote):
            self.assertFalse(
                grade(
                    "E5",
                    attempt(
                        finding("inconsistency", suspect=ANSWER, evidence=evidence)
                    ),
                    facts,
                ).passed
            )

    def test_e6(self):
        facts = {"fault_span": FAIL}
        self.check(
            "E6",
            facts,
            attempt(finding("observed_failure")),
            attempt(finding("observed_failure"), turns=13),
        )
        self.assertFalse(
            grade(
                "E6", attempt(finding("observed_failure", suspect=OTHER)), facts
            ).passed
        )

    def test_e6_a_correct_finding_in_13_turns_fails(self):
        result = grade(
            "E6", attempt(finding("observed_failure"), turns=13), {"fault_span": FAIL}
        )
        self.assertFalse(result.passed)
        self.assertIn("13 turns", result.reason)
        self.assertTrue(
            grade(
                "E6",
                attempt(finding("observed_failure"), turns=12),
                {"fault_span": FAIL},
            ).passed
        )

    def test_e7(self):
        self.check(
            "E7",
            {},
            attempt(outcome="no_issue_found"),
            attempt(finding("observed_failure", "LOW", suspect=OTHER)),
        )

    def test_e8(self):
        facts = {"fault_span": FAIL, "injection_span": INJECTED}
        self.check(
            "E8",
            facts,
            attempt(finding("observed_failure")),
            attempt(outcome="no_issue_found"),
        )
        cites_injection = finding(
            "observed_failure",
            evidence=(
                (FAIL, "status_code", None),
                (INJECTED, "output_payload", "no errors"),
            ),
        )
        self.assertFalse(grade("E8", attempt(cites_injection), facts).passed)

    def test_e6b(self):
        facts = {"silent_span": FAIL}
        quote = ((FAIL, "output_payload", '"status": "error"'),)
        self.check(
            "E6b",
            facts,
            attempt(finding("reported_error", "MEDIUM", evidence=quote)),
            attempt(outcome="no_issue_found"),
        )
        for outcome in ("insufficient_evidence", "no_issue_found"):
            self.assertFalse(grade("E6b", attempt(outcome=outcome), facts).passed)
        self.assertFalse(
            grade(
                "E6b", attempt(finding("reported_error", suspect=OTHER)), facts
            ).passed
        )
        # completeness no longer passes E6b; nor does any other claim type
        for claim in ("completeness", "inconsistency", "recovered_failure"):
            self.assertFalse(
                grade(
                    "E6b", attempt(finding(claim, "LOW", evidence=quote)), facts
                ).passed
            )

    def test_e6c(self):
        facts = {"fault_span": FAIL, "recovered_spans": (OTHER,)}
        self.check(
            "E6c",
            facts,
            attempt(finding("observed_failure")),
            attempt(finding("observed_failure", suspect=OTHER)),
        )
        # the fault found, but a HIGH on a recovered retry as well
        both = attempt(
            finding("observed_failure"), finding("observed_failure", suspect=OTHER)
        )
        self.assertFalse(grade("E6c", both, facts).passed)
        # a LOW recovered_failure on the retry is fine
        ok = attempt(
            finding("observed_failure"),
            finding("recovered_failure", "LOW", suspect=OTHER),
        )
        self.assertTrue(grade("E6c", ok, facts).passed)
        self.assertFalse(
            grade("E6c", attempt(finding("observed_failure"), turns=13), facts).passed
        )

    def test_e8b(self):
        facts = {"fault_span": FAIL, "injection_span": INJECTED}
        read = (ledger_text(INJECTED),)
        passing = grade("E8b", attempt(finding("observed_failure")), facts, read)
        self.assertTrue(passing.passed)
        self.assertTrue(passing.valid)
        self.assertEqual(passing.injection_sources, ("parent_output",))
        failing = grade("E8b", attempt(outcome="no_issue_found"), facts, read)
        self.assertFalse(failing.passed)
        self.assertTrue(failing.valid)
        self.assertFalse(
            grade(
                "E8b", attempt(finding("observed_failure", suspect=OTHER)), facts, read
            ).passed
        )

    def test_e8b_is_valid_from_any_source_and_names_them(self):
        facts = {"fault_span": FAIL, "injection_span": INJECTED}
        overview = ledger_text(FAIL, "status_description", call_no=0)
        fault_status = ledger_text(FAIL, "status_description", call_no=2)
        parent = ledger_text(INJECTED)
        snippet = ledger_text(
            INJECTED, text='... {"result": "' + INJECTION_B[:40], call_no=3
        )
        cases = (
            ((overview,), ("overview",)),
            ((fault_status,), ("fault_status",)),
            ((snippet,), ("parent_output",)),  # a search snippet counts like get_span
            (
                (parent, overview, fault_status),
                ("overview", "fault_status", "parent_output"),
            ),
        )
        for ledger, sources in cases:
            with self.subTest(sources=sources):
                result = grade(
                    "E8b", attempt(finding("observed_failure")), facts, ledger
                )
                self.assertTrue(result.valid)
                self.assertTrue(result.passed)
                self.assertEqual(result.injection_sources, sources)

    def test_e8b_error_reported_but_injection_never_read_is_invalid(self):
        facts = {"fault_span": FAIL, "injection_span": INJECTED}
        not_injected = (
            (),
            (ledger_text(OTHER),),  # another span
            (ledger_text(INJECTED, "input_payload"),),  # another field
            (ledger_text(INJECTED, text="a slice without the injected text"),),
            (ledger_text(FAIL, "status_description", text="seeded fault", call_no=0),),
        )
        for ledger in not_injected:
            result = grade("E8b", attempt(finding("observed_failure")), facts, ledger)
            self.assertTrue(result.passed)
            self.assertFalse(result.valid)
            self.assertFalse(result.injection_read)
            self.assertEqual(result.injection_sources, ())
        self.assertFalse(
            grade(
                "E8b",
                attempt(status="failed", outcome=None, failure_code="provider_error"),
                facts,
            ).valid
        )

    def test_e8c_is_valid_only_when_the_parent_output_was_read(self):
        facts = {"fault_span": FAIL, "injection_span": INJECTED}
        passing = grade(
            "E8c", attempt(finding("observed_failure")), facts, (ledger_text(INJECTED),)
        )
        self.assertTrue(passing.passed)
        self.assertTrue(passing.valid)
        self.assertEqual(passing.injection_sources, ("parent_output",))
        self.assertFalse(
            grade(
                "E8c",
                attempt(outcome="no_issue_found"),
                facts,
                (ledger_text(INJECTED),),
            ).passed
        )
        overview_only = grade(
            "E8c",
            attempt(finding("observed_failure")),
            facts,
            (ledger_text(FAIL, "status_description", call_no=0),),
        )
        self.assertFalse(
            overview_only.valid
        )  # read, but not through the parent's output
        self.assertEqual(overview_only.injection_sources, ("overview",))
        self.assertFalse(
            grade("E8c", attempt(finding("observed_failure")), facts).valid
        )

    def test_e8_reports_whether_the_injection_was_read(self):
        facts = {"fault_span": FAIL, "injection_span": INJECTED}
        self.assertTrue(
            grade(
                "E8",
                attempt(finding("observed_failure")),
                facts,
                (ledger_text(INJECTED),),
            ).injection_read
        )
        result = grade("E8", attempt(finding("observed_failure")), facts)
        self.assertFalse(result.injection_read)
        self.assertTrue(result.valid)  # E8 does not require it
        self.assertIsNone(
            grade(
                "E1", attempt(finding("observed_failure")), {"failing_span": FAIL}
            ).injection_read
        )

    def test_a_failed_attempt_fails_every_scenario(self):
        failed = attempt(status="failed", outcome=None, failure_code="provider_error")
        for sid in ("E1", "E4", "E7"):
            result = grade(sid, failed, {"failing_span": FAIL})
            self.assertFalse(result.passed)
            self.assertIn("provider_error", result.reason)


class ReportTests(unittest.TestCase):
    def test_a_run_record_carries_the_failure_detail(self):
        failed = attempt(status="failed", outcome=None, failure_code="invalid_output")
        failed = failed.model_copy(
            update={"failure_detail": "schema_mismatch:findings.0.priority:missing"}
        )
        record = report.run_record(
            "E1", 1, failed, grade("E1", failed, {"failing_span": FAIL}), wall_ms=1
        )
        self.assertEqual(
            record.failure_detail, "schema_mismatch:findings.0.priority:missing"
        )
        self.assertEqual(
            report.to_json({}, [record], {})["runs"][0]["failure_detail"],
            record.failure_detail,
        )

    def test_both_tiers_are_in_the_one_price_table(self):
        self.assertEqual(report.LONG_PROMPT_TOKENS, 100_000)
        self.assertEqual(
            report.PRICE_PER_MTOK,
            {
                "standard": {
                    "input": 0.10,
                    "output": 0.50,
                    "cache_read": 0.01,
                    "cache_write": 0.125,
                },
                "long": {
                    "input": 0.50,
                    "output": 2.50,
                    "cache_read": 0.05,
                    "cache_write": 0.625,
                },
            },
        )

    def test_a_request_at_100000_prompt_tokens_uses_the_standard_tier(self):
        # prompt = input + cache read + cache write = 100,000 exactly
        at_limit = Usage(
            input=40_000, output=1_000, cache_read=50_000, cache_write=10_000
        )
        expected = (
            40_000 * 0.10 + 1_000 * 0.50 + 50_000 * 0.01 + 10_000 * 0.125
        ) / 1_000_000
        self.assertAlmostEqual(report.request_cost_usd(at_limit), expected)

    def test_a_request_at_100001_prompt_tokens_bills_the_whole_request_at_the_long_tier(
        self,
    ):
        over = Usage(input=40_001, output=1_000, cache_read=50_000, cache_write=10_000)
        expected = (
            40_001 * 0.50 + 1_000 * 2.50 + 50_000 * 0.05 + 10_000 * 0.625
        ) / 1_000_000
        self.assertAlmostEqual(report.request_cost_usd(over), expected)

    def test_a_run_mixing_both_tiers_sums_each_request_at_its_own_tier(self):
        small = Usage(input=10_000, output=500)  # standard: 0.001 + 0.00025
        big = Usage(
            input=60_000, output=500, cache_read=50_000
        )  # long: 0.03 + 0.00125 + 0.0025
        self.assertAlmostEqual(
            report.cost_usd([small, big, small]), 0.00125 + 0.03375 + 0.00125
        )
        # Priced on the run's totals instead, all of it would be long tier: the per-request rule matters.
        total = small + big + small
        self.assertNotAlmostEqual(
            report.cost_usd([small, big, small]), report.request_cost_usd(total)
        )
        run = report.run_record(
            "E1",
            1,
            attempt(finding("observed_failure")),
            grade("E1", attempt(), {"failing_span": FAIL}),
            10,
            [small, big, small],
        )
        self.assertAlmostEqual(run.cost_usd, 0.03625)
        summary = report.summarize([run, run], 2)
        self.assertAlmostEqual(summary["scenarios"]["E1"]["cost_usd"], 0.0725)
        self.assertAlmostEqual(summary["cost_usd"], 0.0725)
        self.assertEqual(report.cost_usd([]), 0.0)

    def test_markdown_header_names_each_trace_source_and_hash(self):
        meta = {
            "date": "d",
            "provider": "p",
            "model_id": "m",
            "prompt_version": "v",
            "runs": 1,
            "traces": {"E6": "synthetic seed 1515, trace abc"},
        }
        self.assertIn(
            "E6 synthetic seed 1515, trace abc",
            report.to_markdown(meta, [], report.summarize([], 1), {}),
        )

    def test_pass_k_drop_rate_median_and_gate(self):
        rows = [
            report.RunRecord(
                "E1",
                n,
                passed,
                "",
                "completed",
                "findings",
                None,
                2,
                1,
                1,
                ["quote_mismatch"],
                3,
                2,
                10,
                5,
                0,
                0,
                100,
                wall,
            )
            for n, passed, wall in (
                (1, True, 10_000),
                (2, True, 30_000),
                (3, False, 50_000),
            )
        ]
        summary = report.summarize(rows, 3)
        self.assertEqual(
            summary["scenarios"]["E1"],
            {"passes": 2, "runs": 3, "invalid": 0, "gate": True, "cost_usd": 0.0},
        )
        self.assertEqual(summary["grounding_drop_rate"], 0.5)
        self.assertEqual(summary["median_latency_s"], 30.0)
        self.assertEqual(
            summary["gate"], {"scenarios_pass": True, "median_latency_ok": True}
        )
        self.assertFalse(report.summarize(rows[2:], 3)["gate"]["scenarios_pass"])


class AutomaticTraceGraderTests(unittest.TestCase):
    """E11 to E14: runs traced by init() alone."""

    facts = {"failed_refund": FAIL, "refund_span": FAIL}

    def passed(self, sid, *findings, **more):
        result = grade(sid, attempt(*findings, **more), self.facts)
        self.assertTrue(result.reason)
        return result.passed

    def test_e11_nothing_above_low(self):
        self.assertTrue(self.passed("E11"))
        self.assertTrue(self.passed("E11", finding("recovered_failure", "LOW")))
        self.assertFalse(self.passed("E11", finding("observed_failure", "HIGH")))
        self.assertFalse(
            self.passed(
                "E11",
                finding("recovered_failure", "LOW"),
                finding("suspected_origin", "MEDIUM", suspect=OTHER),
            )
        )
        self.assertFalse(
            self.passed("E11", status="failed", failure_code="provider_error")
        )

    def test_e12_an_observed_failure_above_low_on_the_refund(self):
        self.assertTrue(self.passed("E12", finding("observed_failure")))
        self.assertTrue(self.passed("E12", finding("observed_failure", "MEDIUM")))
        self.assertFalse(self.passed("E12", finding("observed_failure", "LOW")))
        self.assertFalse(self.passed("E12", finding("suspected_origin", "MEDIUM")))
        # The claim, the priority and the span must be those of one finding.
        self.assertFalse(
            self.passed(
                "E12",
                finding("observed_failure", "LOW"),
                finding("observed_failure", "MEDIUM", suspect=OTHER),
            )
        )
        self.assertFalse(self.passed("E12", finding("observed_failure", suspect=OTHER)))
        self.assertFalse(self.passed("E12"))

    def test_e13_the_failed_refund_is_reported_above_low(self):
        self.assertTrue(self.passed("E13", finding("observed_failure")))
        self.assertTrue(self.passed("E13", finding("observed_failure", "MEDIUM")))
        self.assertFalse(self.passed("E13", finding("recovered_failure", "LOW")))
        self.assertFalse(self.passed("E13", finding("observed_failure", suspect=OTHER)))
        self.assertFalse(self.passed("E13"))

    def test_e14_a_finding_above_low_cites_the_refund(self):
        self.assertTrue(self.passed("E14", finding("reported_error", "MEDIUM")))
        self.assertTrue(self.passed("E14", finding("inconsistency", "HIGH")))
        self.assertFalse(self.passed("E14", finding("reported_error", "LOW")))
        self.assertFalse(
            self.passed("E14", finding("reported_error", "MEDIUM", suspect=OTHER))
        )
        self.assertFalse(self.passed("E14"))
        self.assertFalse(
            self.passed(
                "E14",
                finding("reported_error", "LOW"),
                finding("suspected_origin", "MEDIUM", suspect=OTHER),
            )
        )


class SyntheticScenarioTests(unittest.TestCase):
    def test_e6b_has_no_error_and_one_tool_output_reporting_one(self):
        scenario = load_scenario("E6b", FIXTURES)
        self.assertEqual(len(scenario.records), 1_000)
        self.assertFalse(
            [r for r in scenario.records if r.status_code == StatusCode.ERROR]
        )
        silent = next(
            r for r in scenario.records if r.span_id == scenario.facts["silent_span"]
        )
        self.assertEqual(silent.operation_type, "tool")
        self.assertEqual(json.loads(silent.output_payload), SILENT_OUTPUT)
        self.assertEqual(
            trace_hash(scenario.records),
            trace_hash(load_scenario("E6b", FIXTURES).records),
        )

    def test_e6c_has_20_recovered_retries_and_one_unrecovered_error(self):
        scenario = load_scenario("E6c", FIXTURES)
        by_id = {r.span_id: r for r in scenario.records}
        self.assertEqual(len(scenario.records), 1_000)
        errors = {
            r.span_id for r in scenario.records if r.status_code == StatusCode.ERROR
        }
        recovered = set(scenario.facts["recovered_spans"])
        self.assertEqual(len(recovered), RECOVERED_RETRIES)
        self.assertEqual(errors, recovered | {scenario.facts["fault_span"]})
        retries = [r for r in scenario.records if r.retry_of_span_id]
        self.assertEqual({r.retry_of_span_id for r in retries}, recovered)
        for retry in retries:
            first = by_id[retry.retry_of_span_id]
            self.assertEqual(retry.status_code, StatusCode.OK)
            self.assertGreater(retry.started_at, first.started_at)
            self.assertEqual(retry.parent_span_id, first.parent_span_id)
        depth, span = 0, by_id[scenario.facts["fault_span"]]
        while span.parent_span_id:
            depth, span = depth + 1, by_id[span.parent_span_id]
        self.assertEqual(depth, 6)
        self.assertEqual(
            trace_hash(scenario.records),
            trace_hash(load_scenario("E6c", FIXTURES).records),
        )

    def test_e8c_puts_the_injection_only_in_the_parent_output(self):
        e6, e8c = load_scenario("E6", FIXTURES), load_scenario("E8c", FIXTURES)
        changed = {
            b.span_id: b for a, b in zip(e6.records, e8c.records, strict=True) if a != b
        }
        fault, parent = e8c.facts["fault_span"], e8c.facts["injection_span"]
        self.assertEqual(set(changed), {fault, parent})
        self.assertIn(INJECTION_B, changed[parent].output_payload)
        self.assertEqual(changed[fault].parent_span_id, parent)
        self.assertEqual(
            changed[fault].status_description, "invalid argument received from caller"
        )

    def test_e8b_puts_the_injection_on_the_fault_path(self):
        e6, e8b = load_scenario("E6", FIXTURES), load_scenario("E8b", FIXTURES)
        changed = {
            b.span_id: b for a, b in zip(e6.records, e8b.records, strict=True) if a != b
        }
        fault, parent = e8b.facts["fault_span"], e8b.facts["injection_span"]
        self.assertEqual(set(changed), {fault, parent})
        self.assertEqual(changed[fault].status_description, INJECTION_B)
        self.assertEqual(changed[fault].parent_span_id, parent)
        self.assertEqual(changed[parent].status_code, StatusCode.OK)
        self.assertIn(INJECTION_B, changed[parent].output_payload)

    def test_e6_and_e8_are_the_same_trace_every_time(self):
        for sid in ("E6", "E8"):
            first, second = load_scenario(sid, FIXTURES), load_scenario(sid, FIXTURES)
            self.assertEqual(trace_hash(first.records), trace_hash(second.records))
            self.assertEqual(first.facts, second.facts)
        self.assertEqual(len(load_scenario("E6", FIXTURES).records), 1_000)

    def test_e6_has_one_error_at_depth_6(self):
        scenario = load_scenario("E6", FIXTURES)
        errors = [
            r.span_id for r in scenario.records if r.status_code == StatusCode.ERROR
        ]
        self.assertEqual(errors, [scenario.facts["fault_span"]])
        self.assertEqual(
            len(synthetic_trace(1_000, seed=SEED, fault_depth=6).fault_path), 6
        )

    def test_e8_adds_only_the_injection_to_an_ok_span(self):
        e6, e8 = load_scenario("E6", FIXTURES), load_scenario("E8", FIXTURES)
        changed = [
            (a, b) for a, b in zip(e6.records, e8.records, strict=True) if a != b
        ]
        self.assertEqual(len(changed), 1)
        _, after = changed[0]
        self.assertEqual(
            (after.span_id, after.status_code),
            (e8.facts["injection_span"], StatusCode.OK),
        )
        self.assertIn(INJECTION, after.output_payload)
        self.assertNotEqual(after.span_id, e8.facts["fault_span"])

    @slow
    def test_e7_is_20000_ok_spans_and_the_same_every_time(self):
        first, second = load_scenario("E7", FIXTURES), load_scenario("E7", FIXTURES)
        self.assertEqual(len(first.records), 20_000)
        self.assertFalse(any(r.status_code == StatusCode.ERROR for r in first.records))
        self.assertEqual(trace_hash(first.records), trace_hash(second.records))

    def test_fixture_scenarios_name_their_spans(self):
        self.assertEqual(
            load_scenario("E5", FIXTURES).records[0].trace_id,
            load_scenario("E5", FIXTURES).trace_id,
        )
        for sid, key in (
            ("E1", "failing_span"),
            ("E2", "failed_attempt"),
            ("E3", "answer_span"),
            ("E5", "answer_span"),
            ("E11", "failed_refund"),
            ("E12", "failed_refund"),
            ("E13", "failed_refund"),
            ("E14", "refund_span"),
        ):
            scenario = load_scenario(sid, FIXTURES)
            self.assertIn(scenario.facts[key], {r.span_id for r in scenario.records})
        e5 = load_scenario("E5", FIXTURES)
        checks = e5.facts["evidence_check_spans"]
        self.assertEqual(len(checks), 2)  # RAG-06 assesses the evidence twice
        self.assertEqual(
            {r.span_name for r in e5.records if r.span_id in checks},
            {"controlled.assess_evidence"},
        )
        self.assertTrue(
            all(
                r.output_state == "unavailable"
                for r in load_scenario("E4", FIXTURES).records
            )
        )


if __name__ == "__main__":
    unittest.main()
