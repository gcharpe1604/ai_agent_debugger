"""Grounding against the evidence ledger (`docs/proposals/investigator-agent.md` §9).

The rules are the ones `test_grounding.py` tests on a snapshot. Here the
evidence is `LedgerEvidence`: the trace index for what is recorded, the ledger
for what a tool returned. Every ledger is filled through `run_tool`, so a test
can only quote what a real tool result showed.

    R1   unknown_span (not in the trace) and unseen_span (never returned), for
         evidence, the suspect and a relation endpoint
    R6   a quote must be in returned text: a fetched slice, a search snippet,
         two adjacent slices; not text after next_offset that was never fetched
    R2   a conflicted span with and without the right content_hash
    R3/4 an event or attribute on an unseen span; on a seen one, read from the index
    A5   priority caps, on both evidence sources
    and  the unchanged rules give the same result on both sources (parity)
"""

import random
import unittest

from agent_debugger_api.investigator import grounding
from agent_debugger_api.investigator.grounding import (
    PAYLOAD_LIMITATION,
    PRIORITY_CAPS,
    Evidence,
    GroundingReportEntry,
    LedgerEvidence,
    SnapshotEvidence,
)
from agent_debugger_api.investigator.ledger import Ledger
from agent_debugger_api.investigator.schema import CandidateFinding, EvidenceRef, Relation
from agent_debugger_api.investigator.snapshot import HASH_PREFIX
from agent_debugger_api.investigator.tools import PAYLOAD_SLICE_CHARS, SPAN_FIELDS, ToolContext, run_tool
from agent_debugger_api.investigator.trace_index import TraceIndex
from agent_debugger_api.investigator.triage import build_overview
from tests.contracts.factories import T0, TRACE_2
from tests.investigator.factories import (
    AGENT,
    ORDER,
    PAY_1,
    PAY_2,
    PLAN,
    RESERVE,
    ROOT,
    captured,
    error_span,
    evidence,
    failed_tool_trace,
    finding,
    output,
    read,
    retry_trace,
    sid,
    snapshot_of,
    span,
)
from tests.investigator.test_grounding_fuzz import SEEDS, random_output

MISSING = "f" * 16
LONG = 9  # span number of the long-payload span

# A payload of three slices. BOUNDARY lies across the end of the first slice;
# DEEP is in the second slice only; LAST is in the third.
BOUNDARY, DEEP, LAST = "BOUNDARY-PHRASE", "DEEP-MARKER", "LAST-MARKER"
LONG_OUTPUT = (
    "HEAD-MARKER " + "x" * (PAYLOAD_SLICE_CHARS - 12 - 5) + BOUNDARY + "y" * 1000 + DEEP + "z" * 2500 + LAST + "!" * 40
)
assert LONG_OUTPUT.index(BOUNDARY) == PAYLOAD_SLICE_CHARS - 5
assert PAYLOAD_SLICE_CHARS < LONG_OUTPUT.index(DEEP) < 2 * PAYLOAD_SLICE_CHARS < LONG_OUTPUT.index(LAST)


def candidate(**overrides) -> CandidateFinding:
    """The factories' default finding: an observed failure on the reserve span, citing its status."""
    return CandidateFinding.model_validate(finding(**overrides))


def plain(**overrides) -> CandidateFinding:
    """No suspect, `completeness`: only R1 to R7 can reject it."""
    fields = {"category": "other", "claim_type": "completeness", "suspicious_span_id": None, "priority": "LOW"}
    fields.update(overrides)
    return candidate(**fields)


def relation(kind: str, source: int | str, target: int | str) -> dict:
    as_id = lambda value: value if isinstance(value, str) else sid(value)  # noqa: E731
    return {"kind": kind, "from_span_id": as_id(source), "to_span_id": as_id(target)}


def ref(number: int, field: str = "status_code", **more) -> EvidenceRef:
    return EvidenceRef.model_validate(evidence(number, field, **more))


class LedgerCase(unittest.TestCase):
    """One trace, an empty ledger and the evidence built on both. Tools are run as a model would call them."""

    records = staticmethod(failed_tool_trace)

    def setUp(self):
        self.use(*self.records())

    def use(self, *records):
        self.ctx = ToolContext(TraceIndex.from_trace(read(*records)), Ledger())
        self.evidence = LedgerEvidence(self.ctx.index, self.ctx.ledger)  # reads the ledger as it grows

    def tool(self, name: str, **args) -> dict:
        result = run_tool(self.ctx, name, args)
        self.assertFalse(result.is_error, result.content)
        return result.content

    def get_span(self, number: int, *fields: str, offset=None) -> dict:
        return self.tool("get_span", span_id=sid(number), fields=list(fields or SPAN_FIELDS), offset=offset)

    def list_all(self) -> dict:
        return self.tool("list_spans", operation_type=None, status=None, name_contains=None, cursor=None)

    def read_everything(self):
        for span_id in self.ctx.index.order:
            self.tool("get_span", span_id=span_id, fields=list(SPAN_FIELDS), offset=None)

    def reject(self, **overrides):
        return grounding.reject_code(self.evidence, candidate(**overrides))

    def reject_plain(self, *refs: dict, **overrides):
        return grounding.reject_code(self.evidence, plain(evidence=list(refs), **overrides))


