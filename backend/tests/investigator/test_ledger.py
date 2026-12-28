"""Evidence ledger: what counts as seen and as quotable (`investigator-agent.md` §8).

Most tests drive the ledger through `run_tool`, because what matters is that
it holds exactly what a tool result showed; the rest call `record` directly.
"""

import hashlib
import json
import unittest
import unicodedata

from agent_debugger_api.investigator.ledger import NORMALIZATION, Ledger, normalize, sha256_of
from agent_debugger_api.investigator.tools import ToolContext, run_tool
from agent_debugger_api.investigator.trace_index import TraceIndex
from tests.investigator.factories import (
    AGENT,
    ORDER,
    ORDER_OUTPUT,
    PLAN,
    PLAN_OUTPUT,
    RESERVE,
    RESERVE_INPUT,
    ROOT,
    captured,
    error_span,
    failed_tool_trace,
    read,
    sid,
    span,
)


def context(*records) -> ToolContext:
    return ToolContext(TraceIndex.from_trace(read(*records)), Ledger())


def get_span(ctx, number, *fields, offset=None):
    return run_tool(ctx, "get_span", {"span_id": sid(number), "fields": list(fields), "offset": offset})


class NormalizationTests(unittest.TestCase):
    def test_the_normalization_is_named(self):
        self.assertEqual(NORMALIZATION, "NFC+LF")
        self.assertEqual(Ledger().normalization, "NFC+LF")

    def test_nfc_and_line_endings(self):
        self.assertEqual(normalize("café"), "café")
        self.assertEqual(normalize("a\r\nb\rc\nd"), "a\nb\nc\nd")
        self.assertEqual(normalize("a\r\n\r\nb"), "a\n\nb")

    def test_sha256_is_of_the_normalized_text_and_stable(self):
        expected = hashlib.sha256("café\nx".encode("utf-8")).hexdigest()
        self.assertEqual(sha256_of("café\r\nx"), expected)
        self.assertEqual(sha256_of("café\nx"), expected)
        self.assertEqual(sha256_of("café\rx"), expected)
        self.assertNotEqual(sha256_of("cafe\nx"), expected)


class SeenTests(unittest.TestCase):
    def test_a_span_is_seen_only_after_a_tool_returned_it(self):
        ctx = context(*failed_tool_trace())
        ledger = ctx.ledger
        self.assertFalse(any(ledger.seen(sid(n)) for n in (ROOT, AGENT, PLAN, ORDER, RESERVE)))

        run_tool(ctx, "get_children", {"span_id": sid(AGENT), "cursor": None})
        self.assertEqual(ledger.seen_span_ids, (sid(PLAN), sid(ORDER), sid(RESERVE)))
        self.assertFalse(ledger.seen(sid(ROOT)))
        self.assertFalse(ledger.seen(sid(AGENT)))  # asked about, but not returned as a row

        run_tool(ctx, "get_path", {"span_id": sid(RESERVE)})
        self.assertTrue(ledger.seen(sid(ROOT)))
        self.assertTrue(ledger.seen(sid(AGENT)))
        self.assertFalse(ledger.seen("f" * 16))

    def test_every_tool_that_returns_a_span_marks_it_seen(self):
        calls = {
            "list_spans": {"operation_type": None, "status": "ERROR", "name_contains": None, "cursor": None},
            "get_span": {"span_id": sid(RESERVE), "fields": ["status"], "offset": None},
            "get_path": {"span_id": sid(RESERVE)},
            "get_children": {"span_id": sid(AGENT), "cursor": None},
            "search_trace": {"text": "reserve_inventory", "cursor": None},
        }
        for tool, args in calls.items():
            with self.subTest(tool=tool):
                ctx = context(*failed_tool_trace())
                self.assertFalse(run_tool(ctx, tool, args).is_error)
                self.assertTrue(ctx.ledger.seen(sid(RESERVE)))

    def test_an_error_result_records_nothing(self):
        ctx = context(*failed_tool_trace())
        self.assertTrue(run_tool(ctx, "get_span", {"span_id": "f" * 16, "fields": ["status"], "offset": None}).is_error)
        self.assertTrue(run_tool(ctx, "get_span", {"span_id": sid(RESERVE), "fields": [], "offset": None}).is_error)
        self.assertEqual(ctx.ledger.calls, ())
        self.assertEqual(ctx.ledger.entries, ())
        self.assertFalse(ctx.ledger.seen(sid(RESERVE)))

    def test_a_row_gives_the_name_but_no_payload_text(self):
        ctx = context(*failed_tool_trace())
        run_tool(ctx, "list_spans", {"operation_type": None, "status": None, "name_contains": None, "cursor": None})
        ledger = ctx.ledger
        self.assertTrue(ledger.quote_found(sid(PLAN), "span_name", "controlled.plan"))
        self.assertTrue(ledger.seen(sid(PLAN)))
        self.assertEqual(ledger.texts(sid(PLAN), "output_payload"), ())
        self.assertFalse(ledger.quote_found(sid(PLAN), "output_payload", '"quantity":0'))
        self.assertEqual({text.field for text in ledger.entries}, {"span_name"})


