"""`reported_error` (`docs/proposals/investigator-agent.md` §9.1): the helper, rule R9b, A5 and A1, triage."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from agent_debugger_api.contracts import PayloadState, StatusCode
from agent_debugger_api.contracts.fakes import InMemoryTraceStore
from agent_debugger_api.investigator import grounding
from agent_debugger_api.investigator.eval.scenarios import load_scenario
from agent_debugger_api.investigator.facts import reported_error_keys
from agent_debugger_api.investigator.ledger import Ledger
from agent_debugger_api.investigator.tools import SPAN_FIELDS, ToolContext, run_tool
from agent_debugger_api.investigator.trace_index import TraceIndex
from agent_debugger_api.investigator.triage import build_overview
from agent_debugger_api.trace_writer.content_hash import content_hash

from tests.investigator.factories import (
    AGENT,
    PAY_2,
    ROOT,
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

FIXTURES = Path(__file__).resolve().parents[3] / "scripts" / "fixtures"
TOOL = 3
TIMEOUT = '{"status": "error", "message": "inventory service timeout"}'


def wrapped(content):
    """A tool's output as LangChain records it when a LangGraph `ToolNode` made the call."""
    return json.dumps({
        "type": "tool",
        "data": {"content": content, "name": "issue_refund", "status": "success"},
    })