class ProtocolTests(LedgerCase):
    def test_both_sources_satisfy_the_evidence_protocol(self):
        self.assertIsInstance(self.evidence, Evidence)
        self.assertIsInstance(SnapshotEvidence(snapshot_of(*failed_tool_trace())), Evidence)

    def test_a_snapshot_is_grounded_through_snapshot_evidence(self):
        snapshot = snapshot_of(*failed_tool_trace())
        model_output = output(finding(), finding(suspicious_span_id=MISSING))
        self.assertEqual(grounding.ground(snapshot, model_output), grounding.ground(SnapshotEvidence(snapshot), model_output))
        self.assertIsNone(grounding.reject_code(SnapshotEvidence(snapshot), candidate()))

    def test_a_snapshot_never_reports_unseen_span(self):
        # The whole snapshot was sent, so a rendered span is a seen span.
        source = SnapshotEvidence(snapshot_of(*failed_tool_trace()))
        self.assertTrue(all(source.seen(sid(n)) for n in (ROOT, AGENT, PLAN, ORDER, RESERVE)))
        self.assertFalse(source.seen(MISSING))
        self.assertEqual(grounding.reject_code(source, candidate(suspicious_span_id=MISSING)), "unknown_span")


class R1SeenTests(LedgerCase):
    def test_a_span_that_is_not_in_the_trace_is_unknown_and_one_never_returned_is_unseen(self):
        self.get_span(RESERVE, "status")
        self.assertIsNone(self.reject())  # reserve was returned
        cases = {
            "evidence": lambda span_id: {"evidence": [evidence(RESERVE), {"span_id": span_id, "field": "status_code"}]},
            "suspect": lambda span_id: {"suspicious_span_id": span_id},
        }
        for where, overrides in cases.items():
            with self.subTest(where=where, span="not in the trace"):
                self.assertEqual(self.reject(**overrides(MISSING)), "unknown_span")
            with self.subTest(where=where, span="in the trace, never returned"):
                self.assertFalse(self.ctx.ledger.seen(sid(ORDER)))
                self.assertEqual(self.reject(**overrides(sid(ORDER))), "unseen_span")

    def test_a_relation_to_an_unknown_or_unseen_span_is_dropped_even_when_it_is_recorded(self):
        self.get_span(RESERVE, "status")
        self.assertFalse(self.ctx.ledger.seen(sid(AGENT)))
        true_but_unseen = relation("parent_of", AGENT, RESERVE)
        for bad in (true_but_unseen, relation("parent_of", MISSING, RESERVE)):
            result = grounding.ground(self.evidence, output(finding(relations=[bad])))
            self.assertEqual(result.findings[0].relations, ())
            self.assertEqual([(e.code, e.kept) for e in result.report], [("relation_dropped", True)])
        self.get_span(AGENT, "status")
        result = grounding.ground(self.evidence, output(finding(relations=[true_but_unseen])))
        self.assertEqual((len(result.findings[0].relations), result.report), (1, ()))

    def test_unknown_span_is_reported_before_unseen_span(self):
        both = {"evidence": [evidence(RESERVE), evidence(ORDER)], "suspicious_span_id": MISSING}
        self.assertEqual(self.reject(**both), "unknown_span")

    def test_a_real_span_of_another_trace_is_unknown(self):
        other = TraceIndex.from_trace(read(span(40, operation_type="run")))
        self.assertIn(sid(40), other)
        self.get_span(RESERVE, "status")
        self.assertEqual(self.reject(evidence=[evidence(RESERVE), evidence(40)]), "unknown_span")
        self.assertNotEqual(TRACE_2, self.ctx.index.trace_id)

    def test_nothing_is_seen_before_a_tool_returns_it_not_even_from_the_overview(self):
        overview = build_overview(self.ctx.index).to_text()
        self.assertIn(sid(RESERVE), overview)  # the model can read the ID there
        self.assertEqual(self.reject(), "unseen_span")  # and still has to fetch the span

    def test_every_reader_tool_makes_the_spans_it_returns_seen(self):
        calls = {
            "list_spans": {"operation_type": None, "status": "ERROR", "name_contains": None, "cursor": None},
            "get_span": {"span_id": sid(RESERVE), "fields": ["status"], "offset": None},
            "get_path": {"span_id": sid(RESERVE)},
            "get_children": {"span_id": sid(AGENT), "cursor": None},
            "search_trace": {"text": "reserve_inventory", "cursor": None},
        }
        for name, args in calls.items():
            with self.subTest(tool=name):
                self.setUp()
                self.assertEqual(self.reject(), "unseen_span")
                self.tool(name, **args)
                self.assertIsNone(self.reject())

    def test_an_error_result_makes_nothing_seen(self):
        result = run_tool(self.ctx, "get_span", {"span_id": sid(RESERVE), "fields": [], "offset": None})
        self.assertTrue(result.is_error)
        self.assertEqual(self.reject(), "unseen_span")

    def test_asking_about_a_span_does_not_make_it_seen(self):
        self.tool("get_children", span_id=sid(AGENT), cursor=None)  # returns the children, not the agent span
        self.assertEqual(self.reject_plain(evidence(AGENT)), "unseen_span")
        self.assertIsNone(self.reject_plain(evidence(PLAN)))


