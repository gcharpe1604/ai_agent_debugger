"""Evidence ledger: what the tools actually returned (`docs/proposals/investigator-agent.md` §8).

`run_tool` calls `Ledger.record` with every non-error result. The ledger reads
the result content itself, so it can only hold text that was in a result:
grounding later accepts a quote only when it is in here, not when it is merely
somewhere in the trace.

One `LedgerText` per text value returned:

    field               key              event_index   text
    span_name           -                -             the name as returned
    status_description  -                -             the description
    error_type          -                -             the error type
    attribute           attribute key    -             the value
    event               -                index         name and attribute values, one per line
    event               attribute key    index         that attribute's value
    input_payload ...   -                -             the slice returned, with its offsets

`field` uses the evidence field names of `schema.py`. Offsets count characters
of the stored field; for anything but a payload slice or a search snippet they
are 0 and the length of the stored text.

Text is normalized (`NORMALIZATION`) before it is hashed and before a quote is
matched: Unicode NFC, then "\\r\\n" and "\\r" become "\\n".

A quote may run across slices that were returned separately, when their offset
ranges are contiguous: the raw slices are joined first and normalized after,
so a "\\r\\n" cut in two by a page boundary is still one line ending. A gap
between two slices is text nobody read, so nothing is joined across it.

A payload can hold JSON text inside a JSON string, such as what a LangGraph tool
returned: `{"content": "{\\"error\\": \\"x\\"}"}`. A model reads that as
`"error": "x"` and quotes it so. In a payload field a quote therefore also
counts when it is there as JSON escapes it (`quote_forms`): the same
characters, one level down. Nothing looser is accepted.

The triage overview is text the model read too. Before the loop starts the
engine records it as call 0, tool "overview" (`record_overview`): every span ID
the overview shows counts as seen (for its identity and status fields), and
each flagged row's status_description is a `LedgerText` as rendered there. The
overview carries no payload text, so payload fields are still only in the
ledger once `get_span` or `search_trace` returned them.

Pure and in memory. Nothing here reads the trace.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

NORMALIZATION = "NFC+LF"
PAYLOAD_FIELDS = ("input_payload", "output_payload", "error_payload")
OVERVIEW_CALL_NO = 0  # tool calls are numbered from 1
OVERVIEW_TOOL = "overview"


def normalize(text: str) -> str:
    """The form text is hashed and matched in (`NORMALIZATION`)."""
    return unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")


def quote_forms(field: str, quote: str) -> tuple[str, ...]:
    """The texts that count as `quote` in `field`: the quote, and in a payload also its form inside a JSON string."""
    escaped = json.dumps(quote, ensure_ascii=False)[1:-1]
    return (quote, escaped) if field in PAYLOAD_FIELDS and escaped != quote else (quote,)


def sha256_of(text: str) -> str:
    """SHA-256 of normalized text, as hex."""
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class LedgerText:
    call_no: int
    span_id: str
    content_hash: str | None  # 12 hex chars; only for a version of a conflicted span
    field: str
    key: str | None
    event_index: int | None
    offset_start: int  # in the stored field, as the tool reported it
    offset_end: int
    text: str  # normalized
    sha256: str  # of `text`
    raw: str = ""  # as returned, before normalization; offset_end - offset_start characters


@dataclass(frozen=True)
class LedgerCall:
    call_no: int
    tool: str
    args_json: str  # sorted keys
    span_ids: tuple[str, ...]  # spans this result returned, in result order
    result_sha256: str  # of the result content as sorted-key JSON


class Ledger:
    """Append-only. `record` adds; the queries never change anything."""

    normalization = NORMALIZATION

    def __init__(self) -> None:
        self._calls: list[LedgerCall] = []
        self._texts: list[LedgerText] = []
        self._by_span: dict[tuple[str, str], list[LedgerText]] = {}
        self._seen: dict[str, int] = {}  # span_id -> first call that returned it

    @property
    def calls(self) -> tuple[LedgerCall, ...]:
        return tuple(self._calls)

    @property
    def entries(self) -> tuple[LedgerText, ...]:
        return tuple(self._texts)

    @property
    def seen_span_ids(self) -> tuple[str, ...]:
        """In the order the spans were first returned."""
        return tuple(self._seen)

    def record_overview(self, span_ids: Iterable[str], descriptions: Iterable[tuple[str, str | None, str]]) -> None:
        """Record the triage overview as call 0. `descriptions` are (span_id, content_hash, text) as rendered."""
        shown = [span_id for span_id in dict.fromkeys(span_ids)]
        rows = [(span_id, content_hash, text) for span_id, content_hash, text in descriptions if text]
        texts = [
            LedgerText(
                call_no=OVERVIEW_CALL_NO,
                span_id=span_id,
                content_hash=content_hash,
                field="status_description",
                key=None,
                event_index=None,
                offset_start=0,
                offset_end=len(text),
                text=normalize(text),
                sha256=sha256_of(text),
                raw=text,
            )
            for span_id, content_hash, text in rows
        ]
        self._add(
            OVERVIEW_CALL_NO,
            OVERVIEW_TOOL,
            {},
            [*shown, *(span_id for span_id, _, _ in rows)],
            texts,
            {"span_ids": shown, "status_descriptions": [list(row) for row in rows]},
        )

    def record(self, call_no: int, tool: str, args: dict, result: dict) -> None:
        """Store what one tool result showed the model. `result` is the content dict as returned."""
        span_ids: list[str] = []
        texts: list[LedgerText] = []

        def add(
            span_id: str,
            field: str,
            text: object,
            *,
            content_hash: str | None = None,
            key: str | None = None,
            event_index: int | None = None,
            offset: int = 0,
        ) -> None:
            if not isinstance(text, str) or text == "":
                return  # not recorded, or not returned
            normalized = normalize(text)
            texts.append(
                LedgerText(
                    call_no=call_no,
                    span_id=span_id,
                    content_hash=content_hash,
                    field=field,
                    key=key,
                    event_index=event_index,
                    offset_start=offset,
                    offset_end=offset + len(text),
                    text=normalized,
                    sha256=hashlib.sha256(normalized.encode("utf-8")).hexdigest(),
                    raw=text,
                )
            )

        for row in result.get("rows", ()):
            span_ids.append(row["span_id"])
            add(row["span_id"], "span_name", row.get("span_name"))

        for match in result.get("matches", ()):
            span_ids.append(match["span_id"])
            add(
                match["span_id"],
                match["field"],
                match["snippet"],
                content_hash=match.get("content_hash"),
                offset=match["snippet_offset"],
            )

        if "versions" in result:
            span_id = result["span_id"]
            span_ids.append(span_id)
            add(span_id, "span_name", result.get("span_name"))
            for version in result["versions"]:
                version_hash = version.get("content_hash")
                status = version.get("status") or {}
                add(span_id, "status_description", status.get("status_description"), content_hash=version_hash)
                add(span_id, "error_type", status.get("error_type"), content_hash=version_hash)
                for key, value in (version.get("attributes") or {}).items():
                    add(span_id, "attribute", value, content_hash=version_hash, key=key)
                for event in version.get("events") or ():
                    index, attributes = event["event_index"], event.get("attributes") or {}
                    joined = "\n".join([event["name"], *attributes.values()])
                    add(span_id, "event", joined, content_hash=version_hash, event_index=index)
                    for key, value in attributes.items():
                        add(span_id, "event", value, content_hash=version_hash, key=key, event_index=index)
                for field in PAYLOAD_FIELDS:
                    payload = version.get(field)
                    if payload is not None:
                        add(
                            span_id,
                            field,
                            payload.get("untrusted_payload"),
                            content_hash=version_hash,
                            offset=payload.get("offset") or 0,
                        )

        self._add(call_no, tool, args, span_ids, texts, result)

    def _add(self, call_no: int, tool: str, args: dict, span_ids: list[str], texts: list[LedgerText], result: dict) -> None:
        for span_id in span_ids:
            self._seen.setdefault(span_id, call_no)
        for text in texts:
            self._by_span.setdefault((text.span_id, text.field), []).append(text)
        self._texts.extend(texts)
        self._calls.append(
            LedgerCall(
                call_no=call_no,
                tool=tool,
                args_json=json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
                span_ids=tuple(dict.fromkeys(span_ids)),
                result_sha256=hashlib.sha256(
                    json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
                ).hexdigest(),
            )
        )

    # Queries for grounding. None for key, event_index or content_hash means "any".

    def seen(self, span_id: str) -> bool:
        """True once any tool result returned this span."""
        return span_id in self._seen

    def texts(
        self,
        span_id: str,
        field: str,
        key: str | None = None,
        event_index: int | None = None,
        content_hash: str | None = None,
    ) -> tuple[LedgerText, ...]:
        """Every text returned for one field of one span, in the order it was returned."""
        return tuple(
            text
            for text in self._by_span.get((span_id, field), ())
            if (key is None or text.key == key)
            and (event_index is None or text.event_index == event_index)
            and (content_hash is None or text.content_hash == content_hash)
        )

    def quote_found(
        self,
        span_id: str,
        field: str,
        quote: str,
        key: str | None = None,
        event_index: int | None = None,
        content_hash: str | None = None,
    ) -> bool:
        """True when the normalized quote is in one returned text, or in a run of contiguous ones.

        A run is texts of one span version and field whose raw offset ranges
        follow each other exactly (one ends where the next starts). Slices that
        overlap or leave a gap are not joined.
        """
        if not isinstance(quote, str) or quote == "":
            return False
        needles = [normalize(form) for form in quote_forms(field, quote)]
        texts = self.texts(span_id, field, key, event_index, content_hash)
        if any(needle in text.text for needle in needles for text in texts):
            return True
        groups: dict[tuple, list[LedgerText]] = {}
        for text in texts:
            groups.setdefault((text.content_hash, text.key, text.event_index), []).append(text)
        runs = [normalize(run) for group in groups.values() for run in _runs(group)]
        return any(needle in run for needle in needles for run in runs)


def _runs(texts: list[LedgerText]) -> list[str]:
    """The raw text of every run of two or more contiguous slices, each as far as it reaches.

    All slices are cut from one stored value, so the text between two offsets
    is the same whichever slices cover it; a run is then fixed by where it
    starts and the furthest offset reachable from there.
    """
    starting_at: dict[int, list[LedgerText]] = {}
    for text in texts:
        if text.offset_end > text.offset_start:
            starting_at.setdefault(text.offset_start, []).append(text)
    runs = []
    for start in sorted(starting_at):
        reached = {start: ""}  # offset -> raw text from `start` up to it
        pending = [start]
        while pending:
            offset = pending.pop()
            for text in starting_at.get(offset, ()):
                if text.offset_end not in reached:
                    reached[text.offset_end] = reached[offset] + text.raw
                    pending.append(text.offset_end)
        furthest = max(reached)
        if any(start < offset < furthest for offset in reached):  # more than one slice
            runs.append(reached[furthest])
    return runs
