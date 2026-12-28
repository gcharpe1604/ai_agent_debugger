"""Deterministic facts about one trace (`docs/proposals/investigator.md` §4).

Pure functions over a `TraceRead`: which versions a span has, the tree that
parent IDs describe, originating errors and retry groups. `snapshot.py` and
`trace_index.py` both read a trace through these, so they cannot disagree.

Nothing here reads `received_at` or depends on the order of `trace.spans`:
structure comes from parent IDs and start times, ties are broken by span ID
and content hash.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict

from ..contracts import PayloadState, SpanRecord, StatusCode, TraceRead

STEP = "debugger.step"
RESULT_STATUS = "debugger.result.status"

# Operations that a retry can be inferred for: calls whose input says what was asked.
RETRYABLE_TYPES = frozenset({"tool", "model", "retrieval"})

# Payload states whose text can be read.
READABLE_STATES = frozenset({PayloadState.CAPTURED, PayloadState.TRUNCATED, PayloadState.REDACTED})

# `investigator-agent.md` §9.1: an output that reports an error, read from top-level keys only.
ERROR_STATUSES = frozenset({"error", "failed", "failure"})
ERROR_KEYS = ("error", "error_message")


def _json_object(text: str) -> dict:
    """`text` parsed as a JSON object; {} for anything else."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _tool_message_content(data: dict) -> dict:
    """What a tool returned, when `data` is the wrapper LangChain records around it; else {}.

    Exactly `{"type": "tool", "data": {"content": "<JSON object as text>", ...}}`: the
    output of a tool that a LangGraph `ToolNode` called.
    """
    message = data.get("data")
    if data.get("type") != "tool" or not isinstance(message, dict):
        return {}
    content = message.get("content")
    return _json_object(content) if isinstance(content, str) else {}


def reported_error_keys(payload: str | None) -> tuple[str, ...]:
    """The error-shaped top-level keys of an output payload; () when there are none.

    The payload is parsed as JSON; only a JSON object counts, and only its
    top-level keys are read. One wrapper is opened, a LangChain tool message
    (`_tool_message_content`): there the keys are those of the object the tool
    returned. No other nested object is searched, and the text is never
    matched with a pattern. Error-shaped:
    - `status` a string in ERROR_STATUSES (any case), as "status=<value>";
    - `error` or `error_message` present and not empty (not null, "", {} or []),
      as the key name alone;
    - `success` exactly false, as "success=false".
    Nothing returned is free payload text (the status value is one of
    ERROR_STATUSES), so triage can show it without showing the payload.
    Used by grounding (R9b), triage and the inferred retry groups, so all read
    an output the same way.
    """
    data = _json_object(payload) if payload else {}
    return _error_keys(data) or _error_keys(_tool_message_content(data))


def reported_error(record: SpanRecord) -> tuple[str, ...]:
    """`reported_error_keys` of a span that did not end in ERROR; () when it did, or when no output can be read."""
    if record.status_code is StatusCode.ERROR or record.output_state not in READABLE_STATES:
        return ()
    return reported_error_keys(record.output_payload)


def _error_keys(data: dict) -> tuple[str, ...]:
    keys = []
    status = data.get("status")
    if isinstance(status, str) and status.strip().lower() in ERROR_STATUSES:
        keys.append(f"status={status.strip().lower()}")
    for key in ERROR_KEYS:
        value = data.get(key)
        if value is not None and value != "" and value != {} and value != []:
            keys.append(key)
    if data.get("success") is False:
        keys.append("success=false")
    return tuple(keys)


