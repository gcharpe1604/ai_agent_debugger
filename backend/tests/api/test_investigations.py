"""The investigation API over the real engines, tools and grounding (`investigator-agent.md` §12).

    POST /api/v1/projects/default/runs/{trace_id}/investigations         202 {attempt_id}
    GET  /api/v1/projects/default/runs/{trace_id}/investigations/latest
    GET  /api/v1/investigations/{attempt_id}
    GET  /api/v1/investigations/{attempt_id}/steps

The trace store is an InMemoryTraceStore and the attempt store the in-memory
one; a scripted provider plays the model. No ClickHouse, no PostgreSQL, no
model. The caller is a logged-in user whose project is DEFAULT_PROJECT_ID
(current_user is overridden). The real session check and the PostgreSQL store
behind these routes are in test_investigation_auth.py.

An attempt runs in a worker thread after the POST has answered, so a test
waits for it the way a client does: it polls the GET (`wait`).
"""

import os
import threading
import time
import unittest
from unittest import mock
from uuid import uuid4

from botocore.exceptions import ClientError
from fastapi.testclient import TestClient

from agent_debugger_api.api.routes import investigations
from agent_debugger_api.api.routes.durable_runs import get_trace_store
from agent_debugger_api.api.routes.investigations import (
    DAY_NS,
    get_attempt_store,
    get_investigator_provider,
    get_mode,
)
from agent_debugger_api.auth.deps import current_user
from agent_debugger_api.contracts.fakes import InMemoryTraceStore
from agent_debugger_api.ingest.settings import DEFAULT_PROJECT_ID
from agent_debugger_api.investigator.attempts import AnalysisAttempt, InMemoryAttemptStore
from agent_debugger_api.investigator.bedrock_provider import BedrockProvider
from agent_debugger_api.investigator.factory import NO_MODEL
from agent_debugger_api.investigator.grounding import PAYLOAD_LIMITATION
from agent_debugger_api.investigator.provider import (
    ProviderError,
    ScriptedProvider,
    ScriptedToolLoopProvider,
)
from agent_debugger_api.main import app
from agent_debugger_api.trace_writer.content_hash import content_hash
from agent_debugger_api.traces.read_store import TraceStoreUnavailable
from tests.auth.factories import make_user
from tests.contracts.factories import PROJECT_B, TRACE_1
from tests.investigator.factories import (
    PLAN,
    RESERVE,
    evidence,
    failed_tool_trace,
    finding,
    output_dict,
    sid,
)
from tests.investigator.test_engine_agent import fetch
from tests.investigator.test_loop import call, submit, turn

BASE = f"/api/v1/projects/default/runs/{TRACE_1}/investigations"
ATTEMPTS = "/api/v1/investigations"
QUOTE = '"quantity":0'
SECRET = "provider said sk-synthetic-secret"
# In the reserve span's input and error payloads, which the script reads and never quotes.
UNQUOTED = ("reserve_inventory", "ToolError during span-5")
BUSY = "An investigation is already running; retry shortly."


def stored_trace(payloads=True):
    return [record.model_copy(update={"project_id": DEFAULT_PROJECT_ID}) for record in failed_tool_trace(payloads)]


def grounded():
    return finding(evidence=[evidence(RESERVE), evidence(RESERVE, "input_payload", quote=QUOTE)])


def reads_then_submits(*findings, **more):
    """get_span on the reserve span, a search, then the submit."""
    return [
        turn(fetch("g", RESERVE)),
        turn(call("s", "search_trace", text="quantity", cursor=None)),
        submit(output_dict(*findings, **more)),
    ]


class UnavailableStore:
    def get_trace(self, project_id, trace_id):
        raise TraceStoreUnavailable("down")


class Gated:
    """A provider that waits inside its first call until the test lets it go."""

    name = "stub-scripted-loop"
    model_id = "scripted-1"

    def __init__(self, script):
        self.inner = ScriptedToolLoopProvider(script)
        self.entered, self.go = threading.Event(), threading.Event()

    def step(self, *args):
        self.entered.set()
        if not self.go.wait(10):
            raise AssertionError("the test never released the provider")
        return self.inner.step(*args)


