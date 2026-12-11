"""PostgresAttemptStore against a migrated scratch database (`investigator-agent.md` §11).

The attempts are real ones: `AgentInvestigator` runs a scripted model over the
hand-built TOOL-03 trace, with the real tools, ledger and grounding, and writes
through the store under test. An in-memory store runs the same script beside
it, so "what was stored" is compared with "what the engine produced".

Skipped without PostgreSQL unless POSTGRES_REQUIRED=1 (tests/postgres/harness.py).
"""

import asyncio
import hashlib
import time
import unittest
from uuid import uuid4

from sqlalchemy.exc import IntegrityError

from agent_debugger_api.contracts.fakes import InMemoryTraceStore
from agent_debugger_api.investigator.attempt_store_pg import PostgresAttemptStore, fail_interrupted
from agent_debugger_api.investigator.attempts import (
    AnalysisAttempt,
    AttemptStore,
    IllegalTransition,
    InMemoryAttemptStore,
)
from agent_debugger_api.investigator.engine_agent import AgentInvestigator
from agent_debugger_api.investigator.grounding import GroundedFinding, GroundingReportEntry
from agent_debugger_api.investigator.ledger import LedgerText
from agent_debugger_api.investigator.loop import StepRecord
from agent_debugger_api.investigator.provider import ProviderError, ScriptedToolLoopProvider
from agent_debugger_api.investigator.schema import EvidenceRef
from agent_debugger_api.trace_writer.content_hash import content_hash
from tests.contracts.factories import PROJECT_A, PROJECT_B, TRACE_1, TRACE_2
from tests.investigator.factories import (
    AGENT,
    PLAN,
    RESERVE,
    RESERVE_INPUT,
    evidence,
    failed_tool_trace,
    finding,
    output_dict,
    sid,
)
from tests.investigator.test_engine_agent import fetch
from tests.investigator.test_loop import FakeClock, call, submit, turn
from tests.postgres.harness import PostgresTestCase

USER_A, USER_B = uuid4(), uuid4()
TABLES = ("investigation_steps", "investigation_ledger", "investigation_findings", "investigation_rejections")

GROUNDED = finding(
    evidence=[
        evidence(RESERVE),
        evidence(RESERVE, "input_payload", quote='"quantity":0'),
        evidence(RESERVE, "attribute", key="debugger.step", quote="reserve"),
        evidence(RESERVE, "event", event_index=0, quote="exception"),
    ],
    relations=[{"kind": "parent_of", "from_span_id": sid(AGENT), "to_span_id": sid(RESERVE)}],
    limitations=["Why the quantity was 0 is not recorded."],
)
# Kept, with its priority lowered: A5 caps a completeness claim at LOW.
CAPPED = finding(category="telemetry_incomplete", claim_type="completeness", suspicious_span_id=None, priority="HIGH")
# Rejected: the overview showed the plan span, and it recorded no failure.
NO_FAILURE = finding(suspicious_span_id=sid(PLAN), evidence=[evidence(PLAN)])


def script(*findings, limitations=()):
    """list_spans for the ERROR spans, get_span on the reserve span and its parent, then the submit."""
    return [
        turn(call("l", "list_spans", operation_type=None, status="ERROR", name_contains=None, cursor=None)),
        turn(fetch("g", RESERVE), fetch("a", AGENT, ["status"])),
        submit(output_dict(*findings, limitations=limitations)),
    ]


def attempt_record(**overrides) -> AnalysisAttempt:
    fields = {
        "attempt_id": uuid4(),
        "project_id": PROJECT_A,
        "trace_id": TRACE_1,
        "mode": "bounded_read_only",
        "provider_name": "stub-scripted-loop",
        "model_id": "scripted-1",
        "prompt_version": "agent-v5",
        "created_at": 1_000,
    }
    fields.update(overrides)
    return AnalysisAttempt(**fields)