class TextTests(unittest.TestCase):
    def test_get_span_records_one_text_per_value_returned(self):
        ctx = context(*failed_tool_trace())
        get_span(ctx, RESERVE, "status", "attributes", "events", "input", "error")
        ledger = ctx.ledger
        span_id = sid(RESERVE)

        (name,) = ledger.texts(span_id, "span_name")
        self.assertEqual((name.text, name.offset_start, name.offset_end), ("span-5", 0, 6))
        (error_type,) = ledger.texts(span_id, "error_type")
        self.assertEqual(error_type.text, "ToolError")
        self.assertEqual(ledger.texts(span_id, "status_description"), ())  # empty: not recorded

        self.assertEqual(
            {text.key: text.text for text in ledger.texts(span_id, "attribute")},
            {"debugger.attempt": "1", "debugger.step": "reserve"},
        )
        (step,) = ledger.texts(span_id, "attribute", key="debugger.step")
        self.assertEqual(step.text, "reserve")

        events = ledger.texts(span_id, "event", event_index=0)
        self.assertEqual(
            [(text.key, text.text) for text in events],
            [
                (None, "exception\nToolError during span-5\nToolError"),
                ("exception.message", "ToolError during span-5"),
                ("exception.type", "ToolError"),
            ],
        )
        self.assertEqual(ledger.texts(span_id, "event", event_index=1), ())

        (payload,) = ledger.texts(span_id, "input_payload")
        self.assertEqual(payload.text, RESERVE_INPUT)
        self.assertEqual((payload.offset_start, payload.offset_end), (0, len(RESERVE_INPUT)))
        self.assertEqual(payload.sha256, hashlib.sha256(RESERVE_INPUT.encode("utf-8")).hexdigest())
        self.assertIsNone(payload.content_hash)
        self.assertEqual(payload.call_no, 1)
        self.assertEqual(len(ledger.texts(span_id, "error_payload")), 1)
        self.assertEqual(ledger.texts(span_id, "output_payload"), ())  # not asked for

        for text in ledger.entries:
            self.assertEqual(text.sha256, hashlib.sha256(text.text.encode("utf-8")).hexdigest())

    def test_only_requested_fields_are_recorded(self):
        ctx = context(*failed_tool_trace())
        get_span(ctx, RESERVE, "status")
        self.assertEqual({text.field for text in ctx.ledger.entries}, {"span_name", "error_type"})
        self.assertFalse(ctx.ledger.quote_found(sid(RESERVE), "input_payload", "reserve_inventory"))

    def test_a_search_hit_records_its_snippet_with_offsets(self):
        payload = "x" * 500 + "NEEDLE" + "y" * 500
        ctx = context(span(ROOT, operation_type="run", **captured(output=payload)))
        run_tool(ctx, "search_trace", {"text": "needle", "cursor": None})
        (text,) = ctx.ledger.texts(sid(ROOT), "output_payload")
        self.assertEqual((text.offset_start, text.offset_end), (380, 626))
        self.assertEqual(text.text, payload[380:626])
        self.assertTrue(ctx.ledger.quote_found(sid(ROOT), "output_payload", "xxxNEEDLEyyy"))
        self.assertFalse(ctx.ledger.quote_found(sid(ROOT), "output_payload", "x" * 121 + "NEEDLE"))

    def test_the_call_log_says_what_was_asked_and_what_it_touched(self):
        ctx = context(*failed_tool_trace())
        run_tool(ctx, "get_path", {"span_id": sid(RESERVE)})
        get_span(ctx, RESERVE, "status", "input")
        first, second = ctx.ledger.calls
        self.assertEqual((first.call_no, first.tool, first.span_ids), (1, "get_path", (sid(ROOT), sid(AGENT), sid(RESERVE))))
        self.assertEqual(first.args_json, '{"span_id":"0000000000000005"}')
        self.assertEqual(second.args_json, '{"fields":["status","input"],"offset":0,"span_id":"0000000000000005"}')
        self.assertEqual(second.span_ids, (sid(RESERVE),))
        self.assertRegex(second.result_sha256, r"^[0-9a-f]{64}$")


