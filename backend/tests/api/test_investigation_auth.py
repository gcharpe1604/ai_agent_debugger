"""Who can investigate what: the investigation routes behind the real current_user, with attempts in PostgreSQL.

Users are registered through the API and carry their own session cookie. The
attempt store is the real PostgresAttemptStore on the scratch database, bound
to the logged-in user as in production. The trace store is in memory and a
scripted provider plays the model; no model is called.
"""

import os
import time
from unittest import mock

from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import select

from agent_debugger_api.api.routes import investigations
from agent_debugger_api.api.routes.durable_runs import get_trace_store
from agent_debugger_api.api.routes.investigations import (
    get_attempt_store,
    get_investigator_provider,
    get_mode,
)
from agent_debugger_api.auth.deps import current_user
from agent_debugger_api.contracts.fakes import InMemoryTraceStore
from agent_debugger_api.db.deps import get_db
from agent_debugger_api.db.models import User
from agent_debugger_api.investigator import attempt_store_pg
from agent_debugger_api.investigator.attempt_store_pg import PostgresAttemptStore
from agent_debugger_api.investigator.provider import ScriptedToolLoopProvider
from agent_debugger_api.main import app
from agent_debugger_api.trace_writer.content_hash import content_hash
from tests.contracts.factories import TRACE_1
from tests.investigator.factories import (
    RESERVE,
    evidence,
    failed_tool_trace,
    finding,
    output_dict,
    sid,
)
from tests.investigator.test_attempt_store_pg import attempt_record
from tests.investigator.test_engine_agent import fetch
from tests.investigator.test_loop import submit, turn
from tests.postgres.harness import PostgresTestCase

PROJECT = "/api/v1/projects/default"
BASE = f"{PROJECT}/runs/{TRACE_1}/investigations"
ATTEMPTS = "/api/v1/investigations"
QUOTE = '"quantity":0'
UNQUOTED = "reserve_inventory"  # read by get_span, never quoted by the finding


def script():
    grounded = finding(evidence=[evidence(RESERVE), evidence(RESERVE, "input_payload", quote=QUOTE)])
    return [turn(fetch("g", RESERVE)), submit(output_dict(grounded))]