class R6QuoteTests(LedgerCase):
    @staticmethod
    def records():
        return [*failed_tool_trace(), span(LONG, AGENT, start=20, **captured(output=LONG_OUTPUT))]

    def quote(self, text: str, number: int = LONG, field: str = "output_payload", **more):
        return self.reject_plain(evidence(number, field, quote=text, **more))

    def test_a_quote_from_a_fetched_slice_is_kept(self):
        first = self.get_span(LONG, "output")["versions"][0]["output_payload"]
        self.assertEqual((first["offset"], first["next_offset"]), (0, PAYLOAD_SLICE_CHARS))
        self.assertIsNone(self.quote("HEAD-MARKER"))
        self.assertIsNone(self.quote(BOUNDARY[:5]))  # the part of the phrase that is in this slice

    def test_a_quote_from_text_after_next_offset_that_was_never_fetched_is_a_mismatch(self):
        self.get_span(LONG, "output")
        self.assertIn(DEEP, self.ctx.index.span(sid(LONG)).output_payload)  # recorded, and not read
        self.assertEqual(self.quote(DEEP), "quote_mismatch")
        self.assertEqual(self.quote(LAST), "quote_mismatch")
        self.get_span(LONG, "output", offset=PAYLOAD_SLICE_CHARS)
        self.assertIsNone(self.quote(DEEP))
        self.assertEqual(self.quote(LAST), "quote_mismatch")  # the third slice is still unread

    def test_a_quote_across_two_fetched_adjacent_slices_is_kept(self):
        self.get_span(LONG, "output")
        self.assertEqual(self.quote(BOUNDARY), "quote_mismatch")  # its end is in the next slice
        self.get_span(LONG, "output", offset=PAYLOAD_SLICE_CHARS)
        self.assertIsNone(self.quote(BOUNDARY))

    def test_a_quote_is_not_joined_across_a_slice_that_was_not_fetched(self):
        self.get_span(LONG, "output")
        self.get_span(LONG, "output", offset=2 * PAYLOAD_SLICE_CHARS)
        self.assertIsNone(self.quote(LAST))
        self.assertEqual(self.quote(BOUNDARY), "quote_mismatch")
        self.assertEqual(self.quote(DEEP), "quote_mismatch")

    def test_a_search_snippet_is_quotable_and_the_text_around_it_is_not(self):
        (match,) = self.tool("search_trace", text=DEEP, cursor=None)["matches"]
        self.assertEqual((match["span_id"], match["field"]), (sid(LONG), "output_payload"))
        self.assertIsNone(self.quote(DEEP))
        self.assertIsNone(self.quote("y" * 20 + DEEP + "z" * 20))
        self.assertEqual(self.quote("HEAD-MARKER"), "quote_mismatch")  # same field, outside the snippet
        self.assertEqual(self.quote(BOUNDARY), "quote_mismatch")

    def test_one_different_character_is_a_mismatch(self):
        self.get_span(RESERVE, "input")
        self.assertIsNone(self.quote('"quantity":0', RESERVE, "input_payload"))
        self.assertEqual(self.quote('"quantity":1', RESERVE, "input_payload"), "quote_mismatch")
        self.assertEqual(self.quote('"Quantity":0', RESERVE, "input_payload"), "quote_mismatch")  # case-sensitive

    def test_a_quote_must_be_in_the_text_of_the_cited_span_and_field(self):
        self.get_span(RESERVE, "input", "error")
        self.get_span(PLAN, "output")
        with self.subTest("right text, another field of the same span"):
            self.assertEqual(self.quote("reserve_inventory", RESERVE, "error_payload"), "quote_mismatch")
        with self.subTest("right text, another span"):
            self.assertEqual(self.quote("reserve_inventory", PLAN, "output_payload"), "quote_mismatch")
        with self.subTest("the field was recorded and never returned"):
            self.assertTrue(self.ctx.ledger.seen(sid(PLAN)))
            self.list_all()
            self.assertEqual(self.quote('"quantity":2', ORDER, "output_payload"), "quote_mismatch")
            self.get_span(ORDER, "output")
            self.assertIsNone(self.quote('"quantity":2', ORDER, "output_payload"))

    def test_text_fields_need_the_tool_result_that_returned_them(self):
        self.list_all()  # rows: identity and status, the span name, no descriptions or error types
        self.assertIsNone(self.quote("span-5", RESERVE, "span_name"))
        self.assertEqual(self.quote("ToolError", RESERVE, "error_type"), "quote_mismatch")
        self.get_span(RESERVE, "status")
        self.assertIsNone(self.quote("ToolError", RESERVE, "error_type"))
        self.assertEqual(self.quote("ToolErrorX", RESERVE, "error_type"), "quote_mismatch")

    def test_a_value_field_is_compared_with_the_stored_value_once_the_span_is_seen(self):
        # status_code, attempt and retry_of_span_id are shown as values, so the ledger holds no text for them.
        self.list_all()
        self.assertIsNone(self.quote("ERROR", RESERVE, "status_code"))
        self.assertEqual(self.quote("OK", RESERVE, "status_code"), "quote_mismatch")
        self.assertIsNone(self.quote("1", RESERVE, "attempt"))
        self.assertEqual(self.quote("2", RESERVE, "attempt"), "quote_mismatch")

    def test_an_empty_quote_is_never_found(self):
        self.read_everything()
        for field in ("status_code", "input_payload", "span_name"):
            with self.subTest(field=field):
                self.assertEqual(self.quote("", RESERVE, field), "quote_mismatch")
        self.assertIsNone(self.reject_plain(evidence(RESERVE, "input_payload")))  # no quote at all is allowed

    def test_line_endings_and_unicode_form_do_not_matter(self):
        self.use(*failed_tool_trace(), span(LONG, AGENT, start=20, **captured(output="line one\r\ncafé two")))
        self.get_span(LONG, "output")
        self.assertIsNone(self.quote("one\ncafé two"))

    def test_a_quote_with_the_redaction_marker_cites_nothing_recorded(self):
        self.use(*failed_tool_trace(), span(LONG, AGENT, start=20, output_state="redacted", output_payload='{"card":"[redacted]","name":"Ada"}'))
        self.get_span(LONG, "output")
        self.assertIsNone(self.quote('"name":"Ada"'))
        self.assertEqual(self.quote('"card":"[redacted]"'), "field_not_recorded")


