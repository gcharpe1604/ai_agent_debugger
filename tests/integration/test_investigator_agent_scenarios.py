"""Agent investigator on real controlled runs: scenarios E1 to E4 of `investigator-agent.md` §15.

Each scenario runs through its agent CLI, the SDK's durable exporter and the real
POST /api/v1/traces route (in-memory publisher, no Kafka), as in
`test_investigator_scenarios.py`. The stored spans then go through
`AgentInvestigator`: the real index, overview, tool loop, ledger and grounding, with a
`ScriptedToolLoopProvider` in place of a model. No model is called.

A script behaves like a model that explores: every span ID it uses comes from an earlier
tool result of the same run, and every quote is cut from text a tool returned. So an ID
or a quote the tools did not return cannot reach the submit by accident, and a test
fails loudly if the agent's recorded text changes.

    E1  TOOL-03                observed_failure HIGH on the failing tool span
    E2  TOOL-07                recovered_failure LOW only; no HIGH
    E3  RAG-04                 inconsistency HIGH (14 days vs 30 days quotes)
    E4  RAG-04 metadata-only   insufficient_evidence, or no_issue_found + payload limitation
"""

import re
import unittest

from agent_debugger_api.investigator.attempts import InMemoryAttemptStore
from agent_debugger_api.investigator.engine_agent import AgentInvestigator
from agent_debugger_api.investigator.grounding import PAYLOAD_LIMITATION, GroundingReportEntry
from agent_debugger_api.investigator.provider import ScriptedToolLoopProvider, StepResponse, ToolCall, ToolResultBlock
from tests.integration import test_investigator_scenarios as scenarios
from tests.integration.test_investigator_scenarios import Scenario, metadata_only, ref

setUpModule = scenarios.setUpModule  # the durable app `Scenario` runs its agents against
tearDownModule = scenarios.tearDownModule

ALL_FIELDS = ["status", "input", "output", "error", "events", "attributes"]
QUANTITY_ZERO = re.compile(r'"quantity":\s*0')


def turn(*calls):
    return StepResponse(tuple(calls), "tool_use")


def list_spans(call_id, **filters):
    args = {"operation_type": None, "status": None, "name_contains": None, "cursor": None, **filters}
    return ToolCall(call_id, "list_spans", args)


def get_span(call_id, span_id, fields=ALL_FIELDS):
    return ToolCall(call_id, "get_span", {"span_id": span_id, "fields": list(fields), "offset": None})


def search(call_id, text):
    return ToolCall(call_id, "search_trace", {"text": text, "cursor": None})


def submit(*findings, verdict=None, limitations=()):
    args = {
        "schema_version": 1,
        "verdict": verdict or ("findings" if findings else "no_issue_found"),
        "findings": list(findings),
        "limitations": list(limitations),
    }
    return turn(ToolCall("submit", "submit_findings", args))


def step(build):
    """A turn built from the tool results of this run so far, by call_id."""

    def respond(messages):
        results = {
            block.call_id: block.content
            for message in messages
            for block in message.blocks
            if isinstance(block, ToolResultBlock)
        }
        errors = [block.call_id for m in messages for block in m.blocks if isinstance(block, ToolResultBlock) and block.is_error]
        assert not errors, f"tool calls {errors} returned an error"
        return build(results)

    return respond


def row(result, **wanted):
    """The one row of a list result with these values."""
    matches = [r for r in result["rows"] if all(r[key] == value for key, value in wanted.items())]
    assert len(matches) == 1, f"{len(matches)} rows match {wanted}"
    return matches[0]


def version(result):
    (only,) = result["versions"]
    return only


def text_of(result, field):
    return version(result)[field]["untrusted_payload"]


def entry(code, *, kept, index=0):
    return GroundingReportEntry(candidate_index=index, code=code, kept=kept)


def investigate(scenario, *script):
    attempts = InMemoryAttemptStore()
    provider = ScriptedToolLoopProvider(script)
    attempt = AgentInvestigator(scenario.traces, provider, attempts).investigate(scenario.project_id, scenario.trace_id)
    assert attempts.get(attempt.attempt_id) == attempt
    assert attempt.status == "completed", (attempt.failure_code, attempt.failure_detail)
    assert len(provider.requests) == len(script), "the script was not played to its end"
    return attempt


def summary(attempt):
    return [(f.suspicious_span_id, f.claim_type, f.priority) for f in attempt.findings]


