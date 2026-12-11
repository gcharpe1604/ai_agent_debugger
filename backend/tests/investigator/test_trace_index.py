"""TraceIndex: lookups, facts, paged span list and plain-text search.

Traces are hand-built (`factories.py`) or generated (`synthetic.py`). No
store, model or network is involved.
"""

import unittest
from unittest import mock

from agent_debugger_api.contracts import StatusCode, TraceRead
from agent_debugger_api.investigator import trace_index
from agent_debugger_api.investigator.snapshot import InputTooLarge, build_snapshot
from agent_debugger_api.investigator.trace_index import (
    LIST_PAGE_SIZE,
    MAX_INDEX_SPANS,
    SEARCH_PAGE_SIZE,
    SNIPPET_RADIUS,
    InvalidCursor,
    TraceIndex,
    TraceTooLarge,
)
from tests.contracts.factories import PROJECT_A, TRACE_1, TRACE_2
from tests.investigator.factories import (
    AGENT,
    PAY_1,
    PAY_2,
    RESERVE,
    ROOT,
    captured,
    error_span,
    failed_tool_trace,
    read,
    retry_trace,
    sid,
    span,
)
from tests.investigator.synthetic import reordered, stored, synthetic_trace


def index_of(*records) -> TraceIndex:
    return TraceIndex.from_trace(read(*records))


def all_rows(index, **filters):
    rows, cursor, pages = [], None, 0
    while True:
        page = index.list_spans(cursor=cursor, **filters)
        rows.extend(page.rows)
        pages += 1
        cursor = page.next_cursor
        if cursor is None:
            return rows, pages, page.total


def all_matches(index, text):
    matches, cursor, pages = [], None, 0
    while True:
        page = index.search(text, cursor)
        matches.extend(page.matches)
        pages += 1
        cursor = page.next_cursor
        if cursor is None:
            return matches, pages


def conflicted_trace():
    """failed_tool_trace plus a second version of the reserve span and a searchable payload."""
    records = failed_tool_trace()
    records.append(
        error_span(RESERVE, AGENT, start=6, attempt=1, status_description="second version of reserve",
                   attributes={"debugger.step": "reserve", "debugger.attempt": "1"})
    )
    return records


def everything(index: TraceIndex) -> tuple:
    """Every answer the index gives, for comparing two builds of the same trace."""
    rows, _, total = all_rows(index)
    return (
        index.order,
        index.roots,
        index.orphans,
        index.cycle_span_ids,
        index.conflicted_span_ids,
        index.originating_error_span_ids,
        index.retry_groups,
        index.dangling_retry_span_ids,
        tuple((span_id, tuple(v.content_hash for v in index.versions(span_id))) for span_id in index.order),
        tuple((span_id, index.children(span_id), index.ancestors(span_id)) for span_id in index.order),
        tuple(rows),
        total,
        tuple(all_matches(index, "quantity")[0]),
        tuple(all_matches(index, "reserve")[0]),
    )