def two_reserve_versions():
    """failed_tool_trace with the reserve span stored twice: different description and input."""
    records = [record for record in failed_tool_trace() if record.span_id != sid(RESERVE)]
    for description, quantity in (("first reading", 0), ("second reading", 5)):
        records.append(
            error_span(RESERVE, AGENT, start=6, attempt=1, status_description=description,
                       attributes={"debugger.step": "reserve"}, **captured(input=f'{{"quantity":{quantity}}}'))
        )
    return records


class R2ConflictedSpanTests(LedgerCase):
    records = staticmethod(two_reserve_versions)

    def setUp(self):
        super().setUp()
        index = self.ctx.index
        self.assertTrue(index.is_conflicted(sid(RESERVE)))
        by_description = {v.record.status_description: v.content_hash[:HASH_PREFIX] for v in index.versions(sid(RESERVE))}
        self.first, self.second = by_description["first reading"], by_description["second reading"]

    def cite(self, field: str = "status_code", **more):
        return self.reject_plain(evidence(RESERVE, field, **more))

    def test_without_a_hash_or_with_a_wrong_one_the_version_is_ambiguous(self):
        shown = self.get_span(RESERVE, "status", "input")
        self.assertEqual({v["content_hash"] for v in shown["versions"]}, {self.first, self.second})
        self.assertEqual(self.cite(), "ambiguous_version")
        self.assertEqual(self.cite(content_hash="0" * HASH_PREFIX), "ambiguous_version")
        self.assertEqual(self.cite("input_payload", quote='"quantity":0'), "ambiguous_version")

    def test_with_the_right_hash_the_quote_is_read_from_that_version(self):
        self.get_span(RESERVE, "status", "input")
        self.assertIsNone(self.cite(content_hash=self.first))
        self.assertIsNone(self.cite("status_description", quote="first reading", content_hash=self.first))
        self.assertIsNone(self.cite("input_payload", quote='"quantity":5', content_hash=self.second))

    def test_a_quote_from_the_other_version_is_a_mismatch(self):
        self.get_span(RESERVE, "status", "input")
        self.assertEqual(self.cite("status_description", quote="second reading", content_hash=self.first), "quote_mismatch")
        self.assertEqual(self.cite("input_payload", quote='"quantity":0', content_hash=self.second), "quote_mismatch")

    def test_a_search_snippet_belongs_to_the_version_it_was_found_in(self):
        (match,) = self.tool("search_trace", text="second reading", cursor=None)["matches"]
        self.assertEqual(match["content_hash"], self.second)
        self.assertIsNone(self.cite("status_description", quote="second reading", content_hash=self.second))
        self.assertEqual(self.cite("status_description", quote="second reading", content_hash=self.first), "quote_mismatch")

    def test_the_span_name_is_quoted_with_either_hash(self):
        self.list_all()  # a row has the name and no hash
        for content_hash in (self.first, self.second):
            self.assertIsNone(self.cite("span_name", quote="span-5", content_hash=content_hash))
        self.assertEqual(self.cite("span_name", quote="span-5"), "ambiguous_version")

    def test_a_span_stored_once_ignores_a_hash(self):
        self.get_span(PLAN, "output")
        cited = evidence(PLAN, "output_payload", quote='"quantity":0', content_hash="0" * HASH_PREFIX)
        self.assertIsNone(self.reject_plain(cited))  # as on a snapshot