class StoreCase(PostgresTestCase):
    def setUp(self):
        super().setUp()
        for user_id, project_id, email in ((USER_A, PROJECT_A, "a@example.com"), (USER_B, PROJECT_B, "b@example.com")):
            self.sql(
                "INSERT INTO users (id, email, name, password_hash, project_id, key_prefix, key_hash) "
                "VALUES (:id, :email, 'n', 'unused', :project_id, 'adbg_sk_test', :key_hash)",
                id=user_id, email=email, project_id=project_id, key_hash=uuid4().hex,
            )
        self.store = PostgresAttemptStore(USER_A, PROJECT_A, self.sessions)
        self.other = PostgresAttemptStore(USER_B, PROJECT_B, self.sessions)
        self.traces = InMemoryTraceStore(content_hash)
        self.traces.insert_spans(failed_tool_trace())

    def investigate(self, items, store=None, **options) -> AnalysisAttempt:
        engine = AgentInvestigator(
            self.traces, ScriptedToolLoopProvider(items), store or self.store, clock=FakeClock(), **options
        )
        return engine.investigate(PROJECT_A, TRACE_1)

    def count(self, table: str) -> int:
        return self.sql(f"SELECT count(*) FROM {table}")[0][0]


class RoundTripTests(StoreCase):
    def test_the_store_satisfies_the_port(self):
        self.assertIsInstance(self.store, AttemptStore)

    def test_a_completed_attempt_reads_back_as_the_engine_produced_it(self):
        attempt = self.investigate(script(GROUNDED, CAPPED, NO_FAILURE, limitations=["Only one span was read."]))
        self.assertEqual((attempt.status, attempt.outcome), ("completed", "findings"))
        self.assertEqual([finding.candidate_index for finding in attempt.findings], [0, 1])
        self.assertEqual(
            attempt.grounding_report,
            (
                GroundingReportEntry(candidate_index=1, code="clamped_priority", kept=True),
                GroundingReportEntry(candidate_index=1, code="clamped_claim_priority", kept=True),
                GroundingReportEntry(candidate_index=2, code="no_failure_evidence", kept=False),
            ),
        )
        self.assertEqual(attempt.span_names, {sid(RESERVE): "span-5", sid(AGENT): "span-2"})
        # Everything but the two fields §11 has no column for.
        self.assertEqual(self.store.get(attempt.attempt_id), attempt.model_copy(update={"provider_calls": 0}))
        self.assertEqual(attempt.provider_calls, 3)
        self.assertEqual(self.store.list_for_trace(PROJECT_A, TRACE_1), [self.store.get(attempt.attempt_id)])

    def test_the_row_uses_the_column_values_of_the_spec(self):
        attempt = self.investigate(script(GROUNDED))
        (row,) = self.sql("SELECT * FROM investigation_attempts")
        self.assertEqual(
            (row.id, row.user_id, row.project_id, row.trace_id, row.status, row.outcome),
            (attempt.attempt_id, USER_A, PROJECT_A, TRACE_1, "completed", "findings"),
        )
        self.assertEqual((row.provider, row.model_id, row.prompt_version), ("stub-scripted-loop", "scripted-1", "agent-v5"))
        self.assertEqual((row.turns, row.tool_calls, row.forced_submit, row.forced_reason), (3, 3, False, None))
        self.assertEqual((row.failure_code, row.failure_detail, row.grammar_cold), (None, None, None))
        self.assertEqual((row.created_at, row.started_at, row.finished_at), (attempt.created_at, attempt.started_at, attempt.finished_at))
        (found,) = self.sql("SELECT * FROM investigation_findings")
        self.assertEqual((found.idx, found.category, found.claim_type, found.priority), (0, "tool_failure", "observed_failure", "HIGH"))
        self.assertEqual(found.suspicious_span_id, sid(RESERVE))
        self.assertEqual(found.reference_evidence, [])
        self.assertEqual(
            found.evidence[1],
            {"span_id": sid(RESERVE), "content_hash": None, "field": "input_payload", "key": None, "event_index": None,
             "quote": '"quantity":0', "span_name": "span-5"},
        )
        self.assertEqual(
            found.relations,
            [{"kind": "parent_of", "from_span_id": sid(AGENT), "to_span_id": sid(RESERVE),
              "from_span_name": "span-2", "to_span_name": "span-5"}],
        )

    def test_a_pending_attempt_is_stored_as_queued_and_reads_back_pending(self):
        attempt = attempt_record()
        self.store.create(attempt)
        self.assertEqual(self.sql("SELECT status FROM investigation_attempts")[0][0], "queued")
        self.assertEqual(self.store.get(attempt.attempt_id), attempt)
        self.assertEqual(self.store.steps(attempt.attempt_id), [])

    def test_steps_are_stored_in_order_with_the_kinds_of_the_spec(self):
        attempt = self.investigate(script(GROUNDED))
        rows = self.sql("SELECT step_no, kind, tool, stop_reason, is_error FROM investigation_steps ORDER BY step_no")
        self.assertEqual(
            [tuple(row) for row in rows],
            [
                (1, "model_turn", None, "tool_use", False),
                (2, "tool_call", "list_spans", None, False),
                (3, "model_turn", None, "tool_use", False),
                (4, "tool_call", "get_span", None, False),
                (5, "tool_call", "get_span", None, False),
                (6, "model_turn", None, "tool_use", False),
                (7, "tool_call", "submit_findings", None, False),
            ],
        )
        steps = self.store.steps(attempt.attempt_id)
        self.assertEqual([step.kind for step in steps], ["model", "tool", "model", "tool", "tool", "model", "submit"])
        self.assertEqual(steps[3].args, {"span_id": sid(RESERVE), "fields": ["status", "input", "output", "error", "events", "attributes"], "offset": None})
        self.assertGreater(steps[3].result_chars, 0)
        self.assertEqual((steps[0].latency_ms, steps[6].args, steps[6].result_chars), (7, None, None))  # never the findings

    def test_ledger_rows_are_the_texts_the_tools_returned_each_on_its_tool_call(self):
        memory = InMemoryAttemptStore()
        expected = memory.ledgers[self.investigate(script(GROUNDED), store=memory).attempt_id]
        self.investigate(script(GROUNDED))
        rows = self.sql(
            "SELECT l.*, s.kind, s.tool FROM investigation_ledger l "
            "JOIN investigation_steps s ON s.attempt_id = l.attempt_id AND s.step_no = l.step_no"
        )
        self.assertEqual(len(rows), len(expected))
        self.assertGreater(len(rows), 10)
        key = lambda t: (t.call_no, t.span_id, t.field, t.key or "", -1 if t.event_index is None else t.event_index, t.offset_start)
        row_key = lambda r: (r.step_no, r.span_id, r.field, r.key or "", -1 if r.event_index is None else r.event_index, r.offset_start)
        call_step = {1: 2, 2: 4, 3: 5}  # ledger call number -> step_no (see the step test above)
        for text, row in zip(sorted(expected, key=lambda t: (call_step[t.call_no], *key(t)[1:])), sorted(rows, key=row_key)):
            self.assertEqual((row.step_no, row.call_id), (call_step[text.call_no], {1: "l", 2: "g", 3: "a"}[text.call_no]))
            self.assertEqual((row.span_id, row.field, row.key, row.event_index), (text.span_id, text.field, text.key, text.event_index))
            self.assertEqual((row.offset_start, row.offset_end, row.text, row.sha256), (text.offset_start, text.offset_end, text.text, text.sha256))
            self.assertEqual(row.sha256, hashlib.sha256(row.text.encode("utf-8")).hexdigest())
            self.assertEqual((row.kind, row.chunk_id, row.content_hash), ("tool_call", None, text.content_hash))
        payload = [row for row in rows if row.field == "input_payload"]
        self.assertEqual([(row.span_id, row.text, row.tool) for row in payload], [(sid(RESERVE), RESERVE_INPUT, "get_span")])

    def test_a_dropped_relation_is_stored_as_its_code_and_the_relation_is_not(self):
        bad = {"kind": "parent_of", "from_span_id": sid(RESERVE), "to_span_id": sid(AGENT)}
        attempt = self.investigate(script(dict(GROUNDED, relations=[*GROUNDED["relations"], bad])))
        read_back = self.store.get(attempt.attempt_id)
        self.assertEqual(read_back.grounding_report, (GroundingReportEntry(candidate_index=0, code="relation_dropped", kept=True),))
        self.assertEqual([r.model_dump() for r in read_back.findings[0].relations], GROUNDED["relations"])

    def test_overview_texts_are_stored_on_step_0_as_call_overview(self):
        described = [
            record.model_copy(update={"status_description": "reserve rejected quantity 0"}) if record.span_id == sid(RESERVE) else record
            for record in failed_tool_trace()
        ]
        self.traces = InMemoryTraceStore(content_hash)
        self.traces.insert_spans(described)
        self.investigate(script(GROUNDED))
        rows = self.sql("SELECT step_no, call_id, span_id, field, text FROM investigation_ledger WHERE step_no = 0")
        self.assertEqual([tuple(row) for row in rows], [(0, "overview", sid(RESERVE), "status_description", "reserve rejected quantity 0")])

    def test_a_failed_attempt_keeps_its_code_and_steps_and_no_ledger_text(self):
        attempt = self.investigate([turn(fetch("g", RESERVE)), ProviderError("auth", "provider text sk-secret")])
        self.assertEqual((attempt.status, attempt.failure_code, attempt.failure_detail), ("failed", "provider_error", "auth"))
        stored = self.store.get(attempt.attempt_id)
        self.assertEqual(stored, attempt.model_copy(update={"provider_calls": 0}))
        self.assertEqual([step.kind for step in self.store.steps(attempt.attempt_id)], ["model", "tool"])
        self.assertEqual((self.count("investigation_ledger"), self.count("investigation_findings")), (0, 0))
        self.assertNotIn("sk-secret", str(self.sql("SELECT * FROM investigation_attempts")))

    def test_a_failure_before_the_loop_is_stored_without_steps(self):
        attempt = self.investigate([], max_spans=4)
        stored = self.store.get(attempt.attempt_id)
        self.assertEqual((stored.status, stored.failure_code, stored.failure_detail), ("failed", "input_too_large", "spans=5,max=4"))
        self.assertEqual((stored.started_at, self.store.steps(attempt.attempt_id)), (None, []))

    def test_a_forced_submit_keeps_its_reason(self):
        from agent_debugger_api.investigator.loop import Budgets

        attempt = self.investigate([turn(fetch("g", RESERVE)), submit(output_dict(finding()))], budgets=Budgets(max_tool_calls=1))
        stored = self.store.get(attempt.attempt_id)
        self.assertEqual((stored.forced_submit, stored.forced_reason, stored.outcome), (True, "tool_calls", "findings"))

    def test_attempt_level_limitations_and_token_counts_are_kept(self):
        from agent_debugger_api.investigator.provider import Usage

        usage = Usage(input=120, output=30, cache_read=100, cache_write=20)
        attempt = self.investigate([turn(fetch("g", RESERVE), usage=usage), submit(output_dict(limitations=["Only one span was read."]))])
        stored = self.store.get(attempt.attempt_id)
        self.assertEqual((stored.outcome, stored.limitations), ("no_issue_found", ("Only one span was read.",)))
        self.assertEqual(
            (stored.input_tokens, stored.output_tokens, stored.cache_read_tokens, stored.cache_write_tokens), (120, 30, 100, 20)
        )
        self.assertEqual((stored.candidate_count, stored.has_failure_findings, stored.latency_ms), (0, False, 14))

    def test_attempts_of_a_trace_list_oldest_first(self):
        first, second, elsewhere = attempt_record(created_at=5), attempt_record(created_at=3), attempt_record(trace_id=TRACE_2)
        for attempt in (first, second, elsewhere):
            self.store.create(attempt)
        self.assertEqual(self.store.list_for_trace(PROJECT_A, TRACE_1), [second, first])
        self.assertEqual(self.store.list_for_trace(PROJECT_A, TRACE_2), [elsewhere])
        self.assertEqual(self.store.list_for_trace(PROJECT_A, "f" * 32), [])

    def test_a_nul_character_cannot_fail_the_write(self):
        attempt = attempt_record()
        self.store.create(attempt)
        running = attempt.model_copy(update={"status": "running", "started_at": 2})
        self.store.update(running)
        nul = GroundedFinding(
            candidate_index=0, category="other", claim_type="completeness", priority="LOW",
            explanation="cut\x00here", evidence=(EvidenceRef(span_id=sid(RESERVE), field="span_name", quote="a\x00b"),),
            limitations=("l\x00",),
        )
        steps = (StepRecord("model", stop_reason="tool_use"), StepRecord("tool", tool="search_trace", args={"text": "x\x00y"}, call_id="c", call_no=1))
        text = LedgerText(1, sid(RESERVE), None, "span_name", None, None, 0, 3, "a\x00b", "0" * 64)
        completed = running.model_copy(update={"status": "completed", "outcome": "findings", "findings": (nul,), "limitations": ("n\x00",), "finished_at": 3})
        self.store.finish(completed, steps, (text,))
        stored = self.store.get(attempt.attempt_id)
        self.assertEqual((stored.findings[0].explanation, stored.findings[0].evidence[0].quote), ("cut�here", "a�b"))
        self.assertEqual((stored.limitations, stored.findings[0].limitations), (("n�",), ("l�",)))
        self.assertEqual(self.store.steps(attempt.attempt_id)[1].args, {"text": "x�y"})
        self.assertEqual(self.sql("SELECT text FROM investigation_ledger")[0][0], "a�b")


