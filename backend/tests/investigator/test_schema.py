"""Structured output schema: proposal §9 tests 17 and 18 (O)."""

import json
import unittest

from agent_debugger_api.investigator.schema import (
    InvalidOutput,
    InvestigatorOutput,
    output_json_schema,
    parse_output,
    parse_output_trimmed,
)
from pydantic import ValidationError

from tests.investigator.factories import RESERVE, evidence, finding, output_dict, sid


def invalid(raw):
    """The kind of the failure (the part before the first ":"), or None when the output is valid."""
    detail = invalid_detail(raw)
    return None if detail is None else detail.split(":", 1)[0]


def invalid_detail(raw):
    try:
        parse_output(raw)
    except InvalidOutput as error:
        return str(error)
    return None


class TrimProseTests(unittest.TestCase):
    def test_an_over_long_limitation_is_cut_with_an_ellipsis_and_kept(self):
        output, trimmed = parse_output_trimmed(output_dict(finding(), limitations=["l" * 301, "short"]))
        self.assertEqual(output.limitations, ("l" * 299 + "…", "short"))
        self.assertEqual(len(output.limitations[0]), 300)
        self.assertEqual(trimmed, ("limitations.0",))

    def test_too_many_limitations_keep_the_first(self):
        raw = output_dict(finding(limitations=["a", "b", "c", "d"]), limitations=[str(n) for n in range(7)])
        output, trimmed = parse_output_trimmed(raw)
        self.assertEqual(output.limitations, ("0", "1", "2", "3", "4"))
        self.assertEqual(output.findings[0].limitations, ("a", "b", "c"))
        self.assertEqual(trimmed, ("limitations", "findings.0.limitations"))

    def test_an_over_long_explanation_is_cut(self):
        output, trimmed = parse_output_trimmed(output_dict(finding(explanation="x" * 900)))
        self.assertEqual(output.findings[0].explanation, "x" * 599 + "…")
        self.assertEqual(trimmed, ("findings.0.explanation",))

    def test_an_over_long_quote_is_never_trimmed(self):
        raw = output_dict(finding(evidence=[evidence(RESERVE, "input_payload", quote="q" * 201)]))
        self.assertEqual(invalid_detail(raw), "schema_mismatch:findings.0.evidence.0.quote:string_too_long,findings.0.evidence:too_short")

    def test_evidence_ids_types_priority_and_relations_are_untouched(self):
        relations = [{"kind": "parent_of", "from_span_id": sid(2), "to_span_id": sid(5)}] * 5
        raw = output_dict(finding(claim_type="x" * 700, priority="p" * 700, relations=relations, limitations=["n" * 400]))
        detail = invalid_detail(raw)
        for path in ("findings.0.claim_type:literal_error", "findings.0.priority:literal_error", "findings.0.relations:too_long"):
            self.assertIn(path, detail)
        self.assertNotIn("limitations", detail)  # the prose was trimmed; the rest still fails

    def test_the_input_is_not_changed_and_valid_output_reports_nothing(self):
        raw = output_dict(finding(), limitations=["l" * 301])
        before = json.dumps(raw)
        self.assertEqual(parse_output_trimmed(output_dict(finding()))[1], ())
        parse_output_trimmed(raw)
        self.assertEqual(json.dumps(raw), before)


class MismatchDetailTests(unittest.TestCase):
    def test_a_bad_claim_type_and_a_missing_field(self):
        bad = finding(claim_type="proven_root_cause")
        del bad["priority"]
        self.assertEqual(
            invalid_detail(output_dict(bad)),
            "schema_mismatch:findings.0.claim_type:literal_error,findings.0.priority:missing",
        )

    def test_values_and_invented_keys_never_appear(self):
        secret = "sk-ant-api03-SECRETVALUE0123456789"
        bad = finding(claim_type=secret, explanation=secret * 30, **{secret: secret, "api_key": secret})
        bad["evidence"] = [{"span_id": secret, "field": "status_code", "quote": secret, secret: 1}]
        detail = invalid_detail({**output_dict(bad), "token": secret})
        self.assertTrue(detail.startswith("schema_mismatch:"), detail)
        for text in (secret, "SECRETVALUE", "sk-ant", "api_key", "token"):
            self.assertNotIn(text, detail)
        self.assertIn("findings.0.claim_type:literal_error", detail)
        self.assertIn("*:extra_forbidden", detail)

    def test_at_most_five_errors(self):
        bad = {key: 1 for key in ("category", "claim_type", "priority", "explanation", "suspicious_span_id")}
        bad["evidence"] = []
        detail = invalid_detail(output_dict(bad))
        self.assertEqual(len(detail.removeprefix("schema_mismatch:").split(",")), 5)

    def test_an_error_on_the_whole_object_is_shown_as_dollar(self):
        self.assertEqual(invalid_detail(output_dict(finding(), verdict="no_issue_found")), "schema_mismatch:$:value_error")