class R3R4EventAndAttributeTests(LedgerCase):
    @staticmethod
    def records():
        return [*failed_tool_trace(), span(LONG, AGENT, start=20, attributes={"http.method": "POST", "debugger.step": "ship"})]

    def test_an_event_or_attribute_cited_on_an_unseen_span_is_rejected(self):
        self.get_span(PLAN, "output")
        event, attribute = evidence(RESERVE, "event", event_index=0), evidence(RESERVE, "attribute", key="debugger.step")
        for cited in (event, attribute):
            with self.subTest(field=cited["field"]):
                self.assertEqual(self.reject_plain(cited), "unseen_span")
        # The event and the attribute are in the trace; it is the span that was never returned.
        self.assertFalse(self.evidence.event_exists(EvidenceRef.model_validate(event)))
        self.assertFalse(self.evidence.attribute_exists(EvidenceRef.model_validate(attribute)))
        self.list_all()
        self.assertTrue(self.evidence.event_exists(EvidenceRef.model_validate(event)))
        self.assertTrue(self.evidence.attribute_exists(EvidenceRef.model_validate(attribute)))
        self.assertIsNone(self.reject_plain(event, attribute))

    def test_an_event_index_is_checked_against_the_stored_span(self):
        self.list_all()
        self.assertIsNone(self.reject_plain(evidence(RESERVE, "event", event_index=0)))
        self.assertEqual(self.reject_plain(evidence(RESERVE, "event", event_index=1)), "unknown_event")
        self.assertEqual(self.reject_plain(evidence(PLAN, "event", event_index=0)), "unknown_event")  # no events
        self.assertEqual(self.reject_plain(evidence(RESERVE, "event")), "unknown_event")  # no index given

    def test_an_attribute_key_is_checked_against_the_stored_span(self):
        self.list_all()
        self.assertIsNone(self.reject_plain(evidence(RESERVE, "attribute", key="debugger.step")))
        self.assertEqual(self.reject_plain(evidence(RESERVE, "attribute", key="no.such.key")), "unknown_field")
        self.assertEqual(self.reject_plain(evidence(RESERVE, "attribute")), "unknown_field")  # no key given

    def test_every_stored_attribute_is_citable_not_only_the_ones_a_snapshot_renders(self):
        self.list_all()
        cited = evidence(LONG, "attribute", key="http.method")
        self.assertIsNone(self.reject_plain(cited))
        snapshot = snapshot_of(*self.records())
        self.assertEqual(grounding.reject_code(snapshot, plain(evidence=[cited])), "unknown_field")

    def test_an_event_or_attribute_quote_needs_the_result_that_returned_it(self):
        self.list_all()  # seen, but rows carry no events or attributes
        event = lambda quote, **more: evidence(RESERVE, "event", event_index=0, quote=quote, **more)  # noqa: E731
        attribute = lambda quote: evidence(RESERVE, "attribute", key="debugger.step", quote=quote)  # noqa: E731
        self.assertEqual(self.reject_plain(event("ToolError")), "quote_mismatch")
        self.assertEqual(self.reject_plain(attribute("reserve")), "quote_mismatch")
        self.get_span(RESERVE, "events", "attributes")
        self.assertIsNone(self.reject_plain(event("ToolError")))
        self.assertIsNone(self.reject_plain(event("exception")))  # the event name
        self.assertIsNone(self.reject_plain(event("ToolError", key="exception.type")))
        self.assertEqual(self.reject_plain(event("during span-5", key="exception.type")), "quote_mismatch")  # other key
        self.assertIsNone(self.reject_plain(event("during span-5", key="exception.message")))
        self.assertIsNone(self.reject_plain(attribute("reserve")))
        self.assertEqual(self.reject_plain(attribute("ship")), "quote_mismatch")  # another span's value

    def test_an_event_quote_is_matched_against_the_cited_event_only(self):
        events = [
            {"name": "exception", "time": T0, "attributes": {"exception.message": "first failure"}},
            {"name": "retry.scheduled", "time": T0 + 1, "attributes": {"delay": "second note"}},
        ]
        self.use(*failed_tool_trace(), error_span(LONG, AGENT, start=20, events=events))
        self.get_span(LONG, "events")
        cite = lambda index, quote, **more: evidence(LONG, "event", event_index=index, quote=quote, **more)  # noqa: E731
        self.assertIsNone(self.reject_plain(cite(0, "first failure"), cite(1, "second note"), cite(1, "retry.scheduled")))
        self.assertIsNone(self.reject_plain(cite(1, "second note", key="delay")))
        for name, cited in {
            "the other event's text": cite(1, "first failure"),
            "the other event's name": cite(0, "retry.scheduled"),
            "the other event's attribute": cite(0, "second note", key="delay"),
        }.items():
            with self.subTest(name):
                self.assertEqual(self.reject_plain(cited), "quote_mismatch")