class LifecycleTests(StoreCase):
    def running(self) -> AnalysisAttempt:
        attempt = attempt_record()
        self.store.create(attempt)
        running = attempt.model_copy(update={"status": "running", "started_at": 2})
        self.store.update(running)
        return running

    def test_a_new_attempt_must_be_pending_and_new(self):
        with self.assertRaises(IllegalTransition):
            self.store.create(attempt_record(status="running"))
        attempt = attempt_record()
        self.store.create(attempt)
        with self.assertRaises(IllegalTransition):
            self.store.create(attempt)
        self.assertEqual(self.count("investigation_attempts"), 1)

    def test_an_unknown_attempt_cannot_be_updated(self):
        with self.assertRaisesRegex(IllegalTransition, "unknown attempt"):
            self.store.update(attempt_record(status="running"))

    def test_status_only_moves_forward(self):
        running = self.running()
        completed = running.model_copy(update={"status": "completed", "outcome": "no_issue_found", "finished_at": 3})
        self.store.finish(completed, (), ())
        for back in (running, running.model_copy(update={"status": "failed", "failure_code": "internal_error"}), completed):
            with self.assertRaises(IllegalTransition):
                self.store.update(back)
        self.assertEqual(self.store.get(completed.attempt_id), completed)

    def test_a_completed_attempt_needs_an_outcome_and_a_failed_one_a_code(self):
        running = self.running()
        with self.assertRaises(IllegalTransition):
            self.store.update(running.model_copy(update={"status": "completed"}))
        with self.assertRaises(IllegalTransition):
            self.store.update(running.model_copy(update={"status": "failed"}))
        self.assertEqual(self.store.get(running.attempt_id).status, "running")

    def test_the_last_write_is_one_transaction(self):
        running = self.running()
        twice = GroundedFinding(
            candidate_index=0, category="other", claim_type="completeness", priority="LOW", explanation="e",
            evidence=(EvidenceRef(span_id=sid(RESERVE), field="status_code"),),
        )
        steps = (StepRecord("model", stop_reason="tool_use"), StepRecord("submit", tool="submit_findings", call_id="s"))
        broken = running.model_copy(update={"status": "completed", "outcome": "findings", "findings": (twice, twice), "finished_at": 3})
        with self.assertRaises(IntegrityError):  # two findings with one index: the second insert is refused
            self.store.finish(broken, steps, ())
        # The steps were inserted before the findings; with the failure they are gone, and the attempt is unchanged.
        self.assertEqual([self.count(table) for table in TABLES], [0, 0, 0, 0])
        self.assertEqual(self.store.get(running.attempt_id), running)

    def test_a_ledger_text_without_its_tool_call_is_refused_before_anything_is_written(self):
        running = self.running()
        completed = running.model_copy(update={"status": "completed", "outcome": "no_issue_found", "finished_at": 3})
        text = LedgerText(4, sid(RESERVE), None, "span_name", None, None, 0, 1, "a", "0" * 64)
        with self.assertRaises(ValueError):
            self.store.finish(completed, (StepRecord("model", stop_reason="tool_use"),), (text,))
        self.assertEqual(self.store.get(running.attempt_id), running)


