import os

# Importing agent_debugger_api.main requires SESSION_SECRET (auth/settings.py).
# Tests that do not set one get this test-only value; it signs nothing real.
os.environ.setdefault("SESSION_SECRET", "test-only-session-secret-0123456789abcdef")

# Investigator settings come from the repo-root .env too. A developer's real key and
# provider must never reach a test: that would be a billed model call.
from agent_debugger_api.config import InvestigatorSettings

InvestigatorSettings.model_config["env_file"] = None
for _name in InvestigatorSettings.model_fields:
    os.environ.pop(_name.upper(), None)
