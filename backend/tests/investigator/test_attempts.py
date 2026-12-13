"""InMemoryAttemptStore: lifecycle transitions and listing (moved from test_engine.py when
the single-call engine was removed)."""

import unittest
from uuid import uuid4

from agent_debugger_api.contracts import TraceStore
from agent_debugger_api.contracts.fakes import InMemoryTraceStore
from agent_debugger_api.investigator.attempts import (
    AnalysisAttempt,
    AttemptStore,
    IllegalTransition,
    InMemoryAttemptStore,
)
from tests.contracts.factories import PROJECT_A, PROJECT_B, T0, TRACE_1, TRACE_2


class PortTests(unittest.TestCase):
    def test_the_stubs_satisfy_the_ports(self):
        self.assertIsInstance(InMemoryAttemptStore(), AttemptStore)
        self.assertIsInstance(InMemoryTraceStore(), TraceStore)


class AttemptStoreTests(unittest.TestCase):
    def new(self, **fields):
        return AnalysisAttempt(attempt_id=uuid4(), project_id=PROJECT_A, trace_id=TRACE_1, provider_name="stub",
                               model_id="m", prompt_version="v", created_at=T0, **fields)

    def test_only_lifecycle_transitions_are_accepted(self):
        store = InMemoryAttemptStore()
        attempt = self.new()
        store.create(attempt)
        running = attempt.model_copy(update={"status": "running", "snapshot_json": "{}", "snapshot_hash": "h"})
        completed = running.model_copy(update={"status": "completed", "outcome": "no_issue_found"})
        illegal = [
            ("create twice", lambda: store.create(attempt)),
            ("create not pending", lambda: store.create(self.new(status="running"))),
            ("update unknown", lambda: store.update(self.new())),
            ("pending -> completed", lambda: store.update(attempt.model_copy(update={"status": "completed", "outcome": "findings"}))),
            ("pending -> pending", lambda: store.update(attempt)),
            ("running without a snapshot", lambda: store.update(attempt.model_copy(update={"status": "running"}))),
        ]
        for name, action in illegal:
            with self.subTest(name), self.assertRaises(IllegalTransition):
                action()
        store.update(running)
        after_running = [
            ("snapshot changed", running.model_copy(update={"status": "completed", "outcome": "findings", "snapshot_json": '{"x":1}'})),
            ("trace changed", completed.model_copy(update={"trace_id": TRACE_2})),
            ("completed without an outcome", running.model_copy(update={"status": "completed"})),
            ("failed without a code", running.model_copy(update={"status": "failed"})),
            ("back to pending", running.model_copy(update={"status": "pending"})),
        ]
        for name, changed in after_running:
            with self.subTest(name), self.assertRaises(IllegalTransition):
                store.update(changed)
        store.update(completed)
        for status in ("running", "failed", "completed"):
            with self.subTest(f"completed -> {status}"), self.assertRaises(IllegalTransition):
                store.update(completed.model_copy(update={"status": status, "failure_code": "internal_error"}))
        self.assertEqual(store.get(attempt.attempt_id), completed)
        self.assertIsNone(store.get(uuid4()))

    def test_attempts_are_listed_per_project_and_trace_oldest_first(self):
        store = InMemoryAttemptStore()
        later, earlier = self.new().model_copy(update={"created_at": T0 + 5}), self.new()
        other = self.new().model_copy(update={"project_id": PROJECT_B})
        for attempt in (later, earlier, other):
            store.create(attempt)
        self.assertEqual(store.list_for_trace(PROJECT_A, TRACE_1), [earlier, later])
        self.assertEqual(store.list_for_trace(PROJECT_B, TRACE_1), [other])
        self.assertEqual(store.list_for_trace(PROJECT_A, TRACE_2), [])


if __name__ == "__main__":
    unittest.main()
