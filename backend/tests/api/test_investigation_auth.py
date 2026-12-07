"""Who can investigate what: the investigation routes behind the real current_user, against PostgreSQL.

Users are registered through the API and carry their own session cookie. The
trace store, attempt store and provider are in-memory; no model is called.
"""

from fastapi.testclient import TestClient
from sqlalchemy import select

from agent_debugger_api.api.routes.durable_runs import get_trace_store
from agent_debugger_api.api.routes.investigations import (
    get_attempt_store,
    get_investigator_provider,
)
from agent_debugger_api.contracts.fakes import InMemoryTraceStore
from agent_debugger_api.db.deps import get_db
from agent_debugger_api.db.models import User
from agent_debugger_api.investigator.attempts import InMemoryAttemptStore
from agent_debugger_api.investigator.provider import ScriptedProvider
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
from tests.postgres.harness import PostgresTestCase

PROJECT = "/api/v1/projects/default"
BASE = f"{PROJECT}/runs/{TRACE_1}/investigations"


class InvestigationAuthorizationTests(PostgresTestCase):
    def setUp(self):
        super().setUp()
        sessions = self.sessions

        async def test_db():
            async with sessions() as session:
                yield session

        self.store = InMemoryTraceStore(content_hash)
        self.attempts = InMemoryAttemptStore()
        grounded = finding(evidence=[evidence(RESERVE), evidence(RESERVE, "input_payload", quote='"quantity":0')])
        self.provider = ScriptedProvider([output_dict(grounded)], repeat_last=True)
        app.dependency_overrides[get_db] = test_db
        app.dependency_overrides[get_trace_store] = lambda: self.store
        app.dependency_overrides[get_attempt_store] = lambda: self.attempts
        app.dependency_overrides[get_investigator_provider] = lambda: self.provider
        self.addCleanup(app.dependency_overrides.clear)
        self.owner, self.owner_project = self.account("ada@example.com")
        self.other, self.other_project = self.account("grace@example.com")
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
        return client, self.run_db(lambda s: s.scalar(select(User.project_id).where(User.email == email)))

    def test_without_a_session_every_route_is_401_and_nothing_runs(self):
        self.assertEqual(self.anonymous.post(BASE).status_code, 401)
        self.assertEqual(self.anonymous.get(BASE + "/latest").status_code, 401)
        self.assertEqual(self.anonymous.get(PROJECT + "/investigator").status_code, 401)
        # 401 comes before the project check, as on the read API.
        self.assertEqual(self.anonymous.post(f"/api/v1/projects/other/runs/{TRACE_1}/investigations").status_code, 401)
        self.assertEqual(self.provider.requests, [])
        self.assertEqual(self.attempts.list_for_trace(self.owner_project, TRACE_1), [])

    def test_the_owner_gets_the_attempt_from_post_and_from_latest(self):
        response = self.owner.post(BASE)
        self.assertEqual(response.status_code, 201)
        body = response.json()
        self.assertEqual((body["project"], body["trace_id"], body["status"], body["outcome"]), ("default", TRACE_1, "completed", "findings"))
        self.assertEqual(body["findings"][0]["suspicious_span_id"], sid(RESERVE))
        latest = self.owner.get(BASE + "/latest")
        self.assertEqual(latest.status_code, 200)
        self.assertEqual(latest.json()["attempt_id"], body["attempt_id"])
        (stored,) = self.attempts.list_for_trace(self.owner_project, TRACE_1)
        self.assertEqual(str(stored.attempt_id), body["attempt_id"])
        self.assertEqual(self.owner.get(PROJECT + "/investigator").status_code, 200)

    def test_another_users_trace_is_404_and_the_provider_is_not_called(self):
        response = self.other.post(BASE)
        self.assertEqual(response.status_code, 404)
        # The same answer as for a trace that does not exist.
        missing = self.other.post(f"{PROJECT}/runs/{'2' * 32}/investigations")
        self.assertEqual((missing.status_code, missing.json()), (404, response.json()))
        self.assertEqual(self.provider.requests, [])
        self.assertEqual(self.attempts.list_for_trace(self.other_project, TRACE_1), [])
        self.assertEqual(self.attempts.list_for_trace(self.owner_project, TRACE_1), [])

    def test_another_users_attempt_is_404_on_latest(self):
        self.assertEqual(self.owner.post(BASE).status_code, 201)
        response = self.other.get(BASE + "/latest")
        self.assertEqual(response.status_code, 404)
        self.assertNotIn("attempt_id", response.json())
        self.assertEqual(self.owner.get(BASE + "/latest").status_code, 200)

    def test_a_project_other_than_default_is_404_for_a_logged_in_user(self):
        self.assertEqual(self.owner.post(f"/api/v1/projects/local/runs/{TRACE_1}/investigations").status_code, 404)
        self.assertEqual(self.owner.get(f"/api/v1/projects/local/runs/{TRACE_1}/investigations/latest").status_code, 404)
        self.assertEqual(self.owner.get("/api/v1/projects/local/investigator").status_code, 404)
        self.assertEqual(self.provider.requests, [])
