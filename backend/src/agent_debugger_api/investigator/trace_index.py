"""Read-only, in-memory index over one trace (the read side the investigator's tools will use).

`TraceIndex.from_trace` reads a `TraceRead` once through `facts.py` and then
answers lookups: a span and its versions, children, the ancestor path, the
retry group of a span, a paged span list and a plain-text payload search.

Rules that hold for every answer:
- nothing reads `received_at` or the order of `trace.spans`: the same stored
  spans in any order give identical results;
- a conflicted span is one span ID with several versions; structure (parent,
  name, type, times) is read from its primary version, and it counts as ERROR
  when any version is ERROR, as in the run list;
- search is a case-insensitive plain substring match. The text is never
  compiled as a pattern.

Not here: tool schemas and result capping (`tools.py`), the evidence ledger (`ledger.py`), the loop.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from dataclasses import dataclass
from uuid import UUID

from ..contracts import SpanRecord, StatusCode, TraceRead
from .facts import RetryGroup, build_structure, find_retry_groups, group_versions, originating_errors
from .payload_text import readable_payload
from .snapshot import HASH_PREFIX, InputTooLarge

MAX_INDEX_SPANS = 100_000  # stored versions; a conflicted span counts once per version
LIST_PAGE_SIZE = 50
SEARCH_PAGE_SIZE = 20
SNIPPET_RADIUS = 120  # characters kept on each side of a match
# Evidence field names from `schema.py`, so a search hit can be cited as it is.
SEARCH_FIELDS = ("input_payload", "output_payload", "error_payload", "status_description")


class TraceTooLarge(InputTooLarge):
    """More stored spans than the index accepts. Raised before anything is built."""

    def __init__(self, span_count: int, max_spans: int) -> None:
        Exception.__init__(self, f"trace has {span_count} stored spans; the index limit is {max_spans}")
        self.span_count = span_count
        self.max_spans = max_spans
        # What the engine reads from an InputTooLarge.
        self.reductions = ()
        self.rendered_spans = span_count
        self.size_bytes = 0


class InvalidCursor(ValueError):
    """Not a cursor of this index, or one made for a different query."""


@dataclass(frozen=True)
class SpanVersion:
    content_hash: str
    record: SpanRecord


@dataclass(frozen=True)
class SpanRow:
    span_id: str
    parent_span_id: str | None  # as recorded, even when that span was never received
    depth: int
    name: str
    operation_type: str
    status: StatusCode  # ERROR when any version is ERROR
    offset_ms: float  # from the run start
    duration_ms: float
    child_count: int
    conflicted: bool


@dataclass(frozen=True)
class SpanPage:
    rows: tuple[SpanRow, ...]
    next_cursor: str | None
    total: int  # spans that match the filters, over all pages


@dataclass(frozen=True)
class SearchMatch:
    span_id: str
    content_hash: str | None  # first 12 hex chars; only for a conflicted span
    field: str
    match_offset: int  # characters from the start of the stored field
    snippet: str  # the match with up to SNIPPET_RADIUS characters on each side
    snippet_offset: int = 0  # where the snippet starts in the stored field


@dataclass(frozen=True)
class SearchPage:
    matches: tuple[SearchMatch, ...]
    next_cursor: str | None


def _ms(nanoseconds: int) -> float:
    return round(nanoseconds / 1_000_000, 3)


def _fold(text: str) -> str:
    """Lower case without changing the length, so an offset in the result is an offset in `text`."""
    lowered = text.lower()
    if len(lowered) == len(text):
        return lowered
    # A few characters lower-case to two code points ("İ"); those stay as they are.
    return "".join(char.lower() if len(char.lower()) == 1 else char for char in text)


def _fingerprint(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]


def _encode(fields: dict) -> str:
    raw = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode(cursor: str) -> dict:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        fields = json.loads(raw.decode("utf-8"))
    except (ValueError, binascii.Error, UnicodeDecodeError, AttributeError, TypeError):
        raise InvalidCursor("cursor could not be read") from None
    if not isinstance(fields, dict):
        raise InvalidCursor("cursor could not be read")
    return fields


def _status(value: StatusCode | str | None) -> StatusCode | None:
    if value is None or isinstance(value, StatusCode):
        return value
    try:
        return StatusCode(value)
    except ValueError:
        raise ValueError(f"status must be one of {[code.value for code in StatusCode]}") from None


def _limit(limit: int, page_size: int) -> int:
    """A page holds 1 to `page_size` items."""
    if type(limit) is not int or not 1 <= limit <= page_size:
        raise ValueError(f"limit must be between 1 and {page_size}")
    return limit


class TraceIndex:
    """One trace, read once. Every method is a read; nothing is mutated after `from_trace`."""

    def __init__(self, trace: TraceRead) -> None:
        grouped = group_versions(trace)
        self._versions = {
            span_id: tuple(SpanVersion(content_hash, record) for content_hash, record in items)
            for span_id, items in grouped.versions.items()
        }
        self._primary = grouped.primary
        self._conflicted = grouped.conflicted
        self._error = grouped.error

        structure = build_structure(grouped.primary)
        self._structure = structure
        self._children = {span_id: tuple(children) for span_id, children in structure.children.items()}
        self.roots = tuple(structure.roots)
        self.orphans = tuple(structure.orphans)
        self.cycle_span_ids = tuple(structure.cycle_span_ids)
        self.tops = tuple(structure.tops)
        self.order = tuple(structure.order)  # tree pre-order, siblings by (started_at, span_id)
        self.conflicted_span_ids = tuple(sorted(grouped.conflicted))

        self.originating_error_span_ids = tuple(originating_errors(structure, grouped.error))
        retry_groups, dangling = find_retry_groups(
            grouped.primary, grouped.error, grouped.conflicted, structure.position
        )
        self.retry_groups = retry_groups
        self.dangling_retry_span_ids = tuple(dangling)
        self._retry_group = {span_id: group for group in retry_groups for span_id in group.span_ids}

        first = grouped.primary[structure.order[0]]
        self.project_id: UUID = first.project_id
        self.trace_id: str = first.trace_id
        self.run_start = min(record.started_at for record in grouped.primary.values())
        self.run_end = max(version.record.ended_at for items in self._versions.values() for version in items)

    @classmethod
    def from_trace(cls, trace: TraceRead, max_spans: int = MAX_INDEX_SPANS) -> TraceIndex:
        """Index `trace`; raises TraceTooLarge above `max_spans` stored spans, before building."""
        if not trace.spans:
            raise ValueError("a trace with no spans has no index")
        if len(trace.spans) > max_spans:
            raise TraceTooLarge(len(trace.spans), max_spans)
        return cls(trace)

    # Lookups. A span ID that is not in the trace is a KeyError, except where noted.

    def __len__(self) -> int:
        """Distinct span IDs."""
        return len(self._primary)

    def __contains__(self, span_id: object) -> bool:
        return span_id in self._primary

    def span(self, span_id: str) -> SpanRecord:
        """The primary version: the earliest start, then the lowest content hash."""
        return self._primary[span_id]

    def versions(self, span_id: str) -> tuple[SpanVersion, ...]:
        """Every stored version, primary first; more than one only for a conflicted span."""
        return self._versions[span_id]

    def is_conflicted(self, span_id: str) -> bool:
        self._primary[span_id]  # KeyError for a span that is not in the trace
        return span_id in self._conflicted

    def is_error(self, span_id: str) -> bool:
        return self._error[span_id]

    def status(self, span_id: str) -> StatusCode:
        return StatusCode.ERROR if self._error[span_id] else self._primary[span_id].status_code

    def depth(self, span_id: str) -> int:
        return self._structure.depth[span_id]

    def position(self, span_id: str) -> int:
        """Index in tree pre-order."""
        return self._structure.position[span_id]

    def parent(self, span_id: str) -> str | None:
        """The parent in the walked tree; None for a root, an orphan or the entry of a parent cycle."""
        return self._structure.tree_parent[span_id]

    def children(self, span_id: str) -> tuple[str, ...]:
        """Ordered by (started_at, span_id)."""
        return self._children[span_id]

    def ancestors(self, span_id: str) -> tuple[str, ...]:
        """The path above a span, outermost first; the span itself is not included."""
        tree_parent, path = self._structure.tree_parent, []
        current = tree_parent[span_id]
        while current is not None:
            path.append(current)
            current = tree_parent[current]
        return tuple(reversed(path))

    def retry_group_of(self, span_id: str) -> RetryGroup | None:
        self._primary[span_id]  # KeyError for a span that is not in the trace
        return self._retry_group.get(span_id)

    # Paged reads.

    def row(self, span_id: str) -> SpanRow:
        record = self._primary[span_id]
        return SpanRow(
            span_id=span_id,
            parent_span_id=record.parent_span_id,
            depth=self._structure.depth[span_id],
            name=record.span_name,
            operation_type=record.operation_type,
            status=self.status(span_id),
            offset_ms=_ms(record.started_at - self.run_start),
            duration_ms=_ms(record.ended_at - record.started_at),
            child_count=len(self._children[span_id]),
            conflicted=span_id in self._conflicted,
        )

    def list_spans(
        self,
        operation_type: str | None = None,
        status: StatusCode | str | None = None,
        name_contains: str | None = None,
        cursor: str | None = None,
        limit: int = LIST_PAGE_SIZE,
    ) -> SpanPage:
        """At most `limit` spans in tree pre-order that pass every given filter.

        `status` matches the span's status as `status()` gives it; `name_contains`
        is a case-insensitive substring of the span name. A cursor only continues
        the query it came from.
        """
        wanted = _status(status)
        needle = _fold(name_contains) if name_contains else None
        query = _fingerprint("list", operation_type, wanted.value if wanted else None, needle)
        after = self._resume(cursor, "list", query)["p"] if cursor else -1

        primary = self._primary
        matching = [
            span_id
            for span_id in self.order
            if (operation_type is None or primary[span_id].operation_type == operation_type)
            and (wanted is None or self.status(span_id) is wanted)
            and (needle is None or needle in _fold(primary[span_id].span_name))
        ]
        position = self._structure.position
        rest = [span_id for span_id in matching if position[span_id] > after]
        page = rest[: _limit(limit, LIST_PAGE_SIZE)]
        return SpanPage(
            rows=tuple(self.row(span_id) for span_id in page),
            next_cursor=self._cursor("list", query, p=position[page[-1]]) if len(rest) > len(page) else None,
            total=len(matching),
        )

    def children_page(self, span_id: str, cursor: str | None = None, limit: int = LIST_PAGE_SIZE) -> SpanPage:
        """At most `limit` children of a span, ordered by (started_at, span_id)."""
        children = self._children[span_id]
        query = _fingerprint("children", span_id)
        start = self._resume(cursor, "children", query)["p"] if cursor else 0
        page = children[start: start + _limit(limit, LIST_PAGE_SIZE)]
        end = start + len(page)
        return SpanPage(
            rows=tuple(self.row(child) for child in page),
            next_cursor=self._cursor("children", query, p=end) if page and end < len(children) else None,
            total=len(children),
        )

    def search(self, text: str, cursor: str | None = None, limit: int = SEARCH_PAGE_SIZE) -> SearchPage:
        """At most `limit` occurrences of `text` in payloads and status descriptions.

        Case-insensitive plain substring; occurrences in one field do not overlap.
        Order: spans in tree pre-order, versions primary first, fields as in
        SEARCH_FIELDS, then by offset.
        """
        if not isinstance(text, str) or not text:
            raise ValueError("search text must be a non-empty string")
        needle = _fold(text)
        limit = _limit(limit, SEARCH_PAGE_SIZE)
        query = _fingerprint("search", needle)
        start = (0, 0, 0, 0)
        if cursor:
            fields = self._resume(cursor, "search", query)
            start = (fields["p"], fields["v"], fields["f"], fields["o"])

        matches: list[SearchMatch] = []
        for position in range(start[0], len(self.order)):
            span_id = self.order[position]
            conflicted = span_id in self._conflicted
            for version_index, version in enumerate(self._versions[span_id]):
                for field_index, field in enumerate(SEARCH_FIELDS):
                    here = (position, version_index, field_index)
                    if here < start[:3]:
                        continue
                    value = getattr(version.record, field)
                    if field != "status_description":
                        value = readable_payload(value)  # as get_span shows it
                    if len(value) < len(needle):
                        continue
                    haystack = _fold(value)
                    offset = start[3] if here == start[:3] else 0
                    while (found := haystack.find(needle, offset)) >= 0:
                        if len(matches) == limit:
                            next_cursor = self._cursor(
                                "search", query, p=position, v=version_index, f=field_index, o=found
                            )
                            return SearchPage(tuple(matches), next_cursor)
                        matches.append(
                            SearchMatch(
                                span_id=span_id,
                                content_hash=version.content_hash[:HASH_PREFIX] if conflicted else None,
                                field=field,
                                match_offset=found,
                                snippet=value[max(0, found - SNIPPET_RADIUS): found + len(needle) + SNIPPET_RADIUS],
                                snippet_offset=max(0, found - SNIPPET_RADIUS),
                            )
                        )
                        offset = found + len(needle)
        return SearchPage(tuple(matches), None)

    # Cursors: opaque to the caller, bound to this trace and to one query.

    def _cursor(self, kind: str, query: str, **place: int) -> str:
        return _encode({"k": kind, "t": self.trace_id, "q": query, **place})

    def _resume(self, cursor: str, kind: str, query: str) -> dict:
        fields = _decode(cursor)
        if fields.get("k") != kind or fields.get("t") != self.trace_id:
            raise InvalidCursor("cursor belongs to a different trace or a different read")
        if fields.get("q") != query:
            raise InvalidCursor("cursor belongs to a different query")
        places = ("p", "v", "f", "o") if kind == "search" else ("p",)
        if any(type(fields.get(name)) is not int or fields[name] < 0 for name in places):
            raise InvalidCursor("cursor could not be read")
        return fields