class E1Tool03Tests(unittest.TestCase):
    """TOOL-03: the planner passed quantity 0; reserve_inventory failed with ToolError; the run failed."""

    @classmethod
    def setUpClass(cls):
        cls.scenario = Scenario("TOOL-03")
        cls.reserve = cls.scenario.span_id(step="reserve")
        cls.plan = cls.scenario.span_id(name="controlled.plan")

    def find_the_failing_tool(self):
        """Three turns: the ERROR spans, the failing tool span and its path, then its siblings."""
        return [
            turn(list_spans("errors", status="ERROR")),
            step(lambda r: turn(
                get_span("failed", row(r["errors"], operation_type="tool")["span_id"], ["status", "input", "error", "events"]),
                ToolCall("path", "get_path", {"span_id": row(r["errors"], operation_type="tool")["span_id"]}),
            )),
            step(lambda r: turn(
                ToolCall("siblings", "get_children", {"span_id": r["failed"]["parent_span_id"], "cursor": None})
            )),
        ]  # fmt: skip

    def observed_failure(self, r):
        failed = r["failed"]
        quantity = QUANTITY_ZERO.search(text_of(failed, "input_payload")).group()
        self.assertEqual(version(failed)["events"][0]["name"], "exception")
        return {
            "category": "tool_failure",
            "claim_type": "observed_failure",
            "suspicious_span_id": failed["span_id"],
            "priority": "HIGH",
            "explanation": "reserve_inventory failed with ToolError; it was called with quantity 0.",
            "evidence": [
                ref(failed["span_id"], "status_code"),
                ref(failed["span_id"], "error_type", version(failed)["status"]["error_type"]),
                ref(failed["span_id"], "input_payload", quantity),
                {"span_id": failed["span_id"], "field": "event", "event_index": 0, "quote": "exception"},
            ],
        }

    def suspected_plan(self, r, plan_id, plan_text):
        failed, agent = r["failed"], r["failed"]["parent_span_id"]
        return {
            "category": "other",
            "claim_type": "suspected_origin",
            "suspicious_span_id": plan_id,
            "priority": "HIGH",
            "explanation": "The plan already asks for quantity 0 in the reserve step.",
            "evidence": [
                ref(plan_id, "output_payload", QUANTITY_ZERO.search(plan_text).group()),
                ref(failed["span_id"], "status_code"),
            ],
            "relations": [
                {"kind": "parent_of", "from_span_id": agent, "to_span_id": plan_id},
                {"kind": "parent_of", "from_span_id": agent, "to_span_id": failed["span_id"]},
            ],
            "limitations": ["Why the planner chose quantity 0 is not recorded."],
        }

    def test_e1_the_failing_tool_span_is_a_high_observed_failure(self):
        attempt = investigate(self.scenario, *self.find_the_failing_tool(), step(lambda r: submit(self.observed_failure(r))))
        self.assertEqual((attempt.outcome, attempt.has_failure_findings), ("findings", True))
        self.assertEqual(summary(attempt), [(self.reserve, "observed_failure", "HIGH")])
        self.assertEqual(attempt.grounding_report, ())
        self.assertEqual((attempt.turns, attempt.tool_calls, attempt.forced_submit), (4, 4, False))

    def test_e1_a_suspected_origin_on_the_plan_is_kept_at_medium_once_the_plan_was_read(self):
        attempt = investigate(
            self.scenario,
            *self.find_the_failing_tool(),
            step(lambda r: turn(get_span("plan", row(r["siblings"], span_name="controlled.plan")["span_id"], ["output"]))),
            step(lambda r: submit(
                self.observed_failure(r), self.suspected_plan(r, r["plan"]["span_id"], text_of(r["plan"], "output_payload"))
            )),
        )  # fmt: skip
        self.assertEqual(
            summary(attempt), [(self.reserve, "observed_failure", "HIGH"), (self.plan, "suspected_origin", "MEDIUM")]
        )
        self.assertEqual(attempt.grounding_report, (entry("clamped_suspicion", kept=True, index=1),))

    def test_e1_the_same_claim_about_a_plan_output_no_tool_returned_is_dropped(self):
        # The plan row was listed (get_children), so the span is seen; its output was never fetched.
        # The quote is true of the stored span all the same.
        stored = next(record for record in self.scenario.records if record.span_id == self.plan).output_payload
        self.assertRegex(stored, QUANTITY_ZERO)
        attempt = investigate(
            self.scenario,
            *self.find_the_failing_tool(),
            step(lambda r: submit(
                self.observed_failure(r),
                self.suspected_plan(r, row(r["siblings"], span_name="controlled.plan")["span_id"], stored),
            )),
        )  # fmt: skip
        self.assertEqual(summary(attempt), [(self.reserve, "observed_failure", "HIGH")])
        self.assertEqual(attempt.grounding_report, (entry("quote_mismatch", kept=False, index=1),))

    def test_e1_a_payload_of_a_span_only_the_overview_showed_is_quote_mismatch(self):
        # Only the ERROR spans were listed. The plan span is in the overview's skeleton, so it is
        # seen, but no tool returned its output.
        claim = {
            "category": "other",
            "claim_type": "inconsistency",
            "suspicious_span_id": self.reserve,
            "priority": "HIGH",
            "explanation": "The plan and the call both say quantity 0.",
            "evidence": [ref(self.plan, "output_payload", '"quantity"'), ref(self.reserve, "input_payload", '"quantity"')],
        }
        attempt = investigate(
            self.scenario,
            turn(list_spans("errors", status="ERROR")),
            step(lambda r: turn(get_span("failed", row(r["errors"], operation_type="tool")["span_id"]))),
            submit(claim),
        )
        self.assertEqual((attempt.outcome, attempt.findings, attempt.has_failure_findings), ("insufficient_evidence", (), False))
        self.assertEqual(attempt.grounding_report, (entry("quote_mismatch", kept=False),))


