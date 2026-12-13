"""Synthetic traces for index and triage tests. The generator is `investigator/eval/synthetic.py`.

`synthetic_trace(1000, fault_depth=6)` is a tree of 1,000 spans with one ERROR
span at depth 6 and nothing else wrong. The same arguments always give the
same trace. Records are copied from one validated template (`model_copy`), so
100,000 spans build in about a second.
"""

import os
import random
import unittest

from agent_debugger_api.contracts import StoredSpan, TraceRead
from agent_debugger_api.investigator.eval.synthetic import (  # noqa: F401  (re-exported for the tests)
    FAULT_DESCRIPTION,
    MAX_DEPTH,
    SHAPES,
    Synthetic,
    stored,
    synthetic_id,
    synthetic_trace,
)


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