class RouteCase(unittest.TestCase):
    mode = "agent"

    def setUp(self):
        self.store = InMemoryTraceStore(content_hash)
        self.store.insert_spans(stored_trace())
        self.attempts = InMemoryAttemptStore()
        self.provider = ScriptedToolLoopProvider(reads_then_submits(grounded()))
        app.dependency_overrides[get_trace_store] = lambda: self.store
        app.dependency_overrides[get_attempt_store] = lambda: self.attempts
        app.dependency_overrides[get_investigator_provider] = lambda: self.provider
        app.dependency_overrides[get_mode] = lambda: self.mode
        self.user = make_user(project_id=DEFAULT_PROJECT_ID)
        app.dependency_overrides[current_user] = lambda: self.user
        self.addCleanup(app.dependency_overrides.clear)
        self.addCleanup(self.idle)  # no worker thread outlives its test
        self.client = TestClient(app)

    def post(self, path=BASE):
        return self.client.post(path)

    def idle(self):
        """Wait until no investigation holds the slot."""
        self.assertTrue(investigations.RUNNING.acquire(timeout=10), "an investigation never finished")
        investigations.RUNNING.release()

    def wait(self, attempt_id, timeout=10.0):
        """Poll the attempt until it is completed or failed, like the UI; return its last body."""
        deadline = time.monotonic() + timeout
        while True:
            response = self.client.get(f"{ATTEMPTS}/{attempt_id}")
            self.assertEqual(response.status_code, 200)
            body = response.json()
            if body["status"] in ("completed", "failed"):
                self.idle()
                return body
            self.assertLess(time.monotonic(), deadline, f"attempt still {body['status']}")
            time.sleep(0.01)

    def investigate(self):
        response = self.post()
        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(list(response.json()), ["attempt_id"])
        return self.wait(response.json()["attempt_id"])

    def stored(self):
        return self.attempts.list_for_trace(DEFAULT_PROJECT_ID, TRACE_1)


class PostAndPollTests(RouteCase):
    def test_post_answers_202_with_the_attempt_id_and_the_get_has_the_grounded_finding(self):
        body = self.investigate()
        self.assertEqual((body["status"], body["outcome"], body["has_failure_findings"]), ("completed", "findings", True))
        self.assertEqual((body["project"], body["trace_id"], body["mode"]), ("default", TRACE_1, "bounded_read_only"))
        self.assertEqual(body["provider"], {"kind": "scripted", "name": "stub-scripted-loop", "model_id": "scripted-1", "region": None})
        self.assertEqual((body["model_id"], body["prompt_version"]), ("scripted-1", "agent-v3"))
        self.assertEqual((body["turns"], body["tool_calls"], body["forced_submit"], body["forced_reason"]), (3, 2, False, None))
        self.assertEqual((body["failure_code"], body["candidate_count"], body["rejected"]), (None, 1, []))
        (kept,) = body["findings"]
        self.assertEqual((kept["suspicious_span_id"], kept["claim_type"], kept["priority"]), (sid(RESERVE), "observed_failure", "HIGH"))
        self.assertEqual(kept["suspicious_span_name"], "span-5")
        self.assertEqual(
            kept["evidence"],
            [
                {"span_id": sid(RESERVE), "content_hash": None, "field": "status_code", "key": None, "event_index": None,
                 "quote": None, "span_name": "span-5"},
                {"span_id": sid(RESERVE), "content_hash": None, "field": "input_payload", "key": None, "event_index": None,
                 "quote": QUOTE, "span_name": "span-5"},
            ],
        )

    def test_the_attempt_is_pending_then_running_then_completed_while_a_client_polls(self):
        self.provider = Gated(reads_then_submits(grounded()))
        response = self.post()
        self.assertEqual(response.status_code, 202)
        attempt_id = response.json()["attempt_id"]
        self.assertTrue(self.provider.entered.wait(10))
        try:
            running = self.client.get(f"{ATTEMPTS}/{attempt_id}").json()
            self.assertEqual((running["status"], running["outcome"], running["findings"], running["finished_at"]), ("running", None, [], None))
            self.assertEqual(self.client.get(BASE + "/latest").json()["attempt_id"], attempt_id)
            self.assertEqual(self.client.get(f"{ATTEMPTS}/{attempt_id}/steps").json(), {"attempt_id": attempt_id, "steps": []})
        finally:
            self.provider.go.set()
        done = self.wait(attempt_id)
        self.assertEqual((done["status"], done["outcome"], len(done["findings"])), ("completed", "findings", 1))
        self.assertEqual([status for _, status in self.attempts.history], ["pending", "running", "completed"])

    def test_latest_is_404_before_any_attempt_and_then_the_newest_one(self):
        self.assertEqual(self.client.get(BASE + "/latest").status_code, 404)
        first = self.investigate()["attempt_id"]
        self.provider = ScriptedToolLoopProvider(reads_then_submits(grounded()))
        second = self.investigate()
        self.assertNotEqual(first, second["attempt_id"])
        self.assertEqual(self.client.get(BASE + "/latest").json(), second)

    def test_a_rejected_candidate_is_a_code_not_a_finding(self):
        unseen = finding(suspicious_span_id=sid(PLAN), evidence=[evidence(PLAN)])
        fabricated = finding(suspicious_span_id=sid(99), evidence=[evidence(99)])
        # Only the reserve span is read: a search for "quantity" would return the plan span too.
        self.provider = ScriptedToolLoopProvider([turn(fetch("g", RESERVE)), submit(output_dict(grounded(), unseen, fabricated))])
        body = self.investigate()
        self.assertEqual((body["outcome"], body["candidate_count"], len(body["findings"])), ("findings", 3, 1))
        self.assertEqual(body["rejected"], [{"candidate_index": 1, "code": "unseen_span"}, {"candidate_index": 2, "code": "unknown_span"}])

    def test_an_adjustment_is_reported_beside_the_kept_finding(self):
        capped = finding(category="telemetry_incomplete", claim_type="completeness", suspicious_span_id=None, priority="MEDIUM")
        self.provider = ScriptedToolLoopProvider(reads_then_submits(capped))
        body = self.investigate()
        self.assertEqual([(found["claim_type"], found["priority"]) for found in body["findings"]], [("completeness", "LOW")])
        self.assertEqual((body["adjustments"], body["rejected"]), ([{"candidate_index": 0, "code": "clamped_claim_priority"}], []))

    def test_a_metadata_only_trace_carries_the_payload_limitation(self):
        self.store = InMemoryTraceStore(content_hash)
        self.store.insert_spans(stored_trace(payloads=False))
        abstain = output_dict(verdict="insufficient_evidence", limitations=["Nothing to read."])
        self.provider = ScriptedToolLoopProvider([turn(fetch("g", RESERVE, ["status"])), submit(abstain)])
        body = self.investigate()
        self.assertEqual((body["outcome"], body["limitations"]), ("insufficient_evidence", ["Nothing to read.", PAYLOAD_LIMITATION]))

    def test_a_forced_submit_is_reported_with_its_reason(self):
        self.provider = ScriptedToolLoopProvider([turn(fetch("g", RESERVE)), submit(output_dict(grounded()))])
        with mock.patch.object(investigations, "AgentInvestigator", _with_one_tool_call):
            body = self.investigate()
        self.assertEqual((body["forced_submit"], body["forced_reason"], body["tool_calls"], body["outcome"]), (True, "tool_calls", 1, "findings"))