class QuoteTests(unittest.TestCase):
    def test_returned_text_is_found_and_other_text_is_not(self):
        ctx = context(*failed_tool_trace())
        get_span(ctx, RESERVE, "input")
        ledger = ctx.ledger
        self.assertTrue(ledger.quote_found(sid(RESERVE), "input_payload", '"quantity":0'))
        self.assertTrue(ledger.quote_found(sid(RESERVE), "input_payload", RESERVE_INPUT))
        self.assertFalse(ledger.quote_found(sid(RESERVE), "input_payload", '"quantity":1'))
        self.assertFalse(ledger.quote_found(sid(RESERVE), "input_payload", '"QUANTITY":0'))  # exact, not folded
        self.assertFalse(ledger.quote_found(sid(RESERVE), "input_payload", ""))
        # The right text on the wrong field, and on a span whose payload was never read.
        self.assertFalse(ledger.quote_found(sid(RESERVE), "output_payload", '"quantity":0'))
        self.assertFalse(ledger.quote_found(sid(PLAN), "output_payload", '"quantity":0'))
        self.assertIn('"quantity":0', PLAN_OUTPUT)
        self.assertIn('"quantity":2', ORDER_OUTPUT)

    def test_text_in_a_payload_region_that_was_not_returned_is_not_found(self):
        payload = "A" * 2_990 + "FIRSTSLICE" + "B" * 2_000 + "SECONDSLICE" + "C" * 500
        ctx = context(span(ROOT, operation_type="run", **captured(output=payload)))
        ledger = ctx.ledger

        first = get_span(ctx, ROOT, "output").content["versions"][0]["output_payload"]
        self.assertEqual((first["offset"], first["next_offset"]), (0, 3_000))
        self.assertTrue(ledger.quote_found(sid(ROOT), "output_payload", "AAAFIRSTSLICE"))
        self.assertFalse(ledger.quote_found(sid(ROOT), "output_payload", "SECONDSLICE"))
        self.assertFalse(ledger.quote_found(sid(ROOT), "output_payload", "FIRSTSLICEB"))

        get_span(ctx, ROOT, "output", offset=3_000)
        self.assertTrue(ledger.quote_found(sid(ROOT), "output_payload", "SECONDSLICE"))
        self.assertEqual(
            [(text.offset_start, text.offset_end) for text in ledger.texts(sid(ROOT), "output_payload")],
            [(0, 3_000), (3_000, len(payload))],
        )
        # The two slices are contiguous, so a quote across their boundary is found.
        self.assertTrue(ledger.quote_found(sid(ROOT), "output_payload", "FIRSTSLICEB"))

    def test_nfc_quotes_match_decomposed_payloads_and_the_other_way_round(self):
        decomposed, composed = "résumé sent", "résumé sent"
        self.assertNotEqual(decomposed, composed)
        self.assertEqual(unicodedata.normalize("NFC", decomposed), composed)
        for stored, quote in ((decomposed, composed), (composed, decomposed)):
            with self.subTest(stored=stored):
                ctx = context(span(ROOT, operation_type="run", **captured(output=f"note: {stored}.")))
                get_span(ctx, ROOT, "output")
                self.assertTrue(ctx.ledger.quote_found(sid(ROOT), "output_payload", quote))
                (text,) = ctx.ledger.texts(sid(ROOT), "output_payload")
                self.assertEqual(text.text, f"note: {composed}.")
                self.assertEqual(text.offset_end, len(f"note: {stored}."))  # offsets stay in stored characters

    def test_line_endings_do_not_decide_a_match(self):
        for stored, quote in (
            ("line one\r\nline two\r\n", "line one\nline two"),
            ("line one\nline two\n", "line one\r\nline two"),
            ("line one\rline two", "line one\nline two"),
        ):
            with self.subTest(stored=stored):
                ctx = context(span(ROOT, operation_type="run", **captured(output=stored)))
                get_span(ctx, ROOT, "output")
                self.assertTrue(ctx.ledger.quote_found(sid(ROOT), "output_payload", quote))
                self.assertFalse(ctx.ledger.quote_found(sid(ROOT), "output_payload", "line one line two"))

    def test_the_same_text_has_the_same_hash_whichever_tool_returned_it(self):
        ctx = context(span(ROOT, operation_type="run", **captured(output="café\r\nopen")))
        get_span(ctx, ROOT, "output")
        run_tool(ctx, "search_trace", {"text": "open", "cursor": None})
        by_get, by_search = ctx.ledger.texts(sid(ROOT), "output_payload")
        self.assertEqual((by_get.call_no, by_search.call_no), (1, 2))
        self.assertEqual(by_get.sha256, by_search.sha256)
        self.assertEqual(by_get.sha256, sha256_of("café\nopen"))

    def test_a_conflicted_span_is_matched_per_version(self):
        ok = span(RESERVE, AGENT, start=6, **captured(output="reserved 2 units"))
        failed = error_span(RESERVE, AGENT, start=6, **captured(output="reserved 0 units"))
        ctx = context(span(ROOT, operation_type="run"), span(AGENT, ROOT, start=1, operation_type="agent"), ok, failed)
        result = get_span(ctx, RESERVE, "output")
        hashes = {
            version["output_payload"]["untrusted_payload"]: version["content_hash"]
            for version in result.content["versions"]
        }
        ledger, span_id = ctx.ledger, sid(RESERVE)
        self.assertEqual(len(set(hashes.values())), 2)
        for text, content_hash in hashes.items():
            other = next(value for value in hashes.values() if value != content_hash)
            self.assertTrue(ledger.quote_found(span_id, "output_payload", text, content_hash=content_hash))
            self.assertFalse(ledger.quote_found(span_id, "output_payload", text, content_hash=other))
            self.assertTrue(ledger.quote_found(span_id, "output_payload", text))  # no hash: any version
        self.assertEqual(
            {text.content_hash for text in ledger.texts(span_id, "output_payload")}, set(hashes.values())
        )
        self.assertEqual(len(ledger.texts(span_id, "output_payload", content_hash="0" * 12)), 0)