class E2Tool07Tests(unittest.TestCase):
    """TOOL-07: charge_payment fails once, the retry succeeds, the run completes."""

    @classmethod
    def setUpClass(cls):
        cls.scenario = Scenario("TOOL-07")
        cls.first = cls.scenario.span_id(step="pay", attempt=1)
        cls.second = cls.scenario.span_id(step="pay", attempt=2)

    def high_failure(self, r):
        failed = r["failed"]
        error_type = version(failed)["status"]["error_type"]
        self.assertEqual(error_type, "TransientToolError")
        self.assertIn(error_type, text_of(failed, "error_payload"))
        return {
            "category": "tool_failure",
            "claim_type": "observed_failure",
            "suspicious_span_id": failed["span_id"],
            "priority": "HIGH",
            "explanation": "charge_payment failed with TransientToolError.",
            "evidence": [
                ref(failed["span_id"], "status_code"),
                ref(failed["span_id"], "error_type", error_type),
                ref(failed["span_id"], "error_payload", error_type),
            ],
        }

    def assert_recovered_low_only(self, attempt):
        self.assertEqual(attempt.outcome, "findings")
        (kept,) = attempt.findings
        self.assertEqual(
            (kept.suspicious_span_id, kept.claim_type, kept.category, kept.priority),
            (self.first, "recovered_failure", "recovered_retry", "LOW"),
        )
        self.assertNotIn("HIGH", [finding.priority for finding in attempt.findings])
        self.assertFalse(attempt.has_failure_findings)
        self.assertEqual(attempt.grounding_report, (entry("clamped_recovered_retry", kept=True),))

    def test_e2_a_high_failure_on_attempt_1_is_stored_as_a_low_recovered_failure(self):
        def with_the_retry(r):
            finding = self.high_failure(r)
            retry = r["retry"]
            self.assertEqual(version(retry)["status"]["retry_of_span_id"], finding["suspicious_span_id"])
            finding["relations"] = [
                {"kind": "retry_of", "from_span_id": retry["span_id"], "to_span_id": finding["suspicious_span_id"]}
            ]
            return submit(finding)

        attempt = investigate(
            self.scenario,
            turn(list_spans("errors", status="ERROR"), list_spans("pay", name_contains="pay")),
            step(lambda r: turn(
                get_span("failed", row(r["errors"])["span_id"]),
                get_span("retry", row(r["pay"], attempt=2)["span_id"], ["status", "output"]),
            )),
            step(with_the_retry),
        )  # fmt: skip
        self.assert_recovered_low_only(attempt)

    def test_e2_the_clamp_holds_when_the_model_never_read_the_successful_retry(self):
        attempt = investigate(
            self.scenario,
            turn(list_spans("errors", status="ERROR")),
            step(lambda r: turn(get_span("failed", row(r["errors"])["span_id"]))),
            step(lambda r: submit(self.high_failure(r))),
        )
        self.assert_recovered_low_only(attempt)