class InvestigationAuthorizationTests(PostgresTestCase):
    def setUp(self):
        super().setUp()
        sessions = self.sessions

        async def test_db():
            async with sessions() as session:
                yield session

        def attempt_store(user: User = Depends(current_user)):
            return PostgresAttemptStore(user.id, user.project_id, sessions)

        self.store = InMemoryTraceStore(content_hash)
        self.provider = ScriptedToolLoopProvider(script())
        app.dependency_overrides[get_db] = test_db
        app.dependency_overrides[get_trace_store] = lambda: self.store
        app.dependency_overrides[get_attempt_store] = attempt_store
        app.dependency_overrides[get_investigator_provider] = lambda: self.provider
        app.dependency_overrides[get_mode] = lambda: "agent"
        self.addCleanup(app.dependency_overrides.clear)
        self.addCleanup(self.idle)
        self.owner, self.owner_id, self.owner_project = self.account("ada@example.com")
        self.other, self.other_id, self.other_project = self.account("grace@example.com")
        self.anonymous = TestClient(app)
        # The trace belongs to the owner's project only.
        self.store.insert_spans(
            [record.model_copy(update={"project_id": self.owner_project}) for record in failed_tool_trace()]
        )

    def account(self, email):
        client = TestClient(app)
        response = client.post(
            "/api/v1/auth/register",
            json={"name": email.split("@")[0], "email": email, "password": "correct horse battery"},
        )
        self.assertEqual(response.status_code, 201)
        user_id, project = self.run_db(
            lambda s: s.execute(select(User.id, User.project_id).where(User.email == email))
        ).one()
        return client, user_id, project

    def idle(self):
        self.assertTrue(investigations.RUNNING.acquire(timeout=20), "an investigation never finished")
        investigations.RUNNING.release()

    def investigate(self, client):
        response = client.post(BASE)
        self.assertEqual(response.status_code, 202, response.text)
        self.idle()
        return response.json()["attempt_id"]

    def attempts_in_database(self):
        return self.sql("SELECT count(*) FROM investigation_attempts")[0][0]

    def test_without_a_session_every_route_is_401_and_nothing_runs(self):
        attempt_id = self.investigate(self.owner)
        requests = len(self.provider.requests)
        for response in (
            self.anonymous.post(BASE),
            self.anonymous.get(BASE + "/latest"),
            self.anonymous.get(f"{ATTEMPTS}/{attempt_id}"),
            self.anonymous.get(f"{ATTEMPTS}/{attempt_id}/steps"),
            self.anonymous.get(PROJECT + "/investigator"),
            # 401 comes before the project check, as on the read API.
            self.anonymous.post(f"/api/v1/projects/other/runs/{TRACE_1}/investigations"),
        ):
            self.assertEqual(response.status_code, 401)
            self.assertNotIn(attempt_id, response.text)
        self.assertEqual((len(self.provider.requests), self.attempts_in_database()), (requests, 1))

    def test_the_owner_starts_an_attempt_and_reads_it_three_ways(self):
        attempt_id = self.investigate(self.owner)
        by_id = self.owner.get(f"{ATTEMPTS}/{attempt_id}")
        self.assertEqual(by_id.status_code, 200)
        body = by_id.json()
        self.assertEqual((body["project"], body["trace_id"], body["status"], body["outcome"]), ("default", TRACE_1, "completed", "findings"))
        self.assertEqual((body["turns"], body["tool_calls"], body["forced_submit"]), (2, 1, False))
        (kept,) = body["findings"]
        self.assertEqual((kept["suspicious_span_id"], kept["suspicious_span_name"]), (sid(RESERVE), "span-5"))
        self.assertEqual([(ref["field"], ref["quote"], ref["span_name"]) for ref in kept["evidence"]],
                         [("status_code", None, "span-5"), ("input_payload", QUOTE, "span-5")])
        self.assertEqual(self.owner.get(BASE + "/latest").json(), body)
        steps = self.owner.get(f"{ATTEMPTS}/{attempt_id}/steps").json()["steps"]
        self.assertEqual([(step["kind"], step["tool"]) for step in steps],
                         [("model_turn", None), ("tool_call", "get_span"), ("model_turn", None), ("tool_call", "submit_findings")])
        self.assertEqual(self.owner.get(PROJECT + "/investigator").status_code, 200)

    def test_the_attempt_and_its_ledger_are_stored_under_the_owner(self):
        attempt_id = self.investigate(self.owner)
        ((user_id, project_id, status),) = self.sql("SELECT user_id, project_id, status FROM investigation_attempts")
        self.assertEqual((user_id, project_id, status), (self.owner_id, self.owner_project, "completed"))
        ledger = [row[0] for row in self.sql("SELECT text FROM investigation_ledger")]
        self.assertTrue(any(UNQUOTED in text for text in ledger))  # kept in the database for re-checking
        for path in (f"{ATTEMPTS}/{attempt_id}", f"{ATTEMPTS}/{attempt_id}/steps", BASE + "/latest"):
            self.assertNotIn(UNQUOTED, self.owner.get(path).text)  # and never returned

    def test_another_users_trace_is_404_and_the_provider_is_not_called(self):
        response = self.other.post(BASE)
        self.assertEqual(response.status_code, 404)
        # The same answer as for a trace that does not exist.
        missing = self.other.post(f"{PROJECT}/runs/{'2' * 32}/investigations")
        self.assertEqual((missing.status_code, missing.json()), (404, response.json()))
        self.assertEqual((self.provider.requests, self.attempts_in_database()), ([], 0))

    def test_another_users_attempt_is_404_on_latest_by_id_and_for_its_steps(self):
        attempt_id = self.investigate(self.owner)
        from uuid import uuid4

        unknown = self.other.get(f"{ATTEMPTS}/{uuid4()}")
        self.assertEqual(unknown.status_code, 404)
        for path in (f"{ATTEMPTS}/{attempt_id}", f"{ATTEMPTS}/{attempt_id}/steps"):
            response = self.other.get(path)
            # The same answer as for an attempt that does not exist.
            self.assertEqual((response.status_code, response.json()), (404, unknown.json()))
        latest = self.other.get(BASE + "/latest")
        self.assertEqual(latest.status_code, 404)
        self.assertNotIn(attempt_id, latest.text)
        self.assertEqual(self.owner.get(f"{ATTEMPTS}/{attempt_id}").status_code, 200)

    def test_a_project_other_than_default_is_404_for_a_logged_in_user(self):
        self.assertEqual(self.owner.post(f"/api/v1/projects/local/runs/{TRACE_1}/investigations").status_code, 404)
        self.assertEqual(self.owner.get(f"/api/v1/projects/local/runs/{TRACE_1}/investigations/latest").status_code, 404)
        self.assertEqual(self.owner.get("/api/v1/projects/local/investigator").status_code, 404)
        self.assertEqual(self.provider.requests, [])

    def test_the_user_limit_is_per_user_and_the_global_limit_counts_everyone(self):
        # The other user gets the same trace in their own project.
        self.store.insert_spans(
            [record.model_copy(update={"project_id": self.other_project}) for record in failed_tool_trace()]
        )
        with mock.patch.dict(os.environ, {"INVESTIGATOR_DAILY_USER_LIMIT": "1", "INVESTIGATOR_DAILY_GLOBAL_LIMIT": "3"}):
            self.investigate(self.owner)
            refused = self.owner.post(BASE)
            self.assertEqual((refused.status_code, refused.json()["detail"]["reason"]), (429, "user_daily_limit"))
            self.provider = ScriptedToolLoopProvider(script())
            self.investigate(self.other)  # the owner's attempt does not count against this user
            self.assertEqual(self.attempts_in_database(), 2)
        with mock.patch.dict(os.environ, {"INVESTIGATOR_DAILY_USER_LIMIT": "5", "INVESTIGATOR_DAILY_GLOBAL_LIMIT": "2"}):
            refused = self.other.post(BASE)
            self.assertEqual((refused.status_code, refused.json()["detail"]), (429, {
                "reason": "global_daily_limit", "limit": 2, "message": investigations.REFUSALS["global_daily_limit"]}))
        self.assertEqual(self.attempts_in_database(), 2)

    def test_an_attempt_older_than_24_hours_does_not_count(self):
        self.investigate(self.owner)
        self.sql("UPDATE investigation_attempts SET created_at = created_at - :day", day=investigations.DAY_NS + 60 * 10**9)
        with mock.patch.dict(os.environ, {"INVESTIGATOR_DAILY_USER_LIMIT": "1"}):
            self.provider = ScriptedToolLoopProvider(script())
            self.investigate(self.owner)
            self.assertEqual(self.owner.post(BASE).json()["detail"]["reason"], "user_daily_limit")

    def test_a_restart_fails_open_attempts_and_they_do_not_count_against_the_caps(self):
        store = PostgresAttemptStore(self.owner_id, self.owner_project, self.sessions)
        queued = attempt_record(project_id=self.owner_project, created_at=time.time_ns())
        running = attempt_record(project_id=self.owner_project, created_at=time.time_ns())
        for attempt in (queued, running):
            store.create(attempt)
        store.update(running.model_copy(update={"status": "running", "started_at": time.time_ns()}))
        self.assertEqual(self.owner.get(f"{ATTEMPTS}/{running.attempt_id}").json()["status"], "running")
        # The app starts again: its startup runs the sweep on the database.
        with (
            mock.patch.object(attempt_store_pg, "default_sessions", lambda: self.sessions),
            self.assertLogs("agent_debugger_api.main", "WARNING") as logs,
        ):
            with TestClient(app):
                pass
        self.assertEqual([record.getMessage() for record in logs.records],
                         ["investigation startup sweep: 2 interrupted attempt(s) marked failed"])
        for attempt in (queued, running):
            body = self.owner.get(f"{ATTEMPTS}/{attempt.attempt_id}").json()
            self.assertEqual((body["status"], body["failure_code"], body["outcome"], body["findings"]),
                             ("failed", "interrupted", None, []))
            self.assertIsNotNone(body["finished_at"])
        self.assertEqual(self.owner.get(BASE + "/latest").json()["failure_code"], "interrupted")
        with mock.patch.dict(os.environ, {"INVESTIGATOR_DAILY_USER_LIMIT": "1", "INVESTIGATOR_DAILY_GLOBAL_LIMIT": "1"}):
            self.investigate(self.owner)  # the two interrupted attempts used up neither limit
            refused = self.owner.post(BASE)
            self.assertEqual((refused.status_code, refused.json()["detail"]["reason"]), (429, "user_daily_limit"))
        self.assertEqual(self.attempts_in_database(), 3)

    def test_deleting_the_account_deletes_its_attempts(self):
        self.investigate(self.owner)
        self.sql("DELETE FROM users WHERE id = :id", id=self.owner_id)
        for table in ("investigation_attempts", "investigation_steps", "investigation_ledger", "investigation_findings"):
            self.assertEqual(self.sql(f"SELECT count(*) FROM {table}")[0][0], 0, table)