class AdjacentSliceTests(unittest.TestCase):
    """A quote across slices returned by separate calls: found only when the slices are contiguous."""

    FIELD = "output_payload"

    def payload(self):
        # 9,000 characters; markers sit on the page boundaries at 3,000 and 6,000.
        return "a" * 2_995 + "LEFT|RIGHT" + "b" * 2_991 + "MID|DLE" + "c" * 2_997

    def ctx(self, payload=None):
        return context(span(ROOT, operation_type="run", **captured(output=payload or self.payload())))

    def found(self, ctx, quote, **more):
        return ctx.ledger.quote_found(sid(ROOT), self.FIELD, quote, **more)

    def test_a_quote_across_two_adjacent_pages_is_found(self):
        ctx = self.ctx()
        self.assertEqual(self.payload()[2_995:3_005], "LEFT|RIGHT")
        get_span(ctx, ROOT, "output")
        self.assertFalse(self.found(ctx, "LEFT|RIGHT"))
        get_span(ctx, ROOT, "output", offset=3_000)
        self.assertTrue(self.found(ctx, "LEFT|RIGHT"))
        self.assertTrue(self.found(ctx, "aaLEFT|RIGHTbb"))
        self.assertFalse(self.found(ctx, "LEFT|RIGHTa"))
        self.assertFalse(self.found(ctx, "MID|DLE"))  # the third page is still unread
        get_span(ctx, ROOT, "output", offset=6_000)
        self.assertTrue(self.found(ctx, "MID|DLE"))
        self.assertTrue(self.found(ctx, self.payload()[2_990:6_010]))  # across all three
        self.assertTrue(self.found(ctx, self.payload()))
        # The stored texts are still the three slices.
        self.assertEqual(
            [(t.offset_start, t.offset_end) for t in ctx.ledger.texts(sid(ROOT), self.FIELD)],
            [(0, 3_000), (3_000, 6_000), (6_000, 9_000)],
        )

    def test_the_order_of_the_calls_does_not_matter(self):
        ctx = self.ctx()
        for offset in (6_000, 0, 3_000):
            get_span(ctx, ROOT, "output", offset=offset)
        self.assertTrue(self.found(ctx, self.payload()[2_990:6_010]))

    def test_a_quote_across_a_page_that_was_never_fetched_is_not_found(self):
        ctx = self.ctx()
        payload = self.payload()
        get_span(ctx, ROOT, "output")
        get_span(ctx, ROOT, "output", offset=6_000)
        self.assertTrue(self.found(ctx, "aaLEFT"))
        self.assertTrue(self.found(ctx, "DLEcc"))
        self.assertFalse(self.found(ctx, "LEFT|RIGHT"))
        self.assertFalse(self.found(ctx, "MID|DLE"))
        # Text from both read pages with the unread middle left out is not a quote of the payload.
        self.assertFalse(self.found(ctx, payload[2_990:3_000] + payload[6_000:6_010]))
        self.assertFalse(self.found(ctx, payload[2_990:6_010]))

    def test_a_gap_of_one_character_does_not_join(self):
        ledger = Ledger()
        for call_no, (offset, text) in enumerate(((0, "abcde"), (6, "ghijk")), start=1):
            ledger.record(call_no, "get_span", {}, self.result(offset, text))
        self.assertFalse(ledger.quote_found("a" * 16, self.FIELD, "deg"))
        self.assertFalse(ledger.quote_found("a" * 16, self.FIELD, "defg"))
        ledger.record(3, "get_span", {}, self.result(5, "f"))
        self.assertTrue(ledger.quote_found("a" * 16, self.FIELD, "defg"))
        self.assertTrue(ledger.quote_found("a" * 16, self.FIELD, "abcdefghijk"))

    def result(self, offset, text, content_hash=None):
        return {
            "span_id": "a" * 16,
            "versions": [
                {"content_hash": content_hash, self.FIELD: {"state": "captured", "untrusted_payload": text, "offset": offset}}
            ],
        }

    def test_overlapping_pages_are_found_and_not_joined(self):
        ctx = self.ctx()
        payload = self.payload()
        for offset in (None, 1_500, None, 1_500):  # each fetched twice; the repeats are duplicate calls
            self.assertFalse(get_span(ctx, ROOT, "output", offset=offset).is_error)
        self.assertEqual(
            [(t.offset_start, t.offset_end) for t in ctx.ledger.texts(sid(ROOT), self.FIELD)],
            [(0, 3_000), (1_500, 4_500)],
        )
        self.assertTrue(self.found(ctx, "LEFT|RIGHT"))  # inside the second page
        self.assertTrue(self.found(ctx, payload[1_400:1_600]))  # inside the first
        # Overlapping slices are not glued end to start: that text is not in the payload.
        self.assertFalse(self.found(ctx, payload[2_990:3_000] + payload[1_500:1_510]))
        # 0 to 4,500 was all read, but only as two overlapping slices: a quote needing both is not found.
        self.assertFalse(self.found(ctx, payload[1_400:3_100]))

    def test_the_same_slice_recorded_twice_is_one_slice(self):
        ledger = Ledger()
        ledger.record(1, "get_span", {}, self.result(0, "abc"))
        ledger.record(2, "get_span", {}, self.result(0, "abc"))
        ledger.record(3, "get_span", {}, self.result(3, "def"))
        self.assertTrue(ledger.quote_found("a" * 16, self.FIELD, "cd"))
        self.assertFalse(ledger.quote_found("a" * 16, self.FIELD, "abcabc"))

    def test_slices_of_different_lengths_join_as_far_as_they_reach(self):
        ledger = Ledger()
        for call_no, (offset, text) in enumerate(((0, "ab"), (2, "cdef"), (2, "c"), (3, "defgh"), (8, "ij")), start=1):
            ledger.record(call_no, "get_span", {}, self.result(offset, text))
        self.assertTrue(ledger.quote_found("a" * 16, self.FIELD, "abcdefghij"))
        self.assertFalse(ledger.quote_found("a" * 16, self.FIELD, "ghijk"))

    def test_a_crlf_cut_by_the_page_boundary_is_one_line_ending(self):
        payload = "x" * 2_994 + "first" + "\r\n" + "second" + "y" * 100
        self.assertEqual((payload[2_999], payload[3_000]), ("\r", "\n"))
        ctx = self.ctx(payload)
        get_span(ctx, ROOT, "output")
        get_span(ctx, ROOT, "output", offset=3_000)
        left, right = ctx.ledger.texts(sid(ROOT), self.FIELD)
        self.assertTrue(left.raw.endswith("first\r") and right.raw.startswith("\nsecond"))
        self.assertEqual((left.offset_end, right.offset_start), (3_000, 3_000))
        for quote in ("first\nsecond", "first\r\nsecond", "first\rsecond"):
            with self.subTest(quote=quote):
                self.assertTrue(self.found(ctx, quote))
        self.assertFalse(self.found(ctx, "first\n\nsecond"))  # joined before normalizing: one line ending, not two
        self.assertFalse(self.found(ctx, "firstsecond"))

    def test_a_combining_mark_cut_from_its_letter_by_the_boundary(self):
        payload = "x" * 2_996 + "cafe" + "\u0301" + " ouvert"
        self.assertEqual(payload[3_000], "\u0301")
        ctx = self.ctx(payload)
        get_span(ctx, ROOT, "output")
        get_span(ctx, ROOT, "output", offset=3_000)
        self.assertTrue(self.found(ctx, "caf\u00e9 ouvert"))
        self.assertTrue(self.found(ctx, "cafe\u0301 ouvert"))

    def test_versions_fields_and_spans_are_never_joined_with_each_other(self):
        ledger = Ledger()
        ledger.record(1, "get_span", {}, self.result(0, "abc", content_hash="1" * 12))
        ledger.record(2, "get_span", {}, self.result(3, "def", content_hash="2" * 12))
        self.assertFalse(ledger.quote_found("a" * 16, self.FIELD, "cd"))
        self.assertFalse(ledger.quote_found("a" * 16, self.FIELD, "cd", content_hash="1" * 12))
        ledger.record(3, "get_span", {}, self.result(3, "dxx", content_hash="1" * 12))
        self.assertTrue(ledger.quote_found("a" * 16, self.FIELD, "cdx", content_hash="1" * 12))
        self.assertTrue(ledger.quote_found("a" * 16, self.FIELD, "cdx"))
        self.assertFalse(ledger.quote_found("a" * 16, self.FIELD, "cdx", content_hash="2" * 12))
        self.assertFalse(ledger.quote_found("a" * 16, "input_payload", "cdx"))
        self.assertFalse(ledger.quote_found("b" * 16, self.FIELD, "cdx"))

    def test_a_search_snippet_joins_a_page_that_starts_where_it_ends(self):
        payload = "p" * 100 + "NEEDLE" + "q" * 120 + "TAIL" + "r" * 50
        ctx = self.ctx(payload)
        run_tool(ctx, "search_trace", {"text": "needle", "cursor": None})  # snippet is 0 to 226
        self.assertFalse(self.found(ctx, "qqTAIL"))
        get_span(ctx, ROOT, "output", offset=226)
        self.assertTrue(self.found(ctx, "NEEDLE" + "q" * 120 + "TAIL"))