def _with_one_tool_call(store, provider, attempts):
    from agent_debugger_api.investigator.engine_agent import AgentInvestigator
    from agent_debugger_api.investigator.loop import Budgets

    return AgentInvestigator(store, provider, attempts, Budgets(max_tool_calls=1))


class StepsTests(RouteCase):
    def test_the_step_log_lists_every_model_turn_and_tool_call_in_order(self):
        attempt_id = self.investigate()["attempt_id"]
        response = self.client.get(f"{ATTEMPTS}/{attempt_id}/steps")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["attempt_id"], attempt_id)
        steps = body["steps"]
        self.assertEqual(
            [(step["step_no"], step["kind"], step["tool"], step["stop_reason"]) for step in steps],
            [
                (1, "model_turn", None, "tool_use"),
                (2, "tool_call", "get_span", None),
                (3, "model_turn", None, "tool_use"),
                (4, "tool_call", "search_trace", None),
                (5, "model_turn", None, "tool_use"),
                (6, "tool_call", "submit_findings", None),
            ],
        )
        self.assertEqual(
            set(steps[1]), {"step_no", "kind", "tool", "args", "stop_reason", "result_chars", "is_error", "latency_ms"}
        )
        self.assertEqual(steps[1]["args"], {"span_id": sid(RESERVE), "fields": ["status", "input", "output", "error", "events", "attributes"], "offset": None})
        self.assertEqual(steps[3]["args"], {"text": "quantity", "cursor": None})
        self.assertGreater(steps[1]["result_chars"], 100)
        self.assertEqual((steps[1]["is_error"], steps[0]["latency_ms"], steps[0]["args"], steps[0]["result_chars"]), (False, 7, None, None))
        self.assertEqual((steps[5]["args"], steps[5]["result_chars"]), (None, None))  # the submit: never the findings

    def test_a_failed_tool_call_is_marked_and_a_failed_attempt_keeps_its_steps(self):
        self.provider = ScriptedToolLoopProvider([turn(fetch("m", 99)), ProviderError("auth", SECRET)])
        body = self.investigate()
        self.assertEqual((body["status"], body["failure_code"]), ("failed", "provider_error"))
        steps = self.client.get(f"{ATTEMPTS}/{body['attempt_id']}/steps").json()["steps"]
        self.assertEqual([(step["kind"], step["tool"], step["is_error"]) for step in steps], [("model_turn", None, False), ("tool_call", "get_span", True)])

    def test_no_response_returns_text_the_tools_read_beyond_the_quotes(self):
        attempt_id = self.investigate()["attempt_id"]
        (ledger,) = self.attempts.ledgers.values()
        for text in UNQUOTED:  # the tools did return these to the model
            self.assertTrue(any(text in entry.text for entry in ledger), text)
        responses = [
            self.client.get(f"{ATTEMPTS}/{attempt_id}"),
            self.client.get(f"{ATTEMPTS}/{attempt_id}/steps"),
            self.client.get(BASE + "/latest"),
        ]
        for response in responses:
            self.assertEqual(response.status_code, 200)
            for text in UNQUOTED:
                self.assertNotIn(text, response.text)
            self.assertNotIn("untrusted_payload", response.text)
            self.assertNotIn("cited_value", response.text)
        self.assertIn(QUOTE.replace('"', '\\"'), responses[0].text)  # the quote of the kept finding is returned

    def test_steps_of_an_unknown_attempt_are_404(self):
        self.assertEqual(self.client.get(f"{ATTEMPTS}/{uuid4()}/steps").status_code, 404)
        self.assertEqual(self.client.get(f"{ATTEMPTS}/not-a-uuid/steps").status_code, 422)