class ReportedErrorKeysTests(unittest.TestCase):
    def test_error_shaped_top_level_keys(self):
        cases = {
            TIMEOUT: ("status=error",),
            '{"status": "FAILED"}': ("status=failed",),
            '{"status": " failure "}': ("status=failure",),
            '{"error": "boom"}': ("error",),
            '{"error_message": "boom"}': ("error_message",),
            '{"error": {"code": 7}}': ("error",),
            '{"success": false}': ("success=false",),
            '{"status": "error", "error": "x", "success": false}': (
                "status=error",
                "error",
                "success=false",
            ),
        }
        for payload, keys in cases.items():
            with self.subTest(payload=payload):
                self.assertEqual(reported_error_keys(payload), keys)

    def test_not_error_shaped(self):
        for payload in (
            None,
            "",
            "not json",
            "[1, 2]",
            '"error"',
            '{"status": "ok"}',
            '{"status": 0}',
            '{"error": null}',
            '{"error": ""}',
            '{"error": {}}',
            '{"error_message": []}',
            '{"success": true}',
            '{"success": 0}',  # only the JSON value false counts
            '{"result": {"status": "error", "error": "nested"}}',  # v1 reads top-level keys only
            '{"message": "status error inside text"}',
        ):
            with self.subTest(payload=payload):
                self.assertEqual(reported_error_keys(payload), ())

    def test_the_object_a_tool_node_wraps_is_read(self):
        cases = {
            '{"error": "boom"}': ("error",),
            '{"error_message": "boom"}': ("error_message",),
            '{"success": false}': ("success=false",),
            '{"status": "failed"}': ("status=failed",),
            '{"refunded": 75}': (),
            '{"error": null}': (),
            '{"result": {"error": "nested"}}': (),
            "The error is that the payment failed": (),
            '[{"error": "boom"}]': (),
            '"error"': (),
            '{"error": "boom"': (),
            "": (),
            wrapped('{"error": "boom"}'): (),  # one wrapper is opened, not two
        }
        for content, keys in cases.items():
            with self.subTest(content=content):
                self.assertEqual(reported_error_keys(wrapped(content)), keys)

    def test_only_that_wrapper_is_opened(self):
        content = '{"error": "boom"}'
        for payload in (
            {"data": {"content": content}},
            {"type": "ai", "data": {"content": content}},
            {"type": "tool", "data": [{"content": content}]},
            {"type": "tool", "data": content},
            {"type": "tool", "data": {"error": "boom"}},
            {"type": "tool", "data": {"content": {"error": "boom"}}},
            {"type": "tool", "data": {"text": content}},
            {"type": "tool", "content": content},
            {"messages": [json.loads(wrapped(content))]},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(reported_error_keys(json.dumps(payload)), ())

    def test_an_error_beside_the_data_key_still_counts(self):
        for data in ({"content": '{"refunded": 75}'}, {"id": 4}, None):
            with self.subTest(data=data):
                payload = json.dumps({"type": "tool", "data": data, "error": "boom"})
                self.assertEqual(reported_error_keys(payload), ("error",))

    def test_json_too_deep_to_parse_has_no_keys(self):
        deep = "[" * 100_000
        self.assertEqual(reported_error_keys(deep), ())
        self.assertEqual(reported_error_keys(wrapped(deep)), ())

    def test_returns_no_free_payload_text(self):
        self.assertEqual(
            reported_error_keys('{"error": "secret token abc"}'), ("error",)
        )


def tool_trace(*, status="OK", **payloads):
    """root > agent > tool, the tool with `payloads` (`captured(...)` keyword arguments)."""
    make = error_span if status == "ERROR" else span
    return [
        span(ROOT, start=0, duration=50, operation_type="run"),
        span(AGENT, ROOT, start=1, duration=40, operation_type="agent"),
        make(TOOL, AGENT, start=2, **captured(**payloads)),
    ]


def reported(
    span_number=TOOL,
    *,
    field="output_payload",
    quote='"status": "error"',
    priority="MEDIUM",
    **more,
):
    return finding(
        claim_type="reported_error",
        category="tool_failure",
        suspicious_span_id=sid(span_number),
        priority=priority,
        explanation="The tool returned an error in its output.",
        evidence=[evidence(span_number, field, quote=quote)],
        **more,
    )


class R9bTests(unittest.TestCase):
    """Rule R9b `no_reported_error`, on the ledger (every span read) and on a snapshot."""

    def sources(self, records):
        ctx = ToolContext(TraceIndex.from_trace(read(*records)), Ledger())
        for span_id in ctx.index.order:
            result = run_tool(
                ctx,
                "get_span",
                {"span_id": span_id, "fields": list(SPAN_FIELDS), "offset": None},
            )
            self.assertFalse(result.is_error, result.content)
        return {
            "ledger": grounding.LedgerEvidence(ctx.index, ctx.ledger),
            "snapshot": grounding.SnapshotEvidence(snapshot_of(*records)),
        }

    def ground(self, records, raw):
        return {
            name: grounding.ground(source, output(raw))
            for name, source in self.sources(records).items()
        }

    def assert_rejected(self, records, raw, code="no_reported_error"):
        for name, result in self.ground(records, raw).items():
            with self.subTest(source=name):
                self.assertEqual(result.findings, ())
                self.assertEqual([entry.code for entry in result.report], [code])

    def assert_kept(self, records, raw, priority="MEDIUM", codes=()):
        for name, result in self.ground(records, raw).items():
            with self.subTest(source=name):
                (kept,) = result.findings
                self.assertEqual(kept.claim_type, "reported_error")
                self.assertEqual(kept.priority, priority)
                self.assertEqual([entry.code for entry in result.report], list(codes))

    def test_kept_on_an_ok_span_whose_output_reports_an_error(self):
        self.assert_kept(tool_trace(output=TIMEOUT), reported())

    def test_kept_on_a_wrapped_output_however_the_quote_is_escaped(self):
        records = tool_trace(output=wrapped('{"error": "payment timed out", "id": 4}'))
        for quote in (
            '"error": "payment timed out"',  # as the tool returned it
            '\\"error\\": \\"payment timed out\\"',  # as the payload stores it
            "payment timed out",
        ):
            with self.subTest(quote=quote):
                self.assert_kept(records, reported(quote=quote))
        for quote in ('"error": "payment failed"', '"error":"payment timed out"'):
            with self.subTest(quote=quote):
                self.assert_rejected(records, reported(quote=quote), "quote_mismatch")

    def test_rejected_on_a_wrapped_output_without_an_error(self):
        records = tool_trace(output=wrapped('{"refunded": 75}'))
        self.assert_rejected(records, reported(quote='"refunded": 75'))

    def test_success_false_is_kept(self):
        self.assert_kept(
            tool_trace(output='{"success": false, "id": 4}'),
            reported(quote='"success": false'),
        )

    def test_rejected_on_an_error_span(self):
        records = tool_trace(status="ERROR", output=TIMEOUT)
        self.assertEqual(records[-1].status_code, StatusCode.ERROR)
        self.assert_rejected(records, reported())

    def test_rejected_when_the_quote_is_from_the_input(self):
        records = tool_trace(input='{"status": "error"}', output=TIMEOUT)
        self.assert_rejected(records, reported(field="input_payload"))

    def test_rejected_when_error_is_empty(self):
        self.assert_rejected(
            tool_trace(output='{"error": "", "id": 4}'), reported(quote='"error": ""')
        )

    def test_rejected_when_the_error_key_is_nested(self):
        records = tool_trace(output='{"result": {"status": "error"}}')
        self.assert_rejected(records, reported())

    def test_rejected_when_the_quote_is_from_another_span(self):
        records = [
            *tool_trace(output=TIMEOUT),
            span(4, AGENT, start=5, **captured(output='{"status": "ok"}')),
        ]
        raw = reported(4, quote='"status": "ok"')
        self.assert_rejected(records, raw)

    def test_high_is_capped_at_medium(self):
        self.assert_kept(
            tool_trace(output=TIMEOUT),
            reported(priority="HIGH"),
            "MEDIUM",
            ["clamped_priority"],
        )

    def test_on_a_recovered_retry_it_is_low(self):
        records = retry_trace("ERROR", "OK")
        records[-1] = records[-1].model_copy(
            update={"output_state": PayloadState.CAPTURED, "output_payload": TIMEOUT}
        )
        for name, result in self.ground(records, reported(PAY_2)).items():
            with self.subTest(source=name):
                (kept,) = result.findings
                self.assertEqual(kept.priority, "LOW")
                self.assertIn(
                    "clamped_recovered_retry", [entry.code for entry in result.report]
                )

    def test_other_claim_types_are_unaffected(self):
        # an observed_failure on the same OK span still fails R9, not R9b
        raw = finding(
            suspicious_span_id=sid(TOOL),
            evidence=[evidence(TOOL, "output_payload", quote='"error"')],
        )
        self.assert_rejected(tool_trace(output=TIMEOUT), raw, "no_failure_evidence")


def index_of(records):
    store = InMemoryTraceStore(content_hash)
    store.insert_spans(list(records))
    return TraceIndex.from_trace(
        store.get_trace(records[0].project_id, records[0].trace_id)
    )


class TriageTests(unittest.TestCase):
    def test_e6b_span_is_flagged_as_a_silent_signal_with_its_reason(self):
        scenario = load_scenario("E6b", FIXTURES)
        flagged = build_overview(index_of(scenario.records)).flagged
        silent = scenario.facts["silent_span"]
        row = next(row for row in flagged if row.span_id == silent)
        self.assertEqual(row.kind, "silent")
        self.assertIn("output reports status=error", row.reasons)
        self.assertNotIn(
            "inventory service timeout",
            build_overview(index_of(scenario.records)).to_text(),
        )

    def test_ranked_after_errors_and_before_recovered_groups(self):
        records = [
            *retry_trace("ERROR", "OK"),
            span(20, AGENT, start=30, **captured(output=TIMEOUT)),
            error_span(21, AGENT, start=32),
        ]
        rows = build_overview(index_of(records)).flagged
        kinds = {row.span_id: (row.rank, row.kind) for row in rows}
        self.assertEqual(kinds[sid(20)][1], "silent")
        self.assertLess(kinds[sid(21)][0], kinds[sid(20)][0])
        recovered = [rank for rank, kind in kinds.values() if kind == "retry_recovered"]
        self.assertTrue(recovered)
        self.assertLess(kinds[sid(20)][0], min(recovered))

    def test_an_ok_span_with_error_null_is_not_flagged(self):
        records = tool_trace(output=json.dumps({"error": None, "result": 3}))
        flagged = build_overview(index_of(records)).flagged
        self.assertNotIn(sid(TOOL), [row.span_id for row in flagged])


if __name__ == "__main__":
    unittest.main()