class ScopeTests(StoreCase):
    """Every read and write is under the store's own user and project."""

    def setUp(self):
        super().setUp()
        self.attempt = self.investigate(script(GROUNDED))

    def test_another_users_store_does_not_find_the_attempt(self):
        self.assertIsNotNone(self.store.get(self.attempt.attempt_id))
        self.assertIsNone(self.other.get(self.attempt.attempt_id))
        self.assertIsNone(self.other.steps(self.attempt.attempt_id))
        self.assertEqual(self.other.list_for_trace(PROJECT_B, TRACE_1), [])
        self.assertEqual(self.other.list_for_trace(PROJECT_A, TRACE_1), [])  # not its project: nothing, not a read

    def test_the_same_user_under_another_project_id_does_not_find_it(self):
        moved = PostgresAttemptStore(USER_A, PROJECT_B, self.sessions)
        self.assertIsNone(moved.get(self.attempt.attempt_id))
        self.assertIsNone(moved.steps(self.attempt.attempt_id))
        borrowed = PostgresAttemptStore(USER_B, PROJECT_A, self.sessions)  # the project id alone is not enough
        self.assertIsNone(borrowed.get(self.attempt.attempt_id))
        self.assertEqual(borrowed.list_for_trace(PROJECT_A, TRACE_1), [])

    def test_another_users_store_cannot_write_the_attempt(self):
        fresh = attempt_record()
        self.store.create(fresh)
        with self.assertRaises(ValueError):  # the attempt names a project the store is not bound to
            self.other.update(fresh.model_copy(update={"status": "running", "started_at": 2}))
        with self.assertRaisesRegex(IllegalTransition, "unknown attempt"):
            PostgresAttemptStore(USER_B, PROJECT_A, self.sessions).update(fresh.model_copy(update={"status": "running", "started_at": 2}))
        with self.assertRaises(ValueError):
            self.other.create(attempt_record())
        self.assertEqual(self.store.get(fresh.attempt_id), fresh)

    def test_counts_are_per_user_or_for_everyone(self):
        now = self.attempt.created_at
        self.other.create(attempt_record(project_id=PROJECT_B, created_at=now))
        self.store.create(attempt_record(created_at=now - 10))
        self.assertEqual(self.store.count_created_since(now, PROJECT_A), 1)
        self.assertEqual(self.store.count_created_since(now - 10, PROJECT_A), 2)
        self.assertEqual(self.store.count_created_since(now + 1, PROJECT_A), 0)
        self.assertEqual(self.other.count_created_since(0, PROJECT_B), 1)
        self.assertEqual(self.store.count_created_since(0, PROJECT_B), 0)  # another project: not this store's to count
        self.assertEqual((self.store.count_created_since(0), self.other.count_created_since(0)), (3, 3))
        self.assertEqual(self.store.count_created_since(now), 2)

    def test_interrupted_attempts_are_not_counted_for_the_user_or_for_everyone(self):
        now = self.attempt.created_at
        mine, theirs = attempt_record(created_at=now), attempt_record(project_id=PROJECT_B, created_at=now)
        self.store.create(mine)
        self.other.create(theirs)
        failed = attempt_record(created_at=now)  # failed for another reason: still counted
        self.store.create(failed)
        self.store.update(failed.model_copy(update={"status": "failed", "failure_code": "provider_error", "finished_at": now}))
        before = (self.store.count_created_since(0, PROJECT_A), self.other.count_created_since(0, PROJECT_B), self.store.count_created_since(0))
        self.assertEqual(before, (3, 1, 4))
        self.assertEqual(asyncio.run(fail_interrupted(self.sessions)), 2)
        after = (self.store.count_created_since(0, PROJECT_A), self.other.count_created_since(0, PROJECT_B), self.store.count_created_since(0))
        self.assertEqual(after, (2, 0, 2))  # the completed one and the provider_error one


