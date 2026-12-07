"""Synthetic traces of any size for index and triage tests. No store, no hashing of content.

`synthetic_trace(1000, fault_depth=6)` is a tree of 1,000 spans with one ERROR
span at depth 6 and nothing else wrong. The same arguments always give the
same trace. Records are copied from one validated template (`model_copy`), so
100,000 spans build in about a second.
"""

import hashlib
import os
import random
import unittest
from dataclasses import dataclass

from agent_debugger_api.contracts import SpanRecord, StatusCode, StoredSpan, TraceRead
from tests.contracts.factories import T0, make_span

MAX_DEPTH = 8
# (operation_type, span_name) by depth; deeper levels cycle through the last three.
SHAPES = (
    ("run", "agent.run"),
    ("agent", "agent.step"),
    ("model", "model.plan"),
    ("tool", "tool.search"),
    ("api", "http.get"),
    ("tool", "tool.fetch"),
    ("custom", "parse.result"),
    ("api", "http.post"),
    ("state", "state.save"),
)
FAULT_DESCRIPTION = "seeded fault: upstream returned 503"


@dataclass(frozen=True)
class Synthetic:
    trace: TraceRead
    records: tuple[SpanRecord, ...]
    fault_span_id: str | None
    fault_path: tuple[str, ...]  # ancestors of the fault, outermost first


def slow(test):
    """Marks a test that builds a large trace. `SKIP_SLOW_TESTS=1` skips it."""
    test.slow = True
    return unittest.skipIf(os.environ.get("SKIP_SLOW_TESTS") == "1", "slow test; SKIP_SLOW_TESTS=1")(test)


def reordered(trace: TraceRead, seed: int) -> TraceRead:
    """The same stored versions in another order, received at other times and in another sequence."""
    rng = random.Random(seed)
    spans = [
        StoredSpan(item.record.model_copy(update={"received_at": item.record.received_at + rng.randrange(1, 10**9)}), item.content_hash)
        for item in trace.spans
    ]
    rng.shuffle(spans)
    return TraceRead(spans=tuple(spans), conflicted_span_ids=trace.conflicted_span_ids)


def synthetic_id(number: int) -> str:
    return f"{number + 1:016x}"


def stored(records) -> TraceRead:
    """A TraceRead as a store returns it; the hash is a stand-in (one version per span)."""
    spans = [StoredSpan(record, hashlib.sha256(record.span_id.encode()).hexdigest()) for record in records]
    spans.sort(key=lambda item: (item.record.started_at, item.record.span_id))
    return TraceRead(spans=tuple(spans), conflicted_span_ids=frozenset())


def synthetic_trace(spans: int, *, seed: int = 0, fault_depth: int | None = None) -> Synthetic:
    if spans <= MAX_DEPTH:
        raise ValueError(f"need more than {MAX_DEPTH} spans")
    rng = random.Random(seed)
    template = make_span(input_state="unavailable", output_state="unavailable", error_state="unavailable")

    # A spine down to MAX_DEPTH, so every depth exists; the rest hang on random earlier spans.
    parents: list[int | None] = [None] + list(range(MAX_DEPTH))
    depths = list(range(MAX_DEPTH + 1))
    attachable = list(range(MAX_DEPTH))
    for number in range(MAX_DEPTH + 1, spans):
        parent = attachable[rng.randrange(len(attachable))]
        parents.append(parent)
        depths.append(depths[parent] + 1)
        if depths[number] < MAX_DEPTH:
            attachable.append(number)

    fault = None
    if fault_depth is not None:
        fault = rng.choice([number for number in range(spans) if depths[number] == fault_depth])

    records = []
    for number in range(spans):
        operation_type, name = SHAPES[depths[number]]
        started = T0 + number * 1_000
        update = {
            "span_id": synthetic_id(number),
            "parent_span_id": None if parents[number] is None else synthetic_id(parents[number]),
            "operation_type": operation_type,
            "span_name": name,
            "started_at": started,
            "ended_at": started + 1_000_000 + (number % 5) * 1_000,  # same-named siblings stay close
        }
        if number == fault:
            update.update(status_code=StatusCode.ERROR, error_type="UpstreamError", status_description=FAULT_DESCRIPTION)
        records.append(template.model_copy(update=update))

    path, current = [], parents[fault] if fault is not None else None
    while current is not None:
        path.append(synthetic_id(current))
        current = parents[current]
    return Synthetic(
        trace=stored(records),
        records=tuple(records),
        fault_span_id=None if fault is None else synthetic_id(fault),
        fault_path=tuple(reversed(path)),
    )