class LookupTests(unittest.TestCase):
    def test_the_same_spans_in_any_order_with_any_receipt_time_give_identical_answers(self):
        trace = read(*conflicted_trace())
        first = everything(TraceIndex.from_trace(trace))
        for seed in range(6):
            self.assertEqual(everything(TraceIndex.from_trace(reordered(trace, seed))), first)

    def test_span_by_id_and_every_version_of_a_conflicted_span(self):
        index = index_of(*conflicted_trace())
        self.assertEqual(index.span(sid(ROOT)).operation_type, "run")
        self.assertEqual(len(index.versions(sid(ROOT))), 1)

        versions = index.versions(sid(RESERVE))
        self.assertEqual(len(versions), 2)
        self.assertEqual(len({version.content_hash for version in versions}), 2)
        self.assertIs(versions[0].record, index.span(sid(RESERVE)))  # primary first
        self.assertEqual(versions, tuple(sorted(versions, key=lambda v: (v.record.started_at, v.content_hash))))
        self.assertTrue(index.is_conflicted(sid(RESERVE)))
        self.assertFalse(index.is_conflicted(sid(ROOT)))
        self.assertEqual(index.conflicted_span_ids, (sid(RESERVE),))
        self.assertEqual(len(index), 5)  # distinct span IDs, not stored versions

    def test_a_span_counts_as_error_when_any_version_is_error(self):
        index = index_of(span(1, operation_type="run"), span(2, 1, start=1), error_span(2, 1, start=1))
        self.assertIs(index.status(sid(2)), StatusCode.ERROR)
        self.assertTrue(index.is_error(sid(2)))
        self.assertEqual(index.originating_error_span_ids, (sid(2),))

    def test_children_are_ordered_by_start_then_span_id(self):
        index = index_of(
            span(1, operation_type="run"),
            span(9, 1, start=5),
            span(4, 1, start=5),  # same start as 9: the lower span ID first
            span(7, 1, start=2),
            span(3, 7, start=3),
        )
        self.assertEqual(index.children(sid(1)), (sid(7), sid(4), sid(9)))
        self.assertEqual(index.children(sid(3)), ())
        self.assertEqual(index.order, (sid(1), sid(7), sid(3), sid(4), sid(9)))
        self.assertEqual(index.parent(sid(3)), sid(7))
        self.assertEqual(index.depth(sid(3)), 2)

    def test_ancestor_path_is_outermost_first_and_ends_at_a_cut_cycle(self):
        index = index_of(span(1, operation_type="run"), span(2, 1, start=1), span(3, 2, start=2), span(4, 3, start=3))
        self.assertEqual(index.ancestors(sid(4)), (sid(1), sid(2), sid(3)))
        self.assertEqual(index.ancestors(sid(1)), ())

        cycle = index_of(span(1, operation_type="run"), span(2, 3, start=1), span(3, 2, start=2), span(4, 3, start=3))
        self.assertEqual(cycle.cycle_span_ids, (sid(2), sid(3)))
        self.assertEqual(cycle.ancestors(sid(4)), (sid(2), sid(3)))  # entered at span 2, the earliest member
        self.assertIsNone(cycle.parent(sid(2)))

    def test_retry_group_of_a_span(self):
        index = index_of(*retry_trace("ERROR", "OK"))
        group = index.retry_group_of(sid(PAY_1))
        self.assertEqual(group.span_ids, (sid(PAY_1), sid(PAY_2)))
        self.assertEqual(group.outcome, "recovered")
        self.assertIs(index.retry_group_of(sid(PAY_2)), group)
        self.assertIsNone(index.retry_group_of(sid(ROOT)))

    def test_facts_are_the_ones_the_snapshot_reports(self):
        traces = [
            read(*conflicted_trace()),
            read(*retry_trace("ERROR", "ERROR", "ERROR")),
            read(*retry_trace("ERROR", "OK"), span(20, 99, start=30), span(21, 1, start=31, retry_of_span_id=sid(77))),
            read(span(1, operation_type="run"), span(2, 3, start=1), span(3, 2, start=2), span(5, start=9)),
        ]
        for trace in traces:
            index = TraceIndex.from_trace(trace)
            snapshot = build_snapshot(trace, PROJECT_A, TRACE_1)
            self.assertEqual(index.originating_error_span_ids, snapshot.facts.originating_error_span_ids)
            self.assertEqual(index.retry_groups, snapshot.facts.retry_groups)
            self.assertEqual(index.dangling_retry_span_ids, snapshot.facts.dangling_retry_span_ids)
            self.assertEqual(index.orphans, snapshot.completeness.orphan_span_ids)
            self.assertEqual(index.cycle_span_ids, snapshot.completeness.cycle_span_ids)
            self.assertEqual(index.conflicted_span_ids, snapshot.completeness.conflicted_span_ids)
            self.assertEqual(len(index.roots) > 1, snapshot.completeness.multiple_roots)
            self.assertEqual((index.project_id, index.trace_id), (PROJECT_A, TRACE_1))

    def test_an_unknown_span_is_a_key_error_everywhere(self):
        index = index_of(*failed_tool_trace())
        unknown = "f" * 16
        self.assertNotIn(unknown, index)
        self.assertIn(sid(ROOT), index)
        for lookup in (index.span, index.versions, index.children, index.ancestors, index.parent, index.depth,
                       index.status, index.is_error, index.is_conflicted, index.retry_group_of, index.row):
            with self.subTest(lookup=lookup.__name__), self.assertRaises(KeyError):
                lookup(unknown)

    def test_a_trace_with_no_spans_has_no_index(self):
        with self.assertRaises(ValueError):
            TraceIndex.from_trace(TraceRead(spans=(), conflicted_span_ids=frozenset()))