class RetryGroup(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    span_ids: tuple[str, ...]  # in attempt order; the last one decides the outcome
    # "exhausted": the last attempt failed. In an inferred group that is an ERROR span or an OK
    # span whose output reports an error; in a recorded group only the status is read.
    outcome: Literal["recovered", "exhausted", "no_error"]
    # How the attempts were linked. "retry_of" and "step_attempt" read what the spans
    # recorded; "same_input" is inferred (`_same_input_groups`), no link was recorded.
    basis: Literal["retry_of", "step_attempt", "same_input"]
    step: str | None = None

    @property
    def inferred(self) -> bool:
        return self.basis == "same_input"


@dataclass(frozen=True)
class Versions:
    """The stored versions of every span, and the one version structure is read from."""

    versions: dict[str, list[tuple[str, SpanRecord]]]  # span_id -> (content_hash, record), earliest first
    primary: dict[str, SpanRecord]  # the earliest version, then the lowest hash
    conflicted: set[str]
    error: dict[str, bool]  # True when any version is ERROR


@dataclass(frozen=True)
class Structure:
    """The span tree that parent IDs describe, with the cases a real trace has."""

    roots: list[str]  # no parent ID
    orphans: list[str]  # parent ID not in the trace
    cycle_span_ids: list[str]  # members of a parent cycle
    tops: list[str]  # roots, orphans and one entry per cycle: where the walk starts
    tree_parent: dict[str, str | None]  # the parent in the walked tree; None for a top
    children: dict[str, list[str]]  # ordered by (started_at, span_id)
    order: list[str]  # tree pre-order
    depth: dict[str, int]
    position: dict[str, int]  # index in `order`


def group_versions(trace: TraceRead) -> Versions:
    versions: dict[str, list[tuple[str, SpanRecord]]] = defaultdict(list)
    for stored in trace.spans:
        versions[stored.record.span_id].append((stored.content_hash, stored.record))
    for items in versions.values():
        items.sort(key=lambda item: (item[1].started_at, item[0]))
    return Versions(
        versions=dict(versions),
        # Structure is read from one version per span: the earliest, then lowest hash.
        primary={span_id: items[0][1] for span_id, items in versions.items()},
        conflicted={
            span_id for span_id, items in versions.items() if len(items) > 1 or span_id in trace.conflicted_span_ids
        },
        error={
            span_id: any(record.status_code is StatusCode.ERROR for _, record in items)
            for span_id, items in versions.items()
        },
    )


def build_structure(primary: dict[str, SpanRecord]) -> Structure:
    def key(span_id: str) -> tuple[int, str]:
        return (primary[span_id].started_at, span_id)

    parent = {span_id: record.parent_span_id for span_id, record in primary.items()}
    roots = sorted((s for s in primary if parent[s] is None), key=key)
    orphans = sorted((s for s in primary if parent[s] is not None and parent[s] not in primary), key=key)

    children: dict[str, list[str]] = defaultdict(list)
    for span_id, parent_id in parent.items():
        if parent_id in primary:
            children[parent_id].append(span_id)

    reachable, stack = set(), roots + orphans
    while stack:
        span_id = stack.pop()
        if span_id not in reachable:
            reachable.add(span_id)
            stack.extend(children[span_id])

    # What is left hangs on a parent cycle. Each cycle is entered at its
    # earliest member; that member's parent edge is cut so the walk ends.
    on_cycle, entries = set(), []
    for span_id in sorted(set(primary) - reachable, key=key):
        if span_id in on_cycle:
            continue
        seen, current = [], span_id
        while current not in seen and current not in reachable and current not in on_cycle:
            seen.append(current)
            current = parent[current]
        if current in seen:
            members = seen[seen.index(current):]
            on_cycle.update(members)
            entries.append(min(members, key=key))
    for entry in entries:
        children[parent[entry]].remove(entry)
    tops = sorted(roots + orphans + entries, key=key)
    tree_parent = {s: (parent[s] if parent[s] in primary and s not in entries else None) for s in primary}
    ordered_children = {s: sorted(children[s], key=key) for s in primary}

    order, depth = [], {}
    stack = [(span_id, 0) for span_id in reversed(tops)]
    while stack:
        span_id, level = stack.pop()
        order.append(span_id)
        depth[span_id] = level
        stack.extend((child, level + 1) for child in reversed(ordered_children[span_id]))
    return Structure(
        roots=roots,
        orphans=orphans,
        cycle_span_ids=sorted(on_cycle),
        tops=tops,
        tree_parent=tree_parent,
        children=ordered_children,
        order=order,
        depth=depth,
        position={span_id: index for index, span_id in enumerate(order)},
    )


def originating_errors(structure: Structure, error: dict[str, bool]) -> list[str]:
    """ERROR spans with no ERROR span below them, in tree pre-order."""
    error_below: dict[str, bool] = {}
    for span_id in reversed(structure.order):  # children before parents
        error_below[span_id] = any(error[c] or error_below[c] for c in structure.children[span_id])
    return [s for s in structure.order if error[s] and not error_below[s]]


def _same_input_groups(
    primary: dict[str, SpanRecord], error: dict[str, bool], skip: set[str]
) -> list[tuple[list[str], Literal["recovered", "exhausted"]]]:
    """Retries that nothing recorded: the same call made again after it failed.

    A call is (operation_type, span_name, input payload). Only a `captured`,
    non-empty input counts: under any other state two different inputs can look
    the same. A span with an attempt number or a `retry_of_span_id` has its own
    record of what it is and is left out, and so is every span in `skip`.

    The calls that are equal are read in time order, wherever they are in the
    tree. A group starts at an ERROR span and ends at the first OK span
    (recovered), or at the last failing attempt when there are two or more
    (exhausted). An OK span whose output reports an error (`reported_error`)
    did not succeed: it goes on with the group like a failed attempt, but does
    not start one. An UNSET span is neither. Calls that overlap in time are
    parallel work: none of them is an attempt, and they end the group before
    them. So do two calls with the same start and end: their order is unknown.
    """

    def is_candidate(span_id: str, record: SpanRecord) -> bool:
        return (
            record.operation_type in RETRYABLE_TYPES
            and record.attempt is None
            and record.retry_of_span_id is None
            and record.input_state is PayloadState.CAPTURED
            and span_id not in skip
            and bool(record.input_payload.strip())
        )

    def call(record: SpanRecord) -> tuple[str, str, str]:
        return (record.operation_type, record.span_name, record.input_payload)

    # Only a call that failed at least once can be in a group; most traces stop here.
    failed = {call(record) for span_id, record in primary.items() if error[span_id] and is_candidate(span_id, record)}
    if not failed:
        return []
    same_call: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    for span_id, record in primary.items():
        if is_candidate(span_id, record) and call(record) in failed:
            same_call[call(record)].append(span_id)

    groups = []
    for span_ids in same_call.values():
        times = {span_id: (primary[span_id].started_at, primary[span_id].ended_at) for span_id in span_ids}
        clusters: list[list[str]] = []  # calls that overlap, directly or through another one
        busy_until = 0
        for span_id in sorted(span_ids, key=lambda s: (times[s], s)):
            started, ended = times[span_id]
            if clusters and (started < busy_until or times[span_id] == times[clusters[-1][-1]]):
                clusters[-1].append(span_id)
            else:
                clusters.append([span_id])
            busy_until = max(busy_until, ended)

        attempts: list[str] = []
        for cluster in clusters:
            span_id = cluster[0]
            if len(cluster) > 1:
                if len(attempts) > 1:
                    groups.append((attempts, "exhausted"))
                attempts = []
            elif error[span_id]:
                attempts.append(span_id)
            elif attempts and primary[span_id].status_code is StatusCode.OK:
                attempts.append(span_id)
                if not reported_error(primary[span_id]):
                    groups.append((attempts, "recovered"))
                    attempts = []
        if len(attempts) > 1:
            groups.append((attempts, "exhausted"))
    return groups


def find_retry_groups(
    primary: dict[str, SpanRecord],
    error: dict[str, bool],
    conflicted: set[str],
    position: dict[str, int],
) -> tuple[tuple[RetryGroup, ...], list[str]]:
    """Retry groups in tree order, and the spans whose `retry_of_span_id` is not in the trace.

    Three bases, the first that applies to a span wins: `retry_of` (a recorded
    link), `step_attempt` (recorded step and attempt numbers under one parent),
    `same_input` (inferred, `_same_input_groups`). The index, the snapshot and
    the run read all call this, so they cannot disagree on what recovered.
    """
    # Chains: connected by retry_of_span_id.
    leader = {span_id: span_id for span_id in primary}

    def find(span_id: str) -> str:
        while leader[span_id] != span_id:
            leader[span_id] = leader[leader[span_id]]
            span_id = leader[span_id]
        return span_id

    dangling = []
    for span_id, record in primary.items():
        target = record.retry_of_span_id
        if target is None:
            continue
        if target in primary:
            leader[find(span_id)] = find(target)
        else:
            dangling.append(span_id)
    chains: dict[str, list[str]] = defaultdict(list)
    for span_id in primary:
        chains[find(span_id)].append(span_id)
    groups = [(members, "retry_of") for members in chains.values() if len(members) > 1]
    chained = {span_id for members, _ in groups for span_id in members}

    # Fallback: same parent, same debugger.step, distinct attempt numbers.
    by_step: dict[tuple[str | None, str], list[str]] = defaultdict(list)
    for span_id, record in primary.items():
        step = record.attributes.get(STEP)
        if span_id not in chained and step and record.attempt is not None:
            by_step[(record.parent_span_id, step)].append(span_id)
    for members in by_step.values():
        attempts = {primary[span_id].attempt for span_id in members}
        if len(members) > 1 and len(attempts) == len(members):
            groups.append((members, "step_attempt"))

    def common_step(span_ids: list[str]) -> str | None:
        steps = {primary[span_id].attributes.get(STEP) for span_id in span_ids}
        return steps.pop() if len(steps) == 1 else None

    retry_groups = []
    for members, basis in groups:
        ordered = sorted(
            members,
            key=lambda s: (-1 if primary[s].attempt is None else primary[s].attempt, primary[s].started_at, s),
        )
        if error[ordered[-1]]:
            outcome = "exhausted"
        elif any(error[span_id] for span_id in ordered[:-1]):
            outcome = "recovered"
        else:
            outcome = "no_error"
        retry_groups.append(
            RetryGroup(span_ids=tuple(ordered), outcome=outcome, basis=basis, step=common_step(ordered))
        )
    skip = conflicted | {span_id for members, _ in groups for span_id in members}
    for attempts, outcome in _same_input_groups(primary, error, skip):
        retry_groups.append(
            RetryGroup(span_ids=tuple(attempts), outcome=outcome, basis="same_input", step=common_step(attempts))
        )
    retry_groups.sort(key=lambda group: min(position[span_id] for span_id in group.span_ids))
    return tuple(retry_groups), sorted(dangling)
