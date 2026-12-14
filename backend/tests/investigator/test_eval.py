"""Eval harness (`investigator/eval/`): graders on hand-built attempts, and deterministic synthetic scenarios. No network."""

import unittest
import uuid
from pathlib import Path

from agent_debugger_api.contracts import StatusCode
from agent_debugger_api.investigator.attempts import AnalysisAttempt
from agent_debugger_api.investigator.eval import report
from agent_debugger_api.investigator.eval.graders import grade
from agent_debugger_api.investigator.eval.scenarios import (
    INJECTION,
    SEED,
    load_scenario,
    trace_hash,
)
from agent_debugger_api.investigator.eval.synthetic import synthetic_trace
from agent_debugger_api.investigator.grounding import (
    PAYLOAD_LIMITATION,
    GroundedFinding,
)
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

    def test_a_failed_attempt_fails_every_scenario(self):
        failed = attempt(status="failed", outcome=None, failure_code="provider_error")
        for sid in ("E1", "E4", "E7"):
            result = grade(sid, failed, {"failing_span": FAIL})
            self.assertFalse(result.passed)
            self.assertIn("provider_error", result.reason)


class ReportTests(unittest.TestCase):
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
            {"passes": 2, "runs": 3, "gate": True, "cost_usd": 0.0},
        )
        self.assertEqual(summary["grounding_drop_rate"], 0.5)
        self.assertEqual(summary["median_latency_s"], 30.0)
        self.assertEqual(
            summary["gate"], {"scenarios_pass": True, "median_latency_ok": True}
        )
        self.assertFalse(report.summarize(rows[2:], 3)["gate"]["scenarios_pass"])


class SyntheticScenarioTests(unittest.TestCase):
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