class SizeLimitTests(unittest.TestCase):
    def test_one_span_over_the_limit_is_refused_and_the_limit_itself_is_accepted(self):
        trace = read(*failed_tool_trace())  # 5 stored spans
        self.assertEqual(len(TraceIndex.from_trace(trace, max_spans=5)), 5)
        with self.assertRaises(TraceTooLarge) as raised:
            TraceIndex.from_trace(trace, max_spans=4)
        self.assertEqual((raised.exception.span_count, raised.exception.max_spans), (5, 4))

    def test_the_limit_counts_stored_versions(self):
        trace = read(*conflicted_trace())  # 5 span IDs, 6 stored versions
        with self.assertRaises(TraceTooLarge):
            TraceIndex.from_trace(trace, max_spans=5)

    def test_100_001_spans_are_refused_before_anything_is_built(self):
        self.assertEqual(MAX_INDEX_SPANS, 100_000)
        trace = synthetic_trace(MAX_INDEX_SPANS + 1).trace
        with mock.patch.object(trace_index, "group_versions") as group_versions:
            with self.assertRaises(TraceTooLarge) as raised:
                TraceIndex.from_trace(trace)
        group_versions.assert_not_called()
        # The engine's existing handler for an oversized input catches it.
        self.assertIsInstance(raised.exception, InputTooLarge)
        self.assertEqual(raised.exception.reductions, ())
        self.assertIn("100001", str(raised.exception))


class ListSpansTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.synthetic = synthetic_trace(1_000, fault_depth=6)
        cls.index = TraceIndex.from_trace(cls.synthetic.trace)

    def test_pages_are_complete_in_tree_order_and_at_most_50_rows(self):
        rows, pages, total = all_rows(self.index)
        self.assertEqual(LIST_PAGE_SIZE, 50)
        self.assertEqual((len(rows), total, pages), (1_000, 1_000, 20))
        self.assertEqual(tuple(row.span_id for row in rows), self.index.order)
        self.assertEqual(len({row.span_id for row in rows}), 1_000)

    def test_the_same_cursor_gives_the_same_page_on_any_build_of_the_trace(self):
        first = self.index.list_spans()
        self.assertEqual(len(first.rows), 50)
        second = self.index.list_spans(cursor=first.next_cursor)
        self.assertEqual(self.index.list_spans(cursor=first.next_cursor), second)
        other_build = TraceIndex.from_trace(reordered(self.synthetic.trace, seed=3))
        self.assertEqual(other_build.list_spans(), first)
        self.assertEqual(other_build.list_spans(cursor=first.next_cursor), second)

    def test_a_last_page_of_exactly_50_rows_has_no_next_cursor(self):
        index = TraceIndex.from_trace(synthetic_trace(100).trace)
        first = index.list_spans()
        last = index.list_spans(cursor=first.next_cursor)
        self.assertEqual((len(first.rows), len(last.rows)), (50, 50))
        self.assertIsNotNone(first.next_cursor)
        self.assertIsNone(last.next_cursor)

    def test_filters_by_type_status_and_name(self):
        records = self.synthetic.records
        tools, _, total = all_rows(self.index, operation_type="tool")
        expected = [record.span_id for record in records if record.operation_type == "tool"]
        self.assertEqual(sorted(row.span_id for row in tools), sorted(expected))
        self.assertEqual(total, len(expected))
        self.assertGreater(len(expected), 50)  # the filter is paged too

        failed, _, _ = all_rows(self.index, status="ERROR")
        self.assertEqual([row.span_id for row in failed], [self.synthetic.fault_span_id])
        self.assertIs(failed[0].status, StatusCode.ERROR)
        self.assertEqual(all_rows(self.index, status=StatusCode.ERROR)[0], failed)
        self.assertEqual(all_rows(self.index, status="UNSET")[0], [])

        named, _, _ = all_rows(self.index, name_contains="TOOL.SE")  # case-insensitive substring
        self.assertEqual(
            sorted(row.span_id for row in named),
            sorted(record.span_id for record in records if record.span_name == "tool.search"),
        )
        both, _, _ = all_rows(self.index, operation_type="custom", status="ERROR", name_contains="parse")
        self.assertEqual([row.span_id for row in both], [self.synthetic.fault_span_id])
        self.assertEqual(all_rows(self.index, operation_type="no-such-type")[2], 0)

    def test_a_row_describes_the_span(self):
        row = self.index.row(self.synthetic.fault_span_id)
        record = self.index.span(self.synthetic.fault_span_id)
        self.assertEqual((row.name, row.operation_type, row.depth), ("parse.result", "custom", 6))
        self.assertEqual(row.parent_span_id, self.synthetic.fault_path[-1])
        self.assertEqual(row.child_count, len(self.index.children(self.synthetic.fault_span_id)))
        self.assertEqual(row.duration_ms, round((record.ended_at - record.started_at) / 1_000_000, 3))
        self.assertFalse(row.conflicted)

    def test_a_cursor_only_continues_its_own_query_on_its_own_trace(self):
        cursor = self.index.list_spans(operation_type="tool").next_cursor
        with self.assertRaises(InvalidCursor):
            self.index.list_spans(operation_type="api", cursor=cursor)
        with self.assertRaises(InvalidCursor):
            self.index.list_spans(cursor=cursor)
        with self.assertRaises(InvalidCursor):
            self.index.search("tool", cursor)

        other = [record.model_copy(update={"trace_id": TRACE_2}) for record in self.synthetic.records]
        with self.assertRaises(InvalidCursor):
            TraceIndex.from_trace(stored(other)).list_spans(operation_type="tool", cursor=cursor)

    def test_a_cursor_that_is_not_one_is_refused(self):
        for cursor in ("not a cursor", "e30", "W10", "!!!!", "eyJrIjoibGlzdCJ9"):
            with self.subTest(cursor=cursor), self.assertRaises(InvalidCursor):
                self.index.list_spans(cursor=cursor)

    def test_a_cursor_does_not_show_span_ids(self):
        first = self.index.list_spans()
        self.assertNotIn(first.rows[-1].span_id, first.next_cursor)

    def test_an_unknown_status_is_a_value_error(self):
        with self.assertRaises(ValueError):
            self.index.list_spans(status="FAILED")