class NotFoundTests(RouteCase):
    def test_an_unknown_trace_is_404_and_the_provider_is_not_called(self):
        response = self.post(f"/api/v1/projects/default/runs/{'2' * 32}/investigations")
        self.assertEqual(response.status_code, 404)
        self.assertEqual((self.provider.requests, self.attempts.history), ([], []))

    def test_an_unknown_project_is_404(self):
        self.assertEqual(self.post(f"/api/v1/projects/other/runs/{TRACE_1}/investigations").status_code, 404)
        self.assertEqual(self.client.get(f"/api/v1/projects/other/runs/{TRACE_1}/investigations/latest").status_code, 404)

    def test_a_malformed_trace_id_or_attempt_id_is_422(self):
        self.assertEqual(self.post("/api/v1/projects/default/runs/not-a-trace/investigations").status_code, 422)
        self.assertEqual(self.client.get(f"{ATTEMPTS}/not-a-uuid").status_code, 422)

    def test_an_unknown_attempt_is_404(self):
        self.assertEqual(self.client.get(f"{ATTEMPTS}/{uuid4()}").status_code, 404)

    def test_an_attempt_of_another_project_is_404_by_id_and_for_its_steps(self):
        # The in-memory store is shared, so the route itself must refuse another project's attempt.
        other = AnalysisAttempt(
            attempt_id=uuid4(), project_id=PROJECT_B, trace_id=TRACE_1, mode="bounded_read_only",
            provider_name="stub-scripted-loop", model_id="scripted-1", prompt_version="agent-v3", created_at=1,
        )
        self.attempts.create(other)
        missing = self.client.get(f"{ATTEMPTS}/{uuid4()}")
        for path in (f"{ATTEMPTS}/{other.attempt_id}", f"{ATTEMPTS}/{other.attempt_id}/steps"):
            response = self.client.get(path)
            self.assertEqual((response.status_code, response.json()), (404, missing.json()))
        self.assertEqual(self.client.get(BASE + "/latest").status_code, 404)