class StartupSweepTests(StoreCase):
    """`fail_interrupted`: what the API runs once when it starts."""

    ROW = "SELECT status, failure_code, finished_at FROM investigation_attempts WHERE id = :id"

    def open_attempts(self):
        queued = attempt_record()
        running = attempt_record(project_id=PROJECT_B)  # another user's: the sweep is for every user
        self.store.create(queued)
        self.other.create(running)
        self.other.update(running.model_copy(update={"status": "running", "started_at": 2_000}))
        return queued, running

    def test_queued_and_running_attempts_become_failed_interrupted(self):
        queued, running = self.open_attempts()
        self.assertEqual({row[0] for row in self.sql("SELECT status FROM investigation_attempts")}, {"queued", "running"})
        self.assertEqual(asyncio.run(fail_interrupted(self.sessions, now_ns=9_000)), 2)
        for attempt in (queued, running):
            self.assertEqual(self.sql(self.ROW, id=attempt.attempt_id), [("failed", "interrupted", 9_000)])
        read = self.other.get(running.attempt_id)
        self.assertEqual(
            (read.status, read.failure_code, read.outcome, read.started_at, read.finished_at, read.findings),
            ("failed", "interrupted", None, 2_000, 9_000, ()),
        )
        self.assertEqual(self.other.steps(running.attempt_id), [])

    def test_finished_attempts_are_left_as_they_are(self):
        completed = self.investigate(script(GROUNDED, NO_FAILURE))  # a kept finding and a rejected one
        failed = self.investigate([ProviderError("auth", "x")])
        self.assertEqual((completed.status, failed.status, failed.failure_code), ("completed", "failed", "provider_error"))
        # As stored (a row does not keep provider_calls), so the comparison is with the read before the sweep.
        stored = [self.store.get(completed.attempt_id), self.store.get(failed.attempt_id), self.store.steps(completed.attempt_id)]
        self.open_attempts()
        self.assertEqual(asyncio.run(fail_interrupted(self.sessions, now_ns=9_000)), 2)
        self.assertEqual(
            [self.store.get(completed.attempt_id), self.store.get(failed.attempt_id), self.store.steps(completed.attempt_id)],
            stored,
        )
        for table in TABLES:  # the completed attempt keeps its children
            self.assertGreater(self.count(table), 0, table)

    def test_a_second_sweep_finds_nothing_and_changes_nothing(self):
        queued, _ = self.open_attempts()
        asyncio.run(fail_interrupted(self.sessions, now_ns=9_000))
        self.assertEqual(asyncio.run(fail_interrupted(self.sessions, now_ns=10_000)), 0)
        self.assertEqual(self.sql(self.ROW, id=queued.attempt_id), [("failed", "interrupted", 9_000)])

    def test_with_no_attempts_the_count_is_0(self):
        self.assertEqual(asyncio.run(fail_interrupted(self.sessions)), 0)

    def test_finished_at_is_the_time_of_the_sweep(self):
        queued, _ = self.open_attempts()
        before = time.time_ns()
        asyncio.run(fail_interrupted(self.sessions))
        ((_, _, finished_at),) = self.sql(self.ROW, id=queued.attempt_id)
        self.assertTrue(before <= finished_at <= time.time_ns())

    def test_an_interrupted_attempt_cannot_be_completed_afterwards(self):
        queued, _ = self.open_attempts()
        asyncio.run(fail_interrupted(self.sessions, now_ns=9_000))
        with self.assertRaises(IllegalTransition):
            self.store.update(queued.model_copy(update={"status": "running", "started_at": 9_500}))
        self.assertEqual(self.sql(self.ROW, id=queued.attempt_id), [("failed", "interrupted", 9_000)])