class SearchTests(unittest.TestCase):
    def test_plain_substring_over_payloads_and_status_description_ignoring_case(self):
        index = index_of(
            span(1, operation_type="run"),
            span(2, 1, start=1, **captured(input='{"query":"Refund Policy"}', output="nothing here")),
            span(3, 1, start=2, **captured(output="The REFUND POLICY allows 14 days.")),
            error_span(4, 1, start=3, error_payload='{"message":"refund policy lookup failed"}',
                       status_description="Refund policy service unavailable"),
            span(5, 1, start=4, span_name="refund policy", attributes={"note": "refund policy"}),  # not searched
        )
        matches, _ = all_matches(index, "refund policy")
        self.assertEqual(
            [(match.span_id, match.field) for match in matches],
            [(sid(2), "input_payload"), (sid(3), "output_payload"), (sid(4), "error_payload"),
             (sid(4), "status_description")],
        )
        for match in matches:
            value = getattr(index.span(match.span_id), match.field)
            self.assertEqual(value[match.match_offset: match.match_offset + 13].lower(), "refund policy")
            self.assertIsNone(match.content_hash)
        self.assertEqual(all_matches(index, "REFUND policy")[0], matches)
        self.assertEqual(all_matches(index, "no such text")[0], [])

    def test_the_text_is_never_a_pattern(self):
        index = index_of(
            span(1, operation_type="run", **captured(output="price is 3.50 (approx) for a.c and a+c")),
            span(2, 1, start=1, **captured(output="abc 3x50 aXc")),
        )
        self.assertEqual([m.span_id for m in all_matches(index, "a.c")[0]], [sid(1)])
        self.assertEqual([m.span_id for m in all_matches(index, "3.50")[0]], [sid(1)])
        self.assertEqual(all_matches(index, ".*")[0], [])
        self.assertEqual(all_matches(index, "[a-z]+")[0], [])
        self.assertEqual([m.match_offset for m in all_matches(index, "(")[0]], [14])  # no pattern error
        self.assertEqual(len(all_matches(index, "a+c")[0]), 1)
        self.assertEqual(all_matches(index, "\\")[0], [])

    def test_a_match_at_the_end_of_a_payload_of_the_truncated_length(self):
        length = 131_072  # the ingest's payload cap
        needle = "timeout after 30s"
        payload = "x" * (length - len(needle) - 5) + needle + "yyyyy"
        index = index_of(
            span(1, operation_type="run"),
            span(2, 1, start=1, output_state="truncated", output_payload=payload),
        )
        (match,), pages = all_matches(index, "TIMEOUT AFTER 30S")
        self.assertEqual(pages, 1)
        self.assertEqual((match.span_id, match.field), (sid(2), "output_payload"))
        self.assertEqual(match.match_offset, length - len(needle) - 5)
        self.assertEqual(payload[match.match_offset: match.match_offset + len(needle)], needle)
        self.assertEqual(match.snippet, "x" * SNIPPET_RADIUS + needle + "yyyyy")

    def test_snippet_is_120_characters_each_side_and_is_cut_at_the_ends_of_the_field(self):
        text = "a" * 300 + "NEEDLE" + "b" * 300
        index = index_of(span(1, operation_type="run", **captured(input="NEEDLE at the start", output=text)))
        start, middle = all_matches(index, "needle")[0]
        self.assertEqual(SNIPPET_RADIUS, 120)
        self.assertEqual((start.match_offset, start.snippet), (0, "NEEDLE at the start"))
        self.assertEqual(middle.match_offset, 300)
        self.assertEqual(middle.snippet, "a" * 120 + "NEEDLE" + "b" * 120)

    def test_offsets_stay_correct_after_a_character_whose_lower_case_is_longer(self):
        payload = "İİİ İstanbul: Connection RESET by peer"
        self.assertNotEqual(len(payload.lower()), len(payload))
        index = index_of(span(1, operation_type="run", **captured(output=payload)))
        (match,) = all_matches(index, "connection reset")[0]
        self.assertEqual(payload[match.match_offset: match.match_offset + 16], "Connection RESET")
        (same,) = all_matches(index, "İstanbul")[0]
        self.assertEqual(payload[same.match_offset: same.match_offset + 8], "İstanbul")

    def test_every_occurrence_is_returned_20_to_a_page_without_overlap(self):
        records = [span(1, operation_type="run", **captured(output="aaaa"))]  # "aa" twice, not three times
        records += [span(number, 1, start=number, **captured(input="aa-aa-aa", output="aa")) for number in range(2, 13)]
        index = index_of(*records)
        first = index.search("aa")
        self.assertEqual(SEARCH_PAGE_SIZE, 20)
        self.assertEqual(len(first.matches), 20)
        self.assertIsNotNone(first.next_cursor)
        self.assertEqual(index.search("aa", first.next_cursor), index.search("aa", first.next_cursor))

        matches, pages = all_matches(index, "aa")
        self.assertEqual((len(matches), pages), (2 + 11 * 4, 3))
        self.assertEqual(len(set(matches)), len(matches))
        self.assertEqual([m.match_offset for m in matches[:5]], [0, 2, 0, 3, 6])
        place = [(index.position(m.span_id), m.field != "input_payload", m.match_offset) for m in matches]
        self.assertEqual(place, sorted(place))

    def test_a_page_that_ends_inside_one_field_continues_in_that_field(self):
        index = index_of(span(1, operation_type="run", **captured(output="ab" * 45)))
        matches, pages = all_matches(index, "AB")
        self.assertEqual(pages, 3)
        self.assertEqual([match.match_offset for match in matches], list(range(0, 90, 2)))

    def test_every_version_of_a_conflicted_span_is_searched_and_named_by_hash(self):
        index = index_of(*conflicted_trace())
        matches, _ = all_matches(index, "second version")
        self.assertEqual([(m.span_id, m.field) for m in matches], [(sid(RESERVE), "status_description")])
        hashes = {version.content_hash[:12]: version.record for version in index.versions(sid(RESERVE))}
        self.assertEqual(hashes[matches[0].content_hash].status_description, "second version of reserve")

        both, _ = all_matches(index, "ToolError during")
        self.assertEqual({m.content_hash for m in both if m.span_id == sid(RESERVE)}, set(hashes))

    def test_search_needs_text_and_its_own_cursor(self):
        index = index_of(*[span(number, None if number == 1 else 1, start=number, **captured(output="aa aa aa"))
                           for number in range(1, 12)])
        for text in ("", None, 5):
            with self.subTest(text=text), self.assertRaises(ValueError):
                index.search(text)
        cursor = index.search("aa").next_cursor
        self.assertIsNotNone(cursor)
        with self.assertRaises(InvalidCursor):
            index.search("a", cursor)
        with self.assertRaises(InvalidCursor):
            index.list_spans(cursor=cursor)


