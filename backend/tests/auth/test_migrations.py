"""The Alembic migrations and the SQLAlchemy models describe the same schema."""

import asyncio

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from agent_debugger_api.db import models  # noqa: F401  (registers the tables)
from agent_debugger_api.db.base import Base
from tests.postgres.harness import PostgresTestCase, alembic_config


HEAD = "0003_attempt_trimmed_fields"
INVESTIGATION_TABLES = (
    "investigation_attempts",
    "investigation_steps",
    "investigation_ledger",
    "investigation_findings",
    "investigation_rejections",
)


class MigrationTests(PostgresTestCase):
    def run_sync(self, work):
        async def go():
            engine = create_async_engine(self.database_url, poolclass=NullPool)
            try:
                async with engine.connect() as connection:
                    return await connection.run_sync(work)
            finally:
                await engine.dispose()

        return asyncio.run(go())

    def test_migrated_schema_matches_the_models(self):
        diff = self.run_sync(lambda connection: compare_metadata(MigrationContext.configure(connection), Base.metadata))
        self.assertEqual(diff, [])

    def test_users_constraints_are_named(self):
        rows = self.sql(
            "SELECT conname FROM pg_constraint WHERE conrelid = 'users'::regclass AND contype = 'u' ORDER BY conname"
        )
        self.assertEqual([row[0] for row in rows], ["uq_users_email", "uq_users_key_hash", "uq_users_project_id"])

    def test_downgrade_drops_users_and_upgrade_restores_it(self):
        config = alembic_config(self.database_url)
        command.downgrade(config, "base")
        self.assertEqual(self.sql("SELECT to_regclass('users')")[0][0], None)
        self.assertEqual(self.existing(INVESTIGATION_TABLES), [])
        command.upgrade(config, "head")
        self.assertEqual(self.sql("SELECT to_regclass('users')")[0][0], "users")
        self.assertEqual(self.sql("SELECT version_num FROM alembic_version")[0][0], HEAD)

    def existing(self, tables):
        return [table for table in tables if self.sql("SELECT to_regclass(:name)", name=table)[0][0] is not None]

    def test_head_has_the_investigation_tables(self):
        self.assertEqual(self.sql("SELECT version_num FROM alembic_version")[0][0], HEAD)
        self.assertEqual(self.existing(INVESTIGATION_TABLES), list(INVESTIGATION_TABLES))

    def test_one_step_down_drops_the_investigation_tables_and_keeps_users(self):
        config = alembic_config(self.database_url)
        self.addCleanup(command.upgrade, config, "head")
        command.downgrade(config, "0001_create_users")
        self.assertEqual(self.existing(INVESTIGATION_TABLES), [])
        self.assertEqual(self.sql("SELECT to_regclass('users')")[0][0], "users")
        self.assertEqual(self.sql("SELECT version_num FROM alembic_version")[0][0], "0001_create_users")
        command.upgrade(config, "head")
        self.assertEqual(self.existing(INVESTIGATION_TABLES), list(INVESTIGATION_TABLES))
        diff = self.run_sync(lambda connection: compare_metadata(MigrationContext.configure(connection), Base.metadata))
        self.assertEqual(diff, [])

    def test_every_investigation_foreign_key_cascades(self):
        rows = self.sql(
            "SELECT conrelid::regclass::text, confrelid::regclass::text, confdeltype::text FROM pg_constraint "
            "WHERE contype = 'f' ORDER BY 1"
        )
        self.assertEqual(
            [tuple(row) for row in rows],
            [
                ("investigation_attempts", "users", "c"),
                ("investigation_findings", "investigation_attempts", "c"),
                ("investigation_ledger", "investigation_attempts", "c"),
                ("investigation_rejections", "investigation_attempts", "c"),
                ("investigation_steps", "investigation_attempts", "c"),
            ],
        )

    def test_the_columns_of_the_spec_are_there(self):
        def columns(table):
            rows = self.sql(
                "SELECT column_name FROM information_schema.columns WHERE table_name = :t ORDER BY ordinal_position", t=table
            )
            return [row[0] for row in rows]

        # `investigator-agent.md` §11, in its order; then the columns added to it (see db/models.py).
        self.assertEqual(
            columns("investigation_attempts"),
            ["id", "user_id", "project_id", "trace_id", "status", "outcome", "failure_code", "failure_detail",
             "provider", "model_id", "prompt_version", "turns", "tool_calls", "input_tokens", "output_tokens",
             "cache_read_tokens", "cache_write_tokens", "latency_ms", "forced_submit", "grammar_cold",
             "created_at", "started_at", "finished_at", "forced_reason", "limitations", "trimmed_fields"],
        )
        self.assertEqual(
            columns("investigation_steps"),
            ["attempt_id", "step_no", "kind", "tool", "args_json", "stop_reason", "result_chars", "is_error", "latency_ms"],
        )
        self.assertEqual(
            columns("investigation_ledger"),
            ["attempt_id", "step_no", "call_id", "span_id", "chunk_id", "field", "offset_start", "offset_end", "text",
             "sha256", "content_hash", "key", "event_index"],
        )
        self.assertEqual(
            columns("investigation_findings"),
            ["attempt_id", "idx", "category", "claim_type", "priority", "suspicious_span_id", "explanation", "evidence",
             "reference_evidence", "relations", "limitations"],
        )
        self.assertEqual(columns("investigation_rejections"), ["attempt_id", "candidate_idx", "code"])

    def test_an_unknown_status_is_refused_by_the_database(self):
        from sqlalchemy.exc import IntegrityError

        self.sql(
            "INSERT INTO users (id, email, name, password_hash, project_id, key_prefix, key_hash) VALUES "
            "('00000000-0000-4000-8000-0000000000aa', 'm@example.com', 'n', 'x', '00000000-0000-4000-8000-0000000000ab', 'p', 'h')"
        )
        self.addCleanup(self.sql, "TRUNCATE users CASCADE")
        insert = (
            "INSERT INTO investigation_attempts (id, user_id, project_id, trace_id, status, provider, model_id, "
            "prompt_version, created_at) VALUES (:id, '00000000-0000-4000-8000-0000000000aa', "
            "'00000000-0000-4000-8000-0000000000ab', 't', :status, 'p', 'm', 'v', 1)"
        )
        self.sql(insert, id="00000000-0000-4000-8000-0000000000b1", status="queued")
        with self.assertRaises(IntegrityError):
            self.sql(insert, id="00000000-0000-4000-8000-0000000000b2", status="pending")

    def setUp(self):
        pass  # not PostgresTestCase.setUp: it truncates `users`, which the downgrade test drops for a moment