class RefusalTests(RouteCase):
    """429 with a reason, and no attempt."""

    def refused(self, reason, **more):
        response = self.post()
        self.assertEqual(response.status_code, 429, response.text)
        detail = response.json()["detail"]
        self.assertEqual({key: detail[key] for key in ("reason", *more)}, {"reason": reason, **more})
        self.assertIsInstance(detail["message"], str)
        return response

    def test_busy_while_another_investigation_runs(self):
        self.provider = Gated(reads_then_submits(grounded()))
        first = self.post().json()["attempt_id"]
        self.assertTrue(self.provider.entered.wait(10))
        try:
            response = self.refused("busy", message=BUSY)
            self.assertEqual(len(self.stored()), 1)  # the refused request created nothing
            self.assertEqual(len(self.provider.inner.requests), 0)
        finally:
            self.provider.go.set()
        self.assertEqual(self.wait(first)["status"], "completed")
        self.assertNotIn("limit", response.json()["detail"])
        self.provider = ScriptedToolLoopProvider(reads_then_submits(grounded()))
        self.assertEqual(self.investigate()["status"], "completed")  # the slot was freed

    def test_user_daily_limit(self):
        with mock.patch.dict(os.environ, {"INVESTIGATOR_DAILY_USER_LIMIT": "2"}):
            self.investigate()
            self.provider = ScriptedToolLoopProvider([ProviderError("auth", SECRET)])
            self.assertEqual(self.investigate()["status"], "failed")  # a failed attempt counts too
            self.provider = ScriptedToolLoopProvider(reads_then_submits(grounded()))
            self.refused("user_daily_limit", limit=2)
            self.assertEqual((len(self.stored()), self.provider.requests), (2, []))
        self.assertEqual(self.investigate()["status"], "completed")  # back under the default of 20

    def test_another_users_attempts_do_not_count_against_the_user_limit(self):
        for _ in range(3):
            self.attempts.create(_attempt(PROJECT_B, time.time_ns()))
        with mock.patch.dict(os.environ, {"INVESTIGATOR_DAILY_USER_LIMIT": "1"}):
            self.assertEqual(self.investigate()["status"], "completed")
            self.refused("user_daily_limit", limit=1)

    def test_global_daily_limit_counts_every_user(self):
        for _ in range(2):
            self.attempts.create(_attempt(PROJECT_B, time.time_ns()))
        with mock.patch.dict(os.environ, {"INVESTIGATOR_DAILY_GLOBAL_LIMIT": "3"}):
            self.assertEqual(self.investigate()["status"], "completed")
            self.provider = ScriptedToolLoopProvider(reads_then_submits(grounded()))
            self.refused("global_daily_limit", limit=3)
            self.assertEqual((len(self.stored()), self.provider.requests), (1, []))

    def test_only_the_last_24_hours_count(self):
        now = time.time_ns()
        self.attempts.create(_attempt(DEFAULT_PROJECT_ID, now - DAY_NS - 60 * 10**9))  # 24 h and a minute ago
        with mock.patch.dict(os.environ, {"INVESTIGATOR_DAILY_USER_LIMIT": "1", "INVESTIGATOR_DAILY_GLOBAL_LIMIT": "1"}):
            self.assertEqual(self.investigate()["status"], "completed")
            self.refused("user_daily_limit", limit=1)

    def test_an_attempt_interrupted_by_a_restart_does_not_count(self):
        now = time.time_ns()
        for project in (DEFAULT_PROJECT_ID, PROJECT_B):
            stopped = _attempt(project, now)
            self.attempts.create(stopped)
            self.attempts.update(stopped.model_copy(update={"status": "failed", "failure_code": "interrupted", "finished_at": now}))
        with mock.patch.dict(os.environ, {"INVESTIGATOR_DAILY_USER_LIMIT": "1", "INVESTIGATOR_DAILY_GLOBAL_LIMIT": "1"}):
            self.assertEqual(self.investigate()["status"], "completed")  # neither limit was used up
            self.refused("user_daily_limit", limit=1)

    def test_the_defaults_are_20_per_user_and_200_for_everyone(self):
        now = time.time_ns()
        for _ in range(20):
            self.attempts.create(_attempt(DEFAULT_PROJECT_ID, now))
        with mock.patch.dict(os.environ):
            os.environ.pop("INVESTIGATOR_DAILY_USER_LIMIT", None)
            os.environ.pop("INVESTIGATOR_DAILY_GLOBAL_LIMIT", None)
            self.refused("user_daily_limit", limit=20)
            self.attempts = InMemoryAttemptStore(max_attempts=500)
            for _ in range(200):
                self.attempts.create(_attempt(PROJECT_B, now))
            self.refused("global_daily_limit", limit=200)
        self.assertEqual(self.provider.requests, [])

    def test_a_limit_that_is_not_a_number_falls_back_to_the_default(self):
        with mock.patch.dict(os.environ, {"INVESTIGATOR_DAILY_USER_LIMIT": "many"}):
            self.assertEqual(self.investigate()["status"], "completed")

    def test_the_slot_is_freed_after_a_refusal_and_when_the_attempt_cannot_be_stored(self):
        with mock.patch.dict(os.environ, {"INVESTIGATOR_DAILY_USER_LIMIT": "0"}):
            self.refused("user_daily_limit", limit=0)
        with mock.patch.object(self.attempts, "create", side_effect=OSError("database down")):
            response = self.post()
        self.assertEqual((response.status_code, response.headers.get("Retry-After")), (503, "1"))
        self.assertNotIn("database down", response.text)
        self.assertEqual(self.investigate()["status"], "completed")


def _attempt(project_id, created_at):
    return AnalysisAttempt(
        attempt_id=uuid4(), project_id=project_id, trace_id=TRACE_1, mode="bounded_read_only",
        provider_name="stub-scripted-loop", model_id="scripted-1", prompt_version="agent-v3", created_at=created_at,
    )