class OutputSchemaTests(unittest.TestCase):
    def test_17_a_valid_output_parses_from_an_object_and_from_text(self):
        full = finding(
            evidence=[
                evidence(RESERVE),
                evidence(RESERVE, "event", event_index=0, quote="ToolError"),
                evidence(RESERVE, "attribute", key="debugger.step"),
                {"span_id": sid(RESERVE), "content_hash": "0123456789ab", "field": "input_payload", "quote": '"quantity":0'},
            ],
            relations=[{"kind": "parent_of", "from_span_id": sid(2), "to_span_id": sid(RESERVE)}],
            limitations=["The tool's own error code is not recorded."],
        )
        raw = output_dict(full, limitations=["Payloads were captured."])
        parsed = parse_output(raw)
        self.assertEqual(parsed, parse_output(json.dumps(raw)))
        self.assertEqual(parsed.findings[0].evidence[1].event_index, 0)
        self.assertEqual(parsed.findings[0].suspicious_span_id, sid(RESERVE))
        with self.assertRaises(ValidationError):  # frozen: grounding cannot change its input
            parsed.findings[0].priority = "LOW"

    def test_17_each_limit_and_unknown_field_is_rejected(self):
        cases = {
            "unknown field on the output": {**output_dict(finding()), "confidence": 0.9},
            "unknown field on a finding": output_dict(finding(root_cause=True)),
            "unknown field on an evidence ref": output_dict(finding(evidence=[evidence(RESERVE, note="x")])),
            "seventh evidence ref": output_dict(finding(evidence=[evidence(RESERVE)] * 7)),
            "no evidence": output_dict(finding(evidence=[])),
            "sixth finding": output_dict(*[finding()] * 6),
            "over-long quote": output_dict(finding(evidence=[evidence(RESERVE, "error_payload", quote="q" * 201)])),
            "empty limitation": output_dict(finding(), limitations=[""]),
            "fifth relation": output_dict(finding(relations=[{"kind": "parent_of", "from_span_id": sid(2), "to_span_id": sid(5)}] * 5)),
            "span id that is not 16 hex": output_dict(finding(suspicious_span_id="reserve")),
            "unknown category": output_dict(finding(category="root_cause")),
            "unknown claim type": output_dict(finding(claim_type="proven_root_cause")),
            "priority as a number": output_dict(finding(priority=0.9)),
            "unknown evidence field": output_dict(finding(evidence=[evidence(RESERVE, "stack_trace")])),
            "negative event index": output_dict(finding(evidence=[evidence(RESERVE, "event", event_index=-1)])),
            "wrong schema version": {**output_dict(finding()), "schema_version": 2},
            "missing verdict": {"schema_version": 1, "findings": []},
        }
        for name, raw in cases.items():
            with self.subTest(name):
                self.assertEqual(invalid(raw), "schema_mismatch")
        # The boundary values themselves are accepted.
        parse_output(output_dict(*[finding(evidence=[evidence(RESERVE)] * 6, explanation="x" * 600)] * 5))

    def test_18_verdict_and_findings_must_agree(self):
        self.assertEqual(invalid(output_dict(verdict="findings")), "schema_mismatch")
        self.assertEqual(invalid(output_dict(finding(), verdict="no_issue_found")), "schema_mismatch")
        self.assertEqual(invalid(output_dict(finding(), verdict="insufficient_evidence")), "schema_mismatch")
        for verdict in ("no_issue_found", "insufficient_evidence"):
            self.assertEqual(parse_output(output_dict(verdict=verdict)).findings, ())

    def test_text_that_is_not_one_json_object_is_invalid(self):
        self.assertEqual(invalid("I found no issue."), "not_json")
        self.assertEqual(invalid('```json\n{"verdict": "no_issue_found"}\n```'), "not_json")
        self.assertEqual(invalid("[]"), "not_an_object")
        self.assertEqual(invalid('"no_issue_found"'), "not_an_object")

    def test_an_invalid_output_error_never_repeats_the_output(self):
        secret = "sk-synthetic-secret-value"
        self.assertNotIn(secret, invalid(output_dict(finding(explanation=secret, extra=secret))))
        self.assertNotIn(secret, invalid(secret))

    def test_the_json_schema_handed_to_the_provider_describes_the_output(self):
        schema = output_json_schema()
        self.assertEqual(sorted(schema["properties"]), ["findings", "limitations", "schema_version", "verdict"])
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["properties"]["findings"]["maxItems"], 5)
        self.assertEqual(schema["$defs"]["CandidateFinding"]["properties"]["evidence"]["maxItems"], 6)
        json.dumps(schema)  # plain data
        self.assertEqual(InvestigatorOutput.model_validate(output_dict()).verdict, "no_issue_found")


if __name__ == "__main__":
    unittest.main()
