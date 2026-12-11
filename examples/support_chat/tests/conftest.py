import pytest
from support import Ingest


@pytest.fixture
def ingest(monkeypatch):
    """A stand-in for POST /api/v1/traces on loopback, which the SDK exports to."""
    with Ingest() as server:
        monkeypatch.setenv("AGENT_DEBUGGER_ENDPOINT", server.endpoint)
        monkeypatch.setenv("AGENT_DEBUGGER_API_KEY", "adbg_sk_test")
        monkeypatch.delenv("DEBUGGER_UI_URL", raising=False)
        monkeypatch.delenv("SUPPORT_MODEL", raising=False)
        yield server