class FailureTests(RouteCase):
    def test_a_provider_error_is_a_failed_attempt_with_only_the_kind(self):
        self.provider = ScriptedToolLoopProvider([ProviderError("auth", SECRET)])
        response = self.post()
        self.assertEqual(response.status_code, 202)  # the failure is read from the attempt
        body = self.wait(response.json()["attempt_id"])
        self.assertEqual((body["status"], body["failure_code"], body["failure_detail"], body["findings"]), ("failed", "provider_error", "auth", []))
        for path in (f"{ATTEMPTS}/{body['attempt_id']}", f"{ATTEMPTS}/{body['attempt_id']}/steps", BASE + "/latest"):
            self.assertNotIn("sk-synthetic", self.client.get(path).text)

    def test_every_loop_failure_code_reaches_the_attempt(self):
        from agent_debugger_api.investigator.provider import StepResponse

        cases = {
            "context_exceeded": [StepResponse((), "context_exceeded")],
            "provider_refused": [StepResponse((), "refused")],
            "invalid_output": [submit({"verdict": "findings"})],
        }
        for code, script in cases.items():
            with self.subTest(code):
                self.provider = ScriptedToolLoopProvider(script)
                body = self.investigate()
                self.assertEqual((body["status"], body["failure_code"], body["outcome"], body["findings"]), ("failed", code, None, []))

    def test_a_provider_that_crashes_is_internal_error_without_its_text(self):
        class Crashing:
            name, model_id = "stub-scripted-loop", "scripted-1"

            def step(self, *args):
                raise RuntimeError(f"boom {SECRET}")

        self.provider = Crashing()
        body = self.investigate()
        self.assertEqual((body["status"], body["failure_code"], body["failure_detail"]), ("failed", "internal_error", "loop_failed"))
        self.assertNotIn("boom", str(body))

    def test_trace_store_unavailable_is_503_and_no_attempt_is_left_behind(self):
        self.store = UnavailableStore()
        response = self.post()
        self.assertEqual((response.status_code, response.headers.get("Retry-After")), (503, "1"))
        self.assertEqual(self.attempts.history, [])
        self.idle()

    def test_attempt_store_unavailable_is_503_on_every_read(self):
        attempt_id = self.investigate()["attempt_id"]
        broken = mock.Mock(spec=InMemoryAttemptStore)
        broken.get.side_effect = broken.list_for_trace.side_effect = broken.count_created_since.side_effect = OSError("down")
        self.attempts = broken
        for response in (
            self.client.get(f"{ATTEMPTS}/{attempt_id}"),
            self.client.get(f"{ATTEMPTS}/{attempt_id}/steps"),
            self.client.get(BASE + "/latest"),
            self.post(),
        ):
            self.assertEqual((response.status_code, response.headers.get("Retry-After")), (503, "1"))
        self.idle()

    def test_a_worker_that_cannot_store_its_result_still_frees_the_slot(self):
        failing = InMemoryAttemptStore()
        failing.finish = mock.Mock(side_effect=OSError("database down"))
        update = failing.update
        failing.update = lambda attempt: (_ for _ in ()).throw(OSError("database down")) if attempt.status == "failed" else update(attempt)
        self.attempts = failing
        with self.assertLogs(investigations.logger, "ERROR") as logs:
            response = self.post()
            self.assertEqual(response.status_code, 202)
            self.idle()
        self.assertIn("OSError", logs.output[0])
        self.assertNotIn("database down", logs.output[0])  # the type only
        self.attempts = InMemoryAttemptStore()
        self.provider = ScriptedToolLoopProvider(reads_then_submits(grounded()))
        self.assertEqual(self.investigate()["status"], "completed")