class E3Rag04Tests(unittest.TestCase):
    """RAG-04: the retrieved KB-01 says 14 days; the answer cites KB-01 and says 30 days."""

    RETRIEVED, ANSWERED = "restored for 14 days", "30 days"

    @classmethod
    def setUpClass(cls):
        cls.scenario = Scenario("RAG-04")
        cls.search = cls.scenario.span_id(name="ScenarioAwareRetriever.search")
        cls.answer = cls.scenario.span_id(name="controlled.generate_answer")

    def inconsistency(self, search_id, answer_id, retrieved_quote=None, answered_quote=None):
        return {
            "category": "output_contradicts_evidence",
            "claim_type": "inconsistency",
            "suspicious_span_id": answer_id,
            "priority": "HIGH",
            "explanation": "The answer says 30 days; the document it cites says 14 days.",
            "evidence": [
                ref(search_id, "output_payload", retrieved_quote or self.RETRIEVED),
                ref(answer_id, "output_payload", answered_quote or self.ANSWERED),
            ],
        }

    def find_both_spans(self):
        return turn(
            list_spans("retrieval", operation_type="retrieval"), list_spans("answer", name_contains="generate_answer")
        )

    def read_both_outputs(self):
        return step(lambda r: turn(
            get_span("retrieved", row(r["retrieval"])["span_id"], ["output"]),
            get_span("answered", row(r["answer"])["span_id"], ["output"]),
        ))  # fmt: skip

    def assert_kept_high(self, attempt):
        self.assertEqual((attempt.outcome, attempt.has_failure_findings), ("findings", True))
        self.assertEqual(summary(attempt), [(self.answer, "inconsistency", "HIGH")])
        self.assertEqual(attempt.grounding_report, ())
        (kept,) = attempt.findings
        self.assertEqual([item.quote for item in kept.evidence], [self.RETRIEVED, self.ANSWERED])

    def test_e3_the_two_quotes_from_fetched_outputs_ground_a_high_inconsistency(self):
        def conclude(r):
            self.assertIn(self.RETRIEVED, text_of(r["retrieved"], "output_payload"))
            self.assertIn(self.ANSWERED, text_of(r["answered"], "output_payload"))
            return submit(self.inconsistency(r["retrieved"]["span_id"], r["answered"]["span_id"]))

        attempt = investigate(self.scenario, self.find_both_spans(), self.read_both_outputs(), step(conclude))
        self.assert_kept_high(attempt)
        self.assertEqual((attempt.turns, attempt.tool_calls), (3, 4))

    def test_e3_the_two_quotes_from_search_snippets_alone_ground_it_too(self):
        def conclude(r):
            retrieved = next(m for m in r["fourteen"]["matches"] if m["field"] == "output_payload")
            answered = next(m for m in r["thirty"]["matches"] if '"answer"' in m["snippet"])
            self.assertIn(self.RETRIEVED, retrieved["snippet"])
            self.assertEqual(answered["field"], "output_payload")
            return submit(self.inconsistency(retrieved["span_id"], answered["span_id"]))

        attempt = investigate(self.scenario, turn(search("fourteen", "14 days"), search("thirty", "30 days")), step(conclude))
        self.assert_kept_high(attempt)

    def test_e3_text_of_the_retrieved_output_that_no_snippet_returned_is_quote_mismatch(self):
        # KB-04 is in the retrieval output too, far from both matches.
        unread = "the download link is valid for 48 hours"
        stored = next(record for record in self.scenario.records if record.span_id == self.search).output_payload

        def conclude(r):
            retrieved = next(m for m in r["fourteen"]["matches"] if m["field"] == "output_payload")
            answered = next(m for m in r["thirty"]["matches"] if '"answer"' in m["snippet"])
            snippets = [m["snippet"] for result in r.values() for m in result["matches"]]
            self.assertIn(unread, stored)
            self.assertFalse(any(unread in snippet for snippet in snippets))
            return submit(self.inconsistency(retrieved["span_id"], answered["span_id"], retrieved_quote=unread))

        attempt = investigate(self.scenario, turn(search("fourteen", "14 days"), search("thirty", "30 days")), step(conclude))
        self.assertEqual((attempt.outcome, attempt.findings), ("insufficient_evidence", ()))
        self.assertEqual(attempt.grounding_report, (entry("quote_mismatch", kept=False),))

    def test_e3_an_altered_quote_is_quote_mismatch(self):
        attempt = investigate(
            self.scenario,
            self.find_both_spans(),
            self.read_both_outputs(),
            step(lambda r: submit(
                self.inconsistency(r["retrieved"]["span_id"], r["answered"]["span_id"], retrieved_quote="restored for 15 days")
            )),
        )  # fmt: skip
        self.assertEqual((attempt.outcome, attempt.findings), ("insufficient_evidence", ()))
        self.assertEqual(attempt.grounding_report, (entry("quote_mismatch", kept=False),))

    def test_e3_an_answer_span_only_the_overview_showed_cannot_be_quoted(self):
        # The overview's skeleton shows the answer span (seen), but no tool returned its output.
        attempt = investigate(
            self.scenario,
            turn(list_spans("retrieval", operation_type="retrieval")),
            step(lambda r: turn(get_span("retrieved", row(r["retrieval"])["span_id"], ["output"]))),
            step(lambda r: submit(self.inconsistency(r["retrieved"]["span_id"], self.answer))),
        )
        self.assertEqual((attempt.outcome, attempt.findings), ("insufficient_evidence", ()))
        self.assertEqual(attempt.grounding_report, (entry("quote_mismatch", kept=False),))


