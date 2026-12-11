"""Run by test_chat.py in a new interpreter: start the app and ask about 1077 first."""

import json
import sys

from fastapi.testclient import TestClient
from support import FakeAnthropic

from support_chat.app import create_app

with TestClient(create_app(FakeAnthropic())) as app:
    json.dump(app.post("/api/chat", json={"message": "Where is order #1077?"}).json(), sys.stdout)