class UnchangedRuleTests(LedgerCase):
    """R5 and R7 to R11 read the index. A few direct cases, then the same random outputs on both sources."""

    def test_r5_a_field_with_no_recorded_value_even_on_a_seen_span(self):
        self.read_everything()
        self.assertEqual(self.reject_plain(evidence(ROOT, "input_payload")), "field_not_recorded")  # unavailable
        self.assertEqual(self.reject_plain(evidence(PLAN, "error_type")), "field_not_recorded")  # empty
        self.assertEqual(self.reject_plain(evidence(PLAN, "attempt")), "field_not_recorded")  # None
        self.assertIsNone(self.reject_plain(evidence(RESERVE, "error_payload")))

    def test_r7_relations_are_read_from_the_stored_spans(self):
        self.use(*retry_trace("ERROR", "OK"))
        self.read_everything()
        for kind, source, target, supported in (
            ("retry_of", PAY_2, PAY_1, True),
            ("parent_of", AGENT, PAY_1, True),
            ("retry_of", PAY_1, PAY_2, False),
            ("parent_of", PAY_1, AGENT, False),
        ):
            with self.subTest(kind=kind, source=source):
                edge = Relation.model_validate(relation(kind, source, target))
                self.assertEqual(grounding.relation_supported(self.evidence, edge), supported)

    def test_r8_r9_r10_r11_on_ledger_evidence(self):
        self.read_everything()
        with self.subTest("R8: a suspect with no evidence on itself"):
            self.assertEqual(self.reject(suspicious_span_id=sid(PLAN)), "unsupported_suspect")
        with self.subTest("R9: an observed failure needs an ERROR status or an exception event"):
            ok_only = {"suspicious_span_id": sid(PLAN), "evidence": [evidence(PLAN)]}
            self.assertEqual(self.reject(**ok_only), "no_failure_evidence")
            self.assertIsNone(self.reject(evidence=[evidence(RESERVE, "event", event_index=0)]))
        with self.subTest("R10: an inconsistency needs payload quotes on two spans"):
            quotes = [
                evidence(PLAN, "output_payload", quote='"quantity":0'),
                evidence(ORDER, "output_payload", quote='"quantity":2'),
            ]
            claim = {"claim_type": "inconsistency", "category": "output_contradicts_evidence", "suspicious_span_id": sid(ORDER)}
            self.assertIsNone(self.reject(evidence=quotes, **claim))
            self.assertEqual(self.reject(evidence=quotes[1:], **claim), "insufficient_evidence")
        with self.subTest("R11: a suspected origin is connected to a failing span and states a limitation"):
            origin = {
                "claim_type": "suspected_origin",
                "category": "unsupported_output",
                "suspicious_span_id": sid(PLAN),
                "evidence": [evidence(PLAN, "output_payload", quote='"quantity":0')],
                "relations": [relation("parent_of", AGENT, PLAN), relation("parent_of", AGENT, RESERVE)],
                "limitations": ["The run does not record why quantity 0 was chosen."],
            }
            self.assertIsNone(self.reject(**origin))
            self.assertEqual(self.reject(**{**origin, "limitations": []}), "unsupported_suspicion")
            self.assertEqual(self.reject(**{**origin, "relations": origin["relations"][:1]}), "unsupported_suspicion")

    def test_a1_a_recovered_retry_is_not_a_failure(self):
        self.use(*retry_trace("ERROR", "OK"))
        self.get_span(PAY_1, "status")
        flagged = finding(suspicious_span_id=sid(PAY_1), evidence=[evidence(PAY_1)])
        result = grounding.ground(self.evidence, output(flagged))
        (kept,) = result.findings
        self.assertEqual((kept.claim_type, kept.category, kept.priority), ("recovered_failure", "recovered_retry", "LOW"))
        self.assertEqual(result.report, (GroundingReportEntry(candidate_index=0, code="clamped_recovered_retry", kept=True),))
        self.assertFalse(result.has_failure_findings)

    def test_a3_high_is_kept_for_the_originating_error_and_lowered_for_its_parent(self):
        self.read_everything()
        on_root = finding(suspicious_span_id=sid(ROOT), evidence=[evidence(ROOT)])
        result = grounding.ground(self.evidence, output(finding(), on_root))
        self.assertEqual([f.priority for f in result.findings], ["HIGH", "MEDIUM"])
        self.assertEqual(result.report, (GroundingReportEntry(candidate_index=1, code="clamped_priority", kept=True),))

    def test_no_issue_found_carries_the_payload_limitation_only_when_no_payload_was_captured(self):
        self.assertTrue(self.evidence.payloads_captured)
        self.assertEqual(grounding.ground(self.evidence, output()).limitations, ())
        self.use(*failed_tool_trace(payloads=False))
        self.assertFalse(self.evidence.payloads_captured)  # an error payload alone does not count
        result = grounding.ground(self.evidence, output(limitations=("Only metadata was checked.",)))
        self.assertEqual(result.outcome, "no_issue_found")
        self.assertEqual(result.limitations, ("Only metadata was checked.", PAYLOAD_LIMITATION))

    def test_insufficient_evidence_carries_the_payload_limitation_when_no_payload_was_captured(self):
        self.use(*failed_tool_trace(payloads=False))
        with self.subTest("the model abstained"):
            result = grounding.ground(self.evidence, output(verdict="insufficient_evidence", limitations=("Nothing to read.",)))
            self.assertEqual((result.outcome, result.limitations), ("insufficient_evidence", ("Nothing to read.", PAYLOAD_LIMITATION)))
        with self.subTest("every candidate was rejected"):
            result = grounding.ground(self.evidence, output(finding()))  # nothing was fetched
            self.assertEqual((result.outcome, result.limitations), ("insufficient_evidence", (PAYLOAD_LIMITATION,)))
        with self.subTest("the model already wrote the sentence: it is not repeated"):
            result = grounding.ground(self.evidence, output(verdict="insufficient_evidence", limitations=(PAYLOAD_LIMITATION,)))
            self.assertEqual(result.limitations, (PAYLOAD_LIMITATION,))
        self.use(*failed_tool_trace())
        with self.subTest("payloads captured: no payload limitation"):
            result = grounding.ground(self.evidence, output(verdict="insufficient_evidence", limitations=("Unclear.",)))
            self.assertEqual(result.limitations, ("Unclear.",))

    def test_all_candidates_rejected_is_insufficient_evidence(self):
        result = grounding.ground(self.evidence, output(finding()))  # nothing was fetched
        self.assertEqual((result.outcome, result.findings), ("insufficient_evidence", ()))
        self.assertEqual(result.report, (GroundingReportEntry(candidate_index=0, code="unseen_span", kept=False),))

    def test_random_outputs_ground_the_same_on_a_snapshot_and_on_a_fully_read_ledger(self):
        """One implementation of the rules: with every field of every span read, the sources agree.

        An output with an empty quote is left out: a snapshot accepts "" as a
        substring, the ledger never finds it.
        """
        traces = {
            "failed_tool": failed_tool_trace(),
            "failed_tool_metadata_only": failed_tool_trace(payloads=False),
            "recovered_retry": retry_trace("ERROR", "OK"),
            "exhausted_retry": retry_trace("ERROR", "ERROR", "ERROR"),
        }
        compared = kept = 0
        for name, records in traces.items():
            snapshot = snapshot_of(*records)
            self.use(*records)
            self.read_everything()
            for seed in SEEDS:
                model_output = random_output(random.Random(seed), snapshot)
                if any(cited.quote == "" for found in model_output.findings for cited in found.evidence):
                    continue
                with self.subTest(trace=name, seed=seed):
                    on_snapshot = grounding.ground(snapshot, model_output)
                    self.assertEqual(grounding.ground(self.evidence, model_output), on_snapshot)
                    compared += 1
                    kept += len(on_snapshot.findings)
        # With these seeds: 381 of the 600 outputs have no empty quote, and 8 findings are kept among them.
        self.assertGreaterEqual(compared, 350)
        self.assertGreaterEqual(kept, 8)