class NestedJsonQuoteTests(unittest.TestCase):
    """JSON text inside a JSON string: a quote is found as the inner text reads, and as it is stored."""

    INNER = '{"error": "it said \\"no\\"", "path": "C:\\\\tmp"}'
    STORED = json.dumps({"type": "tool", "data": {"content": INNER}})

    def ledger(self, *, step=None, **fields):
        """Everything of the span read, or its output in slices of `step` characters."""
        ledger = Ledger()
        texts = [(0, self.STORED)] if step is None else [
            (at, self.STORED[at : at + step]) for at in range(0, len(self.STORED), step)
        ]
        for number, (offset, text) in enumerate(texts, start=1):
            version = {"output_payload": {"untrusted_payload": text, "offset": offset}, **fields}
            ledger.record(number, "get_span", {}, {"span_id": sid(ROOT), "versions": [version]})
        return ledger

    def test_found_as_it_reads_and_as_it_is_stored(self):
        for step in (None, 7):  # in slices of 7, every quote below runs across several
            ledger = self.ledger(step=step)
            for quote in (self.INNER, '"error": "it said', json.dumps(self.INNER)[1:-1], '\\"error\\": '):
                with self.subTest(step=step, quote=quote):
                    self.assertTrue(ledger.quote_found(sid(ROOT), "output_payload", quote))

    def test_nothing_looser(self):
        ledger = self.ledger()
        for quote in ('"error":"it said', '"Error": ', "'error': ", 'it said "no"', '"content": "{"error"'):
            with self.subTest(quote=quote):
                self.assertFalse(ledger.quote_found(sid(ROOT), "output_payload", quote))

    def test_only_in_a_payload(self):
        ledger = self.ledger(status={"status_description": self.STORED}, attributes={"k": self.STORED})
        for field in ("status_description", "attribute"):
            with self.subTest(field):
                self.assertTrue(ledger.quote_found(sid(ROOT), field, '\\"error\\": '))
                self.assertFalse(ledger.quote_found(sid(ROOT), field, '"error": '))