class CascadeTests(StoreCase):
    def setUp(self):
        super().setUp()
        self.attempt = self.investigate(script(GROUNDED, NO_FAILURE))
        self.assertTrue(all(self.count(table) > 0 for table in TABLES))

    def test_deleting_an_attempt_deletes_its_steps_ledger_findings_and_rejections(self):
        other = self.investigate(script(GROUNDED, NO_FAILURE))
        self.sql("DELETE FROM investigation_attempts WHERE id = :id", id=self.attempt.attempt_id)
        for table in TABLES:
            self.assertEqual(self.sql(f"SELECT DISTINCT attempt_id FROM {table}"), [(other.attempt_id,)], table)
        self.assertIsNone(self.store.get(self.attempt.attempt_id))
        self.assertIsNotNone(self.store.get(other.attempt_id))

    def test_deleting_a_user_deletes_their_attempts(self):
        mine = PostgresAttemptStore(USER_B, PROJECT_B, self.sessions)
        kept = attempt_record(project_id=PROJECT_B)
        mine.create(kept)
        self.sql("DELETE FROM users WHERE id = :id", id=USER_A)
        self.assertEqual(self.sql("SELECT id FROM investigation_attempts"), [(kept.attempt_id,)])
        self.assertEqual([self.count(table) for table in TABLES], [0, 0, 0, 0])

    def test_an_attempt_needs_an_existing_user(self):
        with self.assertRaises(IntegrityError):
            PostgresAttemptStore(uuid4(), PROJECT_A, self.sessions).create(attempt_record())


if __name__ == "__main__":
    unittest.main()
