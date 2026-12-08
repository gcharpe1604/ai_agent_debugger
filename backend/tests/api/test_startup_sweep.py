"""API startup: investigations left queued or running are failed `interrupted` (main.py).

The UPDATE itself is tested on PostgreSQL in tests/investigator/test_attempt_store_pg.py
(StartupSweepTests) and, through a started app, in test_investigation_auth.py. Here the
store call is replaced, so these run without a database: what is logged, and that a sweep
that cannot run never stops the app from starting.
"""

import asyncio
import logging
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from agent_debugger_api import main
from agent_debugger_api.investigator import attempt_store_pg

LOGGER = "agent_debugger_api.main"
SECRET = "postgresql+asyncpg://user:hunter2@db.internal/app"


def sweep_returning(count):
    return mock.patch.object(attempt_store_pg, "fail_interrupted", mock.AsyncMock(return_value=count))


class StartupSweepLoggingTests(unittest.TestCase):
    def test_interrupted_attempts_are_logged_with_their_count_as_a_warning(self):
        with sweep_returning(3) as sweep, self.assertLogs(LOGGER, logging.INFO) as logs:
            self.assertEqual(asyncio.run(main.fail_interrupted_investigations()), 3)
        sweep.assert_awaited_once_with()
        (record,) = logs.records
        self.assertEqual(
            (record.levelno, record.getMessage()),
            (logging.WARNING, "investigation startup sweep: 3 interrupted attempt(s) marked failed"),
        )

    def test_a_sweep_that_found_nothing_is_logged_with_count_0_at_info(self):
        with sweep_returning(0), self.assertLogs(LOGGER, logging.INFO) as logs:
            self.assertEqual(asyncio.run(main.fail_interrupted_investigations()), 0)
        (record,) = logs.records
        self.assertEqual(
            (record.levelno, record.getMessage()),
            (logging.INFO, "investigation startup sweep: 0 interrupted attempt(s) marked failed"),
        )

    def test_a_database_failure_is_a_warning_with_the_error_type_only(self):
        failing = mock.AsyncMock(side_effect=OSError(SECRET))
        with mock.patch.object(attempt_store_pg, "fail_interrupted", failing), self.assertLogs(LOGGER, logging.INFO) as logs:
            self.assertIsNone(asyncio.run(main.fail_interrupted_investigations()))
        (record,) = logs.records
        self.assertEqual(
            (record.levelno, record.getMessage()), (logging.WARNING, "investigation startup sweep skipped: OSError")
        )
        self.assertNotIn("hunter2", "".join(logs.output))

    def test_a_sweep_that_hangs_is_given_up_after_the_timeout(self):
        async def hang():
            await asyncio.sleep(30)

        with (
            mock.patch.object(attempt_store_pg, "fail_interrupted", hang),
            mock.patch.object(main, "SWEEP_TIMEOUT_S", 0.05),
            self.assertLogs(LOGGER, logging.WARNING) as logs,
        ):
            self.assertIsNone(asyncio.run(main.fail_interrupted_investigations()))
        self.assertIn("skipped: TimeoutError", logs.output[0])


class AppStartupTests(unittest.TestCase):
    """`with TestClient(app)` runs the app's startup and shutdown."""

    def test_starting_the_app_runs_the_sweep_once_before_it_serves(self):
        with sweep_returning(1) as sweep, self.assertLogs(LOGGER, logging.WARNING):
            with TestClient(main.app) as client:
                sweep.assert_awaited_once_with()
                self.assertEqual(client.get("/openapi.json").status_code, 200)
            sweep.assert_awaited_once_with()  # not again on shutdown

    def test_the_app_starts_when_the_sweep_cannot_run(self):
        failing = mock.AsyncMock(side_effect=OSError(SECRET))
        with mock.patch.object(attempt_store_pg, "fail_interrupted", failing), self.assertLogs(LOGGER, logging.WARNING):
            with TestClient(main.app) as client:
                self.assertEqual(client.get("/openapi.json").status_code, 200)