class DirectRecordTests(unittest.TestCase):
    """`record` reads the content dict a tool returned; these pin the shapes it understands."""

    def test_rows_matches_and_versions(self):
        ledger = Ledger()
        ledger.record(1, "list_spans", {"cursor": None}, {"rows": [{"span_id": "a" * 16, "span_name": "tool.pay"}]})
        ledger.record(
            2,
            "search_trace",
            {"text": "declined"},
            {
                "matches": [
                    {
                        "span_id": "b" * 16,
                        "content_hash": "c" * 12,
                        "field": "status_description",
                        "match_offset": 5,
                        "snippet_offset": 0,
                        "snippet": "card declined",
                    }
                ]
            },
        )
        self.assertEqual(ledger.seen_span_ids, ("a" * 16, "b" * 16))
        (hit,) = ledger.texts("b" * 16, "status_description", content_hash="c" * 12)
        self.assertEqual((hit.text, hit.offset_start, hit.offset_end, hit.call_no), ("card declined", 0, 13, 2))
        self.assertEqual([call.tool for call in ledger.calls], ["list_spans", "search_trace"])

    def test_missing_and_empty_values_are_not_texts(self):
        ledger = Ledger()
        ledger.record(
            1,
            "get_span",
            {},
            {
                "span_id": "a" * 16,
                "span_name": "s",
                "versions": [
                    {
                        "content_hash": None,
                        "status": {"status_description": "", "error_type": ""},
                        "input_payload": {"state": "disabled", "untrusted_payload": None, "offset": 0},
                        "output_payload": {"state": "captured", "untrusted_payload": "", "offset": 0},
                    }
                ],
            },
        )
        self.assertTrue(ledger.seen("a" * 16))
        self.assertEqual([text.field for text in ledger.entries], ["span_name"])

    def test_queries_do_not_change_the_ledger(self):
        ctx = context(*failed_tool_trace())
        get_span(ctx, RESERVE, "status", "input")
        before = (ctx.ledger.entries, ctx.ledger.calls, ctx.ledger.seen_span_ids)
        ctx.ledger.seen("f" * 16)
        ctx.ledger.texts("f" * 16, "input_payload")
        ctx.ledger.quote_found("f" * 16, "input_payload", "x")
        self.assertEqual((ctx.ledger.entries, ctx.ledger.calls, ctx.ledger.seen_span_ids), before)