class ProviderConfigTests(unittest.TestCase):
    """The real mode and provider dependencies: read from the environment."""

    def setUp(self):
        self.store = InMemoryTraceStore(content_hash)
        self.store.insert_spans(stored_trace())
        self.attempts = InMemoryAttemptStore()
        app.dependency_overrides[get_trace_store] = lambda: self.store
        app.dependency_overrides[get_attempt_store] = lambda: self.attempts
        user = make_user(project_id=DEFAULT_PROJECT_ID)
        app.dependency_overrides[current_user] = lambda: user
        self.addCleanup(app.dependency_overrides.clear)
        self.addCleanup(lambda: app.state._state.pop("investigator_provider", None))
        app.state._state.pop("investigator_provider", None)
        self.client = TestClient(app)

    def finished(self, response):
        self.assertEqual(response.status_code, 202, response.text)
        self.assertTrue(investigations.RUNNING.acquire(timeout=10))
        investigations.RUNNING.release()
        return self.client.get(f"{ATTEMPTS}/{response.json()['attempt_id']}").json()

    def test_the_default_is_the_agent_loop_with_a_scripted_reader_that_abstains(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            body = self.finished(self.client.post(BASE))
            steps = self.client.get(f"{ATTEMPTS}/{body['attempt_id']}/steps").json()["steps"]
            named = self.client.get("/api/v1/projects/default/investigator").json()
        self.assertEqual((body["mode"], body["provider"]["kind"], body["status"], body["outcome"]), ("bounded_read_only", "scripted", "completed", "insufficient_evidence"))
        self.assertEqual((body["limitations"], body["findings"], body["turns"], body["tool_calls"]), ([NO_MODEL], [], 3, 2))
        self.assertEqual(
            [(step["kind"], step["tool"]) for step in steps],
            [("model_turn", None), ("tool_call", "list_spans"), ("model_turn", None), ("tool_call", "get_span"),
             ("model_turn", None), ("tool_call", "submit_findings")],
        )
        self.assertEqual(steps[1]["args"]["status"], "ERROR")
        self.assertEqual(named, {"kind": "scripted", "name": "stub-scripted-loop", "model_id": "scripted-1", "region": None})

    def test_bedrock_is_the_converse_tool_loop_adapter(self):
        from agent_debugger_api.investigator import bedrock_converse

        answer = {
            "output": {"message": {"role": "assistant", "content": [
                {"toolUse": {"toolUseId": "s", "name": "submit_findings", "input": output_dict()}}
            ]}},
            "stopReason": "tool_use",
            "usage": {"inputTokens": 900, "outputTokens": 40, "cacheReadInputTokens": 0, "cacheWriteInputTokens": 800},
        }
        client = mock.Mock()
        client.converse.return_value = answer
        env = {"INVESTIGATOR_PROVIDER": "bedrock", "AWS_REGION": "us-west-2"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(bedrock_converse, "make_client", return_value=client):
            named = self.client.get("/api/v1/projects/default/investigator")
            body = self.finished(self.client.post(BASE))
        self.assertEqual(
            named.json(),
            {"kind": "bedrock", "name": "bedrock", "model_id": bedrock_converse.DEFAULT_MODEL_ID, "region": "us-west-2"},
        )
        self.assertEqual((body["status"], body["outcome"]), ("completed", "no_issue_found"))
        self.assertEqual((body["provider"]["kind"], body["input_tokens"], body["cache_write_tokens"]), ("bedrock", 900, 800))
        client.converse.assert_called_once()

    def test_a_bedrock_client_that_cannot_be_built_is_503_provider_not_configured(self):
        from agent_debugger_api.investigator import bedrock_converse

        with mock.patch.dict(os.environ, {"INVESTIGATOR_PROVIDER": "bedrock"}, clear=True), mock.patch.object(
            bedrock_converse, "make_client", side_effect=ValueError("secret-setting-value")
        ):
            response = self.client.post(BASE)
        self.assertEqual(response.status_code, 503)
        self.assertIn("provider not configured", response.json()["detail"])
        self.assertNotIn("secret-setting-value", response.text)
        self.assertEqual(self.attempts.history, [])

    def test_an_investigation_waits_for_a_warm_up_before_its_loop_starts(self):
        order = []
        gate = mock.Mock()
        gate.wait.side_effect = lambda: order.append("wait")
        engine = mock.Mock()
        engine.run.side_effect = lambda attempt: order.append("run")
        self.assertTrue(investigations.RUNNING.acquire(blocking=False))
        investigations._work(engine, object(), gate)
        self.assertEqual(order, ["wait", "run"])
        self.assertTrue(investigations.RUNNING.acquire(blocking=False))  # the slot was freed
        investigations.RUNNING.release()

    def test_the_gate_of_the_app_is_handed_to_the_worker(self):
        gate = mock.Mock()
        app.state.investigator_warm_up = gate
        self.addCleanup(lambda: app.state._state.pop("investigator_warm_up", None))
        body = self.finished(self.client.post(BASE))
        self.assertEqual(body["status"], "completed")
        gate.wait.assert_called_once_with()

    def test_a_bad_provider_or_mode_is_503_without_echoing_it(self):
        for setting in ("INVESTIGATOR_PROVIDER", "INVESTIGATOR_MODE"):
            with self.subTest(setting), mock.patch.dict(os.environ, {setting: "secret-setting-value"}, clear=True):
                app.state._state.pop("investigator_provider", None)
                response = self.client.post(BASE)
                self.assertEqual(response.status_code, 503)
                self.assertNotIn("secret-setting-value", response.text)
        self.assertEqual(self.attempts.history, [])

    def test_single_mode_names_its_own_provider(self):
        with mock.patch.dict(os.environ, {"INVESTIGATOR_MODE": "single"}, clear=True):
            scripted = self.client.get("/api/v1/projects/default/investigator").json()
        self.assertEqual(scripted, {"kind": "scripted", "name": "stub-scripted", "model_id": "scripted-1", "region": None})
        env = {"INVESTIGATOR_MODE": "single", "INVESTIGATOR_PROVIDER": "bedrock", "BEDROCK_MODEL_ID": "m", "AWS_REGION": "eu-west-1"}
        with mock.patch.dict(os.environ, env, clear=True):
            app.state._state.pop("investigator_provider", None)
            body = self.client.get("/api/v1/projects/default/investigator").json()
        self.assertEqual(body, {"kind": "bedrock", "name": "bedrock", "model_id": "m", "region": "eu-west-1"})

    def test_the_provider_is_rebuilt_when_the_mode_changes(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            agent = self.client.get("/api/v1/projects/default/investigator").json()
        with mock.patch.dict(os.environ, {"INVESTIGATOR_MODE": "single"}, clear=True):
            single = self.client.get("/api/v1/projects/default/investigator").json()
        self.assertEqual((agent["name"], single["name"]), ("stub-scripted-loop", "stub-scripted"))


class SingleModeTests(RouteCase):
    """INVESTIGATOR_MODE=single: the one-call path, still reachable through the same routes."""

    mode = "single"

    def setUp(self):
        super().setUp()
        self.provider = ScriptedProvider([output_dict(grounded())], repeat_last=True)

    def test_post_answers_202_and_the_attempt_is_already_finished(self):
        response = self.post()
        self.assertEqual(response.status_code, 202)
        body = self.client.get(f"{ATTEMPTS}/{response.json()['attempt_id']}").json()
        self.assertEqual((body["mode"], body["status"], body["outcome"], body["provider_calls"]), ("direct", "completed", "findings", 1))
        self.assertEqual(body["provider"], {"kind": "scripted", "name": "stub-scripted", "model_id": "scripted-1", "region": None})
        status_ref, payload_ref = body["findings"][0]["evidence"]
        self.assertEqual((status_ref["span_id"], status_ref["field"], status_ref["cited_value"]), (sid(RESERVE), "status_code", "ERROR"))
        self.assertEqual((payload_ref["field"], payload_ref["quote"]), ("input_payload", QUOTE))
        self.assertIn(QUOTE, payload_ref["cited_value"])  # the analyzed value, as grounding checked it
        self.assertNotIn("snapshot_json", body)
        self.assertEqual(len(body["snapshot_hash"]), 64)
        self.assertEqual(self.client.get(BASE + "/latest").json(), body)
        self.assertEqual(self.client.get(f"{ATTEMPTS}/{body['attempt_id']}/steps").json()["steps"], [])

    def test_a_fabricated_span_is_reported_as_a_rejection_code(self):
        self.provider = ScriptedProvider([output_dict(finding(suspicious_span_id=sid(99), evidence=[evidence(99)]))])
        body = self.client.get(f"{ATTEMPTS}/{self.post().json()['attempt_id']}").json()
        self.assertEqual((body["status"], body["outcome"], body["findings"]), ("completed", "insufficient_evidence", []))
        self.assertEqual((body["rejected"], body["candidate_count"]), ([{"candidate_index": 0, "code": "unknown_span"}], 1))

    def test_bedrock_attempts_name_the_provider_model_and_region(self):
        client = mock.Mock()
        client.converse.side_effect = ClientError({"Error": {"Code": "ThrottlingException", "Message": SECRET}}, "Converse")
        self.provider = BedrockProvider("us.example.model-v1:0", "us-east-1", client=client)
        response = self.client.get(f"{ATTEMPTS}/{self.post().json()['attempt_id']}")
        body = response.json()
        self.assertEqual(body["provider"], {"kind": "bedrock", "name": "bedrock", "model_id": "us.example.model-v1:0", "region": "us-east-1"})
        self.assertEqual((body["status"], body["failure_code"], body["failure_detail"], body["provider_calls"]), ("failed", "provider_error", "rate_limited", 2))
        self.assertNotIn("sk-synthetic", response.text)

    def test_the_caps_and_the_slot_apply_here_too(self):
        self.assertTrue(investigations.RUNNING.acquire(blocking=False))
        try:
            response = self.post()
        finally:
            investigations.RUNNING.release()
        self.assertEqual((response.status_code, response.json()["detail"]["reason"]), (429, "busy"))
        self.assertEqual(self.provider.requests, [])
        with mock.patch.dict(os.environ, {"INVESTIGATOR_DAILY_USER_LIMIT": "1"}):
            self.assertEqual(self.post().status_code, 202)
            self.assertEqual(self.post().json()["detail"]["reason"], "user_daily_limit")

    def test_the_slot_is_released_when_the_engine_raises(self):
        with mock.patch.object(investigations.Investigator, "investigate", side_effect=RuntimeError("engine bug")):
            with self.assertRaises(RuntimeError):
                self.post()
        self.assertEqual(self.post().status_code, 202)


class SameTickTests(unittest.TestCase):
    def test_attempts_created_in_the_same_clock_tick_list_in_creation_order(self):
        from uuid import UUID

        store = InMemoryAttemptStore()
        # IDs chosen so that sorting by ID would put the second attempt first.
        ids = [UUID("ffffffff-ffff-4fff-8fff-ffffffffffff"), UUID("00000000-0000-4000-8000-000000000000")]
        for attempt_id in ids:
            store.create(AnalysisAttempt(attempt_id=attempt_id, project_id=DEFAULT_PROJECT_ID, trace_id=TRACE_1,
                                         provider_name="stub-scripted", model_id="scripted-1", prompt_version="v", created_at=5))
        self.assertEqual([a.attempt_id for a in store.list_for_trace(DEFAULT_PROJECT_ID, TRACE_1)], ids)


if __name__ == "__main__":
    unittest.main()