class A5PriorityCapTests(LedgerCase):
    """`investigator-agent.md` §9, A5: after A1 to A4, on both evidence sources."""

    def setUp(self):
        super().setUp()
        self.read_everything()
        self.sources = {"ledger": self.evidence, "snapshot": snapshot_of(*failed_tool_trace())}

    def ground_one(self, source, raw: dict):
        result = grounding.ground(source, output(raw))
        (kept,) = result.findings
        return kept.priority, [entry.code for entry in result.report]

    def test_the_caps(self):
        self.assertEqual(
            PRIORITY_CAPS,
            {"suspected_origin": "MEDIUM", "reported_error": "MEDIUM", "completeness": "LOW", "recovered_failure": "LOW"},
        )

    def test_completeness_is_at_most_low(self):
        raw = lambda priority: finding(  # noqa: E731
            claim_type="completeness", category="telemetry_incomplete", suspicious_span_id=None, priority=priority
        )
        for name, source in self.sources.items():
            with self.subTest(source=name):
                self.assertEqual(self.ground_one(source, raw("MEDIUM")), ("LOW", ["clamped_claim_priority"]))
                # A3 lowers HIGH to MEDIUM first, then the cap applies.
                self.assertEqual(self.ground_one(source, raw("HIGH")), ("LOW", ["clamped_priority", "clamped_claim_priority"]))
                self.assertEqual(self.ground_one(source, raw("LOW")), ("LOW", []))

    def test_a_recovered_failure_the_model_proposed_itself_is_low(self):
        # The reserve span is in no recovered retry group, so A1 does not fire: only the cap lowers it.
        raw = lambda priority: finding(claim_type="recovered_failure", category="recovered_retry", priority=priority)  # noqa: E731
        for name, source in self.sources.items():
            with self.subTest(source=name):
                self.assertEqual(self.ground_one(source, raw("MEDIUM")), ("LOW", ["clamped_claim_priority"]))
                self.assertEqual(self.ground_one(source, raw("HIGH")), ("LOW", ["clamped_priority", "clamped_claim_priority"]))
                self.assertEqual(self.ground_one(source, raw("LOW")), ("LOW", []))

    def test_suspected_origin_is_at_most_medium(self):
        raw = lambda priority: finding(  # noqa: E731
            claim_type="suspected_origin",
            category="unsupported_output",
            suspicious_span_id=sid(PLAN),
            priority=priority,
            evidence=[evidence(PLAN, "output_payload", quote='"quantity":0')],
            relations=[relation("parent_of", AGENT, PLAN), relation("parent_of", AGENT, RESERVE)],
            limitations=["The run does not record why quantity 0 was chosen."],
        )
        for name, source in self.sources.items():
            with self.subTest(source=name):
                self.assertEqual(self.ground_one(source, raw("HIGH")), ("MEDIUM", ["clamped_suspicion"]))  # A2 already did it
                self.assertEqual(self.ground_one(source, raw("MEDIUM")), ("MEDIUM", []))
                self.assertEqual(self.ground_one(source, raw("LOW")), ("LOW", []))

    def test_claims_without_a_cap_keep_their_priority(self):
        inconsistency = finding(
            claim_type="inconsistency",
            category="output_contradicts_evidence",
            suspicious_span_id=sid(ORDER),
            evidence=[
                evidence(PLAN, "output_payload", quote='"quantity":0'),
                evidence(ORDER, "output_payload", quote='"quantity":2'),
            ],
        )
        for name, source in self.sources.items():
            with self.subTest(source=name):
                self.assertEqual(self.ground_one(source, finding()), ("HIGH", []))
                self.assertEqual(self.ground_one(source, inconsistency), ("HIGH", []))

    def test_a_rejected_candidate_and_a_duplicate_get_no_cap_entry(self):
        claimed = finding(claim_type="recovered_failure", category="recovered_retry", priority="MEDIUM")
        unknown = finding(claim_type="completeness", category="other", suspicious_span_id=MISSING, priority="MEDIUM")
        for name, source in self.sources.items():
            with self.subTest(source=name):
                result = grounding.ground(source, output(claimed, unknown, claimed))
                self.assertEqual([(f.candidate_index, f.priority) for f in result.findings], [(0, "LOW")])
                self.assertEqual(
                    result.report,
                    (
                        GroundingReportEntry(candidate_index=0, code="clamped_claim_priority", kept=True),
                        GroundingReportEntry(candidate_index=1, code="unknown_span", kept=False),
                        GroundingReportEntry(candidate_index=2, code="duplicate", kept=False),
                    ),
                )

    def test_adjust_does_not_apply_the_cap_and_cap_priority_does(self):
        proposed = plain(priority="MEDIUM", evidence=[evidence(RESERVE)])
        adjusted, codes = grounding.adjust(self.evidence, 0, proposed)
        self.assertEqual((adjusted.priority, codes), ("MEDIUM", ()))
        capped, codes = grounding.cap_priority(adjusted)
        self.assertEqual((capped.priority, codes), ("LOW", ("clamped_claim_priority",)))
        self.assertEqual(capped.model_copy(update={"priority": "MEDIUM"}), adjusted)  # nothing else changed
        self.assertEqual(grounding.cap_priority(capped), (capped, ()))