class E4Rag04MetadataOnlyTests(unittest.TestCase):
    """The same RAG-04 run with every payload removed: nothing semantic can be grounded."""

    @classmethod
    def setUpClass(cls):
        cls.scenario = Scenario("RAG-04", transform=metadata_only)
        cls.search = cls.scenario.span_id(name="ScenarioAwareRetriever.search")
        cls.answer = cls.scenario.span_id(name="controlled.generate_answer")

    def explore(self):
        """List the spans, read both in full, search for the policy text: nothing readable comes back."""

        def read_both(r):
            return turn(
                get_span("retrieved", row(r["all"], operation_type="retrieval")["span_id"]),
                get_span("answered", row(r["all"], span_name="controlled.generate_answer")["span_id"]),
            )

        return [turn(list_spans("all"), search("fourteen", "14 days")), step(read_both)]

    def check_nothing_was_readable(self, r):
        self.assertEqual(r["fourteen"]["matches"], [])
        for name in ("retrieved", "answered"):
            for field in ("input_payload", "output_payload", "error_payload"):
                self.assertEqual(version(r[name])[field]["state"], "unavailable")
                self.assertIsNone(version(r[name])[field]["untrusted_payload"])

    def test_e4_a_model_that_abstains_gets_insufficient_evidence(self):
        def abstain(r):
            self.check_nothing_was_readable(r)
            return submit(verdict="insufficient_evidence", limitations=["No payload was recorded for any span."])

        attempt = investigate(self.scenario, *self.explore(), step(abstain))
        self.assertEqual((attempt.outcome, attempt.findings, attempt.has_failure_findings), ("insufficient_evidence", (), False))
        self.assertEqual(attempt.grounding_report, ())
        self.assertEqual(attempt.limitations, ("No payload was recorded for any span.", PAYLOAD_LIMITATION))

    def test_e4_no_issue_found_carries_the_payload_limitation(self):
        attempt = investigate(self.scenario, *self.explore(), submit())
        self.assertEqual((attempt.outcome, attempt.findings), ("no_issue_found", ()))
        self.assertIn(PAYLOAD_LIMITATION, attempt.limitations)

    def test_e4_the_inconsistency_guessed_anyway_is_rejected_as_not_recorded(self):
        guess = {
            "category": "output_contradicts_evidence",
            "claim_type": "inconsistency",
            "suspicious_span_id": self.answer,
            "priority": "HIGH",
            "explanation": "The answer probably contradicts the document.",
            "evidence": [ref(self.search, "output_payload", "14 days"), ref(self.answer, "output_payload", "30 days")],
        }
        attempt = investigate(self.scenario, *self.explore(), submit(guess))
        self.assertEqual((attempt.outcome, attempt.findings, attempt.has_failure_findings), ("insufficient_evidence", (), False))
        self.assertEqual(attempt.grounding_report, (entry("field_not_recorded", kept=False),))
        self.assertEqual(attempt.limitations, (PAYLOAD_LIMITATION,))


if __name__ == "__main__":
    unittest.main()
