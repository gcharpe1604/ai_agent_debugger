"""Deterministic grounding (`docs/proposals/investigator.md` §6, `investigator-agent.md` §9).

The result types the engines store, `reject_code` (R1 to R11 and R9b as small functions
in the ordered `_RULES`), `adjust` (A1 to A3) and `ground` (A4, A5 and the
attempt outcome).

One set of rules, two evidence sources. A rule never reads a snapshot or a
ledger itself: it asks an `Evidence`.

    SnapshotEvidence   the single-call path. The model was sent the whole
                       snapshot, so a rendered span is a seen span and a quote
                       is checked against the rendered value.
    LedgerEvidence     the agent loop. Structure, states, events, attributes
                       and relations come from the trace index; "seen" and
                       every quote come from the ledger, which holds only what
                       a tool returned.

`reject_code`, `adjust` and `ground` take either an `Evidence` or a `Snapshot`
(wrapped in `SnapshotEvidence`).

What differs with `LedgerEvidence` (the rule functions are the same):
- R1 has two codes: `unknown_span` for an ID that is not in the trace and
  `unseen_span` for a span of the trace that no tool returned.
- R6: a quote must be in ledger text for that span and field (and key, event
  index and version). Text of the trace that was never returned does not count.
- R3 and R4 hold only for a seen span.

The snapshot tests are `tests/investigator/test_grounding.py`, proposal §9
tests 19 to 37, one per rule; the ledger tests are `test_grounding_ledger.py`.

  19 R1  fabricated span ID in evidence, as suspicious_span_id, as a relation
         endpoint, a real ID from another trace, the ID of a collapsed span
  20 R2  conflicted span cited without a hash, with a wrong hash, with the right one
  21 R3  event_index out of range
  22 R4  attribute key not on the span
  23 R5  payload with state unavailable; empty error_type; a redacted payload
         quoted outside its markers (kept); a quote containing "[redacted]"
  24 R6  quote differing by one character; quote from the omitted middle
  25 R7  retry_of relation between unrelated spans
  26 R8  suspect with no evidence on itself
  27 R9  observed_failure citing only OK spans
  28 R10 inconsistency on a metadata-only snapshot; with two payload quotes on
         two spans (kept)
  29 R11 suspected_origin without a relation to a failing span, or without a limitation
  30 A1  HIGH tool_failure on attempt 1 of a recovered group -> recovered_failure, LOW
  31 A1  does not fire for an exhausted group
  32 A2/A3 suspected_origin HIGH -> MEDIUM; observed_failure on a non-originating
         error HIGH -> MEDIUM
  33 A4  duplicate (suspect, category) -> one finding
  34     one bad candidate does not affect a good one in the same output
  35     all candidates rejected -> insufficient_evidence, zero findings, codes recorded
  36     no finding kept on a metadata-only snapshot carries PAYLOAD_LIMITATION
  37     pure: same inputs, same result; the snapshot is not changed

Contract
- Input: the evidence source and the parsed output. Nothing else. No ClickHouse
  read, no provider call, no clock. The evidence source is the only source of
  truth for the attempt (`analysis-engine.md` §9.1).
- Pure: the same inputs give the same result, and no input is changed (the
  snapshot and the output are frozen pydantic models; the index and the ledger
  are only read).
- A candidate that fails a reject rule is dropped whole; a relation that does
  not hold is removed from its candidate (R7). A grounded finding
  never contains a reference that was not checked.
- Grounding does not prove the explanation is right or that the cited step
  caused the outcome (§6.5).

Where the data is (snapshot)
- `snapshot.spans`: rendered spans. `snapshot.versions(span_id)` returns one
  entry, several for a conflicted span (each with a 12-hex `content_hash`), or
  () for an unknown or collapsed span.
- `span.events[i].index`: the citable event position.
- `span.input` / `.output` / `.error`: `PayloadView(state, excerpt, full_length)`.
  The excerpt is the cited value of a payload field. It is None when the state
  is `disabled` or `unavailable`, or when a reduction dropped it. A long
  payload is rendered as head + "…[N chars omitted]…" + tail, so text from the
  omitted middle is not in the excerpt.
- `snapshot.facts.originating_error_span_ids`, `snapshot.facts.retry_groups`
  (`snapshot.retry_group_of(span_id)`), `snapshot.completeness`.
- Parent index: `span.parent_span_id`. Retry edge: `span.retry_of_span_id`.
  Links: `span.links`.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Literal, Protocol, get_args, runtime_checkable

from pydantic import BaseModel, ConfigDict

from ..contracts import SpanRecord, StatusCode
from .facts import RetryGroup, reported_error, reported_error_keys
from .ledger import Ledger, quote_forms
from .schema import (
    PAYLOAD_FIELDS,
    CandidateFinding,
    Category,
    ClaimType,
    EvidenceRef,
    InvestigatorOutput,
    Priority,
    Relation,
)
from .snapshot import HASH_PREFIX, READABLE_STATES, REDACTED_MARKER, Snapshot, SnapshotSpan
from .trace_index import SpanVersion, TraceIndex

RejectionCode = Literal[
    "unknown_span",  # R1: not in the trace
    "unseen_span",  # R1: in the trace, never returned to the model (ledger evidence only)
    "ambiguous_version",  # R2
    "unknown_event",  # R3
    "unknown_field",  # R4
    "field_not_recorded",  # R5
    "quote_mismatch",  # R6
    "unknown_relationship",  # R7, no longer emitted (see "relation_dropped"); attempts stored before 2026-12-11 have it
    "unsupported_suspect",  # R8
    "no_failure_evidence",  # R9
    "no_reported_error",  # R9b (reported_error, investigator-agent.md §9.1)
    "insufficient_evidence",  # R10
    "unsupported_suspicion",  # R11
]
AdjustmentCode = Literal[
    "relation_dropped",  # R7: at least one relation of the candidate was not verified and was removed
    "clamped_recovered_retry",  # A1
    "clamped_suspicion",  # A2
    "clamped_priority",  # A3
    "duplicate",  # A4
    "clamped_claim_priority",  # A5
    "trimmed_text",  # attempt-level, not per candidate: `schema.trim_prose` shortened prose (attempt.trimmed_fields)
]
Outcome = Literal["findings", "no_issue_found", "insufficient_evidence"]

# Every report code, in the order `ground` can emit them for one candidate: one
# rejection, or relation_dropped, then A1 to A3, then A4, then A5.
REPORT_CODES: tuple[str, ...] = (*get_args(RejectionCode), *get_args(AdjustmentCode))


def keeps_candidate(code: str) -> bool:
    """`GroundingReportEntry.kept` for a code: an adjustment keeps the finding, except "duplicate" (A4)."""
    return code in get_args(AdjustmentCode) and code != "duplicate"


EXCEPTION_EVENT = "exception"

# What `snapshot._excerpt` puts between the head and the tail of a long payload: "…[5000 chars omitted]…".
_OMISSION_MARKER = re.compile(r"…\[\d+ chars omitted\]…")

# §6.4: added to the attempt when no finding is kept (no_issue_found or
# insufficient_evidence) and no input or output payload was captured.
PAYLOAD_LIMITATION = "payloads were not captured; semantic checks were not possible"

# A5 (`investigator-agent.md` §9): the highest priority a claim type can carry.
PRIORITY_CAPS: dict[str, Priority] = {
    "suspected_origin": "MEDIUM",
    "reported_error": "MEDIUM",
    "completeness": "LOW",
    "recovered_failure": "LOW",
}
_PRIORITY_RANK = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class GroundedFinding(_Model):
    """A candidate that passed R1 to R11 (and R9b), after A1 to A3 and A5."""

    candidate_index: int  # position in InvestigatorOutput.findings
    category: Category
    claim_type: ClaimType
    suspicious_span_id: str | None = None
    priority: Priority
    explanation: str
    evidence: tuple[EvidenceRef, ...]
    relations: tuple[Relation, ...] = ()
    limitations: tuple[str, ...] = ()


class GroundingReportEntry(_Model):
    """One rejection or adjustment. Kept for evaluation; never shown as a finding."""

    candidate_index: int
    code: RejectionCode | AdjustmentCode
    kept: bool  # False for a rejection and for A4 (duplicate); True for relation_dropped, A1 to A3 and A5


class GroundingResult(_Model):
    findings: tuple[GroundedFinding, ...]
    report: tuple[GroundingReportEntry, ...]
    outcome: Outcome  # §6.4
    limitations: tuple[str, ...] = ()  # attempt-level, e.g. PAYLOAD_LIMITATION
    # False when there is no finding, or every finding is a recovered_failure (A1).
    has_failure_findings: bool


_PAYLOAD_ATTR = {"input_payload": "input", "output_payload": "output", "error_payload": "error"}
_SPAN_ATTR = {
    "status_description": "status_description",
    "error_type": "error_type",
    "span_name": "name",
    "retry_of_span_id": "retry_of_span_id",
}


def cited_value(span: SnapshotSpan, ref: EvidenceRef) -> str | None:
    """The text `ref` points at on `span`, as the snapshot renders it; None when not recorded.

    Per `ref.field`:
    - status_code, status_description, error_type, span_name, attempt,
      retry_of_span_id: the span's value as text. Empty or None means "not
      recorded" and returns None.
    - attribute: `span.attributes[ref.key]`. The caller checks R4 (key present)
      first.
    - event: the event at `ref.event_index`. The caller checks R3 first. Decide
      and document what text a quote is matched against (for example the
      event's name and attribute values).
    - input_payload, output_payload, error_payload: the payload view's
      `excerpt`. None when the state is not captured, truncated or redacted, or
      when the excerpt was dropped by a reduction.

    Used by R5 (recorded at all) and R6 (quote is an exact substring).
    """
    field = ref.field
    value: object | None
    if field == "attribute":
        value = span.attributes.get(ref.key) if ref.key is not None else None
    elif field == "event":
        event = next((e for e in span.events if e.index == ref.event_index), None)
        value = None if event is None else "\n".join([event.name, *event.attributes.values()])
    elif field in PAYLOAD_FIELDS:
        value = getattr(span, _PAYLOAD_ATTR[field]).excerpt
    elif field == "status_code":
        value = span.status_code.value
    elif field == "attempt":
        value = span.attempt
    else:
        value = getattr(span, _SPAN_ATTR[field])
    if value is None or value == "":
        return None
    return str(value)


def _span_ids(candidate: CandidateFinding) -> set[str]:
    ids = {ref.span_id for ref in candidate.evidence}
    for rel in candidate.relations:
        ids.update((rel.from_span_id, rel.to_span_id))
    if candidate.suspicious_span_id is not None:
        ids.add(candidate.suspicious_span_id)
    return ids


def version_for(snapshot: Snapshot, ref: EvidenceRef) -> SnapshotSpan | None:
    """The rendered version `ref` cites: the only one, or for a conflicted span the one with its hash.

    None when the span is not rendered, or is conflicted and `ref.content_hash` matches no version.
    """
    versions = snapshot.versions(ref.span_id)
    if len(versions) == 1:
        return versions[0]
    return next((v for v in versions if ref.content_hash is not None and v.content_hash == ref.content_hash), None)


# Evidence sources.


@runtime_checkable
class Evidence(Protocol):
    """What the rules may ask about one attempt's evidence. Every method is a read.

    A method that takes an evidence ref reads the version the ref cites: the
    only version of the span, or for a conflicted span the one whose
    `content_hash` the ref gives. It answers False when there is no such version.
    """

    @property
    def originating_error_span_ids(self) -> tuple[str, ...]:
        """ERROR spans with no ERROR span below them (A3)."""
        ...

    @property
    def payloads_captured(self) -> bool:
        """At least one readable input or output payload in the trace (the §6.4 limitation)."""
        ...

    def in_trace(self, span_id: str) -> bool:
        """R1, `unknown_span`: the span is part of this attempt's trace."""
        ...

    def seen(self, span_id: str) -> bool:
        """R1, `unseen_span`: the model was shown the span."""
        ...

    def version_resolved(self, ref: EvidenceRef) -> bool:
        """R2: the ref cites exactly one version of its span."""
        ...

    def event_exists(self, ref: EvidenceRef) -> bool:
        """R3: `ref.event_index` is an event of the cited version."""
        ...

    def attribute_exists(self, ref: EvidenceRef) -> bool:
        """R4: `ref.key` is an attribute of the cited version."""
        ...

    def field_recorded(self, ref: EvidenceRef) -> bool:
        """R5: the cited field has a value; for a payload, its state says there is text."""
        ...

    def quote_found(self, ref: EvidenceRef) -> bool:
        """R6: `ref.quote` is text the model was given for (span, field, key, event_index, content_hash)."""
        ...

    def relation_holds(self, relation: Relation) -> bool:
        """R7: parent_of, retry_of or link, read from the span that carries the edge."""
        ...

    def shows_failure(self, ref: EvidenceRef) -> bool:
        """R9: the ref points at `status_code` of an ERROR version, or at an event named "exception"."""
        ...

    def is_failing(self, span_id: str) -> bool:
        """R11: some version of the span is ERROR or has an "exception" event."""
        ...

    def reports_error(self, ref: EvidenceRef) -> bool:
        """R9b: the version `ref` cites is not ERROR and its output payload has an error-shaped
        top-level key (`facts.reported_error_keys`)."""
        ...

    def is_error(self, span_id: str) -> bool:
        """A1: some version of the span is ERROR."""
        ...

    def retry_group_of(self, span_id: str) -> RetryGroup | None:
        """A1, A3: the retry group the span belongs to, if any."""
        ...


def _has_exception_event(span: SnapshotSpan, event_index: int | None = None) -> bool:
    return any(e.name == EXCEPTION_EVENT and event_index in (None, e.index) for e in span.events)


class SnapshotEvidence:
    """The snapshot the model was sent. A rendered span is in the trace and seen; a collapsed one is neither."""

    def __init__(self, snapshot: Snapshot) -> None:
        self.snapshot = snapshot

    @property
    def originating_error_span_ids(self) -> tuple[str, ...]:
        return self.snapshot.facts.originating_error_span_ids

    @property
    def payloads_captured(self) -> bool:
        return self.snapshot.completeness.payloads_captured

    def in_trace(self, span_id: str) -> bool:
        return bool(self.snapshot.versions(span_id))

    seen = in_trace  # the whole snapshot was in the request

    def _version(self, ref: EvidenceRef) -> SnapshotSpan | None:
        return version_for(self.snapshot, ref)

    def version_resolved(self, ref: EvidenceRef) -> bool:
        return self._version(ref) is not None

    def event_exists(self, ref: EvidenceRef) -> bool:
        version = self._version(ref)
        return version is not None and any(event.index == ref.event_index for event in version.events)

    def attribute_exists(self, ref: EvidenceRef) -> bool:
        version = self._version(ref)
        return version is not None and ref.key is not None and ref.key in version.attributes

    def field_recorded(self, ref: EvidenceRef) -> bool:
        version = self._version(ref)
        return version is not None and cited_value(version, ref) is not None

    def quote_found(self, ref: EvidenceRef) -> bool:
        if ref.quote is None:
            return False
        # The omission marker is the snapshot's own text, not recorded text: a quote may not contain it.
        if _OMISSION_MARKER.search(ref.quote):
            return False
        version = self._version(ref)
        value = None if version is None else cited_value(version, ref)
        if value is None:
            return False
        # Exact, case-sensitive.
        return any(form in value for form in quote_forms(ref.field, ref.quote))

    def relation_holds(self, relation: Relation) -> bool:
        """True if any rendered version of the span that carries the edge satisfies it."""
        versions = self.snapshot.versions
        source, target = relation.from_span_id, relation.to_span_id
        if relation.kind == "parent_of":  # the edge is on the child
            return any(v.parent_span_id == source for v in versions(target))
        if relation.kind == "retry_of":
            return any(v.retry_of_span_id == target for v in versions(source))
        return any(link.span_id == target for v in versions(source) for link in v.links)

    def shows_failure(self, ref: EvidenceRef) -> bool:
        version = self._version(ref)
        if version is None:
            return False
        if ref.field == "status_code":
            return version.status_code is StatusCode.ERROR
        return ref.field == "event" and _has_exception_event(version, ref.event_index)

    def is_failing(self, span_id: str) -> bool:
        return any(
            v.status_code is StatusCode.ERROR or _has_exception_event(v) for v in self.snapshot.versions(span_id)
        )

    def reports_error(self, ref: EvidenceRef) -> bool:
        """Read from the rendered output excerpt: a head+tail excerpt is not valid JSON, so a long output never counts."""
        version = self._version(ref)
        if version is None or version.status_code is StatusCode.ERROR:
            return False
        output = version.output
        return output.state in READABLE_STATES and bool(reported_error_keys(output.excerpt))

    def is_error(self, span_id: str) -> bool:
        return any(v.status_code is StatusCode.ERROR for v in self.snapshot.versions(span_id))

    def retry_group_of(self, span_id: str) -> RetryGroup | None:
        return self.snapshot.retry_group_of(span_id)


# Fields a tool shows as a value with the span, not as text: the ledger holds no text for them.
_VALUE_FIELDS = frozenset({"status_code", "attempt", "retry_of_span_id"})


class LedgerEvidence:
    """The trace index for what is recorded, the ledger for what the model was shown.

    - in the trace: the span ID is in the index; seen: a tool result returned it;
    - versions, events, attributes, payload states, relations, retry groups and
      originating errors are read from the index, as stored;
    - a quote is looked up in the ledger, so it must be in text a tool returned
      for that span and field, including a run of adjacent payload slices. The
      full stored payload is never searched;
    - an event index is the event's position in the stored span, as `get_span`
      numbers it (the snapshot numbers events by time instead);
    - `span_name` is the name of the span's primary version, the only one a
      tool shows;
    - `status_code`, `attempt` and `retry_of_span_id` have no ledger text: for a
      seen span a quote is compared with the stored value (spec §8: a returned
      span counts for its identity and status fields).

    An empty quote is never found.
    """

    def __init__(self, index: TraceIndex, ledger: Ledger) -> None:
        self._index = index
        self._ledger = ledger

    @property
    def originating_error_span_ids(self) -> tuple[str, ...]:
        return self._index.originating_error_span_ids

    @property
    def payloads_captured(self) -> bool:
        index = self._index
        return any(
            version.record.input_state in READABLE_STATES or version.record.output_state in READABLE_STATES
            for span_id in index.order
            for version in index.versions(span_id)
        )

    def in_trace(self, span_id: str) -> bool:
        return span_id in self._index

    def seen(self, span_id: str) -> bool:
        return span_id in self._index and self._ledger.seen(span_id)

    def _version(self, ref: EvidenceRef) -> SpanVersion | None:
        if ref.span_id not in self._index:
            return None
        versions = self._index.versions(ref.span_id)
        if len(versions) == 1:
            return versions[0]
        return next(
            (v for v in versions if ref.content_hash is not None and v.content_hash[:HASH_PREFIX] == ref.content_hash),
            None,
        )

    def _seen_version(self, ref: EvidenceRef) -> SpanVersion | None:
        return self._version(ref) if self.seen(ref.span_id) else None

    def _stored(self, ref: EvidenceRef, record: SpanRecord) -> str | None:
        """The stored value of the cited field as text; None when it was not recorded."""
        field = ref.field
        value: object | None
        if field == "attribute":
            value = record.attributes.get(ref.key) if ref.key is not None else None
        elif field == "event":
            index = ref.event_index
            if index is None or not 0 <= index < len(record.events):
                return None
            event = record.events[index]
            value = "\n".join([event.name, *event.attributes.values()])
        elif field in PAYLOAD_FIELDS:
            kind = _PAYLOAD_ATTR[field]
            readable = getattr(record, f"{kind}_state") in READABLE_STATES
            value = getattr(record, field) if readable else None
        elif field == "status_code":
            value = record.status_code.value
        elif field == "span_name":
            value = self._index.span(ref.span_id).span_name
        else:  # status_description, error_type, attempt, retry_of_span_id
            value = getattr(record, field)
        if value is None or value == "":
            return None
        return str(value)

    def version_resolved(self, ref: EvidenceRef) -> bool:
        return self._version(ref) is not None

    def event_exists(self, ref: EvidenceRef) -> bool:
        version = self._seen_version(ref)
        return (
            version is not None
            and ref.event_index is not None
            and 0 <= ref.event_index < len(version.record.events)
        )

    def attribute_exists(self, ref: EvidenceRef) -> bool:
        version = self._seen_version(ref)
        return version is not None and ref.key is not None and ref.key in version.record.attributes

    def field_recorded(self, ref: EvidenceRef) -> bool:
        version = self._version(ref)
        return version is not None and self._stored(ref, version.record) is not None

    def quote_found(self, ref: EvidenceRef) -> bool:
        quote, field = ref.quote, ref.field
        if not quote:
            return False
        version = self._seen_version(ref)
        if version is None:
            return False
        if field in _VALUE_FIELDS:
            value = self._stored(ref, version.record)
            return value is not None and quote in value
        conflicted = self._index.is_conflicted(ref.span_id)
        return self._ledger.quote_found(
            ref.span_id,
            field,
            quote,
            key=ref.key if field in ("attribute", "event") else None,
            event_index=ref.event_index if field == "event" else None,
            # The hash a tool showed with this version's text; span names are returned without one.
            content_hash=version.content_hash[:HASH_PREFIX] if conflicted and field != "span_name" else None,
        )

    def relation_holds(self, relation: Relation) -> bool:
        index = self._index
        source, target = relation.from_span_id, relation.to_span_id
        if source not in index or target not in index:
            return False
        if relation.kind == "parent_of":  # the edge is on the child
            return any(v.record.parent_span_id == source for v in index.versions(target))
        if relation.kind == "retry_of":
            return any(v.record.retry_of_span_id == target for v in index.versions(source))
        return any(link.span_id == target for v in index.versions(source) for link in v.record.links)

    def shows_failure(self, ref: EvidenceRef) -> bool:
        version = self._version(ref)
        if version is None:
            return False
        if ref.field == "status_code":
            return version.record.status_code is StatusCode.ERROR
        if ref.field != "event" or ref.event_index is None:
            return False
        events = version.record.events
        return 0 <= ref.event_index < len(events) and events[ref.event_index].name == EXCEPTION_EVENT

    def is_failing(self, span_id: str) -> bool:
        if span_id not in self._index:
            return False
        return any(
            v.record.status_code is StatusCode.ERROR or any(e.name == EXCEPTION_EVENT for e in v.record.events)
            for v in self._index.versions(span_id)
        )

    def is_error(self, span_id: str) -> bool:
        return span_id in self._index and self._index.is_error(span_id)

    def reports_error(self, ref: EvidenceRef) -> bool:
        """Read from the stored output payload (the whole of it, not the slices a tool returned)."""
        version = self._version(ref)
        return version is not None and bool(reported_error(version.record))

    def retry_group_of(self, span_id: str) -> RetryGroup | None:
        return self._index.retry_group_of(span_id) if span_id in self._index else None


def as_evidence(source: Evidence | Snapshot) -> Evidence:
    """A snapshot is read through `SnapshotEvidence`; an evidence source is used as it is."""
    return SnapshotEvidence(source) if isinstance(source, Snapshot) else source


# Reject rules. Each returns True when the candidate satisfies the rule; `_RULES` is the order they run in.


def _r1_in_trace(evidence: Evidence, candidate: CandidateFinding) -> bool:
    return all(evidence.in_trace(span_id) for span_id in _span_ids(candidate))


def _r1_seen(evidence: Evidence, candidate: CandidateFinding) -> bool:
    return all(evidence.seen(span_id) for span_id in _span_ids(candidate))


def _r2_one_version(evidence: Evidence, candidate: CandidateFinding) -> bool:
    return all(evidence.version_resolved(ref) for ref in candidate.evidence)


def _r3_event_exists(evidence: Evidence, candidate: CandidateFinding) -> bool:
    return all(evidence.event_exists(ref) for ref in candidate.evidence if ref.field == "event")


def _r4_attribute_exists(evidence: Evidence, candidate: CandidateFinding) -> bool:
    return all(evidence.attribute_exists(ref) for ref in candidate.evidence if ref.field == "attribute")


def _r5_field_recorded(evidence: Evidence, candidate: CandidateFinding) -> bool:
    # A quote that contains the redaction marker cites a value that was not recorded (D7).
    return all(
        evidence.field_recorded(ref) and not (ref.quote is not None and REDACTED_MARKER in ref.quote)
        for ref in candidate.evidence
    )


def _r6_quote_found(evidence: Evidence, candidate: CandidateFinding) -> bool:
    return all(evidence.quote_found(ref) for ref in candidate.evidence if ref.quote is not None)


def relation_supported(evidence: Evidence, relation: Relation) -> bool:
    """R7: both endpoints are in the trace and were shown to the model, and the edge is recorded."""
    endpoints = (relation.from_span_id, relation.to_span_id)
    return all(evidence.in_trace(s) and evidence.seen(s) for s in endpoints) and evidence.relation_holds(relation)


def drop_relations(evidence: Evidence, candidate: CandidateFinding) -> tuple[CandidateFinding, tuple[Relation, ...]]:
    """The candidate with only its supported relations, and the ones removed."""
    dropped = tuple(relation for relation in candidate.relations if not relation_supported(evidence, relation))
    if not dropped:
        return candidate, ()
    kept = tuple(relation for relation in candidate.relations if relation not in dropped)
    return candidate.model_copy(update={"relations": kept}), dropped


def _r8_suspect_has_evidence(evidence: Evidence, candidate: CandidateFinding) -> bool:
    suspect = candidate.suspicious_span_id
    return suspect is None or any(ref.span_id == suspect for ref in candidate.evidence)


def _r9_failure_evidence(evidence: Evidence, candidate: CandidateFinding) -> bool:
    if candidate.claim_type != "observed_failure":
        return True
    return any(evidence.shows_failure(ref) for ref in candidate.evidence)


def _r9b_reported_error(evidence: Evidence, candidate: CandidateFinding) -> bool:
    """reported_error: the span (suspect, else first evidence span) is not ERROR, an evidence ref quotes
    its output_payload, and that output has an error-shaped key (`investigator-agent.md` §9.1)."""
    if candidate.claim_type != "reported_error":
        return True
    span_id = candidate.suspicious_span_id or (candidate.evidence[0].span_id if candidate.evidence else None)
    return any(
        ref.span_id == span_id and ref.field == "output_payload" and ref.quote and evidence.reports_error(ref)
        for ref in candidate.evidence
    )


def _r10_two_payload_quotes(evidence: Evidence, candidate: CandidateFinding) -> bool:
    if candidate.claim_type != "inconsistency":
        return True
    quoted = {ref.span_id for ref in candidate.evidence if ref.field in PAYLOAD_FIELDS and ref.quote is not None}
    return len(quoted) >= 2


def _r11_connected_to_failure(evidence: Evidence, candidate: CandidateFinding) -> bool:
    if candidate.claim_type != "suspected_origin":
        return True
    suspect = candidate.suspicious_span_id
    if not candidate.limitations or suspect is None:
        return False
    neighbours: dict[str, set[str]] = {}
    for relation in candidate.relations:  # undirected
        neighbours.setdefault(relation.from_span_id, set()).add(relation.to_span_id)
        neighbours.setdefault(relation.to_span_id, set()).add(relation.from_span_id)
    seen, pending = {suspect}, [suspect]
    while pending:
        for other in neighbours.get(pending.pop(), ()):
            if other not in seen:
                seen.add(other)
                pending.append(other)
    return any(evidence.is_failing(span_id) for span_id in seen - {suspect})


_RULES: tuple[tuple[RejectionCode, Callable[[Evidence, CandidateFinding], bool]], ...] = (
    ("unknown_span", _r1_in_trace),
    ("unseen_span", _r1_seen),
    ("ambiguous_version", _r2_one_version),
    ("unknown_event", _r3_event_exists),
    ("unknown_field", _r4_attribute_exists),
    ("field_not_recorded", _r5_field_recorded),
    ("quote_mismatch", _r6_quote_found),
    ("unsupported_suspect", _r8_suspect_has_evidence),
    ("no_failure_evidence", _r9_failure_evidence),
    ("no_reported_error", _r9b_reported_error),
    ("insufficient_evidence", _r10_two_payload_quotes),
    ("unsupported_suspicion", _r11_connected_to_failure),
)


def reject_code(source: Evidence | Snapshot, candidate: CandidateFinding) -> RejectionCode | None:
    """First failing reject rule for one candidate, or None when it passes all (§6.2).

    The rules run in this order and the first failure wins. The wording below
    is for a snapshot; the module docstring says what a ledger changes.
    Unsupported relations (R7) are set aside first: they never reject a
    candidate themselves, and they do not count for R11.

    R1  unknown_span          every evidence span_id and the suspicious_span_id
                              is a rendered span of this snapshot. A collapsed span is not rendered. An ID
                              from another trace is not in this snapshot.
        unseen_span           ledger evidence only: each of those spans was
                              returned by a tool. Checked after unknown_span
                              for all of them, so an ID that is not in the
                              trace is always reported as unknown_span.
    R2  ambiguous_version     an evidence ref on a conflicted span gives a
                              content_hash that matches one rendered version.
    R3  unknown_event         field = "event": event_index exists on that span.
    R4  unknown_field         field = "attribute": key exists on that span.
    R5  field_not_recorded    the cited field has a value (`cited_value` is not
                              None). A quote that contains "[redacted]" cites a
                              value that was not recorded (D7); the rest of a
                              redacted payload is readable.
    R6  quote_mismatch        quote, when given, is an exact substring of the
                              cited value. One different character fails. Text
                              from the omitted middle of a long payload fails,
                              and so does a quote that contains the snapshot's
                              omission marker ("…[N chars omitted]…"). In a payload
                              the quote may also be there as JSON escapes it, for
                              text inside a JSON string (`ledger.quote_forms`).
    R7  (relation_dropped)    not a rejection: `ground` removes a relation that
                              does not hold, or with an endpoint that is unknown
                              or unseen, and keeps checking the candidate.
                              parent_of: `to` has `from` as parent_span_id.
                              retry_of: `from` has retry_of_span_id = `to`.
                              link: `from` has a link to `to`.
    R8  unsupported_suspect   suspicious_span_id, when given, has at least one
                              evidence ref on that same span.
    R9  no_failure_evidence   observed_failure: at least one evidence ref points
                              at status_code of an ERROR span, or at an event
                              named "exception".
    R9b no_reported_error     reported_error: the span (suspect, else the first
                              evidence span) is not ERROR in the version cited,
                              an evidence ref quotes its output_payload, and that
                              output has an error-shaped top-level key
                              (`facts.reported_error_keys`).
    R10 insufficient_evidence inconsistency: at least two evidence refs on two
                              different spans, each with a quote from a payload
                              field. On a metadata-only snapshot this can never
                              pass, which is the backstop for abstention.
    R11 unsupported_suspicion suspected_origin: `relations` connect the suspect
                              to a span that satisfies R9's condition, and
                              `limitations` is not empty. The tests read
                              "connect" as an undirected path over the given
                              relations (two siblings are connected through
                              their parent by two parent_of relations).
    """
    evidence = as_evidence(source)
    candidate, _ = drop_relations(evidence, candidate)
    for code, satisfied in _RULES:
        if not satisfied(evidence, candidate):
            return code
    return None


def _in_recovered_group(evidence: Evidence, span_id: str | None) -> bool:
    group = None if span_id is None else evidence.retry_group_of(span_id)
    return group is not None and group.outcome == "recovered"


def adjust(
    source: Evidence | Snapshot, candidate_index: int, candidate: CandidateFinding
) -> tuple[GroundedFinding, tuple[AdjustmentCode, ...]]:
    """Apply A1 to A3 to a candidate that passed `reject_code` (§6.3).

    A1  clamped_recovered_retry  the suspect, or any ERROR span in the evidence,
                                 belongs to a retry group with outcome
                                 "recovered", and no evidence points at an ERROR
                                 span outside a recovered group: claim_type
                                 becomes recovered_failure, category
                                 recovered_retry, priority LOW. A recovered
                                 retry is not a failure. Does not fire for an
                                 "exhausted" group.
    A2  clamped_suspicion        suspected_origin: priority at most MEDIUM.
    A3  clamped_priority         HIGH is kept only for an observed_failure whose
                                 suspect is an originating error outside a
                                 recovered group, or for an inconsistency (it
                                 passed R10). Any other HIGH becomes MEDIUM.

    Returns the finding and the codes of the adjustments that changed it, in
    rule order. A rule that changes nothing reports no code. A5 is not applied
    here: `ground` applies it to the findings that are kept (`cap_priority`).
    """
    evidence = as_evidence(source)
    claim_type, category, priority = candidate.claim_type, candidate.category, candidate.priority
    suspect = candidate.suspicious_span_id
    codes: list[AdjustmentCode] = []

    cited_errors = {ref.span_id for ref in candidate.evidence if evidence.is_error(ref.span_id)}
    touches_recovered = (suspect is not None and _in_recovered_group(evidence, suspect)) or any(
        _in_recovered_group(evidence, span_id) for span_id in cited_errors
    )
    cites_unrecovered_error = any(not _in_recovered_group(evidence, span_id) for span_id in cited_errors)
    if touches_recovered and not cites_unrecovered_error:  # A1
        clamped = ("recovered_failure", "recovered_retry", "LOW")
        if (claim_type, category, priority) != clamped:
            claim_type, category, priority = clamped
            codes.append("clamped_recovered_retry")

    if claim_type == "suspected_origin" and priority == "HIGH":  # A2
        priority = "MEDIUM"
        codes.append("clamped_suspicion")

    if priority == "HIGH":  # A3
        is_originating_failure = (
            claim_type == "observed_failure"
            and suspect in evidence.originating_error_span_ids
            and not _in_recovered_group(evidence, suspect)
        )
        if not (is_originating_failure or claim_type == "inconsistency"):
            priority = "MEDIUM"
            codes.append("clamped_priority")

    finding = GroundedFinding(
        candidate_index=candidate_index,
        category=category,
        claim_type=claim_type,
        suspicious_span_id=suspect,
        priority=priority,
        explanation=candidate.explanation,
        evidence=candidate.evidence,
        relations=candidate.relations,
        limitations=candidate.limitations,
    )
    return finding, tuple(codes)


def cap_priority(finding: GroundedFinding) -> tuple[GroundedFinding, tuple[AdjustmentCode, ...]]:
    """A5 (`investigator-agent.md` §9): a claim type's priority cap, applied to a finding that is kept.

    suspected_origin at most MEDIUM, completeness at most LOW, recovered_failure
    LOW (`PRIORITY_CAPS`). A finding at or under its cap is returned as it is,
    with no code. After A2 a suspected_origin is already at most MEDIUM, and
    after A1 a recovered retry is already LOW; what A5 adds is a completeness
    finding above LOW and a recovered_failure the model proposed itself.
    """
    cap = PRIORITY_CAPS.get(finding.claim_type)
    if cap is None or _PRIORITY_RANK[finding.priority] <= _PRIORITY_RANK[cap]:
        return finding, ()
    return finding.model_copy(update={"priority": cap}), ("clamped_claim_priority",)


def ground(source: Evidence | Snapshot, output: InvestigatorOutput) -> GroundingResult:
    """Ground every candidate of `output` against one evidence source (§6.2 to §6.4).

    `source` is a `Snapshot` (single-call path) or an `Evidence` such as
    `LedgerEvidence` (agent loop).

    For each candidate, in order: unsupported relations are removed (one
    "relation_dropped" entry, kept=True, if the candidate is then not
    rejected); `reject_code`; a rejected candidate adds a
    report entry (kept=False) and nothing else. A passing candidate goes
    through `adjust`; each adjustment adds a report entry (kept=True).
    A4: a second finding with the same (suspicious_span_id, category) as an
    earlier grounded one is dropped with code "duplicate" (kept=False). The
    comparison uses the values after A1 to A3. A finding with no suspect is
    never a duplicate.
    A5: a finding that is kept gets its claim type's priority cap
    (`cap_priority`), with a report entry (kept=True) when that lowered it.

    One bad candidate never affects another candidate.

    Outcome (§6.4):
    - "findings": at least one grounded finding.
    - "no_issue_found": the model returned it.
    - "insufficient_evidence": the model returned it, or the model returned
      findings and every one was rejected.

    The model's own `output.limitations` are carried into `limitations`. When
    no finding is kept and the evidence's `payloads_captured` is False,
    PAYLOAD_LIMITATION is added after them (once: not again if the model
    already wrote the same sentence).
    `has_failure_findings` is False when no finding remains or all of them are
    recovered_failure.

    Not this function's job: provider errors, invalid output and unknown traces
    (§6.1) are handled by the engine before grounding is called.
    """
    evidence = as_evidence(source)
    findings: list[GroundedFinding] = []
    report: list[GroundingReportEntry] = []
    seen: set[tuple[str, str]] = set()

    for index, candidate in enumerate(output.findings):
        candidate, dropped = drop_relations(evidence, candidate)  # R7
        code = reject_code(evidence, candidate)
        if code is not None:
            report.append(GroundingReportEntry(candidate_index=index, code=code, kept=False))
            continue
        if dropped:
            report.append(GroundingReportEntry(candidate_index=index, code="relation_dropped", kept=True))
        finding, adjustments = adjust(evidence, index, candidate)
        report.extend(GroundingReportEntry(candidate_index=index, code=a, kept=True) for a in adjustments)
        if finding.suspicious_span_id is not None:  # A4: only a finding with a suspect can duplicate another
            key = (finding.suspicious_span_id, finding.category)  # after A1 to A3, first wins
            if key in seen:
                report.append(GroundingReportEntry(candidate_index=index, code="duplicate", kept=False))
                continue
            seen.add(key)
        finding, caps = cap_priority(finding)  # A5
        report.extend(GroundingReportEntry(candidate_index=index, code=cap, kept=True) for cap in caps)
        findings.append(finding)

    limitations = tuple(output.limitations)
    outcome: Outcome
    if findings:
        outcome = "findings"
    elif output.verdict == "no_issue_found":
        outcome = "no_issue_found"
    else:  # the model said so, or it returned findings and every one was rejected
        outcome = "insufficient_evidence"
    if not findings and not evidence.payloads_captured and PAYLOAD_LIMITATION not in limitations:
        limitations += (PAYLOAD_LIMITATION,)

    return GroundingResult(
        findings=tuple(findings),
        report=tuple(report),
        outcome=outcome,
        limitations=limitations,
        has_failure_findings=any(f.claim_type != "recovered_failure" for f in findings),
    )