if __name__ == "__main__":
    unittest.main()


class OverviewRecordTests(unittest.TestCase):
    def test_the_overview_is_call_0_its_spans_are_seen_and_its_descriptions_are_texts(self):
        ledger = Ledger()
        ledger.record_overview([sid(ROOT), sid(RESERVE), sid(ROOT)], [(sid(RESERVE), None, "reserve\r\nfailed"), (sid(ROOT), None, "")])
        (call,) = ledger.calls
        self.assertEqual((call.call_no, call.tool, call.args_json, call.span_ids), (0, "overview", "{}", (sid(ROOT), sid(RESERVE))))
        self.assertTrue(ledger.seen(sid(RESERVE)))
        self.assertFalse(ledger.seen(sid(PLAN)))
        (text,) = ledger.entries
        self.assertEqual((text.field, text.text, text.raw, text.offset_start, text.offset_end), ("status_description", "reserve\nfailed", "reserve\r\nfailed", 0, 15))
        self.assertEqual(text.sha256, sha256_of("reserve\r\nfailed"))
        self.assertTrue(ledger.quote_found(sid(RESERVE), "status_description", "reserve\nfailed"))
        self.assertFalse(ledger.quote_found(sid(RESERVE), "input_payload", "reserve"))

    def test_a_tool_call_after_the_overview_keeps_its_own_number(self):
        ctx = context(*failed_tool_trace())
        ctx.ledger.record_overview([sid(RESERVE)], [])
        get_span(ctx, RESERVE, "status")
        self.assertEqual([(c.call_no, c.tool) for c in ctx.ledger.calls], [(0, "overview"), (1, "get_span")])
        self.assertEqual(ctx.ledger.seen_span_ids, (sid(RESERVE),))