class PurityTests(LedgerCase):
    def test_grounding_reads_and_changes_nothing(self):
        self.read_everything()
        model_output = output(finding(), finding(suspicious_span_id=MISSING), finding(category="timeout", priority="MEDIUM"))
        ledger, index = self.ctx.ledger, self.ctx.index
        before = (ledger.calls, ledger.entries, ledger.seen_span_ids, model_output.model_dump(), index.order, self.ctx.tool_calls)

        first = grounding.ground(self.evidence, model_output)
        second = grounding.ground(LedgerEvidence(index, ledger), model_output)

        self.assertEqual(first, second)
        after = (ledger.calls, ledger.entries, ledger.seen_span_ids, model_output.model_dump(), index.order, self.ctx.tool_calls)
        self.assertEqual(after, before)
        self.assertEqual([f.candidate_index for f in first.findings], [0, 2])

    def test_one_bad_candidate_does_not_affect_a_good_one(self):
        self.get_span(RESERVE, "status")
        alone = grounding.ground(self.evidence, output(finding()))
        mixed = grounding.ground(self.evidence, output(finding(suspicious_span_id=sid(ORDER)), finding()))
        self.assertEqual([f.model_copy(update={"candidate_index": 0}) for f in mixed.findings], list(alone.findings))
        self.assertEqual(mixed.report, (GroundingReportEntry(candidate_index=0, code="unseen_span", kept=False),))


if __name__ == "__main__":
    unittest.main()