class PageLimitTests(unittest.TestCase):
    """`limit` makes a smaller page; the cursor then starts right after it."""

    def setUp(self):
        self.index = index_of(span(ROOT, operation_type="run"), *[span(10 + i, ROOT, start=1 + i) for i in range(7)])

    def test_list_spans_with_a_limit(self):
        first = self.index.list_spans(limit=3)
        self.assertEqual([row.span_id for row in first.rows], list(self.index.order[:3]))
        self.assertEqual(first.total, 8)
        rest = self.index.list_spans(cursor=first.next_cursor)
        self.assertEqual([row.span_id for row in rest.rows], list(self.index.order[3:]))
        self.assertIsNone(rest.next_cursor)
        self.assertIsNone(self.index.list_spans(limit=8).next_cursor)

    def test_children_page(self):
        children = self.index.children(sid(ROOT))
        seen, cursor, pages = [], None, 0
        while True:
            page = self.index.children_page(sid(ROOT), cursor, limit=3)
            self.assertEqual(page.total, 7)
            seen.extend(row.span_id for row in page.rows)
            cursor, pages = page.next_cursor, pages + 1
            if cursor is None:
                break
        self.assertEqual((seen, pages), (list(children), 3))
        whole = self.index.children_page(sid(ROOT))
        self.assertEqual(([row.span_id for row in whole.rows], whole.next_cursor), (list(children), None))
        leaf = self.index.children_page(sid(10))
        self.assertEqual((leaf.rows, leaf.next_cursor, leaf.total), ((), None, 0))
        with self.assertRaises(KeyError):
            self.index.children_page("f" * 16)

    def test_a_children_cursor_belongs_to_one_span_and_one_kind_of_read(self):
        cursor = self.index.children_page(sid(ROOT), limit=2).next_cursor
        with self.assertRaises(InvalidCursor):
            self.index.children_page(sid(10), cursor)
        with self.assertRaises(InvalidCursor):
            self.index.list_spans(cursor=cursor)
        with self.assertRaises(InvalidCursor):
            self.index.children_page(sid(ROOT), self.index.list_spans(limit=2).next_cursor)

    def test_search_with_a_limit_and_the_snippet_offset(self):
        payload = "-".join(f"{'.' * 200}hit{i}" for i in range(5))
        index = index_of(span(ROOT, operation_type="run", **captured(output=payload)))
        first = index.search("hit", limit=2)
        rest = index.search("hit", cursor=first.next_cursor)
        matches = first.matches + rest.matches
        self.assertEqual((len(first.matches), len(rest.matches), rest.next_cursor), (2, 3, None))
        self.assertEqual([m.match_offset for m in matches], [200 + i * 205 for i in range(5)])
        for match in matches:
            self.assertEqual(match.snippet_offset, match.match_offset - 120)
            self.assertEqual(match.snippet, payload[match.snippet_offset: match.snippet_offset + len(match.snippet)])
        self.assertEqual(index_of(span(ROOT, **captured(output="a hit"))).search("hit").matches[0].snippet_offset, 0)

    def test_a_limit_outside_the_page_size_is_refused(self):
        for limit in (0, -1, 51, True, 2.0, None):
            with self.subTest(limit=limit):
                with self.assertRaises(ValueError):
                    self.index.list_spans(limit=limit)
                with self.assertRaises(ValueError):
                    self.index.children_page(sid(ROOT), limit=limit)
        for limit in (0, 21):
            with self.assertRaises(ValueError):
                self.index.search("span", limit=limit)


if __name__ == "__main__":
    unittest.main()
